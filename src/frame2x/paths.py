"""Platform specific application directories."""

from __future__ import annotations

import os
import sys
from pathlib import Path

SETTINGS_FILENAME = "settings.json"
LOGS_DIRNAME = "logs"
I18N_DIRNAME = "i18n"


def is_frozen() -> bool:
    """Return whether the process is running from a frozen bundle."""
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """Directory of the application checkout or frozen executable."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    package_dir = Path(__file__).resolve().parent
    # src layout in a checkout: <repo>/src/frame2x -> <repo>; installed wheels
    # fall back to the package parent and still search cwd/tools plus PATH.
    if package_dir.parent.name == "src":
        return package_dir.parent.parent
    return package_dir.parent


def resource_root() -> Path:
    """Directory containing read-only bundled application assets."""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return app_root()
    return app_root()


def user_data_root() -> Path:
    if os.name == "nt":  # pragma: no cover - exercised on Windows
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        return Path(base) / "frame2x-app" if base else Path.home() / "frame2x-app"
    if sys.platform == "darwin":  # pragma: no cover
        return Path.home() / "Library" / "Application Support" / "frame2x-app"
    base = os.environ.get("XDG_DATA_HOME")
    return Path(base) / "frame2x-app" if base else Path.home() / ".local" / "share" / "frame2x-app"


def settings_path() -> Path:
    """Path of the user settings file; FRAME2X_SETTINGS may override it."""
    override = os.environ.get("FRAME2X_SETTINGS")
    if override:
        return Path(override).expanduser()
    return user_data_root() / SETTINGS_FILENAME


def logs_dir() -> Path:
    """Directory for application logs; FRAME2X_LOG_DIR may override it."""
    override = os.environ.get("FRAME2X_LOG_DIR")
    root = Path(override).expanduser() if override else user_data_root() / LOGS_DIRNAME
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def i18n_cache_dir() -> Path:
    """Directory for compiled translations; FRAME2X_I18N_DIR may override it."""
    override = os.environ.get("FRAME2X_I18N_DIR")
    root = Path(override).expanduser() if override else user_data_root() / I18N_DIRNAME
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def ensure_workspace(root: str | Path) -> Path:
    """Resolve a workspace root and create its standard subdirectories."""
    path = Path(root).expanduser().resolve()
    for name in ("runs", "cache", "outputs", "tmp"):
        (path / name).mkdir(parents=True, exist_ok=True)
    return path


def default_workspace_root() -> Path:
    """Platform default workspace root, without creating it."""
    override = os.environ.get("FRAME2X_WORKSPACE")
    root = Path(override).expanduser() if override else user_data_root()
    return root.resolve()


def default_workspace() -> Path:
    """Root for run directories and default outputs."""
    return ensure_workspace(default_workspace_root())
