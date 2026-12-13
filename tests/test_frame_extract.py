"""VFR handling in the video split node."""

from __future__ import annotations

from pathlib import Path

import pytest

from frame2x.core.data import VideoData
from frame2x.core.executor import ExecutionError
from frame2x.nodes.frame_extract import _frame_rate_policy


def vfr_video() -> VideoData:
    return VideoData(
        path=Path("vfr.mp4"),
        fps=55000000 / 3066667,
        nominal_fps=30.0,
        is_vfr=True,
    )


def test_vfr_default_policy_converts_to_nominal_cfr():
    fps, mode = _frame_rate_policy(vfr_video(), "cfr")
    assert fps == 30.0
    assert mode == "cfr"


def test_vfr_passthrough_uses_average_rate():
    fps, mode = _frame_rate_policy(vfr_video(), "passthrough")
    assert fps == pytest.approx(55000000 / 3066667)
    assert mode == "passthrough"


def test_vfr_reject_policy_raises():
    with pytest.raises(ExecutionError, match="检测到 VFR"):
        _frame_rate_policy(vfr_video(), "reject")


def test_cfr_input_keeps_passthrough_mode():
    video = VideoData(path=Path("cfr.mp4"), fps=24.0, nominal_fps=24.0)
    assert _frame_rate_policy(video, "cfr") == (24.0, "passthrough")


def test_unknown_vfr_policy_is_rejected():
    with pytest.raises(ExecutionError, match="未知的 VFR 处理方式"):
        _frame_rate_policy(vfr_video(), "invalid")


def test_implausibly_high_nominal_rate_falls_back_to_rounded_average():
    video = VideoData(
        path=Path("screen-capture.mp4"),
        fps=59.94,
        nominal_fps=1000.0,
        is_vfr=True,
    )
    assert _frame_rate_policy(video, "cfr") == (60.0, "cfr")


def test_image_quality_maps_to_jpeg_qscale_and_webp_quality():
    from frame2x.nodes.frame_extract import _image_codec_args

    assert _image_codec_args("jpg", 100) == ["-q:v", "2"]
    assert _image_codec_args("jpg", 1) == ["-q:v", "31"]
    assert _image_codec_args("webp", 83) == [
        "-c:v",
        "libwebp",
        "-quality",
        "83",
    ]
    assert _image_codec_args("png", 83) == []
