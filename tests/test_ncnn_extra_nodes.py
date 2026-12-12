"""Additional ncnn-vulkan upscalers and interpolators."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from frame2x import nodes  # noqa: F401
from frame2x.core.data import FrameSequence, ImageItem, ImageSet
from frame2x.core.executor import ExecutionContext, ExecutionError
from frame2x.core.registry import REGISTRY
from frame2x.nodes import interpolation_nodes, upscale_nodes


@pytest.fixture(autouse=True)
def isolate_scheduler_state(tmp_path, monkeypatch):
    monkeypatch.setenv("FRAME2X_SETTINGS", str(tmp_path / "settings.json"))


def make_context(tmp_path: Path, name: str) -> ExecutionContext:
    return ExecutionContext(
        name,
        name,
        tmp_path / name,
        tmp_path,
        threading.Event(),
        lambda _message: None,
        lambda _value: None,
    )


def make_binary(tmp_path: Path, name: str) -> Path:
    path = tmp_path / "tools" / name / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


class Result:
    returncode = 0
    tail = ""


@pytest.mark.parametrize(
    ("node_type", "executor", "scale", "extra_params", "extra_args"),
    [
        (
            "realesrgan",
            upscale_nodes.RealEsrganExecutor(),
            2,
            {},
            ["-n", "realesr-animevideov3"],
        ),
        ("realsr", upscale_nodes.RealSrExecutor(), 4, {}, []),
        (
            "srmd",
            upscale_nodes.SrmdExecutor(),
            2,
            {"noise": "-1"},
            ["-n", "-1"],
        ),
        (
            "waifu2x",
            upscale_nodes.Waifu2xExecutor(),
            2,
            {"noise": "0"},
            ["-n", "0"],
        ),
    ],
)
def test_upscalers_process_image_sets(
    tmp_path, monkeypatch, node_type, executor, scale, extra_params, extra_args
):
    binary = make_binary(tmp_path, node_type)
    model = tmp_path / "models"
    model.mkdir()
    source = tmp_path / "input.png"
    source.write_bytes(b"input")
    images = ImageSet((ImageItem(source, 8, 6, "input.png"),))
    commands = []
    if node_type == "realesrgan":
        (model / "realesr-animevideov3-x4.param").write_text("", encoding="utf-8")
        extra_params = {
            "model": upscale_nodes.tools.realesrgan_model_selection(
                model, "realesr-animevideov3"
            )
        }

    def fake_run(command, _ctx, **kwargs):
        commands.append((command, kwargs))
        output_dir = Path(command[command.index("-o") + 1])
        (output_dir / "000001.png").write_bytes(b"output")
        return Result()

    monkeypatch.setattr(
        upscale_nodes.tools, "require_binary", lambda *_args: binary
    )
    monkeypatch.setattr(
        upscale_nodes, "require_directory", lambda *_args: model
    )
    monkeypatch.setattr(upscale_nodes, "gpu_memories", lambda _value: [4096])
    monkeypatch.setattr(upscale_nodes, "run_process", fake_run)

    result = executor.run(
        None,
        {
            "model": str(model),
            "scale": str(scale),
            "image_format": "png",
            "tile": 0,
            "jobs": "",
            "tta": False,
            "gpu": "auto",
            **extra_params,
        },
        {"images": images},
        make_context(tmp_path, f"{node_type}-work"),
    )["images"]

    command, kwargs = commands[0]
    assert command[0].endswith(Path(binary).name)
    assert kwargs["cwd"] == binary.parent
    assert command[command.index("-s") + 1] == str(scale)
    assert command[command.index("-f") + 1] == "png"
    for index in range(0, len(extra_args), 2):
        assert command[command.index(extra_args[index]) + 1] == extra_args[index + 1]
    assert result.items[0].width == 8 * scale
    assert result.items[0].height == 6 * scale
    assert result.items[0].source_name == "input.png"


def test_upscalers_also_accept_frame_sequences(tmp_path, monkeypatch):
    binary = make_binary(tmp_path, "realsr")
    model = tmp_path / "models"
    model.mkdir()
    output = FrameSequence(
        directory=tmp_path / "out", fps=24.0, width=32, height=24, frame_count=2
    )
    monkeypatch.setattr(
        upscale_nodes.tools, "require_binary", lambda *_args: binary
    )
    monkeypatch.setattr(
        upscale_nodes, "require_directory", lambda *_args: model
    )
    monkeypatch.setattr(upscale_nodes, "gpu_memories", lambda _value: [4096])
    monkeypatch.setattr(
        upscale_nodes, "scan_frames", lambda _directory, _fps: output
    )
    monkeypatch.setattr(
        upscale_nodes,
        "run_process",
        lambda *_args, **_kwargs: Result(),
    )

    result = upscale_nodes.RealSrExecutor().run(
        None,
        {
            "model": str(model),
            "scale": "4",
            "image_format": "png",
            "tile": 0,
            "jobs": "",
            "tta": False,
            "gpu": "auto",
        },
        {
            "frames": FrameSequence(
                directory=tmp_path / "in",
                fps=24.0,
                width=8,
                height=6,
                frame_count=2,
            )
        },
        make_context(tmp_path, "frames-work"),
    )["frames"]

    assert result is output


@pytest.mark.parametrize(
    ("node_type", "executor", "model_name", "multiplier", "expected_count"),
    [
        ("cain", interpolation_nodes.CainExecutor(), "cain", 2, 6),
        ("dain", interpolation_nodes.DainExecutor(), "best", 2, 6),
        (
            "ifrnet",
            interpolation_nodes.IfrnetExecutor(),
            "IFRNet_GoPro",
            4,
            12,
        ),
    ],
)
def test_interpolators_scale_frame_sequences(
    tmp_path,
    monkeypatch,
    node_type,
    executor,
    model_name,
    multiplier,
    expected_count,
):
    binary = make_binary(tmp_path, node_type)
    model = tmp_path / "models" / model_name
    model.mkdir(parents=True)
    frames = FrameSequence(
        directory=tmp_path / "frames",
        fps=24.0,
        width=32,
        height=32,
        frame_count=3,
    )
    commands = []

    def fake_scan(directory, fps):
        return FrameSequence(
            directory=directory,
            fps=fps,
            width=32,
            height=32,
            frame_count=expected_count,
        )

    monkeypatch.setattr(
        interpolation_nodes.tools, "require_binary", lambda *_args: binary
    )
    monkeypatch.setattr(
        interpolation_nodes, "require_directory", lambda *_args: model
    )
    monkeypatch.setattr(
        interpolation_nodes, "gpu_memories", lambda _value: [4096]
    )
    monkeypatch.setattr(interpolation_nodes, "scan_frames", fake_scan)
    monkeypatch.setattr(
        interpolation_nodes,
        "run_process",
        lambda command, _ctx, **kwargs: commands.append((command, kwargs)) or Result(),
    )
    parameters = {
        "model": str(model),
        "image_format": "png",
        "jobs": "",
        "gpu": "auto",
    }
    if node_type in {"dain", "ifrnet"}:
        parameters.update({"multiplier": str(multiplier), "tile": 256})
    if node_type == "ifrnet":
        parameters.update({"tta": False, "uhd": False})

    result = executor.run(
        None,
        parameters,
        {"frames": frames},
        make_context(tmp_path, f"{node_type}-work"),
    )["frames"]

    command, kwargs = commands[0]
    assert kwargs["cwd"] == binary.parent
    assert result.frame_count == expected_count
    assert result.fps == pytest.approx(24.0 * multiplier)
    if multiplier != 2:
        assert command[command.index("-n") + 1] == str(expected_count)
    if node_type == "dain":
        assert "-j" not in command


def test_ifrnet_custom_multiplier_requires_a_gopro_model(
    tmp_path, monkeypatch
):
    binary = make_binary(tmp_path, "ifrnet")
    model = tmp_path / "IFRNet_Vimeo90K"
    model.mkdir()
    monkeypatch.setattr(
        interpolation_nodes.tools, "require_binary", lambda *_args: binary
    )
    monkeypatch.setattr(
        interpolation_nodes, "require_directory", lambda *_args: model
    )
    monkeypatch.setattr(
        interpolation_nodes,
        "run_process",
        lambda *_args, **_kwargs: pytest.fail("must not execute"),
    )

    with pytest.raises(ExecutionError, match="GoPro"):
        interpolation_nodes.IfrnetExecutor().run(
            None,
            {
                "model": str(model),
                "multiplier": "4",
                "image_format": "png",
                "jobs": "",
                "tta": False,
                "uhd": False,
                "gpu": "auto",
            },
            {
                "frames": FrameSequence(
                    directory=tmp_path / "frames",
                    fps=24.0,
                    width=8,
                    height=8,
                    frame_count=2,
                )
            },
            make_context(tmp_path, "ifrnet-invalid"),
        )


def test_ifrnet_multiplier_choices_follow_the_selected_model():
    definition = REGISTRY.require("ifrnet")
    multiplier = definition.param("multiplier")
    assert multiplier is not None

    vimeo = [value for _label, value in multiplier.resolved_choices(
        {"model": "/models/IFRNet_Vimeo90K"}
    )]
    gopro = [value for _label, value in multiplier.resolved_choices(
        {"model": "/models/IFRNet_GoPro"}
    )]

    assert vimeo == ["2"]
    assert gopro == ["2", "4"]
