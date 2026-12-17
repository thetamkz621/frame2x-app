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
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..paths import settings_path
from .i18n import tr
from .migrations import MigrationError, backup_if_older, migrate, register_format

SETTINGS_FORMAT = "frame2x.settings"
SETTINGS_VERSION = 1
register_format(SETTINGS_FORMAT, SETTINGS_VERSION, {}, "设置")

# Keep runtime defaults in one place; cache/history/artifacts/failures import
# these names so the settings file and the runtime cannot drift apart.
DEFAULT_CACHE_LIMIT_BYTES = 8 * 1024**3
DEFAULT_MAX_RUNS = 100
DEFAULT_KEEP_RUNS = 1
DEFAULT_CPU_WORKERS = 3
DEFAULT_LANGUAGE = "system"
DEFAULT_THEME = "dark"
DEFAULT_SNAP_TO_NODES = True
DEFAULT_REALCUGAN_TILE = 0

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


def _boolean(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def _theme(value: Any) -> str:
    text = _text(value)
    return text if text in _THEMES else DEFAULT_THEME


@dataclass
class ToolSettings:
    ffmpeg: str = ""
    ffprobe: str = ""
    rife: str = ""
    realcugan: str = ""
    anime4kcpp: str = ""
    realesrgan: str = ""
    realsr: str = ""
    srmd: str = ""
    waifu2x: str = ""
    cain: str = ""
    dain: str = ""
    ifrnet: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "ffmpeg": self.ffmpeg,
            "ffprobe": self.ffprobe,
            "rife": self.rife,
            "realcugan": self.realcugan,
            "anime4kcpp": self.anime4kcpp,
            "realesrgan": self.realesrgan,
            "realsr": self.realsr,
            "srmd": self.srmd,
            "waifu2x": self.waifu2x,
            "cain": self.cain,
            "dain": self.dain,
            "ifrnet": self.ifrnet,
        }

    @classmethod
    def from_dict(cls, payload: Any) -> ToolSettings:
        data = payload if isinstance(payload, dict) else {}
        return cls(
            ffmpeg=_text(data.get("ffmpeg")),
            ffprobe=_text(data.get("ffprobe")),
            rife=_text(data.get("rife")),
            realcugan=_text(data.get("realcugan")),
            anime4kcpp=_text(data.get("anime4kcpp")),
            realesrgan=_text(data.get("realesrgan")),
            realsr=_text(data.get("realsr")),
            srmd=_text(data.get("srmd")),
            waifu2x=_text(data.get("waifu2x")),
            cain=_text(data.get("cain")),
            dain=_text(data.get("dain")),
            ifrnet=_text(data.get("ifrnet")),
        )


@dataclass
class ModelSettings:
    rife: str = ""
    realcugan: str = ""
    realesrgan: str = ""
    realsr: str = ""
    srmd: str = ""
    waifu2x: str = ""
    cain: str = ""
    dain: str = ""
    ifrnet: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "rife": self.rife,
            "realcugan": self.realcugan,
            "realesrgan": self.realesrgan,
            "realsr": self.realsr,
            "srmd": self.srmd,
            "waifu2x": self.waifu2x,
            "cain": self.cain,
            "dain": self.dain,
            "ifrnet": self.ifrnet,
        }

    @classmethod
    def from_dict(cls, payload: Any) -> ModelSettings:
        data = payload if isinstance(payload, dict) else {}
        return cls(
            rife=_text(data.get("rife")),
            realcugan=_text(data.get("realcugan")),
            realesrgan=_text(data.get("realesrgan")),
            realsr=_text(data.get("realsr")),
            srmd=_text(data.get("srmd")),
            waifu2x=_text(data.get("waifu2x")),
            cain=_text(data.get("cain")),
            dain=_text(data.get("dain")),
            ifrnet=_text(data.get("ifrnet")),
        )


@dataclass
class RuntimeSettings:
    cpu_workers: int = DEFAULT_CPU_WORKERS
    cache_max_bytes: int = DEFAULT_CACHE_LIMIT_BYTES
    history_max_runs: int = DEFAULT_MAX_RUNS
    keep_runs: int = DEFAULT_KEEP_RUNS

    def to_dict(self) -> dict[str, Any]:
        return {
            "cpu_workers": self.cpu_workers,
            "cache_max_bytes": self.cache_max_bytes,
            "history_max_runs": self.history_max_runs,
            "keep_runs": self.keep_runs,
        }

    @classmethod
    def from_dict(cls, payload: Any) -> RuntimeSettings:
        data = payload if isinstance(payload, dict) else {}
        return cls(
            cpu_workers=_integer(data.get("cpu_workers"), DEFAULT_CPU_WORKERS, 1),
            cache_max_bytes=_integer(data.get("cache_max_bytes"), DEFAULT_CACHE_LIMIT_BYTES, 0),
            history_max_runs=_integer(data.get("history_max_runs"), DEFAULT_MAX_RUNS, 0),
            keep_runs=_integer(data.get("keep_runs"), DEFAULT_KEEP_RUNS, 0),
        )


@dataclass
class UiSettings:
    language: str = DEFAULT_LANGUAGE
    theme: str = DEFAULT_THEME
    snap_to_nodes: bool = DEFAULT_SNAP_TO_NODES

    def to_dict(self) -> dict[str, Any]:
        return {
            "language": self.language,
            "theme": self.theme,
            "snap_to_nodes": self.snap_to_nodes,
        }

    @classmethod
    def from_dict(cls, payload: Any) -> UiSettings:
        data = payload if isinstance(payload, dict) else {}
        language = _text(data.get("language"), DEFAULT_LANGUAGE).strip() or DEFAULT_LANGUAGE
        return cls(
            language=language,
            theme=_theme(data.get("theme")),
            snap_to_nodes=_boolean(
                data.get("snap_to_nodes"), DEFAULT_SNAP_TO_NODES
            ),
        )


@dataclass
class PerformanceSettings:
    realcugan_tile: int = DEFAULT_REALCUGAN_TILE

    def to_dict(self) -> dict[str, Any]:
        return {"realcugan_tile": self.realcugan_tile}

    @classmethod
    def from_dict(cls, payload: Any) -> PerformanceSettings:
        data = payload if isinstance(payload, dict) else {}
        return cls(
            realcugan_tile=_integer(
                data.get("realcugan_tile"), DEFAULT_REALCUGAN_TILE, 0
            )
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
            raise SettingsError(
                tr("无法读取设置文件 {}: {}", self.path, exc)
            ) from exc
        if not isinstance(payload, dict):
            raise SettingsError(tr("设置文件格式无效: {}", self.path))
        try:
            payload = migrate(payload, SETTINGS_FORMAT)
        except MigrationError as exc:
            raise SettingsError(f"{exc}: {self.path}") from exc
        return Settings.from_dict(payload)

    def save(self, settings: Settings) -> Path:
        with self._lock:
            backup_if_older(self.path, SETTINGS_VERSION)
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
