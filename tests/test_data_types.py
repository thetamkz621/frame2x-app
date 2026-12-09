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


def test_data_type_spec_drives_path_summary_presence_and_color(tmp_path):
    video_path = tmp_path / "video.mp4"
    video_path.write_bytes(b"video")
    video = VideoData(path=video_path, width=64, height=32, fps=12.0)
    video_spec = DATA_TYPES.require("video")

    assert video_spec.path_of(video) == video_path
    assert video_spec.is_present(video)
    assert "64x32" in video_spec.summary_of(video)
    assert video_spec.color_key == "video"

    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    (frames_dir / "frame_00000001.png").write_bytes(b"png")
    frames = FrameSequence(
        directory=frames_dir,
        fps=12.0,
        width=64,
        height=32,
        frame_count=1,
        pattern="frame_%08d.png",
        first_number=1,
    )
    frames_spec = DATA_TYPES.require("frame_sequence")
    assert frames_spec.path_of(frames) == frames_dir
    assert frames_spec.is_directory
    assert frames_spec.is_present(frames)
