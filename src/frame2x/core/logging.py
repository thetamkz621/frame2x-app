"""Application log files and crash reports.

Logs live outside the workspace so changing or cleaning a workspace does not
remove diagnostics. A crash report is written next to the normal log and the
GUI can install a callback to show its location.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import platform
import sys
import threading
import traceback
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import __version__
from ..paths import logs_dir
from .i18n import tr

LOGGER_NAME = "frame2x"
LOGGER = logging.getLogger(LOGGER_NAME)
LOG_FILENAME = "frame2x.log"
MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 5

_HANDLER: logging.Handler | None = None
_CRASH_CALLBACK: Callable[[Path], None] | None = None
_HOOKS_INSTALLED = False
_CONTEXT: dict[str, str] = {}


def setup_logging(level: int = logging.INFO) -> Path | None:
    """Configure the rotating file logger; return its path if writable."""
    global _HANDLER
    LOGGER.setLevel(level)
    LOGGER.propagate = False
    try:
        directory = logs_dir()
        path = directory / LOG_FILENAME
        handler = logging.handlers.RotatingFileHandler(
            path,
            maxBytes=MAX_BYTES,
            backupCount=BACKUP_COUNT,
            encoding="utf-8",
        )
    except OSError as exc:
        if _HANDLER is None:
            LOGGER.addHandler(logging.NullHandler())
        LOGGER.error("%s", tr("无法打开日志文件: {}", exc))
        return None

    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
    )
    if _HANDLER is not None:
        LOGGER.removeHandler(_HANDLER)
        try:
            _HANDLER.close()
        except OSError:
            pass
    LOGGER.addHandler(handler)
    _HANDLER = handler
    LOGGER.info(
        "frame2x-app %s starting; python=%s platform=%s frozen=%s",
        __version__,
        sys.version.split()[0],
        platform.platform(),
        bool(getattr(sys, "frozen", False)),
    )
    return path


def reset_logging() -> None:
    """Remove the configured file handler; used by tests and shutdown."""
    global _HANDLER
    if _HANDLER is None:
        return
    LOGGER.removeHandler(_HANDLER)
    try:
        _HANDLER.close()
    except OSError:
        pass
    _HANDLER = None


def set_context(**values: Any) -> None:
    """Attach values such as workspace or run id to subsequent crash reports."""
    for key, value in values.items():
        _CONTEXT[str(key)] = str(value)


def set_crash_callback(callback: Callable[[Path], None] | None) -> None:
    global _CRASH_CALLBACK
    _CRASH_CALLBACK = callback


def log_environment(workspace: str | Path, report: Any | None = None) -> None:
    """Write the resolved settings, tools and models to the log."""
    if report is None:
        from .. import tools

        report = tools.check_environment()
    LOGGER.info("workspace=%s settings=%s", workspace, report.settings_path)
    if report.settings_error:
        LOGGER.error("settings error: %s", report.settings_error)
    for status in report.tools:
        LOGGER.info(
            "tool=%s ok=%s path=%s source=%s models=%d error=%s",
            status.key,
            status.ok,
            status.path or "-",
            status.source,
            len(status.models),
            status.error or "-",
        )


def _crash_path() -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return logs_dir() / f"crash-{stamp}-{os.getpid()}.log"


def report_crash(
    exc_type: type[BaseException],
    exc_value: BaseException,
    exc_tb: Any,
    *,
    source: str = "main",
) -> Path | None:
    """Write a crash report and notify the registered GUI callback."""
    lines = [
        "frame2x-app crash report",
        f"time: {datetime.now().isoformat(timespec='seconds')}",
        f"version: {__version__}",
        f"python: {sys.version.split()[0]}",
        f"platform: {platform.platform()}",
        f"frozen: {bool(getattr(sys, 'frozen', False))}",
        f"source: {source}",
        f"cwd: {Path.cwd()}",
    ]
    for key, value in _CONTEXT.items():
        lines.append(f"{key}: {value}")
    lines.append("")
    lines.append("".join(traceback.format_exception(exc_type, exc_value, exc_tb)))
    text = "\n".join(lines)

    try:
        path = _crash_path()
        path.write_text(text, encoding="utf-8")
    except OSError:
        LOGGER.exception("%s", tr("无法写入崩溃报告"))
        return None

    LOGGER.critical("unhandled exception from %s", source, exc_info=(exc_type, exc_value, exc_tb))
    if _CRASH_CALLBACK is not None:
        try:
            _CRASH_CALLBACK(path)
        except Exception:
            LOGGER.exception("%s", tr("崩溃回调失败"))
    return path


def install_excepthooks() -> None:
    """Report uncaught main-thread and worker-thread exceptions once."""
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return
    original_sys_hook = sys.excepthook
    original_thread_hook = threading.excepthook

    def system_hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            original_sys_hook(exc_type, exc_value, exc_tb)
            return
        report_crash(exc_type, exc_value, exc_tb, source="main")
        original_sys_hook(exc_type, exc_value, exc_tb)

    def thread_hook(args):
        if args.exc_type is SystemExit:
            return
        thread_name = getattr(args.thread, "name", "thread")
        report_crash(
            args.exc_type,
            args.exc_value,
            args.exc_traceback,
            source=f"thread:{thread_name}",
        )
        original_thread_hook(args)

    sys.excepthook = system_hook
    threading.excepthook = thread_hook
    _HOOKS_INSTALLED = True
