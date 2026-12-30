"""Availability and ordering rules for explicit image queues.

Queues store paths exactly as entered.  These helpers inspect only file
metadata and suffixes; decoding and image dimensions remain the executor and
preview's responsibility.
"""

from __future__ import annotations

import stat as stat_module
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .data import (
    image_path_parts_sort_key,
    image_path_sort_key,
    scan_image_files,
)
from .i18n import tr
from .media_formats import IMAGE_EXTENSIONS


class ImageQueueIssue(str, Enum):
    """Cheap checks that can be reported without opening an image."""

    MISSING = "missing"
    NOT_FILE = "not_file"
    UNSUPPORTED = "unsupported"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class ImageQueueEntry:
    path: Path
    issue: ImageQueueIssue | None = None

    @property
    def available(self) -> bool:
        return self.issue is None


def inspect_image_queue(paths: Iterable[str | Path]) -> tuple[ImageQueueEntry, ...]:
    """Classify queue paths without reading image contents."""
    entries: list[ImageQueueEntry] = []
    for raw in paths:
        path = Path(raw)
        try:
            info = path.stat()
        except FileNotFoundError:
            issue = ImageQueueIssue.MISSING
        except OSError:
            issue = ImageQueueIssue.UNREADABLE
        else:
            if not stat_module.S_ISREG(info.st_mode):
                issue = ImageQueueIssue.NOT_FILE
            elif path.suffix.lower() not in IMAGE_EXTENSIONS:
                issue = ImageQueueIssue.UNSUPPORTED
            else:
                issue = None
        entries.append(ImageQueueEntry(path=path, issue=issue))
    return tuple(entries)


def select_importable_images(
    paths: Iterable[str | Path],
) -> tuple[tuple[Path, ...], tuple[ImageQueueEntry, ...]]:
    """Split a new import batch into accepted images and rejected entries.

    The paths are expected to be normalized by the caller.  Rejected entries
    are returned separately so adding files can explain why nothing appeared.
    """
    accepted: list[Path] = []
    rejected: list[ImageQueueEntry] = []
    for entry in inspect_image_queue(paths):
        if entry.available:
            accepted.append(entry.path)
        else:
            rejected.append(entry)
    return tuple(accepted), tuple(rejected)


def snapshot_image_folder(
    directory: str | Path, *, recursive: bool
) -> tuple[Path, ...]:
    """Return the supported images currently in a directory as an ordered snapshot."""
    return tuple(scan_image_files(Path(directory), recursive=recursive))


def sort_image_paths(
    paths: Iterable[str | Path], *, by: str = "name"
) -> tuple[Path, ...]:
    """Sort complete paths naturally while retaining duplicate entries."""
    normalized = tuple(Path(path) for path in paths)
    if by == "name":
        return tuple(
            sorted(
                normalized,
                key=lambda path: (
                    image_path_sort_key(path),
                    image_path_parts_sort_key(path),
                ),
            )
        )
    if by == "path":
        return tuple(sorted(normalized, key=image_path_parts_sort_key))
    raise ValueError(f"unknown image queue sort order: {by}")


def issue_label(issue: ImageQueueIssue) -> str:
    """User-facing description shared by validation and queue feedback."""
    labels = {
        ImageQueueIssue.MISSING: tr("文件不存在"),
        ImageQueueIssue.NOT_FILE: tr("不是文件"),
        ImageQueueIssue.UNSUPPORTED: tr("不支持的格式"),
        ImageQueueIssue.UNREADABLE: tr("无法访问"),
    }
    return labels[issue]


def unavailable_message(entries: Iterable[ImageQueueEntry]) -> str:
    """Describe all unavailable entries, keeping every path visible in the log."""
    issues = tuple(entry for entry in entries if not entry.available)
    details = "\n".join(
        f"{entry.path} — {issue_label(entry.issue)}"
        for entry in issues
        if entry.issue is not None
    )
    return tr("图片队列中有 {} 个不可用条目：\n{}", len(issues), details)
