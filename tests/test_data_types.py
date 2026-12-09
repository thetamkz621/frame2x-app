"""Typed port and data serialization registry."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from frame2x.core.data import AudioData, FrameSequence, VideoData
from frame2x.core.data_types import DATA_TYPES, DataTypeRegistry, DataTypeSpec
from frame2x.core.registry import PortDef


def test_default_data_type_registry_is_bidirectional():
    assert DATA_TYPES.require("video").data_class is VideoData
    assert DATA_TYPES.for_class(FrameSequence).type_id == "frame_sequence"
    assert DATA_TYPES.for_value(AudioData(path=__import__("pathlib").Path("x"))).type_id == "audio"
    assert DATA_TYPES.by_serialization_id("VideoData").type_id == "video"


def test_unknown_port_type_is_rejected():
    with pytest.raises(ValueError, match="未注册的数据类型"):
        PortDef("x", "X", "not-registered")


def test_registry_rejects_duplicate_identity_fields():
    registry = DataTypeRegistry()

    @dataclass(frozen=True)
    class CustomValue:
        value: int

    registry.register(DataTypeSpec("custom", CustomValue, "Custom"))
    with pytest.raises(ValueError):
        registry.register(DataTypeSpec("custom", CustomValue, "Custom"))
    with pytest.raises(ValueError):
        registry.register(DataTypeSpec("other", CustomValue, "Other"))
    with pytest.raises(ValueError):
        registry.register(DataTypeSpec("third", int, "Third", "CustomValue"))


def test_internal_timeline_types_are_not_valid_ports():
    assert DATA_TYPES.require("internal.timeline").port_type is False
    assert DATA_TYPES.require("internal.chunk_plan").port_type is False
    with pytest.raises(ValueError, match="未注册的数据类型"):
        PortDef("timeline", "Timeline", "internal.timeline")
