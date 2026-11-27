"""Real-CUGAN upscaling node (realcugan-ncnn-vulkan)."""

from __future__ import annotations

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


class RealCuganExecutor(NodeExecutor):
    gpu = True

    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        frames: FrameSequence = inputs["frames"]
        binary = tools.require_binary("realcugan", "Real-CUGAN (realcugan-ncnn-vulkan)")
        model = as_str(parameters.get("model"))
        if not model:
            raise ExecutionError("没有找到 Real-CUGAN 模型，请把 models-* 目录放到程序同级目录")
        model_path = require_directory(model, "Real-CUGAN 模型目录")
        scale = as_int(parameters.get("scale"), 2)
        denoise = as_int(parameters.get("denoise"), -1)
        tile = max(0, as_int(parameters.get("tile"), 0))
        tta = as_bool(parameters.get("tta"))
        gpu = gpu_args(parameters.get("gpu"))

        if model_path.name == "models-pro" and denoise not in (-1, 3):
            raise ExecutionError(
                "models-pro 只提供 -1（不降噪）和 3（强降噪）两种模型，"
                "请切换降噪等级或改用 models-se"
            )

        output_dir = ctx.fresh_dir("out")
        cmd = [
            str(binary),
            "-i",
            str(frames.directory),
            "-o",
            str(output_dir),
            "-s",
            str(scale),
            "-n",
            str(denoise),
            "-t",
            str(tile),
            "-m",
            str(model_path),
            "-f",
            "png",
            *gpu,
        ]
        if tta:
            cmd.append("-x")
        ctx.log(
            f"Real-CUGAN: {frames.frame_count} 帧 ({frames.width}x{frames.height})，"
            f"{scale}x，降噪 {denoise}，模型 {model_path.name}"
        )
        ctx.progress(None)
        result = run_process(cmd, ctx)
        if result.returncode != 0:
            raise ExecutionError(f"Real-CUGAN 执行失败（退出码 {result.returncode}）\n{result.tail}")

        upscaled = scan_frames(output_dir, frames.fps, frames.audio_path)
        if upscaled.frame_count != frames.frame_count:
            ctx.log(
                f"警告: 输入 {frames.frame_count} 帧，输出 {upscaled.frame_count} 帧"
            )
        ctx.progress(1.0)
        ctx.log(f"Real-CUGAN 完成: {upscaled.summary()} → {output_dir}")
        return {"frames": upscaled}


REGISTRY.register(
    NodeDefinition(
        type="realcugan",
        label="Real-CUGAN 超分",
        category="AI 处理",
        description="使用 realcugan-ncnn-vulkan 放大帧序列。",
        inputs=(PortDef("frames", "帧序列", FRAME_SEQUENCE),),
        outputs=(PortDef("frames", "帧序列", FRAME_SEQUENCE),),
        params=(
            ParamDef(
                id="scale",
                label="放大倍率",
                kind="choice",
                default="2",
                choices=choice_pairs([("2x", "2"), ("3x", "3"), ("4x", "4")]),
            ),
            ParamDef(
                id="denoise",
                label="降噪等级",
                kind="choice",
                default="-1",
                choices=choice_pairs(
                    [("不降噪 (-1)", "-1"), ("轻 (0)", "0"), ("中 (1)", "1"), ("强 (2)", "2"), ("最强 (3)", "3")]
                ),
            ),
            ParamDef(
                id="model",
                label="模型",
                kind="choice",
                default=tools.default_realcugan_model(),
                choices=tuple(tools.model_choice_pairs("realcugan")),
            ),
            ParamDef(id="tile", label="Tile 大小 (0=自动)", kind="int", default=0, minimum=0, maximum=1024, step=32),
            ParamDef(id="tta", label="TTA 模式", kind="bool", default=False),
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
        executor=RealCuganExecutor,
        lifetime="temporary",
        color="#7a4f7f",
    )
)
