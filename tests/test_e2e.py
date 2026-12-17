"""Full FFmpeg + RIFE + Real-CUGAN pipeline. Enable with FRAME2X_E2E=1."""

from __future__ import annotations

import json
import os
import subprocess
from itertools import pairwise
from pathlib import Path

import pytest

from frame2x import anime4kcpp, nodes, tools  # noqa: F401 - import registers built-in nodes
from frame2x.core.data import AudioData, FrameSequence
from frame2x.core.graph import Edge, WorkflowGraph
from frame2x.core.registry import REGISTRY
from frame2x.core.scheduler import NodeState, Scheduler

pytestmark = pytest.mark.skipif(
    not os.environ.get("FRAME2X_E2E"),
    reason="set FRAME2X_E2E=1 to run the external-tool pipeline test",
)


def build_workflow(source: str, output: str) -> WorkflowGraph:
    graph = WorkflowGraph()
    order = [
        "video_source",
        "frame_extract",
        "rife",
        "realcugan",
        "encode_video",
    ]
    overrides = {
        "video_source": {"path": source},
        "encode_video": {
            "output": str(output),
            "codec": "libx264",
            "preset": "veryfast",
            "crf": 24,
        },
    }
    with_audio = []
    for index, node_type in enumerate(order):
        definition = REGISTRY.require(node_type)
        node = graph.add_node(node_type, position=(index * 300.0, 0.0))
        node.parameters = REGISTRY.default_parameters(definition)
        node.parameters.update(overrides.get(node_type, {}))
        with_audio.append(node.id)
    for source_id, target_id in pairwise(with_audio):
        source_def = REGISTRY.require(graph.nodes[source_id].type)
        target_def = REGISTRY.require(graph.nodes[target_id].type)
        graph.edges.append(
            Edge(source_id, source_def.outputs[0].id, target_id, target_def.inputs[0].id)
        )
    graph.edges.append(Edge(with_audio[1], "audio", with_audio[4], "audio"))
    return graph


def test_full_pipeline(tmp_path):
    for key, label in (("ffmpeg", "FFmpeg"), ("rife", "RIFE"), ("realcugan", "Real-CUGAN")):
        if tools.binary_path(key) is None:
            pytest.skip(f"{label} not available")

    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "encoded.mp4"
    graph = build_workflow(str(source), str(output))
    assert graph.validate(REGISTRY) == []

    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws", max_workers=2).run(graph)
    assert report.state == "succeeded", report.error
    assert output.is_file() and output.stat().st_size > 0

    info = tools.probe_video(output)
    assert info["width"] == 192
    assert info["height"] == 128
    assert info["frame_count"] == 12
    assert info["has_audio"]


def test_realesrgan_model_discovery_and_image_pipeline(tmp_path):
    bundle = tools.binary_path("realesrgan")
    choices = tools.realesrgan_model_choices()
    if bundle is None or not choices:
        pytest.skip("Real-ESRGAN binary or models are not available")
    discovered = {
        tools.parse_realesrgan_model_selection(value)[1]
        for _label, value in choices
    }
    assert "realesr-animevideov3" in discovered
    selection = next(
        value
        for _label, value in choices
        if tools.parse_realesrgan_model_selection(value)[1]
        == "realesr-animevideov3"
    )

    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "source.png"
    subprocess.run(
        [
            str(ffmpeg),
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=32x24:rate=1",
            "-frames:v",
            "1",
            str(source),
        ],
        check=True,
    )

    graph = WorkflowGraph()
    input_node = graph.add_node("image_input", node_id="source")
    input_node.variant = "single"
    input_node.parameters = REGISTRY.default_parameters(
        REGISTRY.require("image_input"), "single"
    )
    input_node.parameters["path"] = str(source)

    upscaler_node = graph.add_node(
        "realesrgan", node_id="upscale", position=(300, 0)
    )
    upscaler_node.variant = "images"
    upscaler_node.parameters = REGISTRY.default_parameters(
        REGISTRY.require("realesrgan"), "images"
    )
    upscaler_node.parameters.update(
        {
            "model": selection,
            "scale": "2",
            "image_format": "png",
            "tile": 32,
            "jobs": "1:2:2",
            "tta": False,
            "gpu": "auto",
        }
    )

    output_dir = tmp_path / "export"
    export_node = graph.add_node(
        "image_export", node_id="export", position=(600, 0)
    )
    export_node.parameters = REGISTRY.default_parameters(
        REGISTRY.require("image_export")
    )
    export_node.parameters.update(
        {"output_dir": str(output_dir), "include_index": True}
    )
    graph.edges.extend(
        [
            Edge("source", "images", "upscale", "images"),
            Edge("upscale", "images", "export", "images"),
        ]
    )
    assert graph.validate(REGISTRY) == []

    report = Scheduler(
        registry=REGISTRY,
        workspace=tmp_path / "ws",
        max_workers=1,
        use_cache=False,
        record_history=False,
    ).run(graph)

    assert report.state == "succeeded", report.error
    output = output_dir / "000001_source.png"
    assert output.is_file()
    assert tools.probe_image_size(output) == (64, 48)


def test_anime4kcpp_image_pipeline(tmp_path):
    if tools.binary_path("anime4kcpp") is None:
        pytest.skip("Anime4KCPP is not available")

    _binary, capabilities = anime4kcpp.require_binary()
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "source.png"
    subprocess.run(
        [
            str(ffmpeg),
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=32x24:rate=1",
            "-frames:v",
            "1",
            str(source),
        ],
        check=True,
    )

    graph = WorkflowGraph()
    input_node = graph.add_node("image_input", node_id="source")
    input_node.variant = "single"
    input_node.parameters = REGISTRY.default_parameters(
        REGISTRY.require("image_input"), "single"
    )
    input_node.parameters["path"] = str(source)

    upscaler_node = graph.add_node(
        "anime4kcpp", node_id="upscale", position=(300, 0)
    )
    upscaler_node.variant = "images"
    upscaler_node.parameters = REGISTRY.default_parameters(
        REGISTRY.require("anime4kcpp"), "images"
    )
    model = (
        anime4kcpp.DEFAULT_MODEL
        if anime4kcpp.DEFAULT_MODEL in capabilities.models
        else capabilities.models[0]
    )
    upscaler_node.parameters.update(
        {
            "model": model,
            "scale": "2",
            "image_format": "png",
            "processor": "auto",
            "device": "-1",
            "threads": "1",
        }
    )

    output_dir = tmp_path / "export"
    export_node = graph.add_node("image_export", node_id="export", position=(600, 0))
    export_node.parameters = REGISTRY.default_parameters(
        REGISTRY.require("image_export")
    )
    export_node.parameters.update(
        {"output_dir": str(output_dir), "include_index": True}
    )
    graph.edges.extend(
        [
            Edge("source", "images", "upscale", "images"),
            Edge("upscale", "images", "export", "images"),
        ]
    )
    assert graph.validate(REGISTRY) == []

    report = Scheduler(
        registry=REGISTRY,
        workspace=tmp_path / "ws",
        max_workers=1,
        use_cache=False,
        record_history=False,
    ).run(graph)

    assert report.state == "succeeded", report.error
    output = output_dir / "000001_source.png"
    assert output.is_file()
    assert tools.probe_image_size(output) == (64, 48)


def _make_source(ffmpeg, source: Path, with_audio: bool = True) -> None:
    cmd = [
        str(ffmpeg),
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=96x64:rate=8:duration=0.75",
    ]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440:duration=0.75"]
    cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
    if with_audio:
        cmd += ["-c:a", "aac", "-shortest"]
    cmd += [str(source)]
    subprocess.run(cmd, check=True)


def _make_vfr_source(ffmpeg, source: Path) -> None:
    """Create a 3 s clip whose 10/30/15 fps sections retain variable timestamps."""
    command = [
        str(ffmpeg),
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=160x90:rate=10:duration=1",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=160x90:rate=30:duration=1",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=160x90:rate=15:duration=1",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000:duration=3",
        "-filter_complex",
        "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
        "-map",
        "[v]",
        "-map",
        "3:a:0",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-fps_mode",
        "vfr",
        "-c:a",
        "aac",
        "-shortest",
        str(source),
    ]
    subprocess.run(command, check=True)


def _frame_durations(ffprobe, path: Path) -> list[float]:
    result = subprocess.run(
        [
            str(ffprobe),
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "frame=duration_time",
            "-of",
            "csv=p=0",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return [
        float(line)
        for line in result.stdout.splitlines()
        if line.strip() and line.strip() != "N/A"
    ]


def _stream_durations(ffprobe, path: Path) -> dict[str, float]:
    result = subprocess.run(
        [
            str(ffprobe),
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_streams",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    streams = json.loads(result.stdout).get("streams", [])
    durations = {}
    for stream in streams:
        try:
            durations[str(stream["codec_type"])] = float(stream["duration"])
        except (KeyError, TypeError, ValueError):
            continue
    return durations


def _split_encode_workflow(source: Path, output: Path):
    graph = WorkflowGraph()
    types = ["video_source", "frame_extract", "encode_video"]
    ids = []
    for index, node_type in enumerate(types):
        definition = REGISTRY.require(node_type)
        node = graph.add_node(node_type, position=(index * 300.0, 0.0))
        node.parameters = REGISTRY.default_parameters(definition)
        ids.append(node.id)
    graph.nodes[ids[0]].parameters["path"] = str(source)
    graph.nodes[ids[2]].parameters.update(
        {"output": str(output), "codec": "libx264", "preset": "veryfast"}
    )
    for source_id, target_id in pairwise(ids):
        source_def = REGISTRY.require(graph.nodes[source_id].type)
        target_def = REGISTRY.require(graph.nodes[target_id].type)
        graph.edges.append(
            Edge(source_id, source_def.outputs[0].id, target_id, target_def.inputs[0].id)
        )
    return graph, ids


def test_vfr_is_converted_to_nominal_cfr_without_duration_drift(tmp_path):
    for key, label in (("ffmpeg", "FFmpeg"), ("ffprobe", "FFprobe")):
        if tools.binary_path(key) is None:
            pytest.skip(f"{label} not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    ffprobe = tools.require_binary("ffprobe", "FFprobe")
    source = tmp_path / "vfr-source.mp4"
    _make_vfr_source(ffmpeg, source)

    source_info = tools.probe_video(source)
    assert source_info["is_vfr"] is True
    assert source_info["frame_count"] == 55
    assert source_info["fps"] == pytest.approx(55000000 / 3066667)
    assert source_info["nominal_fps"] == pytest.approx(30.0)
    source_durations = _frame_durations(ffprobe, source)
    assert max(source_durations) / min(source_durations) > 2

    output = tmp_path / "vfr-cfr-output.mp4"
    graph, ids = _split_encode_workflow(source, output)
    graph.edges.append(Edge(ids[1], "audio", ids[2], "audio"))
    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws-vfr").run(graph)
    assert report.state == "succeeded", report.error

    frames = report.records[ids[1]].outputs["frames"]
    assert isinstance(frames, FrameSequence)
    assert frames.frame_count == 90
    assert frames.fps == pytest.approx(30.0)

    output_info = tools.probe_video(output)
    assert output_info["is_vfr"] is False
    assert output_info["frame_count"] == 90
    assert output_info["fps"] == pytest.approx(30.0)
    assert output_info["nominal_fps"] == pytest.approx(30.0)
    assert output_info["duration"] == pytest.approx(3.0, abs=0.05)
    output_durations = _frame_durations(ffprobe, output)
    assert max(output_durations) - min(output_durations) < 0.002
    stream_durations = _stream_durations(ffprobe, output)
    assert stream_durations["video"] == pytest.approx(3.0, abs=0.05)
    assert stream_durations["audio"] == pytest.approx(3.0, abs=0.05)


def test_encode_video_variant_transcodes_a_video_input(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "variant-source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "variant-output.mp4"

    graph = WorkflowGraph()
    source_node = graph.add_node("video_source")
    encode_node = graph.add_node("encode_video")
    source_node.parameters["path"] = str(source)
    encode_node.variant = "video"
    encode_node.parameters.update(
        {"output": str(output), "codec": "libx264", "preset": "veryfast"}
    )
    graph.connect(source_node.id, "video", encode_node.id, "video", REGISTRY)
    assert graph.validate(REGISTRY) == []

    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws-video-variant").run(
        graph
    )

    assert report.state == "succeeded", report.error
    info = tools.probe_video(output)
    assert info["has_audio"]
    assert info["frame_count"] == 6
    assert encode_node.variant == "video"


def test_vfr_reject_policy_reports_a_clear_error(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "vfr-reject.mp4"
    _make_vfr_source(ffmpeg, source)
    output = tmp_path / "unused.mp4"
    graph, ids = _split_encode_workflow(source, output)
    graph.nodes[ids[1]].parameters["vfr_policy"] = "reject"

    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws-vfr-reject").run(
        graph
    )

    assert report.state == "failed"
    assert "检测到 VFR" in report.records[ids[1]].message
    assert not output.exists()


def test_split_exposes_audio_and_encode_copies_it(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "audio-source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "with-audio.mp4"
    graph, ids = _split_encode_workflow(source, output)
    graph.edges.append(Edge(ids[1], "audio", ids[2], "audio"))
    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws2").run(graph)
    assert report.state == "succeeded", report.error
    audio = report.records[ids[1]].outputs.get("audio")
    assert isinstance(audio, AudioData)
    info = tools.probe_video(output)
    assert info["has_audio"]
    assert info["audio_codec"] == "aac"
    assert info["frame_count"] == 6


def test_split_trim_keeps_all_frames(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "trim.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "trim-output.mp4"
    graph, ids = _split_encode_workflow(source, output)
    graph.nodes[ids[1]].parameters.update({"start": 0.25, "duration": 0.4})
    graph.edges.append(Edge(ids[1], "audio", ids[2], "audio"))
    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws4").run(graph)
    assert report.state == "succeeded", report.error
    info = tools.probe_video(output)
    assert info["frame_count"] == 4
    assert info["duration"] == pytest.approx(0.5, abs=0.05)
    assert info["has_audio"]


def test_split_without_audio_outputs_none(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "silent.mp4"
    _make_source(ffmpeg, source, with_audio=False)
    output = tmp_path / "silent-output.mp4"
    graph, ids = _split_encode_workflow(source, output)
    graph.edges.append(Edge(ids[1], "audio", ids[2], "audio"))
    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws3").run(graph)
    assert report.state == "succeeded", report.error
    assert report.records[ids[1]].outputs["audio"] is None
    info = tools.probe_video(output)
    assert not info["has_audio"]
    assert info["frame_count"] == 6


def test_template_mode_runs_user_commands(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "template-source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "template-output.mp4"
    graph, ids = _split_encode_workflow(source, output)
    graph.edges.append(Edge(ids[1], "audio", ids[2], "audio"))

    split = graph.nodes[ids[1]]
    split.parameters.update(
        {
            "template_mode": True,
            "template": (
                "{ffmpeg} -hide_banner -nostdin -loglevel error -nostats -y"
                " -ss 0 -i {video} -fps_mode passthrough -start_number 1"
                " {frames_pattern}\n"
                "{ffmpeg} -hide_banner -nostdin -loglevel error -nostats -y"
                " -ss 0 -i {video} -vn -sn -dn -map 0:a:0 -c:a copy {audio}"
            ),
        }
    )
    encode = graph.nodes[ids[2]]
    encode.parameters.update(
        {
            "template_mode": True,
            "template": (
                "{ffmpeg} -hide_banner -nostdin -loglevel error -nostats -y"
                " -f concat -safe 0 -i {frames} -r {fps} -i {audio}"
                " -map 0:v:0 -map 1:a:0 -c:a copy -t {duration}"
                " -c:v libx264 -preset veryfast -crf 28 -pix_fmt yuv420p"
                " {output}"
            ),
        }
    )
    scheduler = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws-template")
    report = scheduler.run(graph)
    assert report.state == "succeeded", report.error
    assert output.is_file() and output.stat().st_size > 0
    info = tools.probe_video(output)
    assert info["frame_count"] == 6
    assert info["has_audio"]

    # Template nodes do not reuse results, so a second run executes again.
    second = scheduler.run(graph)
    assert second.state == "succeeded"
    assert second.records[ids[1]].state is not NodeState.CACHED



def test_split_webp_uses_requested_quality(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "webp-source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "webp-output.mp4"
    graph, ids = _split_encode_workflow(source, output)
    graph.nodes[ids[1]].parameters.update(
        {
            "format": "webp",
            "image_quality": 72,
            "start": 0.1,
            "duration": 0.5,
        }
    )
    graph.edges.append(Edge(ids[1], "audio", ids[2], "audio"))

    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws-webp").run(graph)

    assert report.state == "succeeded", report.error
    frames = report.records[ids[1]].outputs["frames"]
    assert isinstance(frames, FrameSequence)
    assert frames.frame_count > 0
    assert frames.fps == pytest.approx(8.0)
    assert all(path.suffix == ".webp" for path in frames.frame_paths())


def test_encode_av1_webm_with_opus(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "av1-source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "av1-output.webm"
    graph, ids = _split_encode_workflow(source, output)
    graph.nodes[ids[2]].parameters.update(
        {
            "codec": "libsvtav1",
            "preset": "12",
            "rate_mode": "bitrate",
            "bitrate_kbps": 300,
            "pixel_format": "yuv420p",
            "audio_mode": "opus",
            "audio_bitrate": 96,
        }
    )
    graph.edges.append(Edge(ids[1], "audio", ids[2], "audio"))

    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws-av1").run(graph)

    assert report.state == "succeeded", report.error
    info = tools.probe_video(output)
    assert info["codec"] == "av1"
    assert info["audio_codec"] == "opus"


def test_encode_hevc_mkv_with_flac(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "hevc-source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "hevc-output.mkv"
    graph, ids = _split_encode_workflow(source, output)
    graph.nodes[ids[2]].parameters.update(
        {
            "codec": "libx265",
            "preset": "ultrafast",
            "crf": 30,
            "pixel_format": "yuv420p",
            "audio_mode": "flac",
        }
    )
    graph.edges.append(Edge(ids[1], "audio", ids[2], "audio"))

    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws-hevc").run(graph)

    assert report.state == "succeeded", report.error
    info = tools.probe_video(output)
    assert info["codec"] == "hevc"
    assert info["audio_codec"] == "flac"


def test_direct_video_template_mode(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "template-source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "template-output.mp4"

    graph = WorkflowGraph()
    source_node = graph.add_node("video_source", node_id="source")
    encode = graph.add_node("encode_video", node_id="encode")
    encode.variant = "video"
    encode.parameters = REGISTRY.default_parameters(
        REGISTRY.require("encode_video"), "video"
    )
    source_node.parameters["path"] = str(source)
    encode.parameters.update(
        {
            "output": str(output),
            "template_mode": True,
            "template": (
                "{ffmpeg} -hide_banner -loglevel error -y -i {video} "
                "-map 0:v:0 -map 0:a:0? -c:v libx264 -preset ultrafast "
                "-c:a aac {output}"
            ),
        }
    )
    graph.connect(source_node.id, "video", encode.id, "video", REGISTRY)

    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws-template").run(graph)

    assert report.state == "succeeded", report.error
    info = tools.probe_video(output)
    assert info["codec"] == "h264"
    assert info["has_audio"]


def test_available_hardware_encoder_smoke(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    capabilities = tools.probe_hardware_capabilities()
    if not capabilities.encoders:
        pytest.skip("No usable hardware video encoder")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "hardware-source.mp4"
    _make_source(ffmpeg, source)
    encoder = next(iter(capabilities.encoders))
    output = tmp_path / "hardware-output.mp4"
    graph, ids = _split_encode_workflow(source, output)
    graph.nodes[ids[2]].parameters.update(
        {
            "codec": encoder,
            "preset": "medium",
            "rate_mode": "quality",
            "pixel_format": "yuv420p",
            "audio_mode": "none",
        }
    )

    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws-hw-enc").run(graph)

    assert report.state == "succeeded", report.error
    assert tools.probe_video(output)["frame_count"] > 0


def test_encode_two_pass_vbr(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "two-pass-source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "two-pass-output.mp4"
    graph, ids = _split_encode_workflow(source, output)
    graph.nodes[ids[2]].parameters.update(
        {
            "codec": "libx264",
            "preset": "ultrafast",
            "rate_mode": "two_pass",
            "bitrate_kbps": 500,
            "max_bitrate_kbps": 800,
            "buffer_kbps": 1200,
            "audio_mode": "none",
        }
    )

    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws-two-pass").run(graph)

    assert report.state == "succeeded", report.error
    info = tools.probe_video(output)
    assert info["codec"] == "h264"
    assert info["frame_count"] == 6


def test_encode_software_cbr(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "cbr-source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "cbr-output.mp4"
    graph, ids = _split_encode_workflow(source, output)
    graph.nodes[ids[2]].parameters.update(
        {
            "codec": "libx264",
            "preset": "ultrafast",
            "rate_mode": "cbr",
            "bitrate_kbps": 600,
            "buffer_kbps": 1200,
            "audio_mode": "none",
        }
    )

    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws-cbr").run(graph)

    assert report.state == "succeeded", report.error
    assert tools.probe_video(output)["frame_count"] == 6


def test_encode_svt_av1_cbr(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "svt-cbr-source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "svt-cbr-output.mp4"
    graph, ids = _split_encode_workflow(source, output)
    graph.nodes[ids[2]].parameters.update(
        {
            "codec": "libsvtav1",
            "preset": "12",
            "rate_mode": "cbr",
            "bitrate_kbps": 350,
            "buffer_kbps": 700,
            "audio_mode": "none",
        }
    )

    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws-svt-cbr").run(graph)

    assert report.state == "succeeded", report.error
    assert tools.probe_video(output)["codec"] == "av1"


def test_encode_x265_two_pass_vbr(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "x265-two-pass-source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "x265-two-pass-output.mkv"
    graph, ids = _split_encode_workflow(source, output)
    graph.nodes[ids[2]].parameters.update(
        {
            "codec": "libx265",
            "preset": "ultrafast",
            "rate_mode": "two_pass",
            "bitrate_kbps": 450,
            "max_bitrate_kbps": 700,
            "buffer_kbps": 1000,
            "audio_mode": "none",
        }
    )

    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws-x265-two-pass").run(graph)

    assert report.state == "succeeded", report.error
    assert tools.probe_video(output)["codec"] == "hevc"


def test_encode_svt_av1_two_pass_vbr(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "svt-two-pass-source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "svt-two-pass-output.mp4"
    graph, ids = _split_encode_workflow(source, output)
    graph.nodes[ids[2]].parameters.update(
        {
            "codec": "libsvtav1",
            "preset": "12",
            "rate_mode": "two_pass",
            "bitrate_kbps": 350,
            "max_bitrate_kbps": 600,
            "buffer_kbps": 900,
            "audio_mode": "none",
        }
    )

    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws-svt-two-pass").run(graph)

    assert report.state == "succeeded", report.error
    assert tools.probe_video(output)["codec"] == "av1"


def test_direct_video_two_pass_vbr(tmp_path):
    if tools.binary_path("ffmpeg") is None:
        pytest.skip("FFmpeg not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "direct-two-pass-source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "direct-two-pass-output.mp4"

    graph = WorkflowGraph()
    source_node = graph.add_node("video_source", node_id="source")
    encode = graph.add_node("encode_video", node_id="encode")
    encode.variant = "video"
    encode.parameters = REGISTRY.default_parameters(
        REGISTRY.require("encode_video"), "video"
    )
    source_node.parameters["path"] = str(source)
    encode.parameters.update(
        {
            "output": str(output),
            "codec": "libx264",
            "preset": "ultrafast",
            "rate_mode": "two_pass",
            "bitrate_kbps": 450,
            "max_bitrate_kbps": 700,
            "buffer_kbps": 1000,
            "audio_mode": "none",
        }
    )
    graph.connect(source_node.id, "video", encode.id, "video", REGISTRY)

    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws-direct-2p").run(graph)

    assert report.state == "succeeded", report.error
    assert tools.probe_video(output)["codec"] == "h264"


@pytest.mark.parametrize(
    ("pixel_format", "expected_pix_fmt"),
    [
        ("yuv420p10le", "yuv420p10le"),
        ("yuv422p10le", "yuv422p10le"),
    ],
)
def test_x264_high_bit_depth_and_422_output(tmp_path, pixel_format, expected_pix_fmt):
    if tools.binary_path("ffmpeg") is None or tools.binary_path("ffprobe") is None:
        pytest.skip("FFmpeg/FFprobe not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    ffprobe = tools.require_binary("ffprobe", "FFprobe")
    source = tmp_path / f"{pixel_format}-source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / f"{pixel_format}-output.mkv"
    graph, ids = _split_encode_workflow(source, output)
    graph.nodes[ids[2]].parameters.update(
        {
            "codec": "libx264",
            "preset": "ultrafast",
            "rate_mode": "quality",
            "crf": 24,
            "pixel_format": pixel_format,
            "audio_mode": "none",
        }
    )

    report = Scheduler(
        registry=REGISTRY, workspace=tmp_path / f"ws-{pixel_format}"
    ).run(graph)

    assert report.state == "succeeded", report.error
    info = subprocess.run(
        [
            str(ffprobe),
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=pix_fmt",
            "-of",
            "default=nw=1:nk=1",
            str(output),
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert info == expected_pix_fmt
