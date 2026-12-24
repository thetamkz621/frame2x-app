"""Application log files and crash reports.

Logs live outside the workspace so changing or cleaning a workspace does not
remove diagnostics. Python crash reports and native fault traces are written
next to the normal log and the GUI can show their directory.
"""

from __future__ import annotations

import atexit
import faulthandler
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
NATIVE_CRASH_PREFIX = "native-crash"
MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 5

_HANDLER: logging.Handler | None = None
_NATIVE_FILE: Any | None = None
_NATIVE_PATH: Path | None = None
_CRASH_CALLBACK: Callable[[Path | None], None] | None = None
_CRASH_LOCK = threading.Lock()
_CRASH_REPORTED = False
_LAST_CRASH_PATH: Path | None = None
_HOOKS_INSTALLED = False
_ATEXIT_REGISTERED = False
_CONTEXT: dict[str, str] = {}


def setup_logging(level: int = logging.INFO) -> Path | None:
    """Configure the rotating file logger; return its path if writable."""
    global _ATEXIT_REGISTERED, _HANDLER, _NATIVE_FILE, _NATIVE_PATH
    _reset_crash_state()
    if not _ATEXIT_REGISTERED:
        atexit.register(reset_logging)
        _ATEXIT_REGISTERED = True
    _reset_native_handler()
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
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    native_path = directory / f"{NATIVE_CRASH_PREFIX}-{stamp}-{os.getpid()}.log"
    native_file = None
    try:
        native_file = native_path.open("w", encoding="utf-8")
        faulthandler.enable(file=native_file, all_threads=True)
    except (OSError, RuntimeError) as exc:
        if native_file is not None:
            try:
                native_file.close()
            except OSError:
                pass
        try:
            native_path.unlink()
        except OSError:
            pass
        LOGGER.error("%s", tr("无法启用原生崩溃日志: {}", exc))
    else:
        _NATIVE_FILE = native_file
        _NATIVE_PATH = native_path
    LOGGER.info(
        "frame2x-app %s starting; python=%s platform=%s frozen=%s",
        __version__,
        sys.version.split()[0],
        platform.platform(),
        bool(getattr(sys, "frozen", False)),
    )
    if _NATIVE_PATH is not None:
        LOGGER.info("native fault log=%s", _NATIVE_PATH)
    return path


def reset_logging() -> None:
    """Remove the configured file handler; used by tests and shutdown."""
    global _HANDLER
    if _HANDLER is not None:
        LOGGER.removeHandler(_HANDLER)
        try:
            _HANDLER.close()
        except OSError:
            pass
        _HANDLER = None
    _reset_native_handler()


def _reset_native_handler() -> None:
    global _NATIVE_FILE, _NATIVE_PATH
    faulthandler.disable()
    if _NATIVE_FILE is not None:
        try:
            _NATIVE_FILE.close()
        except OSError:
            pass
        _NATIVE_FILE = None
    if _NATIVE_PATH is not None:
        try:
            if _NATIVE_PATH.stat().st_size == 0:
                _NATIVE_PATH.unlink()
        except OSError:
            pass
        _NATIVE_PATH = None


def native_log_path() -> Path | None:
    """Return the current process's native fault log, if enabled."""
    return _NATIVE_PATH


def set_context(**values: Any) -> None:
    """Attach values such as workspace or run id to subsequent crash reports."""
    for key, value in values.items():
        _CONTEXT[str(key)] = str(value)


def set_crash_callback(callback: Callable[[Path | None], None] | None) -> None:
    global _CRASH_CALLBACK
    _CRASH_CALLBACK = callback


def _reset_crash_state() -> None:
    global _CRASH_REPORTED, _LAST_CRASH_PATH
    with _CRASH_LOCK:
        _CRASH_REPORTED = False
        _LAST_CRASH_PATH = None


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
    """Write one crash report per process and notify the GUI callback."""
    global _CRASH_REPORTED, _LAST_CRASH_PATH
    with _CRASH_LOCK:
        if _CRASH_REPORTED:
            return _LAST_CRASH_PATH
        _CRASH_REPORTED = True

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

    LOGGER.critical("unhandled exception from %s", source, exc_info=(exc_type, exc_value, exc_tb))
    try:
        path = _crash_path()
        path.write_text(text, encoding="utf-8")
    except OSError:
        LOGGER.exception("%s", tr("无法写入崩溃报告"))
        path = None
    with _CRASH_LOCK:
        _LAST_CRASH_PATH = path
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
