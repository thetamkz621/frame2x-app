"""Video Output node: publish a video to its final destination."""

from __future__ import annotations

import shutil

from ..core.data import VideoData
from ..core.executor import ExecutionContext, ExecutionError, NodeExecutor
from ..core.registry import REGISTRY, VIDEO, NodeDefinition, ParamDef, PortDef
from .common import as_str, ensure_parent


class VideoOutputExecutor(NodeExecutor):
    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        video: VideoData = inputs["video"]
        value = as_str(parameters.get("path"))
        if not value:
            raise ExecutionError("请设置「视频输出」节点的目标路径")
        target = ctx.resolve(value)
        ensure_parent(target)
        if target == video.path.resolve():
            ctx.log(f"输出路径与输入相同，跳过复制: {target}")
        else:
            ctx.log(f"复制 {video.path} → {target}")
            shutil.copy2(video.path, target)
        result = VideoData.from_path(target)
        ctx.progress(1.0)
        ctx.log(f"已输出: {result.summary()}")
        return {"video": result}


REGISTRY.register(
    NodeDefinition(
        type="video_output",
        label="视频输出",
        category="输入 / 输出",
        description="把视频复制到最终位置（工作区内的相对路径会相对于工作区解析）。",
        inputs=(PortDef("video", "视频", VIDEO),),
        outputs=(PortDef("video", "视频", VIDEO),),
        params=(
            ParamDef(
                id="path",
                label="目标文件",
                kind="path",
                default="outputs/final.mp4",
                path_mode="save_file",
                file_filter="视频文件 (*.mp4 *.mkv *.mov);;所有文件 (*)",
            ),
        ),
        executor=VideoOutputExecutor,
        lifetime="persistent",
        color="#4f7a80",
    )
)
