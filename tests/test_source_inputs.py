from __future__ import annotations

from pathlib import Path

from frame2x.core.source_inputs import (
    frame_sequence_source_settings,
    image_input_paths,
    video_source_path,
)


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


def test_image_input_paths_follow_single_queue_and_folder_order(tmp_path):
    first = _touch(tmp_path / "single.png")
    assert image_input_paths({"path": str(first)}, tmp_path, "single") == [first.resolve()]

    second = _touch(tmp_path / "queue-2.webp")
    third = _touch(tmp_path / "queue-10.jpg")
    paths = image_input_paths(
        {"paths": [str(third), "  ", str(second)]}, tmp_path, "queue"
    )
    assert paths == [third.resolve(), second.resolve()]

    folder = tmp_path / "frames"
    frame2 = _touch(folder / "frame_0002.png")
    frame10 = _touch(folder / "frame_0010.png")
    nested = _touch(folder / "nested" / "frame_0001.png")
    _touch(folder / "notes.txt")

    assert image_input_paths(
        {"directory": str(folder), "recursive": False}, tmp_path, "folder"
    ) == [frame2.resolve(), frame10.resolve()]
    assert image_input_paths(
        {"directory": str(folder), "recursive": True}, tmp_path, "folder"
    ) == [frame2.resolve(), frame10.resolve(), nested.resolve()]


def test_image_input_paths_infers_mode_and_rejects_unknown_variant(tmp_path):
    image = _touch(tmp_path / "one.png")
    assert image_input_paths({"path": str(image)}, tmp_path) == [image.resolve()]
    assert image_input_paths({"paths": []}, tmp_path) == []
    assert image_input_paths({}, tmp_path, "single") == []
    assert image_input_paths({}, tmp_path, "unknown") is None


def test_relative_source_paths_resolve_against_the_workspace(tmp_path):
    video = _touch(tmp_path / "clips" / "clip.mp4")
    frames = tmp_path / "frames"
    first = _touch(frames / "0001.png")
    assert video_source_path({"path": "clips/clip.mp4"}, tmp_path) == video.resolve()
    assert video_source_path({"path": ""}, tmp_path) is None
    directory, fps = frame_sequence_source_settings(
        {"directory": "frames", "fps": "12.5"}, tmp_path
    )
    assert directory == frames.resolve()
    assert fps == 12.5
    assert first.is_file()


def test_frame_sequence_fps_falls_back_for_empty_or_invalid_values(tmp_path):
    for raw in ("", "0", "-3", "not-a-number", "nan", "inf"):
        directory, fps = frame_sequence_source_settings(
            {"directory": "missing", "fps": raw}, tmp_path
        )
        assert directory == (tmp_path / "missing").resolve()
        assert fps == 24.0
