"""Video Source node: reference a video file on disk."""

from __future__ import annotations

from pathlib import Path

from ..core.data import VideoData
from ..core.executor import ExecutionContext, ExecutionError, NodeExecutor
from ..core.i18n import tr
from ..core.registry import (
    CATEGORY_COLORS,
    REGISTRY,
    VIDEO,
    NodeDefinition,
    NodeInterface,
    ParamDef,
    PortDef,
)
from ..core.source_inputs import video_source_path as resolve_video_source_path


class VideoSourceExecutor(NodeExecutor):
    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        path = resolve_video_source_path(parameters, ctx.workspace)
        if path is None:
            raise ExecutionError(tr("请先在「视频输入」节点中选择一个视频文件"))
        video = VideoData.from_path(path)
        ctx.log(tr("输入视频: {}", video.path))
        ctx.log(
            f"  {video.summary()}" + (tr(" · 含音频") if video.has_audio else "")
        )
        ctx.progress(1.0)
        return {"video": video}


def _source_signature(parameters: dict, workspace: Path) -> dict:
    path = resolve_video_source_path(parameters, workspace)
    if path is None:
        return {"files": []}
    try:
        stat = path.stat()
    except OSError:
        return {"files": [{"path": str(path), "missing": True}]}
    return {
        "files": [
            {
                "path": str(path),
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
            }
        ]
    }


VIDEO_FILTER = (
    "视频文件 (*.mp4 *.mkv *.mov *.webm *.avi *.m4v *.flv *.ts *.mts *.m2ts);;"
    "所有文件 (*)"
)


REGISTRY.register(
    NodeDefinition(
        type="video_source",
        label="视频输入",
        category="输入 / 输出",
        description="选择一个视频，或按队列批量处理多个视频",
        outputs=(PortDef("video", "视频", VIDEO),),
        interfaces=(
            NodeInterface(
                id="single",
                label="单个视频",
                outputs=(PortDef("video", "视频", VIDEO),),
                params=(
                    ParamDef(
                        id="path",
                        label="视频文件",
                        kind="path",
                        path_mode="open_file",
                        file_filter=VIDEO_FILTER,
                        placeholder="选择或输入视频路径",
                    ),
                ),
            ),
            NodeInterface(
                id="queue",
                label="视频队列",
                outputs=(PortDef("video", "视频", VIDEO),),
                batch_source_param="paths",
                params=(
                    ParamDef(
                        id="paths",
                        label="视频队列",
                        kind="path_list",
                        default=(),
                        file_filter=VIDEO_FILTER,
                        required=True,
                        help="每项单独运行整条工作流；列表顺序也是输出顺序。",
                    ),
                ),
            ),
        ),
        default_interface="single",
        executor=VideoSourceExecutor,
        lifetime="manual",
        color=CATEGORY_COLORS["输入 / 输出"],
        tools=("ffprobe",),
        cache_signature=_source_signature,
    )
)
