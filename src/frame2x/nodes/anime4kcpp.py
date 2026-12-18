"""Anime4KCPP upscaling node (``ac_cli`` image mode)."""

from __future__ import annotations

import math
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from .. import anime4kcpp, tools
from ..core.data import (
    FrameSequence,
    ImageItem,
    ImageSet,
    scan_frames,
    scan_image_files,
)
from ..core.executor import (
    ExecutionContext,
    ExecutionError,
    NodeExecutor,
    ProcessResult,
    run_process,
)
from ..core.i18n import tr
from ..core.media_formats import FormatRule, ImageFormatParameter
from ..core.registry import (
    CATEGORY_COLORS,
    FRAME_SEQUENCE,
    IMAGE_SET,
    REGISTRY,
    NodeDefinition,
    NodeInterface,
    ParamDef,
    PortDef,
    ResourceSpec,
    choice_pairs,
)
from .common import as_str

_BATCH_SIZE = 64
_SUPPORTED_INPUT_SUFFIXES = {".png", ".jpg", ".jpeg"}
_OUTPUT_SUFFIXES = {"png": ".png", "jpg": ".jpg"}
_INPUT_FORMATS = FormatRule.known(("png", "jpg"))
_OUTPUT_FORMATS = ImageFormatParameter("image_format")

_PROGRESS_LINE = re.compile(r"^\[.*?\]\s*(\d+(?:\.\d+)?)\s*%")
_FINISHED_LINE = re.compile(r":\s*Finished in \d+(?:\.\d+)?s\b")
_FAILURE_LINE = re.compile(
    r"failed to (?:load|save|process)|failed due to|no cuda-capable device|cl_[a-z_]+",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _StagedInput:
    source: Path
    staged: Path
    target: Path


class Anime4KCPPProgress:
    """Parse both the v3.2.0 per-file output and current progress-bar output."""

    def __init__(self, ctx: ExecutionContext, total: int) -> None:
        self.ctx = ctx
        self.total = max(0, total)
        self._base = 0
        self._span = 0
        self._batch_done = 0
        self._last = 0.0
        self.processor_line = ""

    def begin_batch(self, base: int, count: int) -> None:
        self._base = max(0, base)
        self._span = max(0, count)
        self._batch_done = 0

    def complete_batch(self) -> None:
        self._report(self._base + self._span)

    def _report(self, done: int) -> None:
        if self.total <= 0:
            return
        done = max(0, min(self.total, int(done)))
        value = max(self._last, min(0.99, done / self.total))
        self._last = value
        self.ctx.progress(value, f"[{done}/{self.total}]")

    def __call__(self, line: str) -> None:
        if line.startswith("Model:"):
            return
        if line.startswith("Processor:"):
            if not self.processor_line:
                self.processor_line = line
            return
        match = _PROGRESS_LINE.match(line)
        if match:
            try:
                percent = float(match.group(1))
            except ValueError:
                return
            done = self._base + round(
                self._span * max(0.0, min(100.0, percent)) / 100.0
            )
            self._report(done)
            return
        if _FINISHED_LINE.search(line):
            self._batch_done = min(self._span, self._batch_done + 1)
            self._report(self._base + self._batch_done)

    @staticmethod
    def is_noise_line(line: str) -> bool:
        return (
            _PROGRESS_LINE.match(line) is not None
            or line.startswith(
                (
                    "Model:",
                    "Processor:",
                    "Load image from ",
                    "Save image to ",
                    "Saved image to ",
                    "Processed ",
                    "Inputs ",
                )
            )
            or re.fullmatch(r"Load \d+ images\.", line) is not None
            or re.fullmatch(r"Saved \d+ images\.", line) is not None
            or _FINISHED_LINE.search(line) is not None
        )


def _format_factor(factor: float) -> str:
    return f"{factor:.10g}"


def _scale(parameters: dict) -> float:
    raw = as_str(parameters.get("scale"))
    if not raw:
        return anime4kcpp.DEFAULT_SCALE
    try:
        value = float(raw)
    except ValueError:
        raise ExecutionError(tr("Anime4KCPP 放大倍率无效: {}", raw)) from None
    if (
        not math.isfinite(value)
        or value < anime4kcpp.MIN_SCALE
        or value > anime4kcpp.MAX_SCALE
    ):
        raise ExecutionError(tr("Anime4KCPP 放大倍率无效: {}", raw))
    return value


def _threads(parameters: dict) -> int:
    raw = as_str(parameters.get("threads"), str(anime4kcpp.DEFAULT_THREADS))
    try:
        numeric = float(raw)
    except ValueError:
        raise ExecutionError(tr("Anime4KCPP 线程数无效: {}", raw)) from None
    if not math.isfinite(numeric) or not numeric.is_integer():
        raise ExecutionError(tr("Anime4KCPP 线程数无效: {}", raw))
    value = int(numeric)
    if value < 0 or value > anime4kcpp.MAX_THREADS:
        raise ExecutionError(tr("Anime4KCPP 线程数无效: {}", raw))
    return value


def _image_format(parameters: dict) -> str:
    value = as_str(parameters.get("image_format"), "png").lower()
    if value == "jpeg":
        value = "jpg"
    if value not in _OUTPUT_SUFFIXES:
        raise ExecutionError(
            tr("Anime4KCPP 仅支持 PNG 和 JPEG 输出格式: {}", value)
        )
    return value


def _link_or_copy(source: Path, target: Path) -> None:
    """Expose *source* under an ASCII staging name without copying when possible."""

    resolved = source.resolve(strict=True)
    try:
        os.link(resolved, target)
        return
    except OSError:
        pass
    try:
        os.symlink(resolved, target)
        return
    except OSError:
        pass
    shutil.copy2(resolved, target)


def _stage_inputs(
    sources: list[Path],
    input_dir: Path,
    output_dir: Path,
    image_format: str,
    ctx: ExecutionContext,
) -> list[_StagedInput]:
    staged: list[_StagedInput] = []
    for index, source in enumerate(sources, start=1):
        ctx.check_cancel()
        suffix = source.suffix.lower()
        if suffix not in _SUPPORTED_INPUT_SUFFIXES:
            raise ExecutionError(
                tr("Anime4KCPP 仅支持 PNG/JPEG 输入，不支持文件: {}", source)
            )
        target_input = input_dir / f"{index:06d}{suffix}"
        try:
            _link_or_copy(source, target_input)
        except OSError as exc:
            raise ExecutionError(
                tr("Anime4KCPP 无法准备输入文件 {}: {}", source, exc)
            ) from exc
        target_output = output_dir / f"{index:06d}{_OUTPUT_SUFFIXES[image_format]}"
        staged.append(
            _StagedInput(source=source, staged=target_input, target=target_output)
        )
    return staged


def _processor_line(result: ProcessResult, progress: Anime4KCPPProgress) -> str:
    if progress.processor_line:
        return progress.processor_line
    return next(
        (line for line in result.lines if line.startswith("Processor:")),
        "",
    )


def _processor_type(line: str) -> str:
    if not line:
        return ""
    value = line.split(":", 1)[1].strip()
    return value.split()[0] if value else ""


def _output_ready(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _validate_batch_result(
    result: ProcessResult,
    batch: list[_StagedInput],
    progress: Anime4KCPPProgress,
    backend: str,
) -> None:
    if result.returncode != 0:
        raise ExecutionError(
            tr(
                "{} 执行失败（退出码 {}）\n{}",
                "Anime4KCPP",
                result.returncode,
                result.tail,
            )
        )
    failures = [line for line in result.lines if _FAILURE_LINE.search(line)]
    missing = [item for item in batch if not _output_ready(item.target)]
    if missing or failures:
        message = (
            tr("Anime4KCPP 执行失败：{} 个输出文件未生成", len(missing))
            if missing
            else tr("Anime4KCPP 执行失败")
        )
        detail = "\n".join(failures[-8:]) if failures else result.tail
        raise ExecutionError(f"{message}\n{detail}" if detail else message)
    if backend in {"cpu", "opencl", "cuda"}:
        actual = _processor_type(_processor_line(result, progress))
        if actual and actual.lower() != backend:
            raise ExecutionError(
                tr(
                    "Anime4KCPP 未按所选后端运行：选择了 {}，实际为 {}。请检查该后端是否在当前构建中可用。",
                    backend.upper(),
                    actual,
                )
            )


class Anime4KCPPExecutor(NodeExecutor):
    gpu = True

    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        frames: FrameSequence | None = inputs.get("frames")
        images: ImageSet | None = inputs.get("images")
        if frames is None and images is None:
            raise ExecutionError(
                tr("{} 缺少帧序列或图片集输入", "Anime4KCPP")
            )

        binary, capabilities = anime4kcpp.require_binary()
        model = as_str(parameters.get("model"), anime4kcpp.DEFAULT_MODEL)
        if capabilities.models and model not in capabilities.models:
            raise ExecutionError(tr("Anime4KCPP 中没有模型: {}", model))
        factor = _scale(parameters)
        image_format = _image_format(parameters)
        threads = _threads(parameters)

        backend = as_str(parameters.get("processor"), "auto").lower()
        if backend not in {"auto", "cpu", "opencl", "cuda"}:
            raise ExecutionError(tr("Anime4KCPP 后端无效: {}", backend))
        if backend != "auto" and backend not in capabilities.available_backends():
            raise ExecutionError(
                tr("Anime4KCPP 当前构建或设备不支持后端: {}", backend)
            )
        device_arg: str | None = None
        if backend in {"opencl", "cuda"}:
            raw_device = as_str(parameters.get("device"), "-1").lower()
            if raw_device in {"auto", "-1"}:
                device_arg = "-1"
            else:
                try:
                    device_index = int(raw_device)
                except ValueError:
                    device_index = -1
                available = {
                    device.index
                    for device in capabilities.devices_for(backend)
                }
                if device_index not in available:
                    raise ExecutionError(
                        tr(
                            "Anime4KCPP 的 {} 后端设备不存在: {}",
                            backend.upper(),
                            raw_device,
                        )
                    )
                device_arg = str(device_index)

        source_items: tuple[ImageItem, ...] = ()
        if frames is not None:
            source_paths = list(frames.frame_paths())
            if not source_paths:
                raise ExecutionError(tr("Anime4KCPP 帧序列为空"))
            input_desc = tr(
                "{} 帧 ({}x{})", len(source_paths), frames.width, frames.height
            )
        else:
            assert images is not None
            source_items = images.items
            if not source_items:
                raise ExecutionError(tr("{} 图片集为空", "Anime4KCPP"))
            source_paths = [item.path for item in source_items]
            input_desc = tr("{} 张图片", len(source_paths))

        input_dir = ctx.fresh_dir("input")
        output_dir = ctx.fresh_dir("out")
        staged = _stage_inputs(
            source_paths, input_dir, output_dir, image_format, ctx
        )
        total = len(staged)

        backend_name = {
            "auto": tr("自动"),
            "cpu": "CPU",
            "opencl": "OpenCL",
            "cuda": "CUDA",
        }[backend]
        ctx.log(
            tr(
                "Anime4KCPP: {}，{}x，模型 {}，后端 {}，线程 {}",
                input_desc,
                _format_factor(factor),
                model,
                backend_name,
                threads,
            )
        )
        ctx.preview_stream(
            "frames" if frames is not None else "images",
            output_dir,
            expected_count=total,
            fps=frames.fps if frames is not None else 0.0,
        )
        ctx.progress(0.0, f"[0/{total}]")

        progress = Anime4KCPPProgress(ctx, total)
        factor_arg = _format_factor(factor)
        for batch_start in range(0, total, _BATCH_SIZE):
            ctx.check_cancel()
            batch = staged[batch_start : batch_start + _BATCH_SIZE]
            input_args = [
                str(item.staged.relative_to(ctx.work_dir)) for item in batch
            ]
            output_args = [
                str(item.target.relative_to(ctx.work_dir)) for item in batch
            ]
            command = [
                str(binary),
                "-i",
                *input_args,
                "-o",
                *output_args,
                "-m",
                model,
                "-p",
                backend,
            ]
            if device_arg is not None:
                command.extend(["-d", device_arg])
            command.extend(["-f", factor_arg, "-t", str(threads)])

            progress.begin_batch(batch_start, len(batch))
            result = run_process(
                command,
                ctx,
                cwd=ctx.work_dir,
                on_line=progress,
                log_filter=Anime4KCPPProgress.is_noise_line,
                log_command=False,
            )
            _validate_batch_result(result, batch, progress, backend)
            progress.complete_batch()
            processor_line = _processor_line(result, progress)
            if batch_start == 0 and processor_line:
                ctx.log(processor_line)

        ctx.progress(1.0, f"[{total}/{total}]")
        if frames is not None:
            upscaled = scan_frames(output_dir, frames.fps)
            if upscaled.frame_count != total:
                raise ExecutionError(
                    tr(
                        "{} 输出帧数不一致：期望 {}，实际 {}",
                        "Anime4KCPP",
                        total,
                        upscaled.frame_count,
                    )
                )
            ctx.log(tr("{} 完成: {} → {}", "Anime4KCPP", upscaled.summary(), output_dir))
            return {"frames": upscaled}

        outputs = scan_image_files(output_dir)
        if len(outputs) != total:
            raise ExecutionError(
                tr(
                    "{} 图片数量不一致：输入 {}，输出 {}",
                    "Anime4KCPP",
                    total,
                    len(outputs),
                )
            )
        result_items: list[ImageItem] = []
        for source, path in zip(source_items, outputs, strict=True):
            if source.width > 0 and source.height > 0:
                width = max(1, int(source.width * factor))
                height = max(1, int(source.height * factor))
            else:
                width, height = tools.probe_image_size(path)
            result_items.append(
                ImageItem(
                    path=path,
                    width=width,
                    height=height,
                    source_name=source.source_name,
                )
            )
        result_images = ImageSet(items=tuple(result_items), root=output_dir)
        ctx.log(
            tr(
                "{} 完成: {} → {}",
                "Anime4KCPP",
                result_images.summary(),
                output_dir,
            )
        )
        return {"images": result_images}


def _register() -> None:
    params = (
        ParamDef(
            id="model",
            label="模型",
            kind="choice",
            default=anime4kcpp.DEFAULT_MODEL,
            required=True,
            choices=lambda _parameters=None: anime4kcpp.model_choices(),
        ),
        ParamDef(
            id="scale",
            label="放大倍率",
            kind="float",
            default=anime4kcpp.DEFAULT_SCALE,
            minimum=anime4kcpp.MIN_SCALE,
            maximum=anime4kcpp.MAX_SCALE,
            step=0.5,
        ),
        ParamDef(
            id="image_format",
            label="输出图片格式",
            kind="choice",
            default="png",
            choices=choice_pairs((("PNG", "png"), ("JPEG", "jpg"))),
        ),
        ParamDef(
            id="processor",
            label="处理后端",
            kind="choice",
            default="auto",
            choices=lambda _parameters=None: anime4kcpp.backend_choices(),
        ),
        ParamDef(
            id="device",
            label="运行设备",
            kind="choice",
            default="-1",
            depends_on=("processor",),
            visible_when=lambda parameters: str(
                parameters.get("processor") or "auto"
            ).lower()
            in {"opencl", "cuda"},
            choices=lambda parameters=None: anime4kcpp.device_choices(
                (parameters or {}).get("processor")
            ),
        ),
        ParamDef(
            id="threads",
            label="线程数 (0=自动)",
            kind="int",
            default=anime4kcpp.DEFAULT_THREADS,
            minimum=0,
            maximum=anime4kcpp.MAX_THREADS,
            step=1,
            help="每批同时处理的图片数；显存或内存不足时保持 1，0 表示由 Anime4KCPP 自动决定。",
            affects_cache=False,
        ),
    )
    REGISTRY.register(
        NodeDefinition(
            type="anime4kcpp",
            label="Anime4KCPP",
            category="超分",
            description="使用 Anime4KCPP 对帧序列或图片集进行超分辨率。",
            inputs=(
                PortDef("frames", "帧序列", FRAME_SEQUENCE, formats=_INPUT_FORMATS),
            ),
            outputs=(
                PortDef(
                    "frames",
                    "帧序列",
                    FRAME_SEQUENCE,
                    formats=_OUTPUT_FORMATS,
                ),
            ),
            interfaces=(
                NodeInterface(
                    id="frames",
                    label="帧序列",
                    inputs=(
                        PortDef(
                            "frames",
                            "帧序列",
                            FRAME_SEQUENCE,
                            formats=_INPUT_FORMATS,
                        ),
                    ),
                    outputs=(
                        PortDef(
                            "frames",
                            "帧序列",
                            FRAME_SEQUENCE,
                            formats=_OUTPUT_FORMATS,
                        ),
                    ),
                ),
                NodeInterface(
                    id="images",
                    label="图片集",
                    inputs=(
                        PortDef(
                            "images",
                            "图片集",
                            IMAGE_SET,
                            formats=_INPUT_FORMATS,
                        ),
                    ),
                    outputs=(
                        PortDef(
                            "images",
                            "图片集",
                            IMAGE_SET,
                            formats=_OUTPUT_FORMATS,
                        ),
                    ),
                ),
            ),
            default_interface="frames",
            params=params,
            executor=Anime4KCPPExecutor,
            lifetime="temporary",
            tools=("anime4kcpp", "ffprobe"),
            resources=ResourceSpec(gpu_slots=1),
            color=CATEGORY_COLORS["超分"],
        )
    )


_register()
