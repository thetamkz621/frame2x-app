from __future__ import annotations

from frame2x.core.video_queue import (
    VideoQueueIssue,
    inspect_video_queue,
    snapshot_video_folder,
    sort_video_paths,
)


def test_video_queue_folder_snapshot_is_naturally_sorted(tmp_path):
    for name in ("10.mp4", "2.mp4", "clip.mkv", "notes.txt"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "1.webm").write_text("x", encoding="utf-8")

    flat = snapshot_video_folder(tmp_path, recursive=False)
    recursive = snapshot_video_folder(tmp_path, recursive=True)

    assert [path.name for path in flat] == ["2.mp4", "10.mp4", "clip.mkv"]
    assert [path.name for path in recursive] == ["1.webm", "2.mp4", "10.mp4", "clip.mkv"]


def test_video_queue_sort_and_duplicates(tmp_path):
    first = tmp_path / "b" / "2.mp4"
    second = tmp_path / "a" / "10.mp4"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_text("x", encoding="utf-8")
    second.write_text("x", encoding="utf-8")
    values = [second, first, second]

    assert sort_video_paths(values, by="name") == (first, second, second)
    assert sort_video_paths(values, by="path") == (second, second, first)


def test_video_queue_preserves_entries_with_cheap_issues(tmp_path):
    valid = tmp_path / "clip.mp4"
    valid.write_text("x", encoding="utf-8")
    entries = inspect_video_queue((valid, tmp_path / "missing.mp4", tmp_path))
    assert [entry.issue for entry in entries] == [
        None,
        VideoQueueIssue.MISSING,
        VideoQueueIssue.NOT_FILE,
    ]
