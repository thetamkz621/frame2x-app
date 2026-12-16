"""Video Source node: reference a video file on disk."""

from __future__ import annotations

from ..core.data import VideoData
from ..core.executor import ExecutionContext, ExecutionError, NodeExecutor
from ..core.i18n import tr
from ..core.registry import (
    CATEGORY_COLORS,
    REGISTRY,
    VIDEO,
    NodeDefinition,
    ParamDef,
    PortDef,
)
from ..core.source_inputs import video_source_path


class VideoSourceExecutor(NodeExecutor):
    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        path = video_source_path(parameters, ctx.workspace)
        if path is None:
            raise ExecutionError(tr("请先在「视频输入」节点中选择一个视频文件"))
        video = VideoData.from_path(path)
        ctx.log(tr("输入视频: {}", video.path))
        ctx.log(
            f"  {video.summary()}" + (tr(" · 含音频") if video.has_audio else "")
        )
        ctx.progress(1.0)
        return {"video": video}


REGISTRY.register(
    NodeDefinition(
        type="video_source",
        label="视频输入",
        category="输入 / 输出",
        description="选择要处理的视频文件",
        outputs=(PortDef("video", "视频", VIDEO),),
        params=(
            ParamDef(
                id="path",
                label="视频文件",
                kind="path",
                path_mode="open_file",
                file_filter="视频文件 (*.mp4 *.mkv *.mov *.webm *.avi *.m4v *.flv);;所有文件 (*)",
                placeholder="选择或输入视频路径",
            ),
        ),
        executor=VideoSourceExecutor,
        lifetime="manual",
        color=CATEGORY_COLORS["输入 / 输出"],
        tools=("ffprobe",),
    )
)
