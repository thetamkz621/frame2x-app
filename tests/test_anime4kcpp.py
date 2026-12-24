"""Anime4KCPP probing, command execution, progress and cache behavior."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from frame2x import anime4kcpp, capabilities, nodes, tools  # noqa: F401 - registers nodes
from frame2x.capabilities import ProbeKind
from frame2x.core import cache as cache_module
from frame2x.core.cache import fingerprint
from frame2x.core.data import FrameSequence, ImageItem, ImageSet
from frame2x.core.executor import ExecutionContext, ExecutionError, ProcessResult
from frame2x.core.registry import REGISTRY
from frame2x.core.settings import Settings, ToolSettings
from frame2x.nodes import anime4kcpp as anime4kcpp_node


@pytest.fixture(autouse=True)
def reset_anime4kcpp_probe():
    anime4kcpp.clear_probe_cache()
    yield
    anime4kcpp.clear_probe_cache()


PROBE_OUTPUT = """Anime4KCPP CLI:
  core version: v3.2.0 (generic sse opencl cuda)
  video module: enabled
  build date: 2026-05-10
  license: GPLv3

Devices:
CPU:
  [0] Auto
  [1] SSE
OpenCL:
  [0] Intel(R) Iris(R) Xe Graphics (Intel(R) OpenCL Graphics, 32.0.101.7088)
CUDA:
  [0] NVIDIA GeForce RTX 5080 (15933MB, CC 12)
  [1] NVIDIA GeForce RTX 5080 (15933MB, CC 12)
Processors:
  auto              Auto-detect reasonable processor and device.
  cpu               General-purpose CPU processing with optional SIMD acceleration.
  opencl            Cross-platform acceleration requiring OpenCL 1.2+ compliant devices.
  cuda              NVIDIA GPU acceleration requiring Compute Capability 5.0+.
Models:
  acnet-legacy-gan:
    parameter count: 4784
    description: Lightweight CNN, detail enhancement.
  acnet-f8b8-hdn:
    parameter count: 5116
    description: Lightweight VGG-style network, trained to mildly denoise.
"""


class ProgressRecorder:
    def __init__(self) -> None:
        self.values: list[float] = []
        self.details: list[str] = []

    def progress(self, value, detail=None) -> None:
        self.values.append(value)
        if detail is not None:
            self.details.append(detail)


def make_caps(*, cuda: bool = True, opencl: bool = False) -> anime4kcpp.Anime4KCPPCapabilities:
    processors = ["auto", "cpu"]
    devices: list[anime4kcpp.Anime4KCPPDevice] = []
    if opencl:
        processors.append("opencl")
        devices.append(
            anime4kcpp.Anime4KCPPDevice("opencl", 0, "Intel(R) Iris(R) Xe Graphics")
        )
    if cuda:
        processors.append("cuda")
        devices.extend(
            [
                anime4kcpp.Anime4KCPPDevice(
                    "cuda", 0, "NVIDIA GeForce RTX 5080 (15933MB, CC 12)"
                ),
                anime4kcpp.Anime4KCPPDevice(
                    "cuda", 1, "NVIDIA GeForce RTX 5080 (15933MB, CC 12)"
                ),
            ]
        )
    return anime4kcpp.Anime4KCPPCapabilities(
        version="v3.2.0",
        video_module="disabled",
        license="MIT",
        processors=tuple(processors),
        devices=tuple(devices),
        models=("acnet-f8b8-hdn", "acnet-f8b8"),
    )


def make_binary(tmp_path: Path) -> Path:
    path = tmp_path / "ac_cli"
    path.write_bytes(b"binary")
    return path


def make_context(tmp_path: Path, name: str):
    events = {"logs": [], "progress": [], "details": [], "previews": []}
    ctx = ExecutionContext(
        node_id=name,
        label="Anime4KCPP",
        work_dir=tmp_path / name,
        workspace=tmp_path,
        cancel_event=threading.Event(),
        log=events["logs"].append,
        progress=events["progress"].append,
        progress_detail=events["details"].append,
        preview=events["previews"].append,
    )
    return ctx, events


def make_images(tmp_path: Path, count: int, suffix: str = ".png") -> ImageSet:
    root = tmp_path / "sources"
    root.mkdir(parents=True, exist_ok=True)
    items = []
    for index in range(1, count + 1):
        path = root / f"source_{index:03d}{suffix}"
        path.write_bytes(b"image")
        items.append(
            ImageItem(
                path=path,
                width=8,
                height=6,
                source_name=f"original_{index:03d}{suffix}",
            )
        )
    return ImageSet(items=tuple(items), root=root)


def parameters(**overrides):
    values = {
        "model": "acnet-f8b8-hdn",
        "scale": "2",
        "image_format": "png",
        "processor": "auto",
        "device": "-1",
        "threads": "1",
    }
    values.update(overrides)
    return values


def command_paths(command: list[str]) -> tuple[list[str], list[str]]:
    output_at = command.index("-o")
    model_at = command.index("-m")
    return (
        command[command.index("-i") + 1 : output_at],
        command[output_at + 1 : model_at],
    )


def write_batch_outputs(command: list[str], ctx: ExecutionContext) -> ProcessResult:
    _inputs, outputs = command_paths(command)
    for relative in outputs:
        target = ctx.work_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"upscaled")
    return ProcessResult(
        returncode=0,
        lines=[
            "Model: acnet-f8b8-hdn",
            "Processor: CUDA NVIDIA GeForce RTX 5080",
            "Saved images.",
        ],
    )


def test_parse_probe_output_reads_backends_devices_and_models():
    caps = anime4kcpp.parse_probe_output(PROBE_OUTPUT)

    assert caps.version == "v3.2.0 (generic sse opencl cuda)"
    assert caps.video_module == "enabled"
    assert caps.license == "GPLv3"
    assert caps.processors == ("auto", "cpu", "opencl", "cuda")
    assert caps.available_backends() == ("auto", "cpu", "opencl", "cuda")
    assert [device.index for device in caps.devices_for("opencl")] == [0]
    assert [device.index for device in caps.devices_for("cuda")] == [0, 1]
    assert caps.models == ("acnet-legacy-gan", "acnet-f8b8-hdn")


def test_parse_probe_output_excludes_compiled_backend_without_devices():
    output = PROBE_OUTPUT.replace(
        "CUDA:\n"
        "  [0] NVIDIA GeForce RTX 5080 (15933MB, CC 12)\n"
        "  [1] NVIDIA GeForce RTX 5080 (15933MB, CC 12)\n",
        "CUDA:\n",
    )

    caps = anime4kcpp.parse_probe_output(output)

    assert "cuda" in caps.processors
    assert caps.devices_for("cuda") == ()
    assert caps.available_backends() == ("auto", "cpu", "opencl")


def test_parse_probe_output_requires_processor_and_model_sections():
    with pytest.raises(anime4kcpp.Anime4KCPPProbeError):
        anime4kcpp.parse_probe_output("Anime4KCPP CLI:\n")
    with pytest.raises(anime4kcpp.Anime4KCPPProbeError):
        anime4kcpp.parse_probe_output("Devices:\nCPU:\n  [0] Auto\n")


def test_capabilities_persist_and_reuse_cache_across_memory_reset(
    tmp_path, monkeypatch
):
    binary = make_binary(tmp_path)
    calls: list[list[str]] = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout=PROBE_OUTPUT, stderr="")

    monkeypatch.setattr(anime4kcpp.subprocess, "run", fake_run)

    first = anime4kcpp.probe_capabilities(binary)
    second = anime4kcpp.probe_capabilities(binary)
    assert first == second
    assert first.from_cache is False
    assert len(calls) == 1
    assert "--version" in calls[0]
    assert "--lm" in calls[0]
    assert "--ld" in calls[0]
    cache_path = anime4kcpp.capabilities_cache_path()
    assert cache_path.is_file()

    binary.write_bytes(b"replacement binary")
    capabilities.clear_memory(ProbeKind.ANIME4KCPP)
    fresh = anime4kcpp.probe_capabilities(binary)
    assert fresh.from_cache is False
    assert len(calls) == 2

    capabilities.clear_memory(ProbeKind.ANIME4KCPP)
    cached = anime4kcpp.probe_capabilities(binary)
    assert len(calls) == 2
    assert cached.from_cache is True
    assert cached.binary_path == binary.resolve()
    assert cached.probed_at > 0
    assert cached.models == ("acnet-legacy-gan", "acnet-f8b8-hdn")

    forced = anime4kcpp.probe_capabilities(binary, force=True)
    assert forced.from_cache is False
    assert len(calls) == 3

    anime4kcpp.clear_capabilities_cache()
    assert not cache_path.exists()
    capabilities.clear_memory(ProbeKind.ANIME4KCPP)
    anime4kcpp.probe_capabilities(binary)
    assert len(calls) == 4


def test_probe_for_unsaved_settings_does_not_replace_runtime_snapshot(
    tmp_path, monkeypatch
):
    binary = make_binary(tmp_path)
    settings = Settings(tools=ToolSettings(anime4kcpp=str(binary)))
    calls: list[list[str]] = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout=PROBE_OUTPUT, stderr="")

    monkeypatch.setattr(anime4kcpp.subprocess, "run", fake_run)

    result = anime4kcpp.probe_capabilities_for(settings, tmp_path)
    assert not result.from_cache
    assert result.binary_path == binary.resolve()
    assert len(calls) == 1
    assert anime4kcpp.capabilities_cache_path().is_file()
    assert not anime4kcpp.probe_complete()

    cached = anime4kcpp.load_capabilities_for(settings, tmp_path)
    assert cached is not None
    assert cached.from_cache is True
    assert cached.models == result.models


def test_current_capabilities_reads_disk_cache_without_running_subprocess(
    tmp_path, monkeypatch
):
    binary = make_binary(tmp_path)
    calls: list[list[str]] = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout=PROBE_OUTPUT, stderr="")

    monkeypatch.setattr(anime4kcpp.subprocess, "run", fake_run)
    monkeypatch.setattr(
        anime4kcpp.tools,
        "binary_path",
        lambda key: binary if key == "anime4kcpp" else None,
    )

    anime4kcpp.probe_capabilities(binary)
    assert len(calls) == 1
    capabilities.clear_memory(ProbeKind.ANIME4KCPP)
    assert not anime4kcpp.probe_complete()

    cached = anime4kcpp.current_capabilities()

    assert cached is not None
    assert cached.from_cache is True
    assert len(calls) == 1
    assert anime4kcpp.probe_complete()


def test_probe_failure_includes_windows_dll_hint(tmp_path, monkeypatch):
    binary = make_binary(tmp_path)
    monkeypatch.setattr(
        anime4kcpp.subprocess,
        "run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("missing dll")),
    )

    with pytest.raises(anime4kcpp.Anime4KCPPProbeError, match="FFmpeg DLL"):
        anime4kcpp.probe_capabilities(binary)
    assert not anime4kcpp.capabilities_cache_path().exists()


def test_choice_helpers_reflect_probe_and_degrade_without_tool(monkeypatch):
    caps = make_caps(cuda=True, opencl=True)
    monkeypatch.setattr(anime4kcpp, "current_capabilities", lambda: caps)

    assert [value for _label, value in anime4kcpp.backend_choices()] == [
        "auto",
        "cpu",
        "opencl",
        "cuda",
    ]
    assert [value for _label, value in anime4kcpp.model_choices()] == [
        "acnet-f8b8-hdn",
        "acnet-f8b8",
    ]
    devices = anime4kcpp.device_choices("cuda")
    assert devices[0] == ("自动（最快设备）", "-1")
    assert [value for _label, value in devices[1:]] == ["0", "1"]
    assert "RTX 5080" in devices[1][0]
    assert anime4kcpp.device_choices("cpu") == (("自动（最快设备）", "-1"),)

    monkeypatch.setattr(anime4kcpp, "current_capabilities", lambda: None)
    assert [value for _label, value in anime4kcpp.backend_choices()] == [
        "auto",
        "cpu",
    ]
    assert anime4kcpp.model_choices() == ()
    assert anime4kcpp.device_choices("cuda") == (("自动（最快设备）", "-1"),)


def test_executor_processes_image_set_with_cuda_device(tmp_path, monkeypatch):
    binary = make_binary(tmp_path)
    caps = make_caps(cuda=True)
    first = tmp_path / "sources" / "first.png"
    second = tmp_path / "sources" / "second.jpg"
    first.parent.mkdir(parents=True)
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    images = ImageSet(
        (
            ImageItem(first, 8, 6, "original-first.png"),
            ImageItem(second, 10, 8, "original-second.jpg"),
        )
    )
    monkeypatch.setattr(anime4kcpp, "require_binary", lambda: (binary, caps))
    calls = []

    def fake_run(command, ctx, **kwargs):
        calls.append((command, ctx, kwargs))
        return write_batch_outputs(command, ctx)

    monkeypatch.setattr(anime4kcpp_node, "run_process", fake_run)
    ctx, events = make_context(tmp_path, "work")

    result = anime4kcpp_node.Anime4KCPPExecutor().run(
        None,
        parameters(
            scale="2.5",
            image_format="jpg",
            processor="cuda",
            device="1",
            threads="4",
        ),
        {"images": images},
        ctx,
    )["images"]

    assert len(calls) == 1
    command, run_ctx, kwargs = calls[0]
    inputs, outputs = command_paths(command)
    assert [Path(value) for value in inputs] == [
        Path("input") / "000001.png",
        Path("input") / "000002.jpg",
    ]
    assert [Path(value) for value in outputs] == [
        Path("out") / "000001.jpg",
        Path("out") / "000002.jpg",
    ]
    assert command[command.index("-m") + 1] == "acnet-f8b8-hdn"
    assert command[command.index("-p") + 1] == "cuda"
    assert command[command.index("-d") + 1] == "1"
    assert command[command.index("-f") + 1] == "2.5"
    assert command[command.index("-t") + 1] == "4"
    assert run_ctx is ctx
    assert kwargs["cwd"] == ctx.work_dir
    assert kwargs["log_command"] is False
    assert Path(inputs[0]).name == "000001.png"
    assert Path(outputs[1]).name == "000002.jpg"
    assert [(path.name, path.exists()) for path in (ctx.work_dir / "input" / "000001.png", ctx.work_dir / "input" / "000002.jpg")] == [
        ("000001.png", True),
        ("000002.jpg", True),
    ]

    assert [item.source_name for item in result.items] == [
        "original-first.png",
        "original-second.jpg",
    ]
    assert [(item.width, item.height) for item in result.items] == [(20, 15), (25, 20)]
    assert result.root == ctx.work_dir / "out"
    assert events["progress"][-1] == 1.0
    assert events["previews"][0].kind == "images"
    assert events["previews"][0].expected_count == 2
    assert any("Processor: CUDA" in line for line in events["logs"])


def test_executor_processes_frame_sequence(tmp_path, monkeypatch):
    binary = make_binary(tmp_path)
    caps = make_caps(cuda=False)
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    for number in (1, 2):
        (frames_dir / f"{number:06d}.png").write_bytes(b"frame")
    frames = FrameSequence(
        directory=frames_dir,
        fps=24.0,
        width=16,
        height=12,
        frame_count=2,
    )
    monkeypatch.setattr(anime4kcpp, "require_binary", lambda: (binary, caps))
    calls = []

    def fake_run(command, ctx, **kwargs):
        calls.append((command, kwargs))
        return write_batch_outputs(command, ctx)

    def fake_scan(directory, fps):
        output = list(Path(directory).glob("*.png"))
        return FrameSequence(
            directory=Path(directory),
            fps=fps,
            width=24,
            height=18,
            frame_count=len(output),
        )

    monkeypatch.setattr(anime4kcpp_node, "run_process", fake_run)
    monkeypatch.setattr(anime4kcpp_node, "scan_frames", fake_scan)
    ctx, events = make_context(tmp_path, "frames-work")

    result = anime4kcpp_node.Anime4KCPPExecutor().run(
        None,
        parameters(scale="1.5", threads="0"),
        {"frames": frames},
        ctx,
    )["frames"]

    command, kwargs = calls[0]
    assert command[command.index("-p") + 1] == "auto"
    assert "-d" not in command
    assert command[command.index("-f") + 1] == "1.5"
    assert command[command.index("-t") + 1] == "0"
    assert kwargs["cwd"] == ctx.work_dir
    assert result.fps == 24.0
    assert result.frame_count == 2
    assert (result.width, result.height) == (24, 18)
    assert events["previews"][0].kind == "frames"
    assert events["previews"][0].fps == 24.0


def test_executor_batches_large_image_sets(tmp_path, monkeypatch):
    binary = make_binary(tmp_path)
    caps = make_caps(cuda=False)
    images = make_images(tmp_path, 70)
    monkeypatch.setattr(anime4kcpp, "require_binary", lambda: (binary, caps))
    batch_sizes: list[int] = []

    def fake_run(command, ctx, **_kwargs):
        inputs, _outputs = command_paths(command)
        batch_sizes.append(len(inputs))
        return write_batch_outputs(command, ctx)

    monkeypatch.setattr(anime4kcpp_node, "run_process", fake_run)
    ctx, events = make_context(tmp_path, "batch-work")

    result = anime4kcpp_node.Anime4KCPPExecutor().run(
        None, parameters(), {"images": images}, ctx
    )["images"]

    assert batch_sizes == [64, 6]
    assert len(result.items) == 70
    assert [(item.width, item.height) for item in result.items[:2]] == [(16, 12), (16, 12)]
    assert result.items[0].source_name == "original_001.png"
    assert result.items[-1].source_name == "original_070.png"
    assert events["progress"][-1] == 1.0


def test_executor_detects_zero_exit_failure_and_missing_output(tmp_path, monkeypatch):
    binary = make_binary(tmp_path)
    caps = make_caps(cuda=False)
    images = make_images(tmp_path, 1)
    monkeypatch.setattr(anime4kcpp, "require_binary", lambda: (binary, caps))
    monkeypatch.setattr(
        anime4kcpp_node,
        "run_process",
        lambda *_args, **_kwargs: ProcessResult(
            returncode=0,
            lines=[
                "Failed to load image from input/000001.png",
                "Inputs 1 files, takes 0.000s",
            ],
        ),
    )
    ctx, _events = make_context(tmp_path, "failure-work")

    with pytest.raises(ExecutionError) as excinfo:
        anime4kcpp_node.Anime4KCPPExecutor().run(
            None, parameters(), {"images": images}, ctx
        )

    assert "执行失败" in str(excinfo.value)
    assert "Failed to load image" in str(excinfo.value)


def test_executor_rejects_silent_backend_fallback(tmp_path, monkeypatch):
    binary = make_binary(tmp_path)
    caps = make_caps(cuda=True)
    images = make_images(tmp_path, 1)
    monkeypatch.setattr(anime4kcpp, "require_binary", lambda: (binary, caps))

    def fake_run(command, ctx, **_kwargs):
        _inputs, outputs = command_paths(command)
        for relative in outputs:
            target = ctx.work_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"upscaled")
        return ProcessResult(returncode=0, lines=["Processor: CPU FMA"])

    monkeypatch.setattr(anime4kcpp_node, "run_process", fake_run)
    ctx, _events = make_context(tmp_path, "fallback-work")

    with pytest.raises(ExecutionError, match="未按所选后端运行"):
        anime4kcpp_node.Anime4KCPPExecutor().run(
            None,
            parameters(processor="cuda", device="0"),
            {"images": images},
            ctx,
        )


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"model": "missing-model"}, "中没有模型"),
        ({"scale": "0.5"}, "放大倍率无效"),
        ({"scale": "9"}, "放大倍率无效"),
        ({"scale": "not-a-number"}, "放大倍率无效"),
        ({"threads": "65"}, "线程数无效"),
        ({"image_format": "webp"}, "仅支持 PNG 和 JPEG 输出格式"),
        ({"processor": "metal"}, "后端无效"),
        ({"processor": "opencl"}, "不支持后端"),
        ({"processor": "cuda", "device": "99"}, "后端设备不存在"),
    ],
)
def test_executor_validates_parameters_before_running(
    tmp_path, monkeypatch, overrides, message
):
    binary = make_binary(tmp_path)
    caps = make_caps(cuda=True)
    images = make_images(tmp_path, 1)
    monkeypatch.setattr(anime4kcpp, "require_binary", lambda: (binary, caps))
    monkeypatch.setattr(
        anime4kcpp_node,
        "run_process",
        lambda *_args, **_kwargs: pytest.fail("must not execute"),
    )
    ctx, _events = make_context(tmp_path, "validation-work")

    with pytest.raises(ExecutionError, match=message):
        anime4kcpp_node.Anime4KCPPExecutor().run(
            None, parameters(**overrides), {"images": images}, ctx
        )


def test_executor_rejects_webp_input_with_clear_error(tmp_path, monkeypatch):
    binary = make_binary(tmp_path)
    caps = make_caps(cuda=False)
    source = tmp_path / "source.webp"
    source.write_bytes(b"webp")
    images = ImageSet((ImageItem(source, 8, 6, "source.webp"),))
    monkeypatch.setattr(anime4kcpp, "require_binary", lambda: (binary, caps))
    monkeypatch.setattr(
        anime4kcpp_node,
        "run_process",
        lambda *_args, **_kwargs: pytest.fail("must not execute"),
    )
    ctx, _events = make_context(tmp_path, "webp-work")

    with pytest.raises(ExecutionError, match="仅支持 PNG/JPEG 输入"):
        anime4kcpp_node.Anime4KCPPExecutor().run(
            None, parameters(), {"images": images}, ctx
        )


def test_progress_parses_current_bar_and_v320_per_file_output():
    ctx = ProgressRecorder()
    progress = anime4kcpp_node.Anime4KCPPProgress(ctx, 4)
    progress.begin_batch(0, 4)
    progress("[>                              ]   0.00% [00m00s < 00m00s]")
    progress("[===============                ]  50.00% [00m00s < 00m00s]")
    progress("[===============================] 100.00% [00m00s < 00m00s]")
    progress.complete_batch()
    assert ctx.values[0] == 0.0
    assert ctx.values[1] == pytest.approx(0.5)
    assert ctx.values[-1] == pytest.approx(0.99)
    assert ctx.details[-1] == "[4/4]"

    ctx2 = ProgressRecorder()
    old = anime4kcpp_node.Anime4KCPPProgress(ctx2, 4)
    old.begin_batch(2, 2)
    old("frame.png: Finished in 0.010000s (00m00s)")
    old("frame2.png: Finished in 0.010000s (00m00s)")
    assert ctx2.values[0] == pytest.approx(0.75)
    assert ctx2.values[-1] == pytest.approx(0.99)


def test_progress_filters_noisy_lines_but_keeps_failures():
    assert anime4kcpp_node.Anime4KCPPProgress.is_noise_line(
        "[===============================] 100.00% [00m00s < 00m00s]"
    )
    assert anime4kcpp_node.Anime4KCPPProgress.is_noise_line(
        "frame.png: Finished in 0.010000s (00m00s)"
    )
    assert anime4kcpp_node.Anime4KCPPProgress.is_noise_line("Load 2 images.")
    assert anime4kcpp_node.Anime4KCPPProgress.is_noise_line("Saved 2 images.")
    assert not anime4kcpp_node.Anime4KCPPProgress.is_noise_line(
        "Failed to load image from input/000001.png"
    )
    assert not anime4kcpp_node.Anime4KCPPProgress.is_noise_line(
        "input/000001.png: Failed to save."
    )


def test_node_definition_and_cache_behavior(tmp_path, monkeypatch):
    definition = REGISTRY.require("anime4kcpp")

    assert definition.label == "Anime4KCPP"
    assert definition.category == "超分"
    assert [interface.id for interface in definition.interfaces] == [
        "frames",
        "images",
    ]
    assert definition.tools == ("anime4kcpp", "ffprobe")
    assert definition.resources.gpu_slots == 1
    assert definition.params[0].id == "model"
    assert definition.param("model").default == anime4kcpp.DEFAULT_MODEL
    assert definition.param("scale").minimum == anime4kcpp.MIN_SCALE
    assert definition.param("scale").maximum == anime4kcpp.MAX_SCALE
    assert definition.param("threads").affects_cache is False
    assert definition.param("device").visible_when(
        {"processor": "cuda"}
    )
    assert not definition.param("device").visible_when({"processor": "cpu"})

    binary = tmp_path / "ac_cli"
    binary.write_bytes(b"binary")
    monkeypatch.setattr(cache_module.tools, "binary_path", lambda _key: binary)
    base = parameters()
    first = fingerprint(definition, base, {}, tmp_path)
    same = fingerprint(definition, {**base, "threads": "8"}, {}, tmp_path)
    different = fingerprint(
        definition,
        {**base, "processor": "cuda", "device": "0"},
        {},
        tmp_path,
    )
    assert first == same
    assert first != different
