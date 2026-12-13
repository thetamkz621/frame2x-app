"""Load an existing numbered image sequence from disk."""

from __future__ import annotations

from pathlib import Path

from ..core.data import DataError, resolve_path, scan_frames, scan_image_files
from ..core.executor import ExecutionContext, NodeExecutor
from ..core.i18n import tr
from ..core.registry import (
    CATEGORY_COLORS,
    FRAME_SEQUENCE,
    REGISTRY,
    NodeDefinition,
    ParamDef,
    PortDef,
)
from .common import as_float, as_str


def _source_signature(parameters: dict, workspace: Path) -> dict:
    raw = as_str(parameters.get("directory"))
    directory = resolve_path(raw, workspace) if raw else None
    files = scan_image_files(directory) if directory is not None else []
    signatures = []
    for path in files:
        try:
            stat = path.stat()
        except OSError:
            signatures.append({"path": str(path.relative_to(directory)), "missing": True})
            continue
        signatures.append(
            {
                "path": str(path.relative_to(directory)),
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
            }
        )
    return {
        "directory": str(directory or ""),
        "files": signatures,
    }


class FrameSequenceSourceExecutor(NodeExecutor):
    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        raw = as_str(parameters.get("directory"))
        if not raw:
            raise DataError(tr("请选择帧序列目录"))
        directory = resolve_path(raw, ctx.workspace)
        if not directory.is_dir():
            raise DataError(tr("帧序列目录不存在: {}", directory))
        fps = as_float(parameters.get("fps"), 24.0)
        frames = scan_frames(directory, fps)
        ctx.progress(1.0)
        ctx.log(tr("已载入帧序列: {}", frames.summary()))
        return {"frames": frames}


REGISTRY.register(
    NodeDefinition(
        type="frame_sequence_source",
        label="帧序列输入",
        category="输入 / 输出",
        description="从磁盘载入现有图片序列，并赋予统一帧率。",
        outputs=(PortDef("frames", "帧序列", FRAME_SEQUENCE),),
        params=(
            ParamDef(
                id="directory",
                label="帧序列目录",
                kind="path",
                path_mode="directory",
                required=True,
            ),
            ParamDef(
                id="fps",
                label="帧率",
                kind="float",
                default=24.0,
                minimum=0.001,
                step=0.001,
                required=True,
            ),
        ),
        executor=FrameSequenceSourceExecutor,
        lifetime="manual",
        tools=("ffprobe",),
        color=CATEGORY_COLORS["输入 / 输出"],
        cache_signature=_source_signature,
    )
)
