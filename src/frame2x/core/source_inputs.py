"""Pure resolution helpers for built-in file-input nodes.

The executors and the GUI live preview both use these helpers so a preview
reads exactly the same paths and ordering that a run would use.  The helpers
only normalize parameters and inspect directories; they never execute a node,
probe media with an external program, or modify a file.
"""

from __future__ import annotations

import math
from pathlib import Path

from .data import resolve_path, scan_image_files


def _text(value: object, default: str = "") -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text if text else default


def _flag(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def video_source_path(parameters: dict, workspace: Path) -> Path | None:
    """Return the selected video path, or ``None`` when it is still empty."""
    raw = _text(parameters.get("path"))
    return resolve_path(raw, workspace) if raw else None



def video_source_paths(parameters: dict, workspace: Path) -> list[Path]:
    """Resolve an explicit video queue while preserving its stored order."""
    values = parameters.get("paths")
    if not isinstance(values, (list, tuple)):
        return []
    return [
        resolve_path(str(value), workspace)
        for value in values
        if str(value).strip()
    ]


def frame_sequence_source_settings(
    parameters: dict, workspace: Path
) -> tuple[Path | None, float]:
    """Return ``(directory, effective_fps)`` for a frame-sequence source."""
    raw = _text(parameters.get("directory"))
    directory = resolve_path(raw, workspace) if raw else None
    try:
        fps = float(parameters.get("fps", 24.0))
    except (TypeError, ValueError):
        fps = 24.0
    if not math.isfinite(fps) or fps <= 0:
        fps = 24.0
    return directory, fps


def image_input_paths(
    parameters: dict,
    workspace: Path,
    variant: str | None = None,
) -> list[Path] | None:
    """Resolve an Image Input node's selected paths in processing order.

    ``None`` means the interface/mode is unknown.  An empty list is a valid
    incomplete selection and is intentionally not an error.  When *variant* is
    omitted, the parameter keys infer the mode; this keeps cache signatures
    independent of node variant plumbing.
    """
    mode = variant or ""
    if not mode:
        if "path" in parameters:
            mode = "single"
        elif "paths" in parameters:
            mode = "queue"
        elif "directory" in parameters:
            mode = "folder"
        else:
            mode = "single"

    if mode == "single":
        raw = _text(parameters.get("path"))
        return [resolve_path(raw, workspace)] if raw else []
    if mode == "queue":
        values = parameters.get("paths")
        if not isinstance(values, (list, tuple)):
            return []
        return [
            resolve_path(str(value), workspace)
            for value in values
            if str(value).strip()
        ]
    if mode == "folder":
        raw = _text(parameters.get("directory"))
        if not raw:
            return []
        return scan_image_files(
            resolve_path(raw, workspace),
            recursive=_flag(parameters.get("recursive")),
        )
    return None
