"""Platform specific application directories."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _user_data_root() -> Path:
    if os.name == "nt":  # pragma: no cover - exercised on Windows
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        return Path(base) / "frame2x-app" if base else Path.home() / "frame2x-app"
    if sys.platform == "darwin":  # pragma: no cover
        return Path.home() / "Library" / "Application Support" / "frame2x-app"
    base = os.environ.get("XDG_DATA_HOME")
    return Path(base) / "frame2x-app" if base else Path.home() / ".local" / "share" / "frame2x-app"


def default_workspace() -> Path:
    """Root for run directories and default outputs."""
    override = os.environ.get("FRAME2X_WORKSPACE")
    root = Path(override).expanduser() if override else _user_data_root()
    root = root.resolve()
    for name in ("runs", "cache", "outputs", "tmp"):
        (root / name).mkdir(parents=True, exist_ok=True)
    return root
