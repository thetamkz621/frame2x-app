"""Discovery of the external binaries (FFmpeg, RIFE, Real-CUGAN) and models.

The application never hard-codes a single installation layout. Binaries are
looked up in this order:

1. explicit environment variables (FRAME2X_FFMPEG, FRAME2X_FFPROBE,
   FRAME2X_RIFE, FRAME2X_REALCUGAN);
2. tool bundles under the portable "tools/" directory may not be shipped
   with the repository;
3. PATH.

Every lookup is cached for the lifetime of the process; call
clear_tool_cache() after changing the environment.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from .core.executor import ExecutionError

_PACKAGE_DIR = Path(__file__).resolve().parent
# src layout in a checkout: <repo>/src/frame2x -> <repo>; installed wheels fall
# back to the package parent and still search cwd/tools plus PATH.
APP_ROOT = (
    _PACKAGE_DIR.parent.parent
    if _PACKAGE_DIR.parent.name == "src"
    else _PACKAGE_DIR.parent
)

_ENV_VARS = {
    "ffmpeg": "FRAME2X_FFMPEG",
    "ffprobe": "FRAME2X_FFPROBE",
    "rife": "FRAME2X_RIFE",
    "realcugan": "FRAME2X_REALCUGAN",
}

_EXE_SUFFIX = ".exe" if os.name == "nt" else ""
_CACHE: dict[str, Path | None] = {}


class ToolNotFoundError(ExecutionError):
    """Raised when an external program required by a node is unavailable."""


def tool_search_roots() -> list[Path]:
    """Directories that may contain unpacked tool bundles."""
    roots: list[Path] = []
    env_root = os.environ.get("FRAME2X_TOOLS")
    if env_root:
        roots.append(Path(env_root).expanduser())
    roots.extend([APP_ROOT / "tools", Path.cwd() / "tools"])
    unique: list[Path] = []
    for root in roots:
        resolved = root.resolve()
        if resolved not in unique and resolved.is_dir():
            unique.append(resolved)
    return unique


def _candidate_from_env(key: str) -> Path | None:
    value = os.environ.get(_ENV_VARS[key])
    if not value:
        return None
    path = Path(value).expanduser()
    return path if path.is_file() else None


def _iter_tool_files(prefix: str, names: tuple[str, ...]):
    for root in tool_search_roots():
        for child in root.iterdir():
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


def _find_binary(key: str, prefixes: tuple[str, ...], names: tuple[str, ...]) -> Path | None:
    env_path = _candidate_from_env(key)
    if env_path:
        return env_path
    for prefix in prefixes:
        for candidate in _iter_tool_files(prefix, names):
            return candidate.resolve()
    for name in names:
        found = shutil.which(name)
        if found:
            return Path(found).resolve()
    return None


def binary_path(key: str) -> Path | None:
    """Return the resolved path of an external binary, or None."""
    if key in _CACHE:
        return _CACHE[key]
    if key == "ffmpeg":
        path = _find_binary("ffmpeg", ("ffmpeg",), ("ffmpeg" + _EXE_SUFFIX, "ffmpeg"))
    elif key == "ffprobe":
        env_path = _candidate_from_env("ffprobe")
        ffmpeg = binary_path("ffmpeg")
        if env_path:
            path = env_path
        elif ffmpeg and (ffmpeg.parent / ("ffprobe" + _EXE_SUFFIX)).is_file():
            path = ffmpeg.parent / ("ffprobe" + _EXE_SUFFIX)
        else:
            path = _find_binary("ffprobe", ("ffmpeg",), ("ffprobe" + _EXE_SUFFIX, "ffprobe"))
    elif key == "rife":
        path = _find_binary("rife", ("rife",), ("rife-ncnn-vulkan" + _EXE_SUFFIX, "rife-ncnn-vulkan"))
    elif key == "realcugan":
        path = _find_binary(
            "realcugan",
            ("realcugan", "real-cugan"),
            ("realcugan-ncnn-vulkan" + _EXE_SUFFIX, "realcugan-ncnn-vulkan"),
        )
    else:  # pragma: no cover - programming error
        raise KeyError(key)
    _CACHE[key] = path
    return path


def require_binary(key: str, label: str) -> Path:
    path = binary_path(key)
    if path is None:
        raise ToolNotFoundError(
            f"找不到 {label}。请把对应程序放到 tools/ 目录，"
            f"或设置环境变量 {_ENV_VARS[key]}。"
        )
    return path


def clear_tool_cache() -> None:
    _CACHE.clear()


def _model_dirs(kind: str) -> list[Path]:
    dirs: list[Path] = []
    if kind == "rife":
        exe = binary_path("rife")
        bases = [exe.parent] if exe else []
        name_prefix = "rife"
    else:
        exe = binary_path("realcugan")
        bases = [exe.parent] if exe else []
        name_prefix = "models"
    bases.extend(tool_search_roots())
    for base in bases:
        try:
            children = sorted(base.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_dir() or not child.name.lower().startswith(name_prefix):
                continue
            if any(child.glob("*.param")) and child not in dirs:
                dirs.append(child)
    return dirs


def rife_models() -> list[tuple[str, Path]]:
    """Available RIFE model directories as (label, path)."""
    return [(path.name, path) for path in _model_dirs("rife")]


def realcugan_models() -> list[tuple[str, Path]]:
    labels = {"models-se": "models-se (通用)", "models-pro": "models-pro (保守)"}
    return [(labels.get(path.name, path.name), path) for path in _model_dirs("realcugan")]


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


def model_choice_pairs(kind: str) -> list[tuple[str, str]]:
    """Pairs suitable for a choice parameter: (label, stored value)."""
    sources = rife_models() if kind == "rife" else realcugan_models()
    return [(label, str(path)) for label, path in sources]


def _run_capture(cmd: list[str], timeout: float = 30.0) -> str:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ToolNotFoundError(f"无法执行 {cmd[0]}: {exc}") from exc
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"{cmd[0]} exited with {proc.returncode}")
    return proc.stdout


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
        raise RuntimeError(f"文件中没有视频流: {path}")
    fmt = data.get("format", {})
    fps = _fraction_to_float(video.get("avg_frame_rate")) or _fraction_to_float(video.get("r_frame_rate"))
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
        raise RuntimeError(f"文件中没有音频流: {path}")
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
        raise RuntimeError(f"无法读取图像尺寸: {path}")
    return int(match.group(1)), int(match.group(2))
