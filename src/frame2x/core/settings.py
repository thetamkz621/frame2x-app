"""Persistent user settings shared by the GUI and the headless runner.

Settings live outside the workspace so changing the workspace does not lose
tool paths or UI preferences. The file is plain JSON so it can be inspected
and edited without the GUI; the CLI reads the same file.

Only the file location is controlled by FRAME2X_SETTINGS here. Existing
FRAME2X_* environment variables for tools, cache size, history retention and
failure capacity remain in their modules and take precedence over this file
when callers resolve effective values.
"""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..paths import settings_path

SETTINGS_FORMAT = "frame2x.settings"
SETTINGS_VERSION = 1

# Keep runtime defaults in one place; cache/history/artifacts/failures import
# these names so the settings file and the runtime cannot drift apart.
DEFAULT_CACHE_LIMIT_BYTES = 8 * 1024**3
DEFAULT_MAX_RUNS = 100
DEFAULT_KEEP_RUNS = 1
DEFAULT_MAX_ENTRIES = 500
DEFAULT_CPU_WORKERS = 3
DEFAULT_LANGUAGE = "system"
DEFAULT_THEME = "dark"
DEFAULT_RIFE_JOBS = "1:2:2"
DEFAULT_REALCUGAN_JOBS = "1:2:2"
DEFAULT_REALCUGAN_TILE = 0

_JOB_PATTERN = re.compile(r"^\d+(?::\d+){1,2}$")
_THEMES = {"dark", "light"}


class SettingsError(ValueError):
    """The settings file exists but cannot be parsed or is unsupported."""


def _text(value: Any, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _optional_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _integer(value: Any, default: int, minimum: int | None = None) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError):
        return default
    if minimum is not None and result < minimum:
        return default
    return result


def _int_list(value: Any) -> list[int]:
    if not isinstance(value, list):
        return []
    result: list[int] = []
    for item in value:
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number not in result:
            result.append(number)
    return result


def _jobs(value: Any, default: str) -> str:
    text = _text(value).strip()
    return text if _JOB_PATTERN.fullmatch(text) else default


def _theme(value: Any) -> str:
    text = _text(value)
    return text if text in _THEMES else DEFAULT_THEME


@dataclass
class ToolSettings:
    ffmpeg: str = ""
    ffprobe: str = ""
    rife: str = ""
    realcugan: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "ffmpeg": self.ffmpeg,
            "ffprobe": self.ffprobe,
            "rife": self.rife,
            "realcugan": self.realcugan,
        }

    @classmethod
    def from_dict(cls, payload: Any) -> ToolSettings:
        data = payload if isinstance(payload, dict) else {}
        return cls(
            ffmpeg=_text(data.get("ffmpeg")),
            ffprobe=_text(data.get("ffprobe")),
            rife=_text(data.get("rife")),
            realcugan=_text(data.get("realcugan")),
        )


@dataclass
class ModelSettings:
    rife: str = ""
    realcugan: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"rife": self.rife, "realcugan": self.realcugan}

    @classmethod
    def from_dict(cls, payload: Any) -> ModelSettings:
        data = payload if isinstance(payload, dict) else {}
        return cls(rife=_text(data.get("rife")), realcugan=_text(data.get("realcugan")))


@dataclass
class RuntimeSettings:
    cpu_workers: int = DEFAULT_CPU_WORKERS
    gpu_devices: list[int] = field(default_factory=list)
    cache_max_bytes: int = DEFAULT_CACHE_LIMIT_BYTES
    history_max_runs: int = DEFAULT_MAX_RUNS
    keep_runs: int = DEFAULT_KEEP_RUNS
    failure_max_entries: int = DEFAULT_MAX_ENTRIES

    def to_dict(self) -> dict[str, Any]:
        return {
            "cpu_workers": self.cpu_workers,
            "gpu_devices": list(self.gpu_devices),
            "cache_max_bytes": self.cache_max_bytes,
            "history_max_runs": self.history_max_runs,
            "keep_runs": self.keep_runs,
            "failure_max_entries": self.failure_max_entries,
        }

    @classmethod
    def from_dict(cls, payload: Any) -> RuntimeSettings:
        data = payload if isinstance(payload, dict) else {}
        return cls(
            cpu_workers=_integer(data.get("cpu_workers"), DEFAULT_CPU_WORKERS, 1),
            gpu_devices=_int_list(data.get("gpu_devices")),
            cache_max_bytes=_integer(data.get("cache_max_bytes"), DEFAULT_CACHE_LIMIT_BYTES, 0),
            history_max_runs=_integer(data.get("history_max_runs"), DEFAULT_MAX_RUNS, 0),
            keep_runs=_integer(data.get("keep_runs"), DEFAULT_KEEP_RUNS, 0),
            failure_max_entries=_integer(data.get("failure_max_entries"), DEFAULT_MAX_ENTRIES, 1),
        )


@dataclass
class UiSettings:
    language: str = DEFAULT_LANGUAGE
    theme: str = DEFAULT_THEME

    def to_dict(self) -> dict[str, str]:
        return {"language": self.language, "theme": self.theme}

    @classmethod
    def from_dict(cls, payload: Any) -> UiSettings:
        data = payload if isinstance(payload, dict) else {}
        language = _text(data.get("language"), DEFAULT_LANGUAGE).strip() or DEFAULT_LANGUAGE
        return cls(language=language, theme=_theme(data.get("theme")))


@dataclass
class PerformanceSettings:
    rife_jobs: str = DEFAULT_RIFE_JOBS
    realcugan_jobs: str = DEFAULT_REALCUGAN_JOBS
    realcugan_tile: int = DEFAULT_REALCUGAN_TILE

    def to_dict(self) -> dict[str, Any]:
        return {
            "rife_jobs": self.rife_jobs,
            "realcugan_jobs": self.realcugan_jobs,
            "realcugan_tile": self.realcugan_tile,
        }

    @classmethod
    def from_dict(cls, payload: Any) -> PerformanceSettings:
        data = payload if isinstance(payload, dict) else {}
        return cls(
            rife_jobs=_jobs(data.get("rife_jobs"), DEFAULT_RIFE_JOBS),
            realcugan_jobs=_jobs(data.get("realcugan_jobs"), DEFAULT_REALCUGAN_JOBS),
            realcugan_tile=_integer(data.get("realcugan_tile"), DEFAULT_REALCUGAN_TILE, 0),
        )


@dataclass
class Settings:
    workspace: str | None = None
    tool_root: str = ""
    tools: ToolSettings = field(default_factory=ToolSettings)
    models: ModelSettings = field(default_factory=ModelSettings)
    runtime: RuntimeSettings = field(default_factory=RuntimeSettings)
    ui: UiSettings = field(default_factory=UiSettings)
    performance: PerformanceSettings = field(default_factory=PerformanceSettings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": SETTINGS_FORMAT,
            "version": SETTINGS_VERSION,
            "workspace": self.workspace,
            "tool_root": self.tool_root,
            "tools": self.tools.to_dict(),
            "models": self.models.to_dict(),
            "runtime": self.runtime.to_dict(),
            "ui": self.ui.to_dict(),
            "performance": self.performance.to_dict(),
        }

    @classmethod
    def from_dict(cls, payload: Any) -> Settings:
        data = payload if isinstance(payload, dict) else {}
        return cls(
            workspace=_optional_text(data.get("workspace")),
            tool_root=_text(data.get("tool_root")),
            tools=ToolSettings.from_dict(data.get("tools")),
            models=ModelSettings.from_dict(data.get("models")),
            runtime=RuntimeSettings.from_dict(data.get("runtime")),
            ui=UiSettings.from_dict(data.get("ui")),
            performance=PerformanceSettings.from_dict(data.get("performance")),
        )


def _migrate(payload: dict[str, Any], version: int) -> dict[str, Any]:
    """Return a current-version payload; add explicit steps when needed."""
    if version == SETTINGS_VERSION:
        return payload
    # There is no older format yet. Keep the hook so v2 can add a conversion
    # without changing SettingsStore.load().
    return payload


class SettingsStore:
    """Reads and writes one settings JSON file."""

    _lock = threading.Lock()

    def __init__(self, path: str | Path | None = None) -> None:
        target = Path(path).expanduser() if path is not None else settings_path()
        self.path = target.resolve()

    def load(self) -> Settings:
        if not self.path.exists():
            return Settings()
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SettingsError(f"无法读取设置文件 {self.path}: {exc}") from exc
        if not isinstance(payload, dict):
            raise SettingsError(f"设置文件格式无效: {self.path}")
        if payload.get("format") != SETTINGS_FORMAT:
            raise SettingsError(f"设置文件格式标识无效: {self.path}")
        try:
            version = int(payload.get("version", SETTINGS_VERSION))
        except (TypeError, ValueError) as exc:
            raise SettingsError(f"设置文件版本无效: {self.path}") from exc
        if version < 1 or version > SETTINGS_VERSION:
            raise SettingsError(
                f"设置文件版本 {version} 不受支持（当前 {SETTINGS_VERSION}）: {self.path}"
            )
        if version < SETTINGS_VERSION:
            payload = _migrate(payload, version)
        return Settings.from_dict(payload)

    def save(self, settings: Settings) -> Path:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
            try:
                temporary.write_text(
                    json.dumps(settings.to_dict(), ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                os.replace(temporary, self.path)
            finally:
                try:
                    temporary.unlink()
                except OSError:
                    pass
        return self.path


def workspace_path(settings: Settings, base: Path | None = None) -> Path | None:
    """Resolve the configured workspace, or None to use the platform default."""
    if not settings.workspace:
        return None
    path = Path(settings.workspace).expanduser()
    if not path.is_absolute():
        path = (base or Path.cwd()) / path
    return path.resolve()


def load_quiet(path: str | Path | None = None) -> Settings:
    """Load settings for runtime limits, falling back to defaults on errors."""
    try:
        return SettingsStore(path).load()
    except SettingsError:
        return Settings()
