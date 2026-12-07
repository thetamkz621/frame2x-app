"""Real-CUGAN model capabilities and command validation."""

from __future__ import annotations

import threading

import pytest

from frame2x import nodes  # noqa: F401  (registers built-in nodes)
from frame2x.core.data import FrameSequence
from frame2x.core.executor import ExecutionContext, ExecutionError
from frame2x.core.registry import REGISTRY
from frame2x.nodes import realcugan

SE_FILES = (
    "up2x-no-denoise.param",
    "up2x-conservative.param",
    "up2x-denoise1x.param",
    "up2x-denoise2x.param",
    "up2x-denoise3x.param",
    "up3x-no-denoise.param",
    "up3x-conservative.param",
    "up3x-denoise3x.param",
    "up4x-no-denoise.param",
    "up4x-conservative.param",
    "up4x-denoise3x.param",
)
PRO_FILES = (
    "up2x-no-denoise.param",
    "up2x-conservative.param",
    "up2x-denoise3x.param",
    "up3x-no-denoise.param",
    "up3x-conservative.param",
    "up3x-denoise3x.param",
)
NOSE_FILES = ("up2x-no-denoise.param",)


def make_model(root, name, files):
    path = root / name
    path.mkdir(parents=True)
    for entry in files:
        (path / entry).write_bytes(b"")
    return path


def test_capabilities_follow_the_model_files(tmp_path):
    se = make_model(tmp_path, "models-se", SE_FILES)
    pro = make_model(tmp_path, "models-pro", PRO_FILES)
    nose = make_model(tmp_path, "models-nose", NOSE_FILES)

    assert realcugan.realcugan_capabilities(str(se)) == {
        2: (-1, 0, 1, 2, 3),
        3: (-1, 0, 3),
        4: (-1, 0, 3),
    }
    assert realcugan.realcugan_capabilities(str(pro)) == {
        2: (-1, 0, 3),
        3: (-1, 0, 3),
    }
    assert realcugan.realcugan_capabilities(str(nose)) == {2: (-1,)}


def test_capabilities_are_unknown_for_an_empty_directory(tmp_path):
    empty = make_model(tmp_path, "models-custom", ("notes.txt",))

    assert realcugan.realcugan_capabilities(str(empty)) is None
    assert realcugan.realcugan_capabilities("") is None
    assert realcugan.realcugan_capabilities(str(tmp_path / "missing")) is None


def test_choice_parameters_follow_the_selected_model(tmp_path):
    se = make_model(tmp_path, "models-se", SE_FILES)
    pro = make_model(tmp_path, "models-pro", PRO_FILES)
    definition = REGISTRY.require("realcugan")
    scale = definition.param("scale")
    denoise = definition.param("denoise")

    assert scale is not None and denoise is not None
    assert [value for _label, value in scale.resolved_choices({"model": str(se)})] == [
        "2",
        "3",
        "4",
    ]
    assert [
        value
        for _label, value in denoise.resolved_choices(
            {"model": str(se), "scale": "2"}
        )
    ] == ["-1", "0", "1", "2", "3"]
    assert [
        value
        for _label, value in denoise.resolved_choices(
            {"model": str(se), "scale": "4"}
        )
    ] == ["-1", "0", "3"]
    assert [value for _label, value in scale.resolved_choices({"model": str(pro)})] == [
        "2",
        "3",
    ]
    assert [
        value
        for _label, value in denoise.resolved_choices(
            {"model": str(pro), "scale": "3"}
        )
    ] == ["-1", "0", "3"]
    # Without a usable model directory the full set stays visible.
    assert [value for _label, value in scale.resolved_choices()] == ["2", "3", "4"]


def make_context(tmp_path):
    return ExecutionContext(
        node_id="cugan",
        label="Real-CUGAN",
        work_dir=tmp_path / "work",
        workspace=tmp_path,
        cancel_event=threading.Event(),
        log=lambda _message: None,
        progress=lambda _value: None,
    )


@pytest.mark.parametrize(
    ("stored", "expected"),
    [("0", "0"), ("1", "1"), ("2", "2"), ("3", "3"), (None, "3")],
)
def test_syncgap_mode_is_passed_to_the_command(
    tmp_path, monkeypatch, stored, expected
):
    se = make_model(tmp_path, "models-se", SE_FILES)
    commands = []

    class Result:
        returncode = 0
        tail = ""

    def fake_scan(directory, fps):
        return FrameSequence(
            directory=directory, fps=fps, width=128, height=128, frame_count=2
        )

    monkeypatch.setattr(
        realcugan.tools, "require_binary", lambda *args: tmp_path / "realcugan"
    )
    monkeypatch.setattr(realcugan, "gpu_memories", lambda _value: [12288])
    monkeypatch.setattr(
        realcugan, "run_process", lambda command, ctx, **kwargs: commands.append(command) or Result()
    )
    monkeypatch.setattr(realcugan, "scan_frames", fake_scan)
    frames = FrameSequence(
        directory=tmp_path / "frames", fps=24.0, width=64, height=64, frame_count=2
    )
    parameters = {
        "model": str(se),
        "scale": 2,
        "denoise": -1,
        "tile": 0,
        "jobs": "2:4:2",
        "image_format": "jpg",
        "tta": False,
        "gpu": "auto",
    }
    if stored is not None:
        parameters["syncgap"] = stored

    realcugan.RealCuganExecutor().run(
        None, parameters, {"frames": frames}, make_context(tmp_path)
    )

    command = commands[0]
    assert command[command.index("-c") + 1] == expected
    assert command[command.index("-j") + 1] == "2:4:2"
    assert command[command.index("-f") + 1] == "jpg"
    assert "-v" in command


def test_unsupported_scale_is_rejected_before_running(tmp_path, monkeypatch):
    pro = make_model(tmp_path, "models-pro", PRO_FILES)
    monkeypatch.setattr(
        realcugan.tools, "require_binary", lambda *args: tmp_path / "realcugan"
    )
    monkeypatch.setattr(realcugan, "gpu_memories", lambda _value: [12288])
    monkeypatch.setattr(
        realcugan, "run_process", lambda *args, **kwargs: pytest.fail("must not execute")
    )
    frames = FrameSequence(
        directory=tmp_path / "frames", fps=24.0, width=64, height=64, frame_count=2
    )

    with pytest.raises(ExecutionError, match="不支持 4x"):
        realcugan.RealCuganExecutor().run(
            None,
            {
                "model": str(pro),
                "scale": 4,
                "denoise": -1,
                "tile": 0,
                "tta": False,
                "gpu": "auto",
            },
            {"frames": frames},
            make_context(tmp_path),
        )


def test_unsupported_denoise_level_is_rejected_before_running(tmp_path, monkeypatch):
    se = make_model(tmp_path, "models-se", SE_FILES)
    monkeypatch.setattr(
        realcugan.tools, "require_binary", lambda *args: tmp_path / "realcugan"
    )
    monkeypatch.setattr(realcugan, "gpu_memories", lambda _value: [12288])
    monkeypatch.setattr(
        realcugan, "run_process", lambda *args, **kwargs: pytest.fail("must not execute")
    )
    frames = FrameSequence(
        directory=tmp_path / "frames", fps=24.0, width=64, height=64, frame_count=2
    )

    with pytest.raises(ExecutionError, match="不支持降噪等级 1"):
        realcugan.RealCuganExecutor().run(
            None,
            {
                "model": str(se),
                "scale": 4,
                "denoise": 1,
                "tile": 0,
                "tta": False,
                "gpu": "auto",
            },
            {"frames": frames},
            make_context(tmp_path),
        )

@pytest.mark.parametrize(
    ("gpu", "tile", "expected"),
    [("auto", 0, "320"), ("auto", 256, "256"), ("cpu", 0, "0")],
)
def test_tile_is_derived_from_vram_and_process(
    tmp_path, monkeypatch, gpu, tile, expected
):
    se = make_model(tmp_path, "models-se", SE_FILES)
    commands = []

    class Result:
        returncode = 0
        tail = ""

    def fake_scan(directory, fps):
        return FrameSequence(
            directory=directory, fps=fps, width=128, height=128, frame_count=2
        )

    monkeypatch.setattr(
        realcugan.tools, "require_binary", lambda *args: tmp_path / "realcugan"
    )
    monkeypatch.setattr(realcugan, "gpu_memories", lambda _value: [4096])
    monkeypatch.setattr(
        realcugan, "run_process", lambda command, ctx, **kwargs: commands.append(command) or Result()
    )
    monkeypatch.setattr(realcugan, "scan_frames", fake_scan)
    frames = FrameSequence(
        directory=tmp_path / "frames", fps=24.0, width=64, height=64, frame_count=2
    )

    realcugan.RealCuganExecutor().run(
        None,
        {
            "model": str(se),
            "scale": 2,
            "denoise": -1,
            "tile": tile,
            "jobs": "1:4:2",
            "tta": False,
            "gpu": gpu,
        },
        {"frames": frames},
        make_context(tmp_path),
    )

    assert commands[0][commands[0].index("-t") + 1] == expected

@pytest.mark.parametrize(("tile", "expected"), [(0, "400,320"), (256, "256,256")])
def test_multi_gpu_tiles_are_repeated_per_device(
    tmp_path, monkeypatch, tile, expected
):
    se = make_model(tmp_path, "models-se", SE_FILES)
    commands = []

    class Result:
        returncode = 0
        tail = ""

    def fake_scan(directory, fps):
        return FrameSequence(
            directory=directory, fps=fps, width=128, height=128, frame_count=2
        )

    monkeypatch.setattr(
        realcugan.tools, "require_binary", lambda *args: tmp_path / "realcugan"
    )
    monkeypatch.setattr(realcugan, "gpu_args", lambda _value: ["-g", "0,1"])
    monkeypatch.setattr(realcugan, "gpu_memories", lambda _value: [12288, 4096])
    monkeypatch.setattr(
        realcugan, "run_process", lambda command, ctx, **kwargs: commands.append(command) or Result()
    )
    monkeypatch.setattr(realcugan, "scan_frames", fake_scan)
    frames = FrameSequence(
        directory=tmp_path / "frames", fps=24.0, width=64, height=64, frame_count=2
    )

    realcugan.RealCuganExecutor().run(
        None,
        {
            "model": str(se),
            "scale": 2,
            "denoise": -1,
            "tile": tile,
            "jobs": "1:4,4:2",
            "tta": False,
            "gpu": "0,1",
        },
        {"frames": frames},
        make_context(tmp_path),
    )

    command = commands[0]
    assert command[command.index("-g") + 1] == "0,1"
    assert command[command.index("-j") + 1] == "1:4,4:2"
    assert command[command.index("-t") + 1] == expected
