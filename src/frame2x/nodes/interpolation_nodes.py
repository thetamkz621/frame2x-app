"""Additional ncnn-vulkan frame interpolation nodes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .. import tools
from ..core.data import FrameSequence, scan_frames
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
    REGISTRY,
    NodeDefinition,
    ParamDef,
    PortDef,
    ResourceSpec,
    choice_pairs,
)
from ..core.threads import JOBS_INPUT_PATTERN, JobCountError, resolve_jobs
from ..vulkan import gpu_choices, gpu_memories
from .common import (
    JOBS_HELP,
    TILE_HELP,
    TTA_HELP,
    UHD_HELP,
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
class InterpolationSpec:
    key: str
    label: str
    description: str
    default_model: str
    variable_multiplier: bool
    supports_tile: bool
    default_tile: int
    supports_tta: bool
    supports_uhd: bool
    custom_multiplier_suffix: str = ""
    conservative_auto_jobs: bool = False
    omit_auto_jobs: bool = False


class NcnnInterpolationExecutor(NodeExecutor):
    gpu = True
    spec: InterpolationSpec

    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        frames: FrameSequence = inputs["frames"]
        if frames.frame_count < 2:
            raise ExecutionError(
                tr("{} 至少需要 2 帧输入", self.spec.label)
            )
        binary = tools.require_binary(self.spec.key, self.spec.label)
        raw_model = as_str(parameters.get("model"))
        if not raw_model:
            raise ExecutionError(
                tr("没有找到 {} 模型，请把模型目录放到程序同级目录", self.spec.label)
            )
        model_path = require_directory(
            raw_model, tr("{} 模型目录", self.spec.label)
        ).resolve()
        multiplier = (
            as_int(parameters.get("multiplier"), 2)
            if self.spec.variable_multiplier
            else 2
        )
        if multiplier not in {2, 4}:
            raise ExecutionError(
                tr("{} 暂不支持 {} 倍插帧，请选择 2 或 4", self.spec.label, multiplier)
            )
        if (
            multiplier != 2
            and self.spec.custom_multiplier_suffix
            and not model_path.name.endswith(self.spec.custom_multiplier_suffix)
        ):
            raise ExecutionError(
                tr(
                    "{} 仅 {} 模型支持自定义插帧倍率",
                    self.spec.label,
                    self.spec.custom_multiplier_suffix.lstrip("_"),
                )
            )
        expected_frames = frames.frame_count * multiplier
        tile = max(0, as_int(parameters.get("tile"), self.spec.default_tile))
        tta = self.spec.supports_tta and as_bool(parameters.get("tta"))
        uhd = self.spec.supports_uhd and as_bool(parameters.get("uhd"))
        image_format = output_image_format(parameters)
        gpu_value = parameters.get("gpu")
        cpu_mode = gpu_is_cpu(gpu_value)
        gpu = gpu_args(gpu_value)
        try:
            memories = gpu_memories(gpu_value)
        except ValueError:
            raise ExecutionError(tr("无效的 GPU 参数: {}", gpu_value)) from None
        jobs_value = as_str(parameters.get("jobs"))
        if self.spec.conservative_auto_jobs and not jobs_value:
            process = ",".join("2" for _ in (memories or [None]))
            jobs = f"1:{process}:2"
        else:
            try:
                jobs = resolve_jobs(
                    jobs_value,
                    cpu_mode,
                    pixels=frames.width * frames.height,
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
                        jobs_value,
                    )
                ) from None

        output_dir = ctx.fresh_dir("out")
        command = [
            local_executable(binary),
            "-i",
            str(frames.directory),
            "-o",
            str(output_dir),
            "-m",
            tool_model_argument(binary, model_path),
        ]
        if self.spec.variable_multiplier and multiplier != 2:
            command.extend(["-n", str(expected_frames)])
        if self.spec.supports_tile:
            command.extend(["-t", str(tile)])
        command.extend(gpu)
        if jobs_value or not self.spec.omit_auto_jobs:
            command.extend(["-j", jobs])
        command.extend(["-f", f"%08d.{image_format}", "-v"])
        if tta:
            command.append("-x")
        if uhd:
            command.append("-u")
        ctx.log(
            tr(
                "{}: {} 帧 ({}x{})，{}x，模型 {}",
                self.spec.label,
                frames.frame_count,
                frames.width,
                frames.height,
                multiplier,
                model_path.name,
            )
        )
        describe = lambda done, total: f"[{done}/{total}]"
        progress = NcnnProgress(ctx, expected_frames, describe=describe)
        ctx.preview_stream(
            "frames",
            output_dir,
            expected_count=expected_frames,
            fps=frames.fps * multiplier,
        )
        ctx.progress(0.0, describe(0, expected_frames))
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
        output = scan_frames(output_dir, frames.fps)
        if output.frame_count != expected_frames:
            raise ExecutionError(
                tr(
                    "{} 输出帧数不一致：期望 {}，实际 {}",
                    self.spec.label,
                    expected_frames,
                    output.frame_count,
                )
            )
        output = output.with_fps(frames.fps * multiplier)
        ctx.progress(1.0)
        ctx.log(tr("{} 完成: {}", self.spec.label, output.summary()))
        return {"frames": output}


class CainExecutor(NcnnInterpolationExecutor):
    spec = InterpolationSpec(
        key="cain",
        label="CAIN",
        description="使用 cain-ncnn-vulkan 对帧序列进行 2x 插帧。",
        default_model=tools.default_cain_model(),
        variable_multiplier=False,
        supports_tile=False,
        default_tile=0,
        supports_tta=False,
        supports_uhd=False,
        conservative_auto_jobs=True,
        omit_auto_jobs=True,
    )


class DainExecutor(NcnnInterpolationExecutor):
    spec = InterpolationSpec(
        key="dain",
        label="DAIN",
        description="使用 dain-ncnn-vulkan 对帧序列进行 2x 插帧。",
        default_model=tools.default_dain_model(),
        variable_multiplier=False,
        supports_tile=True,
        default_tile=256,
        supports_tta=False,
        supports_uhd=False,
        conservative_auto_jobs=True,
        omit_auto_jobs=True,
    )


class IfrnetExecutor(NcnnInterpolationExecutor):
    spec = InterpolationSpec(
        key="ifrnet",
        label="IFRNet",
        description="使用 ifrnet-ncnn-vulkan 对帧序列进行 2x/4x 插帧。",
        default_model=tools.default_ifrnet_model(),
        variable_multiplier=True,
        supports_tile=False,
        default_tile=0,
        supports_tta=True,
        supports_uhd=True,
        custom_multiplier_suffix="_GoPro",
    )


def _register_interpolator(executor, spec: InterpolationSpec) -> None:
    params = [
        ParamDef(
            id="model",
            label="模型",
            kind="choice",
            default=spec.default_model,
            required=True,
            choices=lambda _parameters=None, tool=spec.key: tuple(
                tools.model_choice_pairs(tool)
            ),
        ),
    ]
    if spec.variable_multiplier:
        choices = choice_pairs([("2x", "2"), ("4x", "4")])
        if spec.key == "ifrnet":
            choices = lambda parameters=None: choice_pairs(
                [("2x", "2")]
                + (
                    [("4x", "4")]
                    if as_str((parameters or {}).get("model"))
                    .replace("\\", "/")
                    .rsplit("/", 1)[-1]
                    .endswith("_GoPro")
                    else []
                )
            )
        params.append(
            ParamDef(
                id="multiplier",
                label="插帧倍率",
                kind="choice",
                default="2",
                choices=choices,
                depends_on=("model",),
                help="4x 仅在使用 GoPro 模型时可用。" if spec.key == "ifrnet" else "",
            )
        )
    params.append(
        ParamDef(
            id="image_format",
            label="输出图片格式",
            kind="choice",
            default="png",
            choices=choice_pairs(
                [("PNG", "png"), ("JPEG", "jpg"), ("WebP", "webp")]
            ),
        )
    )
    if spec.supports_tile:
        params.append(
            ParamDef(
                id="tile",
                label="Tile 大小",
                kind="int",
                default=spec.default_tile,
                minimum=128,
                maximum=1024,
                step=32,
                help=TILE_HELP,
            )
        )
    params.extend(
        [
            ParamDef(
                id="jobs",
                label="线程分配",
                default="",
                placeholder="自动",
                help=JOBS_HELP,
                pattern=JOBS_INPUT_PATTERN,
                affects_cache=False,
            ),
        ]
    )
    if spec.supports_tta:
        params.append(
            ParamDef(
                id="tta",
                label="TTA 模式",
                kind="bool",
                default=False,
                help=TTA_HELP,
            )
        )
    if spec.supports_uhd:
        params.append(
            ParamDef(
                id="uhd",
                label="UHD 模式",
                kind="bool",
                default=False,
                help=UHD_HELP,
            )
        )
    params.extend(
        [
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
            category="插帧",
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
            params=tuple(params),
            executor=executor,
            lifetime="temporary",
            tools=(spec.key, "ffprobe"),
            resources=ResourceSpec(gpu_slots=1),
            color=CATEGORY_COLORS["插帧"],
        )
    )


for _executor in (CainExecutor, DainExecutor, IfrnetExecutor):
    _register_interpolator(_executor, _executor.spec)
