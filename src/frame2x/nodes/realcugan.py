"""Real-CUGAN upscaling node (realcugan-ncnn-vulkan)."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from .. import tools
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
    NcnnProgress,
    NodeExecutor,
    run_process,
)
from ..core.i18n import tr
from ..core.media_formats import ImageFormatParameter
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
from ..core.threads import (
    JOBS_INPUT_PATTERN,
    JobCountError,
    realcugan_tile_sizes,
    resolve_jobs,
)
from ..vulkan import gpu_choices, gpu_memories
from .common import (
    JOBS_HELP,
    TILE_HELP,
    TTA_HELP,
    VULKAN_GPU_HELP,
    as_bool,
    as_int,
    as_str,
    gpu_args,
    gpu_is_cpu,
    output_image_format,
    require_directory,
    tool_model_argument,
)

SCALE_LABELS = {2: "2x", 3: "3x", 4: "4x"}
DENOISE_LABELS = {
    -1: "不降噪 (-1)",
    0: "轻 (0)",
    1: "中 (1)",
    2: "强 (2)",
    3: "最强 (3)",
}
_MODEL_FILE = re.compile(r"^up(\d+)x-(no-denoise|conservative|denoise(\d+)x)\.param$")


Capabilities = dict[int, tuple[int, ...]]
_FALLBACK_CAPABILITIES: Capabilities = {
    scale: tuple(DENOISE_LABELS) for scale in SCALE_LABELS
}


def realcugan_capabilities(model: str | None) -> Capabilities | None:
    """Denoise levels available for each scale in a model directory.

    ncnn ships one pair of files per combination, for example
    up2x-conservative.param or up4x-denoise3x.param, so the file names are the
    authoritative list. Levels differ per scale: models-se has 1x/2x denoise
    only at 2x, while every scale offers no-denoise, conservative and 3x.
    Returns None when the directory is missing or has no recognizable files.
    """
    if not model:
        return None
    directory = Path(model).expanduser()
    if not directory.is_dir():
        return None
    levels: dict[int, set[int]] = {}
    for entry in directory.glob("*.param"):
        match = _MODEL_FILE.match(entry.name)
        if match is None:
            continue
        scale = int(match.group(1))
        kind = match.group(2)
        if kind == "no-denoise":
            value = -1
        elif kind == "conservative":
            value = 0
        else:
            value = int(match.group(3))
        levels.setdefault(scale, set()).add(value)
    if not levels:
        return None
    return {scale: tuple(sorted(values)) for scale, values in sorted(levels.items())}


def _capabilities(parameters: dict | None) -> Capabilities:
    model = as_str((parameters or {}).get("model"))
    return realcugan_capabilities(model) or _FALLBACK_CAPABILITIES


def _selected_scale(parameters: dict | None) -> int:
    return as_int((parameters or {}).get("scale"), 2)


def _scale_choices(parameters=None):
    return choice_pairs(
        [
            (SCALE_LABELS.get(scale, f"{scale}x"), str(scale))
            for scale in _capabilities(parameters)
        ]
    )


def _denoise_choices(parameters=None):
    capabilities = _capabilities(parameters)
    scale = _selected_scale(parameters)
    levels = capabilities.get(scale) or capabilities[min(capabilities)]
    return choice_pairs(
        [(DENOISE_LABELS.get(level, str(level)), str(level)) for level in levels]
    )


class RealCuganExecutor(NodeExecutor):
    gpu = True

    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        frames: FrameSequence | None = inputs.get("frames")
        images: ImageSet | None = inputs.get("images")
        if frames is None and images is None:
            raise ExecutionError(tr("Real-CUGAN 缺少帧序列或图片集输入"))
        binary = tools.require_binary("realcugan", "Real-CUGAN (realcugan-ncnn-vulkan)")
        model = as_str(parameters.get("model"))
        if not model:
            raise ExecutionError(tr("没有找到 Real-CUGAN 模型，请把 models-* 目录放到程序同级目录"))
        model_path = require_directory(model, tr("Real-CUGAN 模型目录")).resolve()
        model_arg = tool_model_argument(binary, model_path)
        scale = as_int(parameters.get("scale"), 2)
        denoise = as_int(parameters.get("denoise"), -1)
        tile = max(0, as_int(parameters.get("tile"), 0))
        syncgap = min(3, max(0, as_int(parameters.get("syncgap"), 2)))
        tta = as_bool(parameters.get("tta"))
        image_format = output_image_format(parameters)
        gpu_value = parameters.get("gpu")
        cpu_mode = gpu_is_cpu(gpu_value)
        gpu = gpu_args(gpu_value)
        try:
            memories = gpu_memories(gpu_value)
        except ValueError:
            raise ExecutionError(tr("无效的 GPU 参数: {}", gpu_value)) from None
        try:
            jobs = resolve_jobs(
                as_str(parameters.get("jobs")),
                cpu_mode,
                vram_mb=memories,
                tile=tile or (400 if syncgap == 1 else 256),
            )
        except JobCountError as exc:
            raise ExecutionError(
                tr(
                    "线程分配有 {} 个处理线程组，但选择了 {} 张显卡",
                    exc.groups,
                    exc.gpus,
                )
            ) from None
        except ValueError:
            raise ExecutionError(
                tr(
                    "线程分配格式无效: {}（应为 加载:处理:保存，例如 1:2:2）",
                    as_str(parameters.get("jobs")),
                )
            ) from None
        if tile == 0 and not cpu_mode:
            tiles = realcugan_tile_sizes(jobs, memories, syncgap)
        else:
            tiles = [tile] * max(1, len(memories))
        tile_arg = ",".join(str(value) for value in tiles)

        capabilities = realcugan_capabilities(str(model_path))
        if capabilities is not None:
            if scale not in capabilities:
                raise ExecutionError(
                    tr(
                        "Real-CUGAN 模型 {} 不支持 {}x 放大，支持的倍率: {}",
                        model_path.name,
                        scale,
                        "、".join(f"{value}x" for value in capabilities),
                    )
                )
            denoise_levels = capabilities[scale]
            if denoise not in denoise_levels:
                raise ExecutionError(
                    tr(
                        "Real-CUGAN 模型 {} 不支持降噪等级 {}，支持的等级: {}",
                        model_path.name,
                        denoise,
                        "、".join(str(value) for value in denoise_levels),
                    )
                )

        if frames is not None:
            input_dir = frames.directory
            source_items: tuple[ImageItem, ...] = ()
            item_count = frames.frame_count
            input_desc = tr(
                "{} 帧 ({}x{})", frames.frame_count, frames.width, frames.height
            )
        else:
            assert images is not None
            source_items = images.items
            item_count = len(source_items)
            if item_count == 0:
                raise ExecutionError(tr("Real-CUGAN 图片集为空"))
            input_dir = ctx.fresh_dir("input")
            for index, item in enumerate(source_items, start=1):
                ctx.check_cancel()
                target = input_dir / f"{index:06d}{item.path.suffix.lower()}"
                try:
                    shutil.copy2(item.path, target)
                except OSError as exc:
                    raise ExecutionError(
                        tr("无法读取图片 {}: {}", item.path, exc)
                    ) from exc
            input_desc = tr("{} 张图片", item_count)
        output_dir = ctx.fresh_dir("out")
        cmd = [
            str(binary),
            "-i",
            str(input_dir),
            "-o",
            str(output_dir),
            "-s",
            str(scale),
            "-n",
            str(denoise),
            "-t",
            tile_arg,
            "-c",
            str(syncgap),
            "-j",
            jobs,
            "-m",
            model_arg,
            "-f",
            image_format,
            *gpu,
            "-v",
        ]
        if tta:
            cmd.append("-x")
        ctx.log(
            tr(
                "Real-CUGAN: {}，{}x，降噪 {}，模型 {}",
                input_desc,
                scale,
                denoise,
                model_path.name,
            )
        )
        describe = lambda done, total: f"[{done}/{total}]"
        progress = NcnnProgress(ctx, item_count, describe=describe)
        ctx.preview_stream(
            "frames" if frames is not None else "images",
            output_dir,
            expected_count=item_count,
            fps=frames.fps if frames is not None else 0.0,
        )
        ctx.progress(0.0, describe(0, item_count))
        result = run_process(
            cmd,
            ctx,
            on_line=progress,
            log_filter=NcnnProgress.is_frame_line,
        )
        if result.returncode != 0:
            raise ExecutionError(
                tr(
                    "Real-CUGAN 执行失败（退出码 {}）\n{}",
                    result.returncode,
                    result.tail,
                )
            )

        if frames is not None:
            upscaled = scan_frames(output_dir, frames.fps)
            if upscaled.frame_count != frames.frame_count:
                ctx.log(
                    tr(
                        "警告: 输入 {} 帧，输出 {} 帧",
                        frames.frame_count,
                        upscaled.frame_count,
                    )
                )
            ctx.progress(1.0)
            ctx.log(tr("Real-CUGAN 完成: {} → {}", upscaled.summary(), output_dir))
            return {"frames": upscaled}

        outputs = scan_image_files(output_dir)
        if len(outputs) != item_count:
            raise ExecutionError(
                tr(
                    "Real-CUGAN 图片数量不一致：输入 {}，输出 {}",
                    item_count,
                    len(outputs),
                )
            )
        result = ImageSet(
            items=tuple(
                ImageItem(
                    path=path,
                    width=source.width * scale,
                    height=source.height * scale,
                    source_name=source.source_name,
                )
                for source, path in zip(source_items, outputs, strict=True)
            ),
            root=output_dir,
        )
        ctx.progress(1.0)
        ctx.log(tr("Real-CUGAN 完成: {} → {}", result.summary(), output_dir))
        return {"images": result}


REGISTRY.register(
    NodeDefinition(
        type="realcugan",
        label="Real-CUGAN",
        category="超分",
        description="使用 realcugan-ncnn-vulkan 对帧序列或图片集进行超分辨率。",
        inputs=(PortDef("frames", "帧序列", FRAME_SEQUENCE),),
        outputs=(
            PortDef(
                "frames",
                "帧序列",
                FRAME_SEQUENCE,
                formats=ImageFormatParameter("image_format"),
            ),
        ),
        interfaces=(
            NodeInterface(
                id="frames",
                label="帧序列",
                inputs=(PortDef("frames", "帧序列", FRAME_SEQUENCE),),
                outputs=(
                    PortDef(
                        "frames",
                        "帧序列",
                        FRAME_SEQUENCE,
                        formats=ImageFormatParameter("image_format"),
                    ),
                ),
            ),
            NodeInterface(
                id="images",
                label="图片集",
                inputs=(PortDef("images", "图片集", IMAGE_SET),),
                outputs=(
                    PortDef(
                        "images",
                        "图片集",
                        IMAGE_SET,
                        formats=ImageFormatParameter("image_format"),
                    ),
                ),
            ),
        ),
        default_interface="frames",
        params=(
            ParamDef(
                id="scale",
                label="放大倍率",
                kind="choice",
                default="2",
                choices=_scale_choices,
                depends_on=("model",),
            ),
            ParamDef(
                id="denoise",
                label="降噪等级",
                kind="choice",
                default="-1",
                choices=_denoise_choices,
                depends_on=("model", "scale"),
            ),
            ParamDef(
                id="model",
                label="模型",
                kind="choice",
                default=tools.default_realcugan_model(),
                choices=lambda _parameters=None: tuple(
                    tools.model_choice_pairs("realcugan")
                ),
            ),
            ParamDef(
                id="image_format",
                label="输出图片格式",
                kind="choice",
                default="png",
                choices=choice_pairs(
                    [("PNG", "png"), ("JPEG", "jpg"), ("WebP", "webp")]
                ),
            ),
            ParamDef(
                id="tile",
                label="Tile 大小 (0=自动)",
                kind="int",
                default=0,
                minimum=0,
                maximum=1024,
                step=32,
                help=TILE_HELP,
            ),
            ParamDef(
                id="syncgap",
                label="接缝修正",
                kind="choice",
                default="2",
                choices=choice_pairs(
                    [
                        ("关闭（最快） (0)", "0"),
                        ("精确 (1)", "1"),
                        ("粗略 (2)", "2"),
                        ("最粗略 (3)", "3"),
                    ]
                ),
                help="数值增大通常更快，但部分显卡上 3 反而比 2 更慢。",
            ),
            ParamDef(
                id="jobs",
                label="线程分配",
                default="",
                placeholder="自动",
                help=JOBS_HELP,
                pattern=JOBS_INPUT_PATTERN,
                affects_cache=False,
            ),
            ParamDef(
                id="tta",
                label="TTA 模式",
                kind="bool",
                default=False,
                help=TTA_HELP,
            ),
            ParamDef(
                id="multi_gpu",
                label="多显卡",
                kind="bool",
                default=False,
                affects_cache=False,
            ),
            ParamDef(
                id="gpu",
                label="运行设备",
                kind="multi_choice",
                default="auto",
                choices=lambda _parameters=None: gpu_choices(),
                exclusive_values=("auto", "cpu"),
                toggle_param="multi_gpu",
                help=VULKAN_GPU_HELP,
            ),
        ),
        executor=RealCuganExecutor,
        lifetime="temporary",
        tools=("realcugan", "ffprobe"),
        resources=ResourceSpec(gpu_slots=1),
        color=CATEGORY_COLORS["超分"],
    )
)
