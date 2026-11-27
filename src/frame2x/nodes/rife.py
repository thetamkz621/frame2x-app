"""RIFE frame interpolation node (rife-ncnn-vulkan)."""

from __future__ import annotations

import math
import shutil

from .. import tools
from ..core.data import FrameSequence, scan_frames
from ..core.executor import ExecutionContext, ExecutionError, NodeExecutor, run_process
from ..core.registry import (
    FRAME_SEQUENCE,
    REGISTRY,
    NodeDefinition,
    ParamDef,
    PortDef,
    choice_pairs,
)
from .common import as_bool, as_int, as_str, gpu_args, require_directory


class RifeExecutor(NodeExecutor):
    gpu = True

    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        frames: FrameSequence = inputs["frames"]
        if frames.frame_count < 2:
            raise ExecutionError("RIFE 至少需要 2 帧输入")
        rife = tools.require_binary("rife", "RIFE (rife-ncnn-vulkan)")
        model = as_str(parameters.get("model"))
        if not model:
            raise ExecutionError("没有找到 RIFE 模型，请把模型目录放到 RIFE 程序同级目录")
        require_directory(model, "RIFE 模型目录")
        multiplier = max(2, as_int(parameters.get("multiplier"), 2))
        passes = max(1, round(math.log2(multiplier)))
        if 2 ** passes != multiplier:
            raise ExecutionError(f"暂不支持 {multiplier} 倍插帧，请选择 2 或 4")
        tta = as_bool(parameters.get("tta"))
        uhd = as_bool(parameters.get("uhd"))
        gpu = gpu_args(parameters.get("gpu"))

        current = frames
        for index in range(1, passes + 1):
            ctx.check_cancel()
            output_dir = ctx.fresh_dir(f"pass{index}")
            cmd = [
                str(rife),
                "-i",
                str(current.directory),
                "-o",
                str(output_dir),
                "-m",
                str(model),
                *gpu,
            ]
            if tta:
                cmd.append("-x")
            if uhd:
                cmd.append("-u")
            ctx.log(
                f"RIFE 第 {index}/{passes} 遍: {current.frame_count} 帧 "
                f"({current.width}x{current.height})，模型 {model}"
            )
            ctx.progress(None)
            result = run_process(cmd, ctx)
            if result.returncode != 0:
                if "vk" in result.tail.lower() or "vulkan" in result.tail.lower():
                    raise ExecutionError(
                        f"RIFE 执行失败（退出码 {result.returncode}）。"
                        f"请确认 Vulkan 驱动可用。\n{result.tail}"
                    )
                raise ExecutionError(f"RIFE 执行失败（退出码 {result.returncode}）\n{result.tail}")

            new_frames = scan_frames(output_dir, current.fps, current.audio_path)
            if new_frames.frame_count <= current.frame_count:
                raise ExecutionError(
                    f"RIFE 没有生成足够的帧（{current.frame_count} → {new_frames.frame_count}）"
                )
            scale = new_frames.frame_count / current.frame_count
            new_frames = new_frames.with_fps(current.fps * scale)
            ctx.log(
                f"RIFE 第 {index} 遍完成: {new_frames.frame_count} 帧，"
                f"输出帧率 {new_frames.fps:.4g} fps"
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
        label="RIFE 插帧",
        category="AI 处理",
        description="使用 rife-ncnn-vulkan 对帧序列进行插帧，输出帧率同步提高。",
        inputs=(PortDef("frames", "帧序列", FRAME_SEQUENCE),),
        outputs=(PortDef("frames", "帧序列", FRAME_SEQUENCE),),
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
                choices=tuple(tools.model_choice_pairs("rife")),
            ),
            ParamDef(id="tta", label="空间 TTA", kind="bool", default=False),
            ParamDef(id="uhd", label="UHD 模式", kind="bool", default=False),
            ParamDef(
                id="gpu",
                label="GPU",
                kind="choice",
                default="auto",
                choices=choice_pairs(
                    [("自动", "auto"), ("CPU", "cpu"), ("GPU 0", "0"), ("GPU 1", "1")]
                ),
            ),
        ),
        executor=RifeExecutor,
        lifetime="temporary",
        color="#8a5f3f",
    )
)
