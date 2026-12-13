"""Import single images, ordered file queues, or image folders."""

from __future__ import annotations

from pathlib import Path

from ..core.data import DataError, ImageSet, resolve_path, scan_image_files
from ..core.executor import ExecutionContext, NodeExecutor
from ..core.i18n import tr
from ..core.registry import (
    CATEGORY_COLORS,
    IMAGE_SET,
    REGISTRY,
    NodeDefinition,
    NodeInterface,
    ParamDef,
    PortDef,
)
from .common import as_bool, as_str

IMAGE_FILTER = "图片文件 (*.png *.jpg *.jpeg *.webp);;所有文件 (*)"


def _selected_paths(parameters: dict, workspace: Path) -> list[Path] | None:
    if "path" in parameters:
        raw = as_str(parameters.get("path"))
        return [resolve_path(raw, workspace)] if raw else []
    if "paths" in parameters:
        values = parameters.get("paths")
        if not isinstance(values, (list, tuple)):
            return []
        return [
            resolve_path(str(value), workspace)
            for value in values
            if str(value).strip()
        ]
    if "directory" in parameters:
        raw = as_str(parameters.get("directory"))
        if not raw:
            return []
        recursive = as_bool(parameters.get("recursive"))
        return scan_image_files(resolve_path(raw, workspace), recursive=recursive)
    return None


def _source_signature(parameters: dict, workspace: Path) -> dict:
    paths = _selected_paths(parameters, workspace) or []
    files: list[dict] = []
    for path in paths:
        try:
            stat = path.stat()
        except OSError:
            files.append({"path": str(path), "missing": True})
            continue
        files.append(
            {
                "path": str(path),
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
            }
        )
    return {"files": files}


class ImageInputExecutor(NodeExecutor):
    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        mode = node.variant or "single"
        paths = _selected_paths(parameters, ctx.workspace)
        if paths is None:
            raise DataError(tr("未知的图片输入模式: {}", mode))
        if not paths:
            raise DataError(tr("图片集为空，请选择图片"))
        images = ImageSet.from_paths(paths)
        ctx.progress(1.0)
        ctx.log(tr("已载入图片集: {}", images.summary()))
        return {"images": images}


REGISTRY.register(
    NodeDefinition(
        type="image_input",
        label="图片输入",
        category="输入 / 输出",
        description="导入单张图片、有序文件队列或目录中的全部图片。",
        outputs=(PortDef("images", "图片集", IMAGE_SET),),
        interfaces=(
            NodeInterface(
                id="single",
                label="单张图片",
                outputs=(PortDef("images", "图片集", IMAGE_SET),),
                params=(
                    ParamDef(
                        id="path",
                        label="图片文件",
                        kind="path",
                        path_mode="open_file",
                        file_filter=IMAGE_FILTER,
                        required=True,
                    ),
                ),
            ),
            NodeInterface(
                id="queue",
                label="文件队列",
                outputs=(PortDef("images", "图片集", IMAGE_SET),),
                params=(
                    ParamDef(
                        id="paths",
                        label="图片队列",
                        kind="path_list",
                        default=(),
                        file_filter=IMAGE_FILTER,
                        required=True,
                        help="列表顺序即处理与导出顺序；可拖放调整。",
                    ),
                ),
            ),
            NodeInterface(
                id="folder",
                label="文件夹",
                outputs=(PortDef("images", "图片集", IMAGE_SET),),
                params=(
                    ParamDef(
                        id="directory",
                        label="图片目录",
                        kind="path",
                        path_mode="directory",
                        required=True,
                    ),
                    ParamDef(
                        id="recursive",
                        label="包含子目录",
                        kind="bool",
                        default=False,
                    ),
                ),
            ),
        ),
        default_interface="single",
        executor=ImageInputExecutor,
        lifetime="manual",
        tools=("ffprobe",),
        color=CATEGORY_COLORS["输入 / 输出"],
        cache_signature=_source_signature,
    )
)
