from __future__ import annotations

import threading
from pathlib import Path

import pytest

from frame2x import nodes  # noqa: F401
from frame2x.core import data
from frame2x.core.data import DataError, ImageSet
from frame2x.core.executor import ExecutionContext
from frame2x.core.graph import NodeInstance
from frame2x.core.image_queue import (
    ImageQueueIssue,
    inspect_image_queue,
    select_importable_images,
    snapshot_image_folder,
    sort_image_paths,
    unavailable_message,
)
from frame2x.nodes import image_input


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"image")
    return path


def test_inspect_image_queue_distinguishes_metadata_failures(tmp_path):
    ready = _touch(tmp_path / "ready.png")
    missing = tmp_path / "missing.jpg"
    directory = tmp_path / "folder.png"
    directory.mkdir()
    unsupported = _touch(tmp_path / "archive.bmp")

    entries = inspect_image_queue((ready, missing, directory, unsupported))

    assert [entry.issue for entry in entries] == [
        None,
        ImageQueueIssue.MISSING,
        ImageQueueIssue.NOT_FILE,
        ImageQueueIssue.UNSUPPORTED,
    ]
    assert entries[0].available
    assert str(missing) in unavailable_message(entries)
    assert "文件不存在" in unavailable_message(entries)


def test_import_accepts_supported_files_and_explains_rejections(tmp_path):
    good = _touch(tmp_path / "good.webp")
    unsupported = _touch(tmp_path / "bad.bmp")
    directory = tmp_path / "folder"
    directory.mkdir()

    accepted, rejected = select_importable_images((good, unsupported, directory))

    assert accepted == (good,)
    assert [(entry.path, entry.issue) for entry in rejected] == [
        (unsupported, ImageQueueIssue.UNSUPPORTED),
        (directory, ImageQueueIssue.NOT_FILE),
    ]


def test_sort_image_paths_is_natural_and_keeps_duplicates(tmp_path):
    ten = _touch(tmp_path / "b" / "image10.png")
    two = _touch(tmp_path / "a" / "image2.png")
    duplicate = two

    assert sort_image_paths((ten, two, duplicate), by="name") == (
        two,
        duplicate,
        ten,
    )
    assert sort_image_paths((ten, two), by="path") == (two, ten)

    with pytest.raises(ValueError):
        sort_image_paths((two,), by="unknown")


def test_name_and_path_sorting_use_different_keys(tmp_path):
    in_first_folder = _touch(tmp_path / "a" / "z.png")
    in_second_folder = _touch(tmp_path / "b" / "a.png")

    assert sort_image_paths((in_second_folder, in_first_folder), by="name") == (
        in_second_folder,
        in_first_folder,
    )
    assert sort_image_paths((in_second_folder, in_first_folder), by="path") == (
        in_first_folder,
        in_second_folder,
    )


def test_folder_snapshot_is_ordered_and_does_not_follow_later_changes(tmp_path):
    folder = tmp_path / "images"
    ten = _touch(folder / "image10.png")
    two = _touch(folder / "image2.jpg")
    nested = _touch(folder / "nested" / "image1.png")
    _touch(folder / "notes.txt")

    snapshot = snapshot_image_folder(folder, recursive=False)
    recursive = snapshot_image_folder(folder, recursive=True)
    late = _touch(folder / "image3.webp")

    assert snapshot == (two, ten)
    assert recursive == (two, ten, nested)
    assert snapshot_image_folder(folder, recursive=False) == (two, late, ten)


def _context(tmp_path: Path) -> ExecutionContext:
    workspace = tmp_path / "work"
    workspace.mkdir()
    return ExecutionContext(
        "test-node",
        "Test",
        workspace,
        tmp_path,
        threading.Event(),
        lambda _message: None,
        lambda _value: None,
    )


def test_queue_executor_rejects_all_unavailable_entries_before_loading(
    tmp_path, monkeypatch
):
    missing = tmp_path / "gone.png"
    good = _touch(tmp_path / "good.png")
    calls = []
    monkeypatch.setattr(
        data.tools,
        "probe_image_size",
        lambda path: calls.append(path) or (8, 8),
    )
    executor = image_input.ImageInputExecutor()

    with pytest.raises(DataError) as error:
        executor.run(
            NodeInstance("queue", "image_input", variant="queue"),
            {"paths": [str(good), str(missing)]},
            {},
            _context(tmp_path),
        )

    assert "1 个不可用条目" in str(error.value)
    assert str(missing) in str(error.value)
    assert calls == []


def test_queue_executor_still_preserves_duplicate_inputs(tmp_path, monkeypatch):
    image = _touch(tmp_path / "same.png")
    monkeypatch.setattr(data.tools, "probe_image_size", lambda _path: (8, 8))
    executor = image_input.ImageInputExecutor()

    result = executor.run(
        NodeInstance("queue", "image_input", variant="queue"),
        {"paths": [str(image), str(image)]},
        {},
        _context(tmp_path),
    )

    assert isinstance(result["images"], ImageSet)
    assert result["images"].paths() == (image.resolve(), image.resolve())
