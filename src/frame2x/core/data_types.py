"""Registry of typed values that can travel between node ports."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .data import (
    AudioData,
    ChunkPlan,
    ChunkRef,
    FrameSequence,
    FrameTimeline,
    VideoData,
)


@dataclass(frozen=True)
class DataTypeSpec:
    """One data type understood by ports, cache serialization and previews."""

    type_id: str
    data_class: type
    label: str
    serialization_id: str = ""
    preview_kind: str = ""
    port_type: bool = True

    def __post_init__(self) -> None:
        if not self.serialization_id:
            object.__setattr__(self, "serialization_id", self.data_class.__name__)
        if not self.preview_kind:
            object.__setattr__(self, "preview_kind", self.type_id)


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


DATA_TYPES = DataTypeRegistry()
DATA_TYPES.register(DataTypeSpec("video", VideoData, "Video", "VideoData", "video"))
DATA_TYPES.register(
    DataTypeSpec("frame_sequence", FrameSequence, "Frame sequence", "FrameSequence", "frames")
)
DATA_TYPES.register(DataTypeSpec("audio", AudioData, "Audio", "AudioData", "audio"))
DATA_TYPES.register(
    DataTypeSpec(
        "internal.timeline",
        FrameTimeline,
        "Frame timeline",
        "FrameTimeline",
        "timeline",
        port_type=False,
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
    )
)
