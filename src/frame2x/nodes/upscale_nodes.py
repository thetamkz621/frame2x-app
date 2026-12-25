"""Additional ncnn-vulkan upscalers for frame sequences and image sets."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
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
from ..core.threads import JOBS_INPUT_PATTERN, JobCountError, resolve_jobs
from ..vulkan import gpu_choices, gpu_memories
from .common import (
    JOBS_HELP,
    NUMERIC_NOISE_HELP,
    TILE_HELP,
    TTA_HELP,
    VULKAN_GPU_HELP,
    as_bool,
    as_int,
    as_str,
    gpu_args,
    gpu_is_cpu,
    local_executable,
    output_image_format,
    require_directory,
    tool_model_argument,
)


@dataclass(frozen=True)
class UpscaleSpec:
    key: str
    label: str
    description: str
    scales: tuple[int, ...]
    default_scale: int
    default_model: str
    noise_levels: tuple[int, ...] = ()
    default_noise: int = 0


class NcnnUpscaleExecutor(NodeExecutor):
    gpu = True
    spec: UpscaleSpec

    def _resolve_model(self, parameters: dict) -> tuple[Path, str]:
        raw_model = as_str(parameters.get("model"))
        if not raw_model:
            raise ExecutionError(
                tr("没有找到 {} 模型，请把模型目录放到程序同级目录", self.spec.label)
            )
        model_path = require_directory(
            raw_model, tr("{} 模型目录", self.spec.label)
        ).resolve()
        return model_path, ""

    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        frames: FrameSequence | None = inputs.get("frames")
        images: ImageSet | None = inputs.get("images")
        if frames is None and images is None:
            raise ExecutionError(tr("{} 缺少帧序列或图片集输入", self.spec.label))
        binary = tools.require_binary(self.spec.key, self.spec.label)
        model_path, model_name = self._resolve_model(parameters)
        scale = as_int(parameters.get("scale"), self.spec.default_scale)
        if scale not in self.spec.scales:
            raise ExecutionError(
                tr(
                    "{} 不支持 {}x 放大，支持的倍率: {}",
                    self.spec.label,
                    scale,
                    "、".join(f"{value}x" for value in self.spec.scales),
                )
            )
        noise = as_int(parameters.get("noise"), self.spec.default_noise)
        if self.spec.noise_levels and noise not in self.spec.noise_levels:
            raise ExecutionError(
                tr("{} 不支持降噪等级 {}", self.spec.label, noise)
            )
        tile = max(0, as_int(parameters.get("tile"), 0))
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
                pixels=(frames.width * frames.height) if frames is not None else None,
                vram_mb=memories,
                tile=tile or 256,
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

        source_items: tuple[ImageItem, ...] = ()
        if frames is not None:
            input_dir = frames.directory
            item_count = frames.frame_count
            input_desc = tr(
                "{} 帧 ({}x{})", frames.frame_count, frames.width, frames.height
            )
        else:
            assert images is not None
            source_items = images.items
            item_count = len(source_items)
            if not source_items:
                raise ExecutionError(tr("{} 图片集为空", self.spec.label))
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
        command = [
            local_executable(binary),
            "-i",
            str(input_dir),
            "-o",
            str(output_dir),
            "-s",
            str(scale),
            "-t",
            str(tile),
            "-m",
            tool_model_argument(binary, model_path),
        ]
        command.extend(gpu)
        command.extend(["-j", jobs, "-f", image_format, "-v"])
        if model_name:
            command.extend(["-n", model_name])
        if self.spec.noise_levels:
            command.extend(["-n", str(noise)])
        if tta:
            command.append("-x")
        ctx.log(
            tr(
                "{}: {}，{}x，模型 {}",
                self.spec.label,
                input_desc,
                scale,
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
            command,
            ctx,
            cwd=Path(binary).parent,
            on_line=progress,
            log_filter=NcnnProgress.is_frame_line,
        )
        if result.returncode != 0:
            raise ExecutionError(
                tr(
                    "{} 执行失败（退出码 {}）\n{}",
                    self.spec.label,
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
            ctx.log(tr("{} 完成: {} → {}", self.spec.label, upscaled.summary(), output_dir))
            return {"frames": upscaled}

        outputs = scan_image_files(output_dir)
        if len(outputs) != item_count:
            raise ExecutionError(
                tr(
                    "{} 图片数量不一致：输入 {}，输出 {}",
                    self.spec.label,
                    item_count,
                    len(outputs),
                )
            )
        result_images = ImageSet(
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
        ctx.log(
            tr(
                "{} 完成: {} → {}",
                self.spec.label,
                result_images.summary(),
                output_dir,
            )
        )
        return {"images": result_images}


class RealEsrganExecutor(NcnnUpscaleExecutor):
    spec = UpscaleSpec(
        key="realesrgan",
        label="Real-ESRGAN",
        description="使用 realesrgan-ncnn-vulkan 对帧序列或图片集进行超分辨率。",
        scales=(2, 3, 4),
        default_scale=4,
        default_model=tools.default_realesrgan_model(),
    )

    def _resolve_model(self, parameters: dict) -> tuple[Path, str]:
        selection = tools.parse_realesrgan_model_selection(
            as_str(parameters.get("model"))
        )
        if selection is None:
            raise ExecutionError(tr("请选择 Real-ESRGAN 模型"))
        model_path, model_name = selection
        model_path = require_directory(
            model_path, tr("{} 模型目录", self.spec.label)
        ).resolve()
        if model_name not in tools.realesrgan_model_names(model_path):
            raise ExecutionError(
                tr("{} 模型目录中没有模型 {}", self.spec.label, model_name)
            )
        return model_path, model_name


class RealSrExecutor(NcnnUpscaleExecutor):
    spec = UpscaleSpec(
        key="realsr",
        label="RealSR",
        description="使用 realsr-ncnn-vulkan 对帧序列或图片集进行 4x 超分辨率。",
        scales=(4,),
        default_scale=4,
        default_model=tools.default_realsr_model(),
    )


class SrmdExecutor(NcnnUpscaleExecutor):
    spec = UpscaleSpec(
        key="srmd",
        label="SRMD",
        description="使用 srmd-ncnn-vulkan 对帧序列或图片集进行超分辨率和降噪。",
        scales=(2, 3, 4),
        default_scale=2,
        default_model=tools.default_srmd_model(),
        noise_levels=tuple(range(-1, 11)),
        default_noise=3,
    )


class Waifu2xExecutor(NcnnUpscaleExecutor):
    spec = UpscaleSpec(
        key="waifu2x",
        label="waifu2x",
        description="使用 waifu2x-ncnn-vulkan 对帧序列或图片集进行超分辨率和降噪。",
        scales=(1, 2, 4, 8, 16, 32),
        default_scale=2,
        default_model=tools.default_waifu2x_model(),
        noise_levels=(-1, 0, 1, 2, 3),
        default_noise=0,
    )


def _model_param(kind: str, default: str) -> ParamDef:
    return ParamDef(
        id="model",
        label="模型",
        kind="choice",
        default=default,
        required=True,
        choices=lambda _parameters=None, tool=kind: tuple(
            tools.model_choice_pairs(tool)
        ),
    )


def _register_upscaler(executor, spec: UpscaleSpec) -> None:
    noise_param = (
        ParamDef(
            id="noise",
            label="降噪等级",
            kind="choice",
            default=str(spec.default_noise),
            choices=choice_pairs(
                [(str(value), str(value)) for value in spec.noise_levels]
            ),
            help=NUMERIC_NOISE_HELP,
        )
        if spec.noise_levels
        else None
    )
    params = [
        _model_param(spec.key, spec.default_model),
        ParamDef(
            id="scale",
            label="放大倍率",
            kind="choice",
            default=str(spec.default_scale),
            choices=choice_pairs(
                [(f"{value}x", str(value)) for value in spec.scales]
            ),
        ),
    ]
    if noise_param is not None:
        params.append(noise_param)
    params.extend(
        [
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
        ]
    )
    REGISTRY.register(
        NodeDefinition(
            type=spec.key,
            label=spec.label,
            category="超分",
            description=spec.description,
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
            params=tuple(params),
            executor=executor,
            lifetime="temporary",
            tools=(spec.key, "ffprobe"),
            resources=ResourceSpec(gpu_slots=1),
            color=CATEGORY_COLORS["超分"],
        )
    )


for _executor in (
    RealEsrganExecutor,
    RealSrExecutor,
    SrmdExecutor,
    Waifu2xExecutor,
):
    _register_upscaler(_executor, _executor.spec)
