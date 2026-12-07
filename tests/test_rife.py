"""RIFE command-line flags."""

from __future__ import annotations

import threading

import pytest

from frame2x.core.data import FrameSequence
from frame2x.core.executor import ExecutionContext
from frame2x.nodes import rife


@pytest.mark.parametrize(
    ("spatial", "temporal", "expected"),
    [
        (False, False, []),
        (True, False, ["-x"]),
        (False, True, ["-z"]),
        (True, True, ["-x", "-z"]),
    ],
)
def test_tta_switches_map_to_command_flags(
    tmp_path, monkeypatch, spatial, temporal, expected
):
    commands = []

    class Result:
        returncode = 0
        tail = ""

    def fake_scan(directory, fps):
        return FrameSequence(
            directory=directory, fps=fps, width=64, height=64, frame_count=4
        )

    monkeypatch.setattr(rife.tools, "require_binary", lambda *args: tmp_path / "rife")
    monkeypatch.setattr(rife, "require_directory", lambda *args: tmp_path)
    monkeypatch.setattr(rife, "scan_frames", fake_scan)
    monkeypatch.setattr(
        rife, "run_process", lambda command, ctx: commands.append(command) or Result()
    )

    frames = FrameSequence(
        directory=tmp_path / "frames", fps=24.0, width=64, height=64, frame_count=2
    )
    ctx = ExecutionContext(
        node_id="rife",
        label="RIFE",
        work_dir=tmp_path / "work",
        workspace=tmp_path,
        cancel_event=threading.Event(),
        log=lambda _message: None,
        progress=lambda _value: None,
    )

    rife.RifeExecutor().run(
        None,
        {
            "model": str(tmp_path / "model"),
            "multiplier": 2,
            "tta": spatial,
            "temporal_tta": temporal,
            "uhd": False,
            "gpu": "auto",
        },
        {"frames": frames},
        ctx,
    )

    flags = [argument for argument in commands[0] if argument in {"-x", "-z", "-u"}]
    assert flags == expected
