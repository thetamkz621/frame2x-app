"""Full FFmpeg + RIFE + Real-CUGAN pipeline. Enable with FRAME2X_E2E=1."""

from __future__ import annotations

import os
import subprocess
from itertools import pairwise
from pathlib import Path

import pytest

from frame2x import nodes, tools  # noqa: F401 - import registers built-in nodes
from frame2x.core.graph import Edge, WorkflowGraph
from frame2x.core.registry import REGISTRY
from frame2x.core.scheduler import Scheduler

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
        "video_output",
    ]
    overrides = {
        "video_source": {"path": source},
        "encode_video": {
            "output": str(output),
            "codec": "libx264",
            "preset": "veryfast",
            "crf": 24,
        },
        "video_output": {"path": str(output)},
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
    graph.edges.append(Edge(with_audio[0], "video", with_audio[4], "audio"))
    return graph


def test_full_pipeline(tmp_path):
    for key, label in (("ffmpeg", "FFmpeg"), ("rife", "RIFE"), ("realcugan", "Real-CUGAN")):
        if tools.binary_path(key) is None:
            pytest.skip(f"{label} not available")

    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "final.mp4"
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


def _make_source(ffmpeg, source: Path) -> None:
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
            "testsrc2=size=96x64:rate=8:duration=0.75",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.75",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(source),
        ],
        check=True,
    )


def test_audio_is_reused_without_explicit_connection(tmp_path):
    for key, label in (("ffmpeg", "FFmpeg"),):
        if tools.binary_path(key) is None:
            pytest.skip(f"{label} not available")
    ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
    source = tmp_path / "audio-source.mp4"
    _make_source(ffmpeg, source)
    output = tmp_path / "with-audio.mp4"
    graph = WorkflowGraph()
    types = ["video_source", "frame_extract", "encode_video"]
    ids = []
    for index, node_type in enumerate(types):
        definition = REGISTRY.require(node_type)
        node = graph.add_node(node_type, position=(index * 300.0, 0.0))
        node.parameters = REGISTRY.default_parameters(definition)
        ids.append(node.id)
    graph.nodes[ids[0]].parameters["path"] = str(source)
    graph.nodes[ids[2]].parameters.update({"output": str(output), "codec": "libx264", "preset": "veryfast"})
    for source_id, target_id in pairwise(ids):
        source_def = REGISTRY.require(graph.nodes[source_id].type)
        target_def = REGISTRY.require(graph.nodes[target_id].type)
        graph.edges.append(Edge(source_id, source_def.outputs[0].id, target_id, target_def.inputs[0].id))
    report = Scheduler(registry=REGISTRY, workspace=tmp_path / "ws2").run(graph)
    assert report.state == "succeeded", report.error
    info = tools.probe_video(output)
    assert info["has_audio"]
    assert info["frame_count"] == 6

