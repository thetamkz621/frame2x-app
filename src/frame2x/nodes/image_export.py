"""Copy an image set to a persistent user-selected directory."""

from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path

from ..core.data import ImageItem, ImageSet, resolve_path
from ..core.executor import ExecutionContext, ExecutionError, NodeExecutor
from ..core.i18n import tr
from ..core.media_formats import FormatRule
from ..core.registry import (
    CATEGORY_COLORS,
    IMAGE_SET,
    REGISTRY,
    NodeDefinition,
    ParamDef,
    PortDef,
)
from .common import as_bool, as_str

_INCLUDE_INDEX_HELP = "序号作为前缀。重名时自动追加后缀。"


def _unique_target(directory: Path, name: str, reserved: set[Path]) -> Path:
    candidate = directory / name
    stem = candidate.stem
    suffix = candidate.suffix
    index = 1
    while candidate.exists() or candidate in reserved:
        candidate = directory / f"{stem}_{index}{suffix}"
        index += 1
    reserved.add(candidate)
    return candidate


class ImageExportExecutor(NodeExecutor):
    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        images: ImageSet = inputs["images"]
        raw_output = as_str(parameters.get("output_dir"))
        if not raw_output:
            raise ExecutionError(tr("请选择图片输出目录"))
        output_dir = resolve_path(raw_output, ctx.workspace)
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ExecutionError(tr("无法创建图片输出目录: {}", exc)) from exc

        include_index = as_bool(parameters.get("include_index", True))
        width = max(6, len(str(max(1, len(images.items)))))
        reserved: set[Path] = set()
        destinations: list[Path] = []
        temporaries: list[Path] = []
        for index, item in enumerate(images.items, start=1):
            ctx.check_cancel()
            suffix = item.path.suffix.lower()
            stem = Path(item.source_name or item.path.name).stem or "image"
            name = (
                f"{index:0{width}d}_{stem}{suffix}"
                if include_index
                else f"{stem}{suffix}"
            )
            destination = _unique_target(output_dir, name, reserved)
            temporary = output_dir / (
                f".{destination.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
            )
            try:
                shutil.copy2(item.path, temporary)
            except OSError as exc:
                for path in temporaries:
                    path.unlink(missing_ok=True)
                temporary.unlink(missing_ok=True)
                raise ExecutionError(tr("导出图片失败: {}", exc)) from exc
            destinations.append(destination)
            temporaries.append(temporary)
            ctx.progress(len(destinations) / max(1, len(images.items)))

        committed: list[Path] = []
        try:
            for temporary, destination in zip(
                temporaries, destinations, strict=True
            ):
                os.replace(temporary, destination)
                committed.append(destination)
        except OSError as exc:
            for path in committed:
                path.unlink(missing_ok=True)
            for path in temporaries:
                path.unlink(missing_ok=True)
            raise ExecutionError(tr("完成图片导出失败: {}", exc)) from exc

        result = ImageSet(
            items=tuple(
                ImageItem(
                    path=destination,
                    width=source.width,
                    height=source.height,
                    source_name=source.source_name,
                )
                for source, destination in zip(
                    images.items, destinations, strict=True
                )
            ),
            root=output_dir,
        )
        ctx.progress(1.0)
        ctx.log(tr("图片导出完成: {} 张 → {}", len(result.items), output_dir))
        return {"images": result}


REGISTRY.register(
    NodeDefinition(
        type="image_export",
        label="图片导出",
        category="输入 / 输出",
        description="把图片集复制到持久目录，并按顺序安全命名。",
        inputs=(PortDef("images", "图片集", IMAGE_SET),),
        outputs=(
            PortDef(
                "images",
                "图片集",
                IMAGE_SET,
                formats=FormatRule.follow("images"),
            ),
        ),
        params=(
            ParamDef(
                id="output_dir",
                label="输出目录",
                kind="path",
                default="outputs/images",
                path_mode="directory",
                required=True,
                batch_output="directory",
            ),
            ParamDef(
                id="include_index",
                label="文件名包含序号",
                kind="bool",
                default=True,
                help=_INCLUDE_INDEX_HELP,
            ),
        ),
        executor=ImageExportExecutor,
        lifetime="persistent",
        color=CATEGORY_COLORS["输入 / 输出"],
        cacheable_when=lambda _parameters: False,
    )
)
