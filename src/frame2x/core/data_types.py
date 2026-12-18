"""Registry of typed values that can travel between node ports."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .data import (
    AudioData,
    ChunkPlan,
    ChunkRef,
    FrameSequence,
    FrameTimeline,
    ImageItem,
    ImageSet,
    VideoData,
    scan_image_files,
)
from .media_formats import formats_from_paths


@dataclass(frozen=True)
class DataTypeSpec:
    """One data type understood by ports, cache serialization and previews."""

    type_id: str
    data_class: type
    label: str
    serialization_id: str = ""
    preview_kind: str = ""
    port_type: bool = True
    color_key: str = ""
    path_field: str = ""
    is_directory: bool = False
    artifact_kind: str = ""
    present: Callable[[Any], bool] | None = None
    paths_of: Callable[[Any], tuple[Path, ...]] | None = None
    formats_of: Callable[[Any], frozenset[str] | None] | None = None
    open_path: Callable[[Any], Path | None] | None = None

    def __post_init__(self) -> None:
        if not self.color_key:
            object.__setattr__(self, "color_key", self.type_id)
        if not self.artifact_kind and self.port_type:
            object.__setattr__(self, "artifact_kind", self.type_id)
        if not self.serialization_id:
            object.__setattr__(self, "serialization_id", self.data_class.__name__)
        if not self.preview_kind:
            object.__setattr__(self, "preview_kind", self.type_id)

    def path_of(self, value: Any) -> Path | None:
        if not self.path_field:
            return None
        path = getattr(value, self.path_field, None)
        return Path(path) if path is not None else None

    def is_present(self, value: Any) -> bool:
        if self.present is not None:
            return bool(self.present(value))
        path = self.path_of(value)
        if path is None:
            return True
        return path.is_dir() if self.is_directory else path.is_file()

    def all_paths(self, value: Any) -> tuple[Path, ...]:
        if self.paths_of is not None:
            return tuple(self.paths_of(value))
        path = self.path_of(value)
        return (path,) if path is not None else ()

    def open_target(self, value: Any) -> Path | None:
        if self.open_path is not None:
            return self.open_path(value)
        return self.path_of(value)

    def concrete_formats(self, value: Any) -> frozenset[str] | None:
        if self.formats_of is None:
            return None
        return self.formats_of(value)

    @staticmethod
    def summary_of(value: Any) -> str:
        summary = getattr(value, "summary", None)
        return str(summary()) if callable(summary) else ""


class DataTypeRegistry:
    """Bidirectional registry for port types and serialized payload names."""

    def __init__(self) -> None:
        self._by_type: dict[str, DataTypeSpec] = {}
        self._by_serialization: dict[str, DataTypeSpec] = {}
        self._by_class: dict[type, DataTypeSpec] = {}

    def register(self, spec: DataTypeSpec) -> DataTypeSpec:
        if spec.type_id in self._by_type:
            raise ValueError(f"data type already registered: {spec.type_id}")
        if spec.serialization_id in self._by_serialization:
            raise ValueError(
                f"serialization id already registered: {spec.serialization_id}"
            )
        if spec.data_class in self._by_class:
            raise ValueError(f"data class already registered: {spec.data_class}")
        self._by_type[spec.type_id] = spec
        self._by_serialization[spec.serialization_id] = spec
        self._by_class[spec.data_class] = spec
        return spec

    def get(self, type_id: str) -> DataTypeSpec | None:
        return self._by_type.get(type_id)

    def require(self, type_id: str) -> DataTypeSpec:
        spec = self.get(type_id)
        if spec is None:
            raise KeyError(f"unknown data type: {type_id}")
        return spec

    def by_serialization_id(self, serialization_id: str) -> DataTypeSpec | None:
        return self._by_serialization.get(serialization_id)

    def for_class(self, cls: type) -> DataTypeSpec | None:
        return self._by_class.get(cls)

    def for_value(self, value: Any) -> DataTypeSpec | None:
        return self.for_class(type(value))

    def all(self) -> list[DataTypeSpec]:
        return sorted(self._by_type.values(), key=lambda spec: spec.type_id)

    def type_ids(self) -> frozenset[str]:
        return frozenset(
            type_id for type_id, spec in self._by_type.items() if spec.port_type
        )


def _frames_present(value: FrameSequence) -> bool:
    if value.frame_count <= 0 or not value.directory.is_dir():
        return False
    if not value.pattern:
        return bool(scan_image_files(value.directory))
    try:
        first = value.directory / (value.pattern % value.first_number)
        last_number = value.first_number + value.frame_count - 1
        last = value.directory / (value.pattern % last_number)
    except (TypeError, ValueError):
        return False
    return first.is_file() and last.is_file()


def _images_present(value: ImageSet) -> bool:
    return bool(value.items) and all(item.path.is_file() for item in value.items)


def _image_set_formats(value: ImageSet) -> frozenset[str] | None:
    return formats_from_paths(item.path for item in value.items)


def _frame_sequence_formats(value: FrameSequence) -> frozenset[str] | None:
    try:
        paths = value.frame_paths()
    except OSError:
        return None
    return formats_from_paths(paths)


DATA_TYPES = DataTypeRegistry()
DATA_TYPES.register(
    DataTypeSpec(
        "video",
        VideoData,
        "Video",
        "VideoData",
        "video",
        color_key="video",
        path_field="path",
        artifact_kind="video",
    )
)
DATA_TYPES.register(
    DataTypeSpec(
        "internal.image_item",
        ImageItem,
        "Image item",
        "ImageItem",
        "image",
        port_type=False,
        path_field="path",
        artifact_kind="",
    )
)
DATA_TYPES.register(
    DataTypeSpec(
        "image_set",
        ImageSet,
        "Image set",
        "ImageSet",
        "images",
        color_key="image_set",
        path_field="root",
        is_directory=True,
        artifact_kind="image_set",
        present=_images_present,
        paths_of=lambda value: value.paths(),
        formats_of=_image_set_formats,
        open_path=lambda value: (
            value.root
            or (value.first().path.parent if value.first() is not None else None)
        ),
    )
)
DATA_TYPES.register(
    DataTypeSpec(
        "frame_sequence",
        FrameSequence,
        "Frame sequence",
        "FrameSequence",
        "frames",
        color_key="frame_sequence",
        path_field="directory",
        is_directory=True,
        artifact_kind="frame_sequence",
        present=_frames_present,
        formats_of=_frame_sequence_formats,
    )
)
DATA_TYPES.register(
    DataTypeSpec(
        "audio",
        AudioData,
        "Audio",
        "AudioData",
        "audio",
        color_key="audio",
        path_field="path",
        artifact_kind="audio",
    )
)
DATA_TYPES.register(
    DataTypeSpec(
        "internal.timeline",
        FrameTimeline,
        "Frame timeline",
        "FrameTimeline",
        "timeline",
        port_type=False,
        artifact_kind="",
    )
)
DATA_TYPES.register(
    DataTypeSpec(
        "internal.chunk_ref",
        ChunkRef,
        "Chunk reference",
        "ChunkRef",
        "chunk",
        port_type=False,
        artifact_kind="",
    )
)
DATA_TYPES.register(
    DataTypeSpec(
        "internal.chunk_plan",
        ChunkPlan,
        "Chunk plan",
        "ChunkPlan",
        "chunks",
        port_type=False,
        artifact_kind="",
    )
)
