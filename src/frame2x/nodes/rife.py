"""RIFE frame interpolation node (rife-ncnn-vulkan)."""

from __future__ import annotations

import math
import shutil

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
    UHD_HELP,
    VULKAN_GPU_HELP,
    as_bool,
    as_int,
    as_str,
    gpu_args,
    gpu_is_cpu,
    output_image_format,
    require_directory,
)

_SPATIAL_TTA_HELP = "翻转、转置画面并多次推理取平均，可能改善细节，但会明显变慢。"
_TEMPORAL_TTA_HELP = "交换前后帧再推理一次并取平均，可能改善相邻帧一致性，但会明显变慢。"


class RifeExecutor(NodeExecutor):
    gpu = True

    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        frames: FrameSequence = inputs["frames"]
        if frames.frame_count < 2:
            raise ExecutionError(tr("RIFE 至少需要 2 帧输入"))
        rife = tools.require_binary("rife", "RIFE (rife-ncnn-vulkan)")
        model = as_str(parameters.get("model"))
        if not model:
            raise ExecutionError(tr("没有找到 RIFE 模型，请把模型目录放到 RIFE 程序同级目录"))
        require_directory(model, tr("RIFE 模型目录"))
        multiplier = max(2, as_int(parameters.get("multiplier"), 2))
        passes = max(1, round(math.log2(multiplier)))
        if 2 ** passes != multiplier:
            raise ExecutionError(tr("暂不支持 {} 倍插帧，请选择 2 或 4", multiplier))
        tta = as_bool(parameters.get("tta"))
        temporal_tta = as_bool(parameters.get("temporal_tta"))
        uhd = as_bool(parameters.get("uhd"))
        image_format = output_image_format(parameters)
        gpu_value = parameters.get("gpu")
        cpu_mode = gpu_is_cpu(gpu_value)
        gpu = gpu_args(gpu_value)
        pixels = frames.width * frames.height
        try:
            memories = gpu_memories(gpu_value)
        except ValueError:
            raise ExecutionError(tr("无效的 GPU 参数: {}", gpu_value)) from None
        try:
            jobs = resolve_jobs(
                as_str(parameters.get("jobs")),
                cpu_mode,
                tool="rife",
                pixels=pixels,
                vram_mb=memories,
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

        current = frames
        # Each 2x pass saves frames: 2N, then 4N for 4x. Weight progress by
        # that work, not by the final frame count, so pass two gets its share.
        total_output = frames.frame_count * 2 * (multiplier - 1)
        completed_output = 0
        for index in range(1, passes + 1):
            ctx.check_cancel()
            output_dir = ctx.fresh_dir(f"pass{index}")
            pass_total = current.frame_count * 2
            def describe(done, total, i=index):
                frames = f"[{done}/{total}]"
                if passes == 1:
                    return frames
                return f"{tr('第 {}/{} 遍', i, passes)} · {frames}"

            progress = NcnnProgress(
                ctx,
                pass_total,
                base=completed_output / total_output,
                span=pass_total / total_output,
                describe=describe,
            )
            completed_output += pass_total
            ctx.preview_stream(
                "frames",
                output_dir,
                expected_count=pass_total,
                stage=tr("第 {}/{} 遍", index, passes) if passes > 1 else "",
                fps=current.fps * 2,
            )
            ctx.progress(min(0.99, progress.base), describe(0, pass_total))
            cmd = [
                str(rife),
                "-i",
                str(current.directory),
                "-o",
                str(output_dir),
                "-m",
                str(model),
                "-j",
                jobs,
                *gpu,
                "-v",
            ]
            if tta:
                cmd.append("-x")
            if temporal_tta:
                cmd.append("-z")
            if uhd:
                cmd.append("-u")
            if index == passes:
                # Keep intermediate 4x passes lossless; only the final frames
                # use the format chosen by the user.
                cmd.extend(["-f", f"%08d.{image_format}"])
            ctx.log(
                tr(
                    "RIFE 第 {}/{} 遍: {} 帧 ({}x{})，模型 {}",
                    index,
                    passes,
                    current.frame_count,
                    current.width,
                    current.height,
                    model,
                )
            )
            result = run_process(
                cmd,
                ctx,
                on_line=progress,
                log_filter=NcnnProgress.is_frame_line,
            )
            if result.returncode != 0:
                if "vk" in result.tail.lower() or "vulkan" in result.tail.lower():
                    raise ExecutionError(
                        tr(
                            "RIFE 执行失败（退出码 {}）。请确认 Vulkan 驱动可用。\n{}",
                            result.returncode,
                            result.tail,
                        )
                    )
                raise ExecutionError(
                    tr("RIFE 执行失败（退出码 {}）\n{}", result.returncode, result.tail)
                )

            new_frames = scan_frames(output_dir, current.fps)
            if new_frames.frame_count <= current.frame_count:
                raise ExecutionError(
                    tr(
                        "RIFE 没有生成足够的帧（{} → {}）",
                        current.frame_count,
                        new_frames.frame_count,
                    )
                )
            scale = new_frames.frame_count / current.frame_count
            new_frames = new_frames.with_fps(current.fps * scale)
            ctx.log(
                tr(
                    "RIFE 第 {} 遍完成: {} 帧，输出帧率 {:.4g} fps",
                    index,
                    new_frames.frame_count,
                    new_frames.fps,
                )
            )
            old_dir = current.directory
            current = new_frames
            if old_dir != frames.directory and old_dir.is_dir():
                shutil.rmtree(old_dir, ignore_errors=True)

        ctx.progress(1.0)
        return {"frames": current}


REGISTRY.register(
    NodeDefinition(
        type="rife",
        label="RIFE",
        category="插帧",
        description="使用 rife-ncnn-vulkan 对帧序列进行插帧",
        inputs=(PortDef("frames", "帧序列", FRAME_SEQUENCE),),
        outputs=(
            PortDef(
                "frames",
                "帧序列",
                FRAME_SEQUENCE,
                formats=ImageFormatParameter("image_format"),
            ),
        ),
        params=(
            ParamDef(
                id="multiplier",
                label="插帧倍率",
                kind="choice",
                default="2",
                choices=choice_pairs([("2x", "2"), ("4x", "4")]),
            ),
            ParamDef(
                id="model",
                label="模型",
                kind="choice",
                default=tools.default_rife_model(),
                choices=lambda _parameters=None: tuple(
                    tools.model_choice_pairs("rife")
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
                label="空间 TTA",
                kind="bool",
                default=False,
                help=_SPATIAL_TTA_HELP,
            ),
            ParamDef(
                id="temporal_tta",
                label="时间 TTA",
                kind="bool",
                default=False,
                help=_TEMPORAL_TTA_HELP,
            ),
            ParamDef(
                id="uhd",
                label="UHD 模式",
                kind="bool",
                default=False,
                help=UHD_HELP,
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
        executor=RifeExecutor,
        lifetime="temporary",
        color=CATEGORY_COLORS["插帧"],
        tools=("rife", "ffprobe"),
        resources=ResourceSpec(gpu_slots=1),
    )
)
