"""Small helpers shared by built-in executors."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from ..core.executor import ExecutionContext, ExecutionError
from ..core.i18n import tr
from ..core.media_formats import IMAGE_FORMATS as IMAGE_FORMAT_IDS
from ..core.media_formats import normalise_image_format
from ..vulkan import gpu_indices

# Shared parameter help kept identical across related node types.
JOBS_HELP = "格式：加载:处理:保存，例如 1:2:2。多显卡时，每张卡的处理线程数用逗号分隔，例如 1:2,4:2。"
TILE_HELP = "每块处理区域的边长（像素）。减小可降低显存占用，增大通常更快。"
TTA_HELP = "测试时增强（TTA）：对翻转、转置后的输入多次推理并取平均，可能改善画质，但会明显变慢。"
UHD_HELP = "在较低分辨率下估算帧间运动，再放大回原尺寸。可减少高分辨率输入的计算量，但可能损失运动细节。"
VULKAN_GPU_HELP = "自动使用默认 Vulkan 设备。"
NUMERIC_NOISE_HELP = "数值越大降噪越强，-1 表示不降噪。"


def as_str(value, default: str = "") -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text if text else default


def as_int(value, default: int = 0) -> int:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return default


def as_float(value, default: float = 0.0) -> float:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return default


def as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


IMAGE_FORMATS = set(IMAGE_FORMAT_IDS)


def output_image_format(parameters: dict) -> str:
    """Validate the image format selected for the ncnn output frames."""
    text = normalise_image_format(as_str(parameters.get("image_format"), "png"))
    if text is None or text not in IMAGE_FORMATS:
        raise ExecutionError(
            tr("不支持的输出图片格式: {}", parameters.get("image_format", ""))
        )
    return text


def gpu_is_cpu(value) -> bool:
    """Whether a node's GPU choice selects the CPU (-g -1)."""
    text = as_str(value, "auto").lower()
    return text in {"cpu", "-1"}


def gpu_args(value) -> list[str]:
    """Translate the GPU parameter into ncnn-vulkan command line flags."""
    text = as_str(value, "auto").lower()
    if text in {"auto", ""}:
        return []
    if text in {"cpu", "-1"}:
        return ["-g", "-1"]
    try:
        indices = gpu_indices(text)
    except ValueError as exc:
        raise ExecutionError(tr("无效的 GPU 参数: {}", value)) from exc
    return ["-g", ",".join(str(index) for index in indices)]


def require_directory(value, label: str) -> Path:
    path = Path(str(value)).expanduser()
    if not value or not path.is_dir():
        raise ExecutionError(tr("{}不存在: {}", tr(label), value))
    return path


def tool_model_argument(binary: str | Path, model_path: str | Path) -> str:
    """Model path as expected by ncnn tools, relative to the executable."""
    resolved = Path(model_path).expanduser().resolve()
    try:
        return os.path.relpath(resolved, Path(binary).expanduser().resolve().parent)
    except ValueError:
        # Windows may not provide a relative path across drives.
        return str(resolved)


def local_executable(binary: str | Path) -> str:
    """Executable name relative to its own directory for cwd-local launches."""
    return os.path.join(".", Path(binary).name)


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def remove_tree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)


def add_ffmpeg_progress(cmd: list[str]) -> list[str]:
    """Insert ffmpeg progress/logging flags just after the program name."""
    return [cmd[0], "-hide_banner", "-nostdin", "-loglevel", "error", "-nostats", "-progress", "pipe:1", *cmd[1:]]


def ffmpeg_common(ctx: ExecutionContext) -> list[str]:
    return ["-hide_banner", "-nostdin", "-loglevel", "error", "-nostats", "-progress", "pipe:1"]
