"""Image set sources, Real-CUGAN image mode, export and cache signatures."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from frame2x import nodes  # noqa: F401
from frame2x.core import data
from frame2x.core.cache import (
    OutputCache,
    deserialize_data_value,
    fingerprint,
    serialize_data_value,
)
from frame2x.core.data import DataError, ImageItem, ImageSet, scan_image_files
from frame2x.core.executor import ExecutionContext, ExecutionError
from frame2x.core.graph import NodeInstance
from frame2x.core.registry import REGISTRY
from frame2x.nodes import frame_sequence_source, image_export, image_input, realcugan


def make_context(tmp_path: Path, name: str = "work") -> ExecutionContext:
    work = tmp_path / name
    work.mkdir(parents=True, exist_ok=True)
    return ExecutionContext(
        "test-node",
        "Test",
        work,
        tmp_path,
        threading.Event(),
        lambda _message: None,
        lambda _value: None,
    )


def make_image(path: Path, content: bytes | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if content is not None else path.name.encode())
    return path


def test_image_set_round_trip_and_scan_order(tmp_path, monkeypatch):
    first = make_image(tmp_path / "in" / "10.png")
    second = make_image(tmp_path / "in" / "2.jpg")
    nested = make_image(tmp_path / "in" / "sub" / "1.webp")
    make_image(tmp_path / "in" / "ignored.txt")
    monkeypatch.setattr(
        data.tools,
        "probe_image_size",
        lambda path: (10, 20) if Path(path).name != "1.webp" else (30, 40),
    )

    images = ImageSet.from_paths((second, first, nested))
    assert images.paths() == (second, first, nested)
    assert [item.source_name for item in images.items] == ["2.jpg", "10.png", "1.webp"]
    assert images.summary() == "3 张图片 · 尺寸不一"
    assert deserialize_data_value(serialize_data_value(images)) == images

    assert scan_image_files(tmp_path / "in") == [second, first]
    assert scan_image_files(tmp_path / "in", recursive=True) == [
        second,
        first,
        nested,
    ]


def test_image_input_modes_preserve_queue_and_folder_order(tmp_path, monkeypatch):
    first = make_image(tmp_path / "a" / "first.png")
    second = make_image(tmp_path / "b" / "second.webp")
    folder = tmp_path / "folder"
    frame_01 = make_image(folder / "frame_0001.png")
    frame_02 = make_image(folder / "frame_0002.png")
    nested = make_image(folder / "sub" / "frame_0003.png")
    monkeypatch.setattr(data.tools, "probe_image_size", lambda _path: (8, 8))
    executor = image_input.ImageInputExecutor()

    single = executor.run(
        NodeInstance("single", "image_input", variant="single"),
        {"path": str(first)},
        {},
        make_context(tmp_path, "single-work"),
    )["images"]
    assert single.paths() == (first,)

    queue = executor.run(
        NodeInstance("queue", "image_input", variant="queue"),
        {"paths": (str(second), str(first), str(second))},
        {},
        make_context(tmp_path, "queue-work"),
    )["images"]
    assert queue.paths() == (second, first, second)

    flat = executor.run(
        NodeInstance("flat", "image_input", variant="folder"),
        {"directory": str(folder), "recursive": False},
        {},
        make_context(tmp_path, "flat-work"),
    )["images"]
    assert flat.paths() == (frame_01, frame_02)

    recursive = executor.run(
        NodeInstance("recursive", "image_input", variant="folder"),
        {"directory": str(folder), "recursive": True},
        {},
        make_context(tmp_path, "recursive-work"),
    )["images"]
    assert recursive.paths() == (frame_01, frame_02, nested)

    with pytest.raises(DataError):
        executor.run(
            NodeInstance("empty", "image_input", variant="queue"),
            {"paths": ()},
            {},
            make_context(tmp_path, "empty-work"),
        )


def test_image_input_interfaces_expose_their_parameters():
    definition = REGISTRY.require("image_input")

    assert [param.id for param in definition.params_for("single")] == ["path"]
    assert [param.id for param in definition.params_for("queue")] == ["paths"]
    assert [param.id for param in definition.params_for("folder")] == [
        "directory",
        "recursive",
    ]


def test_image_queue_paths_round_trip_through_workflow_json(tmp_path):
    from frame2x.core.graph import WorkflowGraph

    first = str((tmp_path / "one.png").resolve())
    second = str((tmp_path / "two.png").resolve())
    graph = WorkflowGraph()
    node = graph.add_node(
        "image_input",
        node_id="queue",
        parameters={"paths": (first, second)},
    )
    node.variant = "queue"

    loaded = WorkflowGraph.from_dict(json.loads(json.dumps(graph.to_dict())))

    assert loaded.nodes["queue"].parameters["paths"] == [first, second]


def test_image_source_signature_changes_when_folder_contents_change(tmp_path):
    folder = tmp_path / "folder"
    make_image(folder / "0001.png", b"one")
    definition = REGISTRY.require("image_input")
    parameters = {"directory": str(folder), "recursive": True}
    before = fingerprint(definition, parameters, {}, tmp_path)

    make_image(folder / "0002.png", b"two")

    assert fingerprint(definition, parameters, {}, tmp_path) != before


def test_frame_sequence_source_loads_existing_numbered_frames(tmp_path, monkeypatch):
    directory = tmp_path / "frames"
    make_image(directory / "shot_0001.png")
    make_image(directory / "shot_0002.png")
    monkeypatch.setattr(data.tools, "probe_image_size", lambda _path: (64, 32))

    frames = frame_sequence_source.FrameSequenceSourceExecutor().run(
        None,
        {"directory": str(directory), "fps": 30.0},
        {},
        make_context(tmp_path, "sequence-work"),
    )["frames"]

    assert frames.directory == directory.resolve()
    assert frames.fps == 30.0
    assert frames.frame_count == 2
    assert (frames.width, frames.height) == (64, 32)


def test_realcugan_images_mode_stages_order_and_maps_outputs(tmp_path, monkeypatch):
    first = make_image(tmp_path / "source-a.jpg", b"first")
    second = make_image(tmp_path / "source-b.webp", b"second")
    images = ImageSet(
        items=(
            ImageItem(first, 10, 20, "alpha.jpg"),
            ImageItem(second, 30, 40, "beta.webp"),
        )
    )
    commands = []

    class Result:
        returncode = 0
        tail = ""

    def fake_run(command, _ctx, **_kwargs):
        commands.append(command)
        input_dir = Path(command[command.index("-i") + 1])
        assert (input_dir / "000001.jpg").read_bytes() == b"first"
        assert (input_dir / "000002.webp").read_bytes() == b"second"
        output_dir = Path(command[command.index("-o") + 1])
        make_image(output_dir / "000001.png", b"first-up")
        make_image(output_dir / "000002.png", b"second-up")
        return Result()

    monkeypatch.setattr(
        realcugan.tools, "require_binary", lambda *_args: tmp_path / "realcugan"
    )
    monkeypatch.setattr(realcugan, "require_directory", lambda *_args: tmp_path)
    monkeypatch.setattr(realcugan, "gpu_memories", lambda _value: [4096])
    monkeypatch.setattr(realcugan, "run_process", fake_run)

    result = realcugan.RealCuganExecutor().run(
        None,
        {
            "model": str(tmp_path),
            "scale": 2,
            "denoise": -1,
            "tile": 0,
            "jobs": "",
            "image_format": "png",
            "tta": False,
            "gpu": "auto",
        },
        {"images": images},
        make_context(tmp_path, "realcugan-images"),
    )["images"]

    assert commands
    assert [item.source_name for item in result.items] == [
        "alpha.jpg",
        "beta.webp",
    ]
    assert [(item.width, item.height) for item in result.items] == [
        (20, 40),
        (60, 80),
    ]
    assert result.root is not None
    assert [path.read_bytes() for path in result.paths()] == [
        b"first-up",
        b"second-up",
    ]


def test_realcugan_images_mode_rejects_a_count_mismatch(tmp_path, monkeypatch):
    first = make_image(tmp_path / "one.png", b"one")
    second = make_image(tmp_path / "two.png", b"two")
    images = ImageSet(
        items=(
            ImageItem(first, 4, 4, "one.png"),
            ImageItem(second, 4, 4, "two.png"),
        )
    )

    class Result:
        returncode = 0
        tail = ""

    def fake_run(command, _ctx, **_kwargs):
        output_dir = Path(command[command.index("-o") + 1])
        make_image(output_dir / "000001.png", b"one")
        return Result()

    monkeypatch.setattr(
        realcugan.tools, "require_binary", lambda *_args: tmp_path / "realcugan"
    )
    monkeypatch.setattr(realcugan, "require_directory", lambda *_args: tmp_path)
    monkeypatch.setattr(realcugan, "gpu_memories", lambda _value: [4096])
    monkeypatch.setattr(realcugan, "run_process", fake_run)

    with pytest.raises(ExecutionError, match="数量不一致"):
        realcugan.RealCuganExecutor().run(
            None,
            {
                "model": str(tmp_path),
                "scale": 2,
                "denoise": -1,
                "tile": 0,
                "jobs": "",
                "image_format": "png",
                "tta": False,
                "gpu": "auto",
            },
            {"images": images},
            make_context(tmp_path, "realcugan-mismatch"),
        )


def test_image_export_uses_indexes_and_auto_renames_collisions(tmp_path):
    first = make_image(tmp_path / "source-a" / "photo.png", b"first")
    second = make_image(tmp_path / "source-b" / "photo.png", b"second")
    images = ImageSet(
        items=(
            ImageItem(first, 4, 4, "photo.png"),
            ImageItem(second, 4, 4, "photo.png"),
        )
    )
    output_dir = tmp_path / "export"
    output_dir.mkdir()
    make_image(output_dir / "000001_photo.png", b"existing")

    result = image_export.ImageExportExecutor().run(
        None,
        {"output_dir": str(output_dir), "include_index": True},
        {"images": images},
        make_context(tmp_path, "export-work"),
    )["images"]

    assert (output_dir / "000001_photo.png").read_bytes() == b"existing"
    assert [path.name for path in result.paths()] == [
        "000001_photo_1.png",
        "000002_photo.png",
    ]
    assert [path.read_bytes() for path in result.paths()] == [b"first", b"second"]

    without_index = image_export.ImageExportExecutor().run(
        None,
        {"output_dir": str(output_dir), "include_index": False},
        {"images": images},
        make_context(tmp_path, "export-work-2"),
    )["images"]
    assert [path.name for path in without_index.paths()] == [
        "photo.png",
        "photo_1.png",
    ]


def test_image_set_cache_manifest_tracks_every_file(tmp_path):
    output = tmp_path / "cache-images"
    output.mkdir()
    first = make_image(output / "000001.png", b"one")
    second = make_image(output / "000002.png", b"two")
    images = ImageSet(
        items=(
            ImageItem(first, 4, 4, "one.png"),
            ImageItem(second, 4, 4, "two.png"),
        ),
        root=output,
    )
    cache = OutputCache(tmp_path)
    definition = REGISTRY.require("realcugan")
    cache.store("image-set-key", definition, {}, {}, {"images": images})

    assert cache.load("image-set-key") == {"images": images}

    second.write_bytes(b"two changed")
    assert cache.load("image-set-key") is None
