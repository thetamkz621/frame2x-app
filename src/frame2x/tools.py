"""Discovery of external tools and their model directories.

Binaries are resolved with the following precedence:

1. explicit FRAME2X_* environment variables for the tool;
2. explicit paths in the user settings file;
3. FRAME2X_TOOLS, the settings tool_root, then tools/ under the application,
   the user data directory and the current directory;
4. PATH.

A configured environment variable or settings path that does not exist stops
the lookup instead of falling through.  The .tools/ directory is not searched.

The settings file is read without importing Qt so the headless runner and the
GUI share exactly the same discovery rules. Every lookup is cached for the
lifetime of the process; call clear_tool_cache() after changing the
environment or saving settings.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .core.executor import ExecutionError
from .core.i18n import tr
from .core.settings import Settings, SettingsError, SettingsStore
from .paths import app_root, user_data_root

APP_ROOT = app_root()

_ENV_VARS = {
    "ffmpeg": "FRAME2X_FFMPEG",
    "ffprobe": "FRAME2X_FFPROBE",
    "rife": "FRAME2X_RIFE",
    "realcugan": "FRAME2X_REALCUGAN",
    "anime4kcpp": "FRAME2X_ANIME4KCPP",
    "realesrgan": "FRAME2X_REALESRGAN",
    "realsr": "FRAME2X_REALSR",
    "srmd": "FRAME2X_SRMD",
    "waifu2x": "FRAME2X_WAIFU2X",
    "cain": "FRAME2X_CAIN",
    "dain": "FRAME2X_DAIN",
    "ifrnet": "FRAME2X_IFRNET",
}

_TOOL_LABELS = {
    "ffmpeg": "FFmpeg",
    "ffprobe": "FFprobe",
    "rife": "RIFE",
    "realcugan": "Real-CUGAN",
    "anime4kcpp": "Anime4KCPP",
    "realesrgan": "Real-ESRGAN",
    "realsr": "RealSR",
    "srmd": "SRMD",
    "waifu2x": "waifu2x",
    "cain": "CAIN",
    "dain": "DAIN",
    "ifrnet": "IFRNet",
}

_EXE_SUFFIX = ".exe" if os.name == "nt" else ""
_SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_NCNN_BINARY_SPECS = {
    "rife": (
        ("rife",),
        ("rife-ncnn-vulkan" + _EXE_SUFFIX, "rife-ncnn-vulkan"),
    ),
    "realcugan": (
        ("realcugan", "real-cugan"),
        ("realcugan-ncnn-vulkan" + _EXE_SUFFIX, "realcugan-ncnn-vulkan"),
    ),
    "realesrgan": (
        ("realesrgan", "real-esrgan"),
        ("realesrgan-ncnn-vulkan" + _EXE_SUFFIX, "realesrgan-ncnn-vulkan"),
    ),
    "realsr": (
        ("realsr",),
        ("realsr-ncnn-vulkan" + _EXE_SUFFIX, "realsr-ncnn-vulkan"),
    ),
    "srmd": (
        ("srmd",),
        ("srmd-ncnn-vulkan" + _EXE_SUFFIX, "srmd-ncnn-vulkan"),
    ),
    "waifu2x": (
        ("waifu2x",),
        ("waifu2x-ncnn-vulkan" + _EXE_SUFFIX, "waifu2x-ncnn-vulkan"),
    ),
    "cain": (
        ("cain",),
        ("cain-ncnn-vulkan" + _EXE_SUFFIX, "cain-ncnn-vulkan"),
    ),
    "dain": (
        ("dain",),
        ("dain-ncnn-vulkan" + _EXE_SUFFIX, "dain-ncnn-vulkan"),
    ),
    "ifrnet": (
        ("ifrnet",),
        ("ifrnet-ncnn-vulkan" + _EXE_SUFFIX, "ifrnet-ncnn-vulkan"),
    ),
}
_MODEL_PREFIXES = {
    "rife": ("rife",),
    "realcugan": ("models",),
    "realesrgan": ("models",),
    "realsr": ("models",),
    "srmd": ("models",),
    "waifu2x": ("models",),
    "cain": ("cain", "models"),
    "dain": ("best", "models"),
    "ifrnet": ("ifrnet", "models"),
}
_CACHE: dict[str, Path | None] = {}
_WHICH_CACHE: dict[str, Path | None] = {}
_SETTINGS: Settings | None = None
_SETTINGS_PATH: Path | None = None
_SETTINGS_ERROR = ""

# Hardware encoders are identified by their stable FFmpeg encoder names.
# Each value lists the pixel formats that are meaningful for this codec family;
# runtime probing still decides which formats the current GPU/driver supports.
_SOFTWARE_VIDEO_ENCODERS = frozenset({"libx264", "libx265", "libsvtav1"})
_AUDIO_ENCODERS = frozenset({"aac", "libopus", "flac"})
_HARDWARE_ENCODERS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "h264_nvenc": ("nvidia", "h264", ("yuv420p", "p010le", "p210le")),
    "hevc_nvenc": ("nvidia", "hevc", ("yuv420p", "p010le", "p210le")),
    "av1_nvenc": ("nvidia", "av1", ("yuv420p", "p010le")),
    "h264_qsv": ("intel", "h264", ("nv12",)),
    "hevc_qsv": ("intel", "hevc", ("nv12", "p010le", "yuyv422", "y210le")),
    "av1_qsv": ("intel", "av1", ("nv12", "p010le")),
    "h264_amf": ("amd", "h264", ("yuv420p",)),
    "hevc_amf": ("amd", "hevc", ("yuv420p", "p010le")),
    "av1_amf": ("amd", "av1", ("yuv420p", "p010le")),
}
_HARDWARE_PROBE_LOCK = threading.Lock()
_HARDWARE_PROBE_DONE = threading.Event()
_HARDWARE_PROBE_RUNNING = False
_HARDWARE_PROBED = False
_HARDWARE_ENCODER_FORMATS: dict[str, frozenset[str]] = {}
_HARDWARE_SOFTWARE_ENCODERS: frozenset[str] | None = None
_HARDWARE_AUDIO_ENCODERS: frozenset[str] | None = None
_HARDWARE_FFMPEG_PATH: Path | None = None
_HARDWARE_PROBED_AT = 0.0
_HARDWARE_FROM_CACHE = False

_HARDWARE_CACHE_FILENAME = "ffmpeg-hardware.json"
_HARDWARE_CACHE_FORMAT = "frame2x.ffmpeg-hardware"
_HARDWARE_CACHE_VERSION = 2
_HARDWARE_PROBE_VERSION = 2


class ToolNotFoundError(ExecutionError):
    """Raised when an external program required by a node is unavailable."""


@dataclass(frozen=True)
class ToolStatus:
    """The result of checking one external tool."""

    key: str
    label: str
    path: Path | None
    source: str
    models: tuple[Path, ...] = ()
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.path is not None and not self.error


@dataclass(frozen=True)
class HardwareCapabilities:
    """Encoder support for one FFmpeg executable.

    ``encoders`` maps hardware encoders to verified pixel formats.
    ``software_video_encoders`` and ``audio_encoders`` contain the known
    software encoders reported by ``ffmpeg -encoders``. ``None`` means that
    the list could not be read, while an empty set is a successful result.
    """

    encoders: dict[str, frozenset[str]]
    ffmpeg_path: Path | None = None
    probed_at: float = 0.0
    from_cache: bool = False
    software_video_encoders: frozenset[str] | None = None
    audio_encoders: frozenset[str] | None = None


@dataclass(frozen=True)
class EnvironmentReport:
    """Tool and settings status used by the GUI and --check-env."""

    settings_path: Path
    settings_error: str
    tools: tuple[ToolStatus, ...]

    @property
    def ok(self) -> bool:
        return not self.settings_error and all(tool.ok for tool in self.tools)

    def status(self, key: str) -> ToolStatus | None:
        for tool in self.tools:
            if tool.key == key:
                return tool
        return None


def _load_settings() -> tuple[Settings, Path, str]:
    """Return settings, the settings-file directory, and a load error."""
    global _SETTINGS, _SETTINGS_PATH, _SETTINGS_ERROR
    if _SETTINGS is not None and _SETTINGS_PATH is not None:
        return _SETTINGS, _SETTINGS_PATH.parent, _SETTINGS_ERROR
    store = SettingsStore()
    _SETTINGS_PATH = store.path
    try:
        _SETTINGS = store.load()
        _SETTINGS_ERROR = ""
    except SettingsError as exc:
        _SETTINGS = Settings()
        _SETTINGS_ERROR = str(exc)
    return _SETTINGS, _SETTINGS_PATH.parent, _SETTINGS_ERROR


def _setting_path(value: str, base: Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    return path


def _env_path(key: str) -> tuple[Path | None, bool]:
    """Return (path, was_set); a set-but-missing path blocks fallback."""
    raw = os.environ.get(_ENV_VARS[key])
    if raw is None or not raw.strip():
        return None, False
    path = Path(raw).expanduser()
    return (path.resolve() if path.is_file() else None), True


def _search_roots(
    settings: Settings | None = None,
    base: Path | None = None,
) -> list[tuple[Path, str]]:
    if settings is None or base is None:
        loaded, loaded_base, _ = _load_settings()
        settings = settings or loaded
        base = base or loaded_base
    roots: list[tuple[Path, str]] = []
    env_root = os.environ.get("FRAME2X_TOOLS")
    if env_root:
        roots.append((_setting_path(env_root, Path.cwd()), "env-tools"))
    if settings.tool_root:
        roots.append((_setting_path(settings.tool_root, base), "settings-tools"))
    roots.extend(
        [
            (APP_ROOT / "tools", "app-tools"),
            (user_data_root() / "tools", "user-tools"),
            (Path.cwd() / "tools", "cwd-tools"),
        ]
    )
    unique: list[tuple[Path, str]] = []
    seen: set[Path] = set()
    for root, source in roots:
        resolved = root.resolve()
        if resolved in seen or not resolved.is_dir():
            continue
        seen.add(resolved)
        unique.append((resolved, source))
    return unique


def tool_search_roots() -> list[Path]:
    """Directories that may contain unpacked tool bundles."""
    return [root for root, _source in _search_roots()]


def _iter_tool_files(root: Path, prefix: str, names: tuple[str, ...]):
    try:
        children = list(root.iterdir())
    except OSError:
        return
    for child in children:
        if not child.name.lower().startswith(prefix):
            continue
        if child.is_file() and child.name.lower() in names:
            yield child
            continue
        if not child.is_dir():
            continue
        for pattern in ("*", "bin/*"):
            for candidate in child.glob(pattern):
                if candidate.is_file() and candidate.name.lower() in names:
                    yield candidate


def _which_candidates(
    names: tuple[str, ...], *, windows: bool | None = None
) -> tuple[str, ...]:
    """Deduplicate executable names before querying PATH.

    On Windows ``shutil.which`` already expands PATHEXT, so probing both
    ``tool.exe`` and ``tool`` doubles a costly directory scan.  Prefer one
    extensionless candidate there; on POSIX the generated names are already
    identical and are deduplicated as well.
    """

    if windows is None:
        windows = os.name == "nt"
    candidates: list[str] = []
    seen: set[str] = set()
    for name in names:
        candidate = (
            name[:-4]
            if windows and name.lower().endswith(".exe")
            else name
        )
        key = candidate.lower() if windows else candidate
        if not key or key in seen:
            continue
        seen.add(key)
        candidates.append(candidate)
    return tuple(candidates)


def _which(name: str) -> Path | None:
    """Return a cached PATH lookup, including negative results."""

    key = name.lower() if os.name == "nt" else name
    if key in _WHICH_CACHE:
        return _WHICH_CACHE[key]
    found = shutil.which(name)
    path = Path(found).resolve() if found else None
    _WHICH_CACHE[key] = path
    return path


def _find_binary(
    prefixes: tuple[str, ...],
    names: tuple[str, ...],
    settings: Settings | None = None,
    base: Path | None = None,
) -> tuple[Path | None, str]:
    roots = _search_roots(settings, base)
    for prefix in prefixes:
        for root, source in roots:
            for candidate in _iter_tool_files(root, prefix, names):
                return candidate.resolve(), source
    for name in _which_candidates(names):
        found = _which(name)
        if found is not None:
            return found, "path"
    return None, "missing"


def _resolve_binary(
    key: str,
    settings: Settings | None = None,
    base: Path | None = None,
) -> tuple[Path | None, str]:
    env_path, env_set = _env_path(key)
    if env_set:
        return env_path, "env"

    if settings is None or base is None:
        loaded, loaded_base, _ = _load_settings()
        settings = settings or loaded
        base = base or loaded_base
    configured = getattr(settings.tools, key, "")
    if configured:
        path = _setting_path(configured, base)
        return (path.resolve() if path.is_file() else None), "settings"

    if key == "ffprobe":
        ffmpeg, _source = _resolve_binary("ffmpeg", settings, base)
        if ffmpeg is not None:
            sibling = ffmpeg.parent / ("ffprobe" + _EXE_SUFFIX)
            if sibling.is_file():
                return sibling.resolve(), "ffmpeg-sibling"
        return _find_binary(
            ("ffmpeg",),
            ("ffprobe" + _EXE_SUFFIX, "ffprobe"),
            settings,
            base,
        )

    if key == "ffmpeg":
        return _find_binary(
            ("ffmpeg",), ("ffmpeg" + _EXE_SUFFIX, "ffmpeg"), settings, base
        )
    if key == "anime4kcpp":
        names = tuple(
            dict.fromkeys(
                (
                    "ac_cli" + _EXE_SUFFIX,
                    "ac_cli",
                    "anime4kcpp" + _EXE_SUFFIX,
                    "anime4kcpp",
                )
            )
        )
        return _find_binary(
            ("anime4kcpp", "ac_cli"),
            names,
            settings,
            base,
        )
    if key in _NCNN_BINARY_SPECS:
        return _find_binary(*_NCNN_BINARY_SPECS[key], settings=settings, base=base)
    raise KeyError(key)  # pragma: no cover - programming error


def binary_path(key: str) -> Path | None:
    """Return the resolved path of an external binary, or None."""
    if key in _CACHE:
        return _CACHE[key]
    path, _source = _resolve_binary(key)
    _CACHE[key] = path
    return path


def require_binary(key: str, label: str) -> Path:
    path = binary_path(key)
    if path is None:
        raise ToolNotFoundError(
            tr(
                "找不到 {}。请在设置中指定路径、把程序放到 tools/ 目录，或设置环境变量 {}。",
                label,
                _ENV_VARS[key],
            )
        )
    return path


def clear_tool_cache() -> None:
    global _SETTINGS, _SETTINGS_PATH, _SETTINGS_ERROR
    global _HARDWARE_PROBED, _HARDWARE_PROBE_RUNNING
    global _HARDWARE_FFMPEG_PATH, _HARDWARE_PROBED_AT, _HARDWARE_FROM_CACHE
    global _HARDWARE_SOFTWARE_ENCODERS, _HARDWARE_AUDIO_ENCODERS
    _CACHE.clear()
    _WHICH_CACHE.clear()
    _SETTINGS = None
    _SETTINGS_PATH = None
    _SETTINGS_ERROR = ""
    with _HARDWARE_PROBE_LOCK:
        _HARDWARE_PROBED = False
        _HARDWARE_PROBE_RUNNING = False
        _HARDWARE_PROBE_DONE.clear()
        _HARDWARE_ENCODER_FORMATS.clear()
        _HARDWARE_SOFTWARE_ENCODERS = None
        _HARDWARE_AUDIO_ENCODERS = None
        _HARDWARE_FFMPEG_PATH = None
        _HARDWARE_PROBED_AT = 0.0
        _HARDWARE_FROM_CACHE = False
    try:
        from . import anime4kcpp
    except ImportError:
        pass
    else:
        anime4kcpp.clear_probe_cache()


def _is_model_dir(path: Path) -> bool:
    try:
        return path.is_dir() and any(path.glob("*.param"))
    except OSError:
        return False


def _models_under(root: Path, prefixes: tuple[str, ...]) -> list[Path]:
    if _is_model_dir(root):
        return [root]
    try:
        children = sorted(root.iterdir())
    except OSError:
        return []
    result: list[Path] = []
    for child in children:
        if (
            child.is_dir()
            and any(child.name.lower().startswith(prefix.lower()) for prefix in prefixes)
            and _is_model_dir(child)
        ):
            result.append(child)
    return result


def _model_dirs(
    kind: str,
    settings: Settings | None = None,
    base: Path | None = None,
    *,
    binary: Path | None = None,
    binary_known: bool = False,
) -> list[Path]:
    global_lookup = settings is None and base is None
    if settings is None or base is None:
        loaded, loaded_base, _ = _load_settings()
        settings = settings or loaded
        base = base or loaded_base
    explicit = getattr(settings.models, kind, "")
    prefixes = _MODEL_PREFIXES.get(kind, ("models",))
    if explicit:
        return _models_under(_setting_path(explicit, base), prefixes)

    if binary_known:
        exe = binary
    elif global_lookup:
        exe = binary_path(kind)
    else:
        exe, _source = _resolve_binary(kind, settings, base)
    bases = [exe.parent] if exe else []
    bases.extend(root for root, _source in _search_roots(settings, base))
    dirs: list[Path] = []
    seen: set[Path] = set()
    for base in bases:
        for candidate in _models_under(base, prefixes):
            resolved = candidate.resolve()
            if resolved not in seen:
                seen.add(resolved)
                dirs.append(candidate)
    return dirs


def rife_models() -> list[tuple[str, Path]]:
    """Available RIFE model directories as (label, path)."""
    return [(path.name, path) for path in _model_dirs("rife")]


def realcugan_models() -> list[tuple[str, Path]]:
    labels = {"models-se": "models-se (通用)", "models-pro": "models-pro (保守)"}
    return [(labels.get(path.name, path.name), path) for path in _model_dirs("realcugan")]


def realesrgan_models() -> list[tuple[str, Path]]:
    return [(path.name, path) for path in _model_dirs("realesrgan")]


_REALESRGAN_SCALE_SUFFIX = re.compile(r"-x[234]$", re.IGNORECASE)


def realesrgan_model_names(model_dir: str | Path) -> list[str]:
    """Model names inferred from Real-ESRGAN ``*.param`` files."""
    directory = Path(model_dir)
    try:
        files = list(directory.glob("*.param"))
    except OSError:
        return []
    names = {
        _REALESRGAN_SCALE_SUFFIX.sub("", path.stem)
        for path in files
        if path.is_file()
    }
    return sorted(name for name in names if name)


def realesrgan_model_selection(model_dir: str | Path, model_name: str) -> str:
    return json.dumps(
        [str(Path(model_dir).resolve()), model_name],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def parse_realesrgan_model_selection(value: str) -> tuple[Path, str] | None:
    try:
        payload = json.loads(value)
    except (TypeError, ValueError):
        return None
    if (
        not isinstance(payload, list)
        or len(payload) != 2
        or not all(isinstance(item, str) and item for item in payload)
    ):
        return None
    return Path(payload[0]), payload[1]


def realesrgan_model_choices() -> list[tuple[str, str]]:
    directories = realesrgan_models()
    if not directories:
        return []
    _label, directory = directories[0]
    return [
        (
            name,
            realesrgan_model_selection(directory, name),
        )
        for name in realesrgan_model_names(directory)
    ]


def realsr_models() -> list[tuple[str, Path]]:
    labels = {
        "models-DF2K": "models-DF2K",
        "models-DF2K_JPEG": "models-DF2K_JPEG (JPEG)",
    }
    return [(labels.get(path.name, path.name), path) for path in _model_dirs("realsr")]


def srmd_models() -> list[tuple[str, Path]]:
    return [(path.name, path) for path in _model_dirs("srmd")]


def waifu2x_models() -> list[tuple[str, Path]]:
    labels = {
        "models-cunet": "models-cunet (通用)",
        "models-upconv_7_anime_style_art_rgb": "upconv-7 动画",
        "models-upconv_7_photo": "upconv-7 照片",
    }
    return [(labels.get(path.name, path.name), path) for path in _model_dirs("waifu2x")]


def cain_models() -> list[tuple[str, Path]]:
    return [(path.name, path) for path in _model_dirs("cain")]


def dain_models() -> list[tuple[str, Path]]:
    return [(path.name, path) for path in _model_dirs("dain")]


def ifrnet_models() -> list[tuple[str, Path]]:
    return [(path.name, path) for path in _model_dirs("ifrnet")]


def default_rife_model() -> str:
    models = rife_models()
    if not models:
        return ""
    for name, path in models:
        if name == "rife-v4.6":
            return str(path)
    return str(models[-1][1])


def default_realcugan_model() -> str:
    models = realcugan_models()
    if not models:
        return ""
    for _, path in models:
        if path.name == "models-se":
            return str(path)
    return str(models[0][1])


def default_model_for_tool(kind: str, preferred: tuple[str, ...] = ()) -> str:
    providers = {
        "realesrgan": realesrgan_models,
        "realsr": realsr_models,
        "srmd": srmd_models,
        "waifu2x": waifu2x_models,
        "cain": cain_models,
        "dain": dain_models,
        "ifrnet": ifrnet_models,
    }
    provider = providers.get(kind)
    if provider is None:
        return ""
    models = provider()
    if not models:
        return ""
    for name, path in models:
        if path.name in preferred:
            return str(path)
    return str(models[0][1])


def default_realesrgan_model() -> str:
    choices = realesrgan_model_choices()
    if not choices:
        return ""
    preferred = next(
        (value for label, value in choices if label.startswith("realesr-animevideov3")),
        choices[0][1],
    )
    return preferred


def default_realsr_model() -> str:
    return default_model_for_tool("realsr", ("models-DF2K_JPEG",))


def default_srmd_model() -> str:
    return default_model_for_tool("srmd", ("models-srmd",))


def default_waifu2x_model() -> str:
    return default_model_for_tool("waifu2x", ("models-cunet",))


def default_cain_model() -> str:
    return default_model_for_tool("cain", ("cain",))


def default_dain_model() -> str:
    return default_model_for_tool("dain", ("best",))


def default_ifrnet_model() -> str:
    return default_model_for_tool("ifrnet", ("IFRNet_Vimeo90K",))


def inspect_tool(key: str, settings: Settings, base: Path) -> ToolStatus:
    """Inspect one tool using an in-memory settings snapshot.

    This is used by the settings editor so status can follow unsaved path
    changes without swapping the process-wide settings cache.
    """
    path, source = _resolve_binary(key, settings, base)
    models: tuple[Path, ...] = ()
    if key in _MODEL_PREFIXES:
        models = tuple(
            _model_dirs(key, settings, base, binary=path, binary_known=True)
        )
    error = ""
    if path is None:
        if source == "env":
            error = tr("环境变量 {} 指定的文件不存在", _ENV_VARS[key])
        elif source == "settings":
            error = tr("设置文件中指定的路径不存在")
        else:
            error = tr("未找到可执行文件")
    elif key in _MODEL_PREFIXES and not models:
        error = tr("未找到模型目录（需包含 .param）")
    return ToolStatus(
        key=key,
        label=_TOOL_LABELS[key],
        path=path,
        source=source,
        models=models,
        error=error,
    )


def model_choice_pairs(kind: str) -> list[tuple[str, str]]:
    """Pairs suitable for a choice parameter: (label, stored value)."""
    if kind == "realesrgan":
        return realesrgan_model_choices()
    providers = {
        "rife": rife_models,
        "realcugan": realcugan_models,
        "realesrgan": realesrgan_models,
        "realsr": realsr_models,
        "srmd": srmd_models,
        "waifu2x": waifu2x_models,
        "cain": cain_models,
        "dain": dain_models,
        "ifrnet": ifrnet_models,
    }
    provider = providers.get(kind)
    if provider is None:
        return []
    sources = provider()
    return [(label, str(path)) for label, path in sources]


def check_environment(refresh: bool = False) -> EnvironmentReport:
    """Inspect settings, binaries and model directories without running tools."""
    if refresh:
        clear_tool_cache()
    settings_value, base, settings_error = _load_settings()
    tool_keys = (
        "ffmpeg",
        "ffprobe",
        "anime4kcpp",
        *_NCNN_BINARY_SPECS,
    )
    statuses = [inspect_tool(key, settings_value, base) for key in tool_keys]
    return EnvironmentReport(
        settings_path=_SETTINGS_PATH or Path(),
        settings_error=settings_error,
        tools=tuple(statuses),
    )


def _run_capture(cmd: list[str], timeout: float = 30.0) -> str:
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_SUBPROCESS_FLAGS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ToolNotFoundError(tr("无法执行 {}: {}", cmd[0], exc)) from exc
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"{cmd[0]} exited with {proc.returncode}")
    return proc.stdout


def _listed_codecs(ffmpeg: Path, kind: str) -> set[str] | None:
    try:
        output = _run_capture(
            [str(ffmpeg), "-hide_banner", f"-{kind}"], timeout=15.0
        )
    except (RuntimeError, ToolNotFoundError):
        return None
    names: set[str] = set()
    for line in output.splitlines():
        match = re.match(r"\s*[VAS][.A-Z]{5}\s+(\S+)\s+", line)
        if match:
            names.add(match.group(1))
    return names


def _probe_encoder(
    ffmpeg: Path, encoder: str, pixel_format: str, quality_args: list[str]
) -> bool:
    vendor = _HARDWARE_ENCODERS[encoder][0]
    command = [str(ffmpeg), "-hide_banner", "-nostdin", "-loglevel", "error"]
    if vendor == "intel":
        command += ["-init_hw_device", "qsv=hw"]
    command += [
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=320x240:r=1:d=0.1",
        "-pix_fmt",
        pixel_format,
    ]
    command += ["-frames:v", "1", "-an", "-c:v", encoder, *quality_args]
    command += ["-f", "null", "-"]
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10.0,
            creationflags=_SUBPROCESS_FLAGS,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def hardware_probe_cache_path() -> Path:
    """Return the persistent hardware probe cache path."""
    return SettingsStore().path.with_name(_HARDWARE_CACHE_FILENAME)


def _ffmpeg_cache_identity(ffmpeg: Path | None) -> dict[str, object] | None:
    if ffmpeg is None:
        return None
    try:
        stat = ffmpeg.stat()
    except OSError:
        return None
    return {
        "path": str(ffmpeg.resolve()),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }


def _read_hardware_probe_cache(ffmpeg: Path | None) -> HardwareCapabilities | None:
    identity = _ffmpeg_cache_identity(ffmpeg)
    if identity is None:
        return None
    try:
        payload = json.loads(hardware_probe_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("format") != _HARDWARE_CACHE_FORMAT
        or payload.get("version") != _HARDWARE_CACHE_VERSION
        or payload.get("probe_version") != _HARDWARE_PROBE_VERSION
        or payload.get("ffmpeg") != identity
    ):
        return None

    raw_encoders = payload.get("encoders")
    if not isinstance(raw_encoders, dict):
        return None
    encoders: dict[str, frozenset[str]] = {}
    for encoder, formats in raw_encoders.items():
        if encoder not in _HARDWARE_ENCODERS or not isinstance(formats, list):
            return None
        allowed = set(_HARDWARE_ENCODERS[encoder][2])
        if any(not isinstance(item, str) or item not in allowed for item in formats):
            return None
        if formats:
            encoders[encoder] = frozenset(formats)
    raw_software = payload.get("software_video_encoders")
    raw_audio = payload.get("audio_encoders")
    if not isinstance(raw_software, list) or not isinstance(raw_audio, list):
        return None
    if any(
        not isinstance(item, str) or item not in _SOFTWARE_VIDEO_ENCODERS
        for item in raw_software
    ):
        return None
    if any(not isinstance(item, str) or item not in _AUDIO_ENCODERS for item in raw_audio):
        return None
    try:
        probed_at = float(payload.get("probed_at", 0.0))
    except (TypeError, ValueError):
        probed_at = 0.0
    return HardwareCapabilities(
        encoders=encoders,
        ffmpeg_path=ffmpeg,
        probed_at=probed_at,
        from_cache=True,
        software_video_encoders=frozenset(raw_software),
        audio_encoders=frozenset(raw_audio),
    )


def _write_hardware_probe_cache(capabilities: HardwareCapabilities) -> None:
    identity = _ffmpeg_cache_identity(capabilities.ffmpeg_path)
    if (
        identity is None
        or capabilities.software_video_encoders is None
        or capabilities.audio_encoders is None
    ):
        return
    payload = {
        "format": _HARDWARE_CACHE_FORMAT,
        "version": _HARDWARE_CACHE_VERSION,
        "probe_version": _HARDWARE_PROBE_VERSION,
        "ffmpeg": identity,
        "probed_at": capabilities.probed_at,
        "software_video_encoders": sorted(capabilities.software_video_encoders),
        "audio_encoders": sorted(capabilities.audio_encoders),
        "encoders": {
            encoder: sorted(formats)
            for encoder, formats in sorted(capabilities.encoders.items())
            if formats
        },
    }
    path = hardware_probe_cache_path()
    temporary = path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    except OSError:
        pass
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass


def clear_hardware_probe_cache() -> None:
    """Remove the persisted hardware probe result, if it exists."""
    try:
        hardware_probe_cache_path().unlink()
    except OSError:
        pass


def _run_hardware_probe(ffmpeg: Path | None) -> HardwareCapabilities:
    encoder_results: dict[str, frozenset[str]] = {}
    software_video_encoders: frozenset[str] | None = None
    audio_encoders: frozenset[str] | None = None
    if ffmpeg is not None:
        encoders = _listed_codecs(ffmpeg, "encoders")
    else:
        encoders = None

    if encoders is not None:
        software_video_encoders = frozenset(encoders & _SOFTWARE_VIDEO_ENCODERS)
        audio_encoders = frozenset(encoders & _AUDIO_ENCODERS)

        encoder_jobs: list[tuple[str, str, list[str]]] = []
        for encoder, (vendor, _codec, pixel_formats) in _HARDWARE_ENCODERS.items():
            if encoder not in encoders:
                continue
            if vendor == "nvidia":
                args = ["-tune", "hq", "-rc", "vbr", "-cq", "25", "-b:v", "0"]
            elif vendor == "intel":
                args = ["-global_quality", "25"]
            else:
                args = ["-rc", "qvbr", "-qvbr_quality_level", "25"]
            for pixel_format in pixel_formats:
                encoder_jobs.append((encoder, pixel_format, args))

        found_encoders: dict[str, set[str]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futures = {
                pool.submit(_probe_encoder, ffmpeg, encoder, pixel_format, args): (
                    encoder,
                    pixel_format,
                )
                for encoder, pixel_format, args in encoder_jobs
            }
            for future, (encoder, pixel_format) in futures.items():
                try:
                    ok = future.result()
                except (
                    concurrent.futures.CancelledError,
                    OSError,
                    RuntimeError,
                ):
                    ok = False
                if ok:
                    found_encoders.setdefault(encoder, set()).add(pixel_format)
        encoder_results = {
            encoder: frozenset(pixel_formats)
            for encoder, pixel_formats in found_encoders.items()
        }
    return HardwareCapabilities(
        encoders=encoder_results,
        ffmpeg_path=ffmpeg,
        probed_at=time.time(),
        software_video_encoders=software_video_encoders,
        audio_encoders=audio_encoders,
    )


def _store_hardware_snapshot(capabilities: HardwareCapabilities) -> None:
    """Store a capability snapshot in the process-wide cache."""
    global _HARDWARE_PROBED, _HARDWARE_FFMPEG_PATH, _HARDWARE_PROBED_AT
    global _HARDWARE_FROM_CACHE, _HARDWARE_SOFTWARE_ENCODERS
    global _HARDWARE_AUDIO_ENCODERS
    _HARDWARE_ENCODER_FORMATS.clear()
    _HARDWARE_ENCODER_FORMATS.update(capabilities.encoders)
    _HARDWARE_SOFTWARE_ENCODERS = capabilities.software_video_encoders
    _HARDWARE_AUDIO_ENCODERS = capabilities.audio_encoders
    _HARDWARE_FFMPEG_PATH = capabilities.ffmpeg_path
    _HARDWARE_PROBED_AT = capabilities.probed_at
    _HARDWARE_FROM_CACHE = capabilities.from_cache
    _HARDWARE_PROBED = True


def _current_hardware_snapshot() -> HardwareCapabilities:
    return HardwareCapabilities(
        encoders=dict(_HARDWARE_ENCODER_FORMATS),
        ffmpeg_path=_HARDWARE_FFMPEG_PATH,
        probed_at=_HARDWARE_PROBED_AT,
        from_cache=_HARDWARE_FROM_CACHE,
        software_video_encoders=_HARDWARE_SOFTWARE_ENCODERS,
        audio_encoders=_HARDWARE_AUDIO_ENCODERS,
    )


def probe_hardware_capabilities(force: bool = False) -> HardwareCapabilities:
    """Return encoder support, reusing the persistent result when possible."""
    global _HARDWARE_PROBED, _HARDWARE_PROBE_RUNNING
    global _HARDWARE_SOFTWARE_ENCODERS, _HARDWARE_AUDIO_ENCODERS
    ffmpeg = binary_path("ffmpeg")
    with _HARDWARE_PROBE_LOCK:
        if not _HARDWARE_PROBE_RUNNING:
            if force:
                _HARDWARE_PROBED = False
                _HARDWARE_PROBE_DONE.clear()
                _HARDWARE_ENCODER_FORMATS.clear()
                _HARDWARE_SOFTWARE_ENCODERS = None
                _HARDWARE_AUDIO_ENCODERS = None
            if _HARDWARE_PROBED and _HARDWARE_FFMPEG_PATH == ffmpeg:
                return _current_hardware_snapshot()
            if not force:
                cached = _read_hardware_probe_cache(ffmpeg)
                if cached is not None:
                    _store_hardware_snapshot(cached)
                    _HARDWARE_PROBE_DONE.set()
                    return cached
            _HARDWARE_PROBE_RUNNING = True
            _HARDWARE_PROBE_DONE.clear()
            owner = True
        else:
            owner = False

    if not owner:
        _HARDWARE_PROBE_DONE.wait(timeout=90.0)
        if force:
            return probe_hardware_capabilities(force=True)
        return hardware_capabilities()

    capabilities: HardwareCapabilities | None = None
    try:
        capabilities = _run_hardware_probe(ffmpeg)
        _write_hardware_probe_cache(capabilities)
        return capabilities
    finally:
        with _HARDWARE_PROBE_LOCK:
            if capabilities is None:
                capabilities = HardwareCapabilities(
                    encoders={},
                    ffmpeg_path=ffmpeg,
                    probed_at=time.time(),
                )
            _store_hardware_snapshot(capabilities)
            _HARDWARE_PROBE_RUNNING = False
            _HARDWARE_PROBE_DONE.set()


def load_hardware_capabilities_for(
    settings: Settings, base: Path
) -> HardwareCapabilities | None:
    """Return a cached result for an unsaved settings snapshot."""
    ffmpeg, _source = _resolve_binary("ffmpeg", settings, base)
    return _read_hardware_probe_cache(ffmpeg)


def probe_hardware_capabilities_for(
    settings: Settings, base: Path
) -> HardwareCapabilities:
    """Probe the FFmpeg selected by an unsaved settings snapshot."""
    ffmpeg, _source = _resolve_binary("ffmpeg", settings, base)
    capabilities = _run_hardware_probe(ffmpeg)
    _write_hardware_probe_cache(capabilities)
    return capabilities


def hardware_capabilities() -> HardwareCapabilities:
    """Return the current snapshot without starting a hardware probe."""
    with _HARDWARE_PROBE_LOCK:
        return _current_hardware_snapshot()


def hardware_probe_complete() -> bool:
    with _HARDWARE_PROBE_LOCK:
        return _HARDWARE_PROBED


def hardware_encoder_formats(encoder: str) -> frozenset[str]:
    """Return probed pixel formats for a hardware encoder."""
    probe_hardware_capabilities()
    return hardware_capabilities().encoders.get(encoder, frozenset())


def software_encoder_available(encoder: str) -> bool:
    ffmpeg = binary_path("ffmpeg")
    if ffmpeg is None:
        return False
    snapshot = hardware_capabilities()
    if snapshot.ffmpeg_path == ffmpeg:
        if (
            encoder in _SOFTWARE_VIDEO_ENCODERS
            and snapshot.software_video_encoders is not None
        ):
            return encoder in snapshot.software_video_encoders
        if encoder in _AUDIO_ENCODERS and snapshot.audio_encoders is not None:
            return encoder in snapshot.audio_encoders
    listed = _listed_codecs(ffmpeg, "encoders")
    return listed is not None and encoder in listed


def require_video_encoder(encoder: str) -> None:
    """Raise a clear error if the selected video encoder is unavailable."""
    if encoder in _HARDWARE_ENCODERS:
        if not hardware_encoder_formats(encoder):
            raise ToolNotFoundError(
                tr(
                    "{} 当前不可用。请检查显卡驱动和 FFmpeg 硬件编码支持，"
                    "或改用软件编码器。",
                    encoder,
                )
            )
        return
    if not software_encoder_available(encoder):
        raise ToolNotFoundError(
            tr(
                "当前 FFmpeg 不包含视频编码器 {}。"
                "请更换 FFmpeg 构建或改用其他编码器。",
                encoder,
            )
        )


def _fraction_to_float(value: str | None) -> float | None:
    if not value or value in {"0/0", "N/A"}:
        return None
    try:
        if "/" in value:
            num, den = value.split("/", 1)
            den_f = float(den)
            return float(num) / den_f if den_f else None
        return float(value)
    except ValueError:
        return None


def probe_video(path: str | Path) -> dict:
    """Return normalised video metadata using ffprobe."""
    ffprobe = require_binary("ffprobe", "FFprobe")
    data = json.loads(
        _run_capture(
            [
                str(ffprobe),
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ]
        )
    )
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise RuntimeError(tr("文件中没有视频流: {}", path))
    fmt = data.get("format", {})
    avg_fps = _fraction_to_float(video.get("avg_frame_rate")) or 0.0
    nominal_fps = _fraction_to_float(video.get("r_frame_rate")) or 0.0
    fps = avg_fps or nominal_fps
    is_vfr = bool(
        avg_fps
        and nominal_fps
        and abs(avg_fps - nominal_fps) > max(0.01, nominal_fps * 0.005)
    )
    duration = None
    for raw in (video.get("duration"), fmt.get("duration")):
        try:
            if raw is not None:
                duration = float(raw)
                break
        except (TypeError, ValueError):
            continue
    frame_count = None
    try:
        if video.get("nb_frames") not in (None, "N/A"):
            frame_count = int(video["nb_frames"])
    except (TypeError, ValueError):
        frame_count = None
    if frame_count is None and duration and fps:
        frame_count = max(1, round(duration * fps))
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    return {
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "fps": fps or 0.0,
        "avg_fps": avg_fps,
        "nominal_fps": nominal_fps,
        "is_vfr": is_vfr,
        "duration": duration or 0.0,
        "frame_count": frame_count or 0,
        "has_audio": audio is not None,
        "codec": video.get("codec_name", ""),
        "audio_codec": (audio or {}).get("codec_name", ""),
    }


def probe_audio(path: str | Path) -> dict:
    """Return normalised metadata for the first audio stream in *path*."""
    ffprobe = require_binary("ffprobe", "FFprobe")
    data = json.loads(
        _run_capture(
            [
                str(ffprobe),
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ]
        )
    )
    streams = data.get("streams", [])
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if audio is None:
        raise RuntimeError(tr("文件中没有音频流: {}", path))
    fmt = data.get("format", {})
    duration = 0.0
    for raw in (audio.get("duration"), fmt.get("duration")):
        try:
            if raw is not None:
                duration = float(raw)
                break
        except (TypeError, ValueError):
            continue
    try:
        sample_rate = int(audio.get("sample_rate") or 0)
    except (TypeError, ValueError):
        sample_rate = 0
    try:
        channels = int(audio.get("channels") or 0)
    except (TypeError, ValueError):
        channels = 0
    return {
        "codec": audio.get("codec_name", ""),
        "sample_rate": sample_rate,
        "channels": channels,
        "duration": duration,
    }


def probe_image_size(path: str | Path) -> tuple[int, int]:
    ffprobe = require_binary("ffprobe", "FFprobe")
    out = _run_capture(
        [
            str(ffprobe),
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "csv=p=0:s=x",
            str(path),
        ]
    ).strip()
    match = re.match(r"(\d+)x(\d+)", out)
    if not match:
        raise RuntimeError(tr("无法读取图像尺寸: {}", path))
    return int(match.group(1)), int(match.group(2))
