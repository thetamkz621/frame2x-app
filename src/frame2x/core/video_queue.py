"""Ordering and cheap availability checks for explicit video queues."""

from __future__ import annotations

import re
import stat as stat_module
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .i18n import tr

VIDEO_EXTENSIONS = frozenset(
    {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".flv", ".ts", ".mts", ".m2ts"}
)


class VideoQueueIssue(str, Enum):
    MISSING = "missing"
    NOT_FILE = "not_file"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class VideoQueueEntry:
    path: Path
    issue: VideoQueueIssue | None = None

    @property
    def available(self) -> bool:
        return self.issue is None


def inspect_video_queue(paths: Iterable[str | Path]) -> tuple[VideoQueueEntry, ...]:
    entries: list[VideoQueueEntry] = []
    for raw in paths:
        path = Path(raw)
        try:
            info = path.stat()
        except FileNotFoundError:
            issue = VideoQueueIssue.MISSING
        except OSError:
            issue = VideoQueueIssue.UNREADABLE
        else:
            issue = None if stat_module.S_ISREG(info.st_mode) else VideoQueueIssue.NOT_FILE
        entries.append(VideoQueueEntry(path=path, issue=issue))
    return tuple(entries)


def _natural_key(value: str) -> tuple[tuple[int, object], ...]:
    parts = re.split(r"(\d+)", value.casefold())
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part)
        for part in parts
        if part
    )


def video_path_sort_key(path: Path) -> tuple:
    return (*_natural_key(path.name), path.suffix.casefold())


def video_path_parts_sort_key(path: Path) -> tuple:
    return tuple((*_natural_key(part), part.casefold()) for part in path.parts)


def snapshot_video_folder(directory: str | Path, *, recursive: bool) -> tuple[Path, ...]:
    root = Path(directory)
    iterator = root.rglob("*") if recursive else root.iterdir()
    try:
        paths = [
            path
            for path in iterator
            if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS
        ]
    except OSError:
        return ()
    return tuple(sorted(paths, key=lambda path: (video_path_sort_key(path), video_path_parts_sort_key(path))))


def sort_video_paths(paths: Iterable[str | Path], *, by: str = "name") -> tuple[Path, ...]:
    values = tuple(Path(path) for path in paths)
    if by == "name":
        return tuple(sorted(values, key=lambda p: (video_path_sort_key(p), video_path_parts_sort_key(p))))
    if by == "path":
        return tuple(sorted(values, key=video_path_parts_sort_key))
    raise ValueError(f"unknown video queue sort order: {by}")


def video_issue_label(issue: VideoQueueIssue) -> str:
    return {
        VideoQueueIssue.MISSING: tr("文件不存在"),
        VideoQueueIssue.NOT_FILE: tr("不是文件"),
        VideoQueueIssue.UNREADABLE: tr("无法访问"),
    }[issue]
