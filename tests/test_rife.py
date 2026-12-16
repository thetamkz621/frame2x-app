"""RIFE command-line flags."""

from __future__ import annotations

import threading

import pytest

from frame2x.core.data import FrameSequence
from frame2x.core.executor import ExecutionContext, ExecutionError
from frame2x.core.threads import rife_auto_jobs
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
    monkeypatch.setattr(rife, "gpu_memories", lambda _value: [8192])
    monkeypatch.setattr(rife, "require_directory", lambda *args: tmp_path)
    monkeypatch.setattr(rife, "scan_frames", fake_scan)
    monkeypatch.setattr(
        rife, "run_process", lambda command, ctx, **kwargs: commands.append(command) or Result()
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
    assert "-v" in commands[0]
    assert commands[0][commands[0].index("-j") + 1] == rife_auto_jobs(
        False, pixels=64 * 64, vram_mb=8192
    )


def test_invalid_jobs_is_rejected_before_running(tmp_path, monkeypatch):
    monkeypatch.setattr(rife.tools, "require_binary", lambda *args: tmp_path / "rife")
    monkeypatch.setattr(rife, "gpu_memories", lambda _value: [8192])
    monkeypatch.setattr(rife, "require_directory", lambda *args: tmp_path)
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

    with pytest.raises(ExecutionError, match="线程分配格式无效"):
        rife.RifeExecutor().run(
            None,
            {
                "model": str(tmp_path / "model"),
                "multiplier": 2,
                "jobs": "1:2",
                "gpu": "auto",
            },
            {"frames": frames},
            ctx,
        )

def test_multi_gpu_command_uses_one_process_group_per_device(tmp_path, monkeypatch):
    commands = []

    class Result:
        returncode = 0
        tail = ""

    def fake_scan(directory, fps):
        return FrameSequence(
            directory=directory, fps=fps, width=1920, height=1080, frame_count=4
        )

    monkeypatch.setattr(rife.tools, "require_binary", lambda *args: tmp_path / "rife")
    monkeypatch.setattr(rife, "require_directory", lambda *args: tmp_path)
    monkeypatch.setattr(rife, "scan_frames", fake_scan)
    monkeypatch.setattr(rife, "gpu_args", lambda _value: ["-g", "0,1"])
    monkeypatch.setattr(rife, "gpu_memories", lambda _value: [12288, 4096])
    monkeypatch.setattr(
        rife, "run_process", lambda command, ctx, **kwargs: commands.append(command) or Result()
    )

    frames = FrameSequence(
        directory=tmp_path / "frames", fps=24.0, width=1920, height=1080, frame_count=2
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
        {"model": str(tmp_path / "model"), "multiplier": 2, "gpu": "0,1"},
        {"frames": frames},
        ctx,
    )

    command = commands[0]
    assert command[command.index("-g") + 1] == "0,1"
    assert command[command.index("-j") + 1] == rife_auto_jobs(
        False, pixels=1920 * 1080, vram_mb=[12288, 4096]
    )

def test_invalid_gpu_index_is_rejected_before_running(tmp_path, monkeypatch):
    monkeypatch.setattr(rife.tools, "require_binary", lambda *args: tmp_path / "rife")
    monkeypatch.setattr(rife, "require_directory", lambda *args: tmp_path)

    def fail(_value):
        raise ValueError("7")

    monkeypatch.setattr(rife, "gpu_memories", fail)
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

    with pytest.raises(ExecutionError, match="无效的 GPU 参数"):
        rife.RifeExecutor().run(
            None,
            {"model": str(tmp_path / "model"), "multiplier": 2, "gpu": "7"},
            {"frames": frames},
            ctx,
        )


def test_manual_jobs_must_match_selected_gpus(tmp_path, monkeypatch):
    monkeypatch.setattr(rife.tools, "require_binary", lambda *args: tmp_path / "rife")
    monkeypatch.setattr(rife, "require_directory", lambda *args: tmp_path)
    monkeypatch.setattr(rife, "gpu_args", lambda _value: ["-g", "0,1"])
    monkeypatch.setattr(rife, "gpu_memories", lambda _value: [8192, 8192])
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

    with pytest.raises(ExecutionError, match="处理线程组"):
        rife.RifeExecutor().run(
            None,
            {
                "model": str(tmp_path / "model"),
                "multiplier": 2,
                "jobs": "1:2:10",
                "gpu": "0,1",
            },
            {"frames": frames},
            ctx,
        )

@pytest.mark.parametrize(("multiplier", "passes"), [(2, 1), (4, 2)])
def test_output_format_only_applies_to_the_final_pass(
    tmp_path, monkeypatch, multiplier, passes
):
    commands = []

    class Result:
        returncode = 0
        tail = ""

    counts = iter([4, 8])

    def fake_scan(directory, fps):
        return FrameSequence(
            directory=directory,
            fps=fps,
            width=64,
            height=64,
            frame_count=next(counts),
        )

    monkeypatch.setattr(rife.tools, "require_binary", lambda *args: tmp_path / "rife")
    monkeypatch.setattr(rife, "require_directory", lambda *args: tmp_path)
    monkeypatch.setattr(rife, "scan_frames", fake_scan)
    monkeypatch.setattr(rife, "gpu_memories", lambda _value: [8192])
    monkeypatch.setattr(
        rife, "run_process", lambda command, ctx, **kwargs: commands.append(command) or Result()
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
            "multiplier": multiplier,
            "image_format": "jpg",
            "gpu": "auto",
        },
        {"frames": frames},
        ctx,
    )

    assert len(commands) == passes
    for command in commands[:-1]:
        assert "-f" not in command
    final = commands[-1]
    assert final[final.index("-f") + 1] == "%08d.jpg"


def test_unknown_image_format_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(rife.tools, "require_binary", lambda *args: tmp_path / "rife")
    monkeypatch.setattr(rife, "require_directory", lambda *args: tmp_path)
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

    with pytest.raises(ExecutionError, match="不支持的输出图片格式"):
        rife.RifeExecutor().run(
            None,
            {
                "model": str(tmp_path / "model"),
                "multiplier": 2,
                "image_format": "bmp",
                "gpu": "auto",
            },
            {"frames": frames},
            ctx,
        )

def test_rife_progress_weights_the_two_passes(tmp_path, monkeypatch):
    values: list[float] = []
    calls = 0

    class Result:
        returncode = 0
        tail = ""

    counts = iter([4, 8])

    def fake_scan(directory, fps):
        return FrameSequence(
            directory=directory,
            fps=fps,
            width=64,
            height=64,
            frame_count=next(counts),
        )

    def fake_run(command, ctx, **kwargs):
        nonlocal calls
        calls += 1
        total = 4 if calls == 1 else 8
        for _ in range(total):
            kwargs["on_line"]("in.jpg out.jpg done")
        return Result()

    monkeypatch.setattr(rife.tools, "require_binary", lambda *args: tmp_path / "rife")
    monkeypatch.setattr(rife, "require_directory", lambda *args: tmp_path)
    monkeypatch.setattr(rife, "scan_frames", fake_scan)
    monkeypatch.setattr(rife, "gpu_memories", lambda _value: [8192])
    monkeypatch.setattr(rife, "run_process", fake_run)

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
        progress=values.append,
    )

    rife.RifeExecutor().run(
        None,
        {
            "model": str(tmp_path / "model"),
            "multiplier": 4,
            "gpu": "auto",
        },
        {"frames": frames},
        ctx,
    )

    assert values[0] == 0.0
    assert pytest.approx(1 / 3) in [round(value, 6) for value in values]
    assert max(values[:-1]) <= 0.99
    assert values[-1] == 1.0


def test_rife_scales_converted_vfr_rate_by_actual_output_ratio(tmp_path, monkeypatch):
    class Result:
        returncode = 0
        tail = ""

    def fake_scan(directory, fps):
        return FrameSequence(
            directory=directory,
            fps=fps,
            width=160,
            height=90,
            frame_count=180,
        )

    monkeypatch.setattr(rife.tools, "require_binary", lambda *args: tmp_path / "rife")
    monkeypatch.setattr(rife, "require_directory", lambda *args: tmp_path)
    monkeypatch.setattr(rife, "gpu_memories", lambda _value: [8192])
    monkeypatch.setattr(rife, "scan_frames", fake_scan)
    monkeypatch.setattr(rife, "run_process", lambda *args, **kwargs: Result())

    nominal_cfr_fps = 30.0
    frames = FrameSequence(
        directory=tmp_path / "frames",
        fps=nominal_cfr_fps,
        width=160,
        height=90,
        frame_count=90,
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

    result = rife.RifeExecutor().run(
        None,
        {
            "model": str(tmp_path / "model"),
            "multiplier": 2,
            "gpu": "auto",
        },
        {"frames": frames},
        ctx,
    )

    assert result["frames"].fps == pytest.approx(nominal_cfr_fps * 2)


def test_rife_publishes_a_reset_preview_stream_for_each_pass(tmp_path, monkeypatch):
    streams = []
    counts = iter([4, 8])

    class Result:
        returncode = 0
        tail = ""

    def fake_scan(directory, fps):
        return FrameSequence(
            directory=directory,
            fps=fps,
            width=64,
            height=64,
            frame_count=next(counts),
        )

    monkeypatch.setattr(rife.tools, "require_binary", lambda *args: tmp_path / "rife")
    monkeypatch.setattr(rife, "require_directory", lambda *args: tmp_path)
    monkeypatch.setattr(rife, "scan_frames", fake_scan)
    monkeypatch.setattr(rife, "gpu_memories", lambda _value: [8192])
    monkeypatch.setattr(rife, "run_process", lambda *_args, **_kwargs: Result())

    frames = FrameSequence(
        directory=tmp_path / "frames",
        fps=24.0,
        width=64,
        height=64,
        frame_count=2,
    )
    ctx = ExecutionContext(
        node_id="rife",
        label="RIFE",
        work_dir=tmp_path / "work",
        workspace=tmp_path,
        cancel_event=threading.Event(),
        log=lambda _message: None,
        progress=lambda _value: None,
        preview=streams.append,
    )

    rife.RifeExecutor().run(
        None,
        {"model": str(tmp_path / "model"), "multiplier": 4, "gpu": "auto"},
        {"frames": frames},
        ctx,
    )

    assert len(streams) == 2
    assert streams[0].operation_id == streams[1].operation_id
    assert [stream.revision for stream in streams] == [1, 2]
    assert [stream.expected_count for stream in streams] == [4, 8]
    assert [stream.fps for stream in streams] == [48.0, 96.0]
    assert streams[0].stage and streams[1].stage
    assert streams[0].stage != streams[1].stage
    assert streams[0].directory != streams[1].directory
    assert streams[0].kind == streams[1].kind == "frames"
