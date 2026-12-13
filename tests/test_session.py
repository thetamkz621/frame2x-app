"""Session marker used to detect an unclean shutdown."""

from __future__ import annotations

import json
import os

from frame2x.core.session import SESSION_FORMAT, SESSION_VERSION, SessionStore


def test_start_read_and_finish(tmp_path):
    store = SessionStore(tmp_path)
    assert store.read() is None

    path = store.start()
    info = store.read()

    assert path == tmp_path / "state" / "session.json"
    assert info is not None
    assert info.pid == os.getpid()
    assert info.workspace == str(tmp_path.resolve())
    assert info.session_id
    assert info.session_id == store.session_id

    store.finish()
    assert not path.exists()
    assert store.read() is None


def test_invalid_session_marker_is_ignored(tmp_path):
    path = tmp_path / "state" / "session.json"
    path.parent.mkdir(parents=True)
    path.write_text("{", encoding="utf-8")

    assert SessionStore(tmp_path).read() is None


def test_newer_session_version_is_ignored(tmp_path):
    path = tmp_path / "state" / "session.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "format": SESSION_FORMAT,
                "version": SESSION_VERSION + 1,
                "pid": 123,
            }
        ),
        encoding="utf-8",
    )

    assert SessionStore(tmp_path).read() is None
