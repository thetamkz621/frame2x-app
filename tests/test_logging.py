"""Application logging and crash report files."""

from __future__ import annotations

import faulthandler
import sys
from pathlib import Path

import pytest

from frame2x import tools
from frame2x.core.logging import (
    LOGGER,
    log_environment,
    native_log_path,
    report_crash,
    reset_logging,
    set_crash_callback,
    setup_logging,
)


@pytest.fixture(autouse=True)
def clean_logging():
    reset_logging()
    yield
    set_crash_callback(None)
    reset_logging()


def _flush():
    for handler in LOGGER.handlers:
        handler.flush()


def test_setup_logging_writes_rotating_log(tmp_path, monkeypatch):
    monkeypatch.setenv("FRAME2X_LOG_DIR", str(tmp_path / "logs"))
    path = setup_logging()

    assert path is not None
    native = native_log_path()
    assert native is not None
    assert native.exists()
    assert faulthandler.is_enabled()
    LOGGER.info("hello from the test")
    _flush()

    text = path.read_text(encoding="utf-8")
    assert "frame2x-app" in text
    assert "hello from the test" in text

    reset_logging()
    assert not native.exists()
    assert not faulthandler.is_enabled()


def test_report_crash_writes_traceback_and_notifies(tmp_path, monkeypatch):
    monkeypatch.setenv("FRAME2X_LOG_DIR", str(tmp_path / "logs"))
    setup_logging()
    calls: list[Path] = []
    set_crash_callback(calls.append)

    try:
        raise RuntimeError("boom")
    except RuntimeError:
        path = report_crash(*sys.exc_info(), source="test")

    assert path is not None
    assert path.name.startswith("crash-")
    text = path.read_text(encoding="utf-8")
    assert "RuntimeError: boom" in text
    assert "source: test" in text
    assert calls == [path]


def test_report_crash_is_emitted_only_once(tmp_path, monkeypatch):
    monkeypatch.setenv("FRAME2X_LOG_DIR", str(tmp_path / "logs"))
    setup_logging()
    calls: list[Path] = []
    set_crash_callback(calls.append)

    paths = []
    for message in ("first", "second"):
        try:
            raise RuntimeError(message)
        except RuntimeError:
            paths.append(report_crash(*sys.exc_info(), source="test"))

    assert paths[0] is not None
    assert paths[1] == paths[0]
    assert calls == [paths[0]]
    assert len(list((tmp_path / "logs").glob("crash-*.log"))) == 1


def test_report_crash_notifies_when_report_cannot_be_written(tmp_path, monkeypatch):
    monkeypatch.setenv("FRAME2X_LOG_DIR", str(tmp_path / "logs"))
    setup_logging()
    calls: list[Path | None] = []
    set_crash_callback(calls.append)
    monkeypatch.setattr(
        "frame2x.core.logging._crash_path",
        lambda: tmp_path / "missing" / "crash.log",
    )

    try:
        raise RuntimeError("unwritable")
    except RuntimeError:
        path = report_crash(*sys.exc_info(), source="test")

    assert path is None
    assert calls == [None]


def test_log_environment_writes_tool_status(tmp_path, monkeypatch):
    monkeypatch.setenv("FRAME2X_LOG_DIR", str(tmp_path / "logs"))
    path = setup_logging()
    report = tools.EnvironmentReport(
        settings_path=tmp_path / "settings.json",
        settings_error="",
        tools=(
            tools.ToolStatus(
                key="ffmpeg",
                label="FFmpeg",
                path=Path("/opt/ffmpeg"),
                source="settings",
            ),
        ),
    )

    log_environment(tmp_path / "workspace", report)
    _flush()

    assert path is not None
    text = path.read_text(encoding="utf-8")
    assert "workspace=" in text
    assert "tool=ffmpeg" in text
    assert "source=settings" in text


def test_setup_logging_replaces_handler(tmp_path, monkeypatch):
    monkeypatch.setenv("FRAME2X_LOG_DIR", str(tmp_path / "logs-first"))
    first = setup_logging()
    assert first is not None
    LOGGER.info("first")
    _flush()

    monkeypatch.setenv("FRAME2X_LOG_DIR", str(tmp_path / "logs-second"))
    second = setup_logging()
    assert second is not None
    assert second.parent.name == "logs-second"

    # Replacing the handler must release the old file even on Windows.
    first.unlink()
    LOGGER.info("second")
    _flush()
    assert "second" in second.read_text(encoding="utf-8")
    assert sum(1 for _handler in LOGGER.handlers if getattr(_handler, "baseFilename", "")) == 1
