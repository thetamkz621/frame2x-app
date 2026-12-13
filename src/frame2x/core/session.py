"""A lightweight marker for detecting an unclean application shutdown.

The marker lives inside the workspace because it describes that workspace. It
is written on startup and removed on a clean exit; a leftover file means the
previous process did not shut down normally.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .. import __version__

SESSION_FORMAT = "frame2x.session"
SESSION_VERSION = 2
SESSION_DIRNAME = "state"
SESSION_FILENAME = "session.json"


@dataclass(frozen=True)
class SessionInfo:
    pid: int
    started_at: float
    version: str
    workspace: str
    session_id: str = ""


class SessionStore:
    """Reads and writes <workspace>/state/session.json."""

    def __init__(self, workspace: str | Path) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.path = self.workspace / SESSION_DIRNAME / SESSION_FILENAME
        self._session_id = ""

    @property
    def session_id(self) -> str:
        return self._session_id

    def start(self) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._session_id = uuid.uuid4().hex
        payload = {
            "format": SESSION_FORMAT,
            "version": SESSION_VERSION,
            "pid": os.getpid(),
            "started_at": time.time(),
            "app_version": __version__,
            "workspace": str(self.workspace),
            "session_id": self._session_id,
        }
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary, self.path)
        finally:
            try:
                temporary.unlink()
            except OSError:
                pass
        return self.path

    def finish(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass

    def read(self) -> SessionInfo | None:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        if payload.get("format") != SESSION_FORMAT:
            return None
        try:
            version = int(payload.get("version", SESSION_VERSION))
            pid = int(payload.get("pid", 0))
            started_at = float(payload.get("started_at", 0.0) or 0.0)
        except (TypeError, ValueError):
            return None
        if version not in {1, SESSION_VERSION} or pid <= 0:
            return None
        return SessionInfo(
            pid=pid,
            started_at=started_at,
            version=str(payload.get("app_version", "")),
            workspace=str(payload.get("workspace", "")),
            session_id=str(payload.get("session_id", "")),
        )
