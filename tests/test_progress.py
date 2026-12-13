"""Per-frame progress parsing for the ncnn tools."""

from __future__ import annotations

import pytest

from frame2x.core.executor import FFmpegProgress, NcnnProgress


class _Context:
    def __init__(self) -> None:
        self.values: list[float] = []

    def progress(self, value, detail=None) -> None:
        self.values.append(value)


def test_frame_lines_are_counted_and_device_lines_ignored():
    ctx = _Context()
    progress = NcnnProgress(ctx, 4)

    progress("[0 NVIDIA GeForce RTX 5080] queueC=1")
    progress("a.jpg -> out/0001.png done")
    progress("b.jpg -> out/0002.png done")

    assert ctx.values == [0.25, 0.5]
    assert NcnnProgress.is_frame_line("a.jpg b.jpg 0.5 -> out/0001.png done")
    assert not NcnnProgress.is_frame_line("done")


def test_pass_weight_is_applied():
    ctx = _Context()
    progress = NcnnProgress(ctx, 4, base=1 / 3, span=2 / 3)

    progress("a.jpg -> out/0001.png done")

    assert ctx.values == [pytest.approx(0.5)]


def test_progress_stops_below_one_until_the_process_ends():
    ctx = _Context()
    progress = NcnnProgress(ctx, 1)

    progress("a.jpg -> out/0001.png done")

    assert ctx.values == [0.99]


def test_ffmpeg_pass_weight_is_applied():
    ctx = _Context()
    progress = FFmpegProgress(ctx, 10, base=0.5, span=0.5)

    progress("frame=5")

    assert ctx.values == [pytest.approx(0.75)]
