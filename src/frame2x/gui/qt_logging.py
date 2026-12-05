"""Bridge Qt's message stream into the application logger."""

from __future__ import annotations

import logging

from PySide6.QtCore import QtMsgType, qInstallMessageHandler

from ..core.logging import LOGGER

_LEVELS = {
    QtMsgType.QtDebugMsg: logging.DEBUG,
    QtMsgType.QtInfoMsg: logging.INFO,
    QtMsgType.QtWarningMsg: logging.WARNING,
    QtMsgType.QtCriticalMsg: logging.ERROR,
    QtMsgType.QtFatalMsg: logging.CRITICAL,
}


def install_qt_message_handler() -> None:
    """Route Qt warnings and errors to the frame2x log file."""

    def handler(mode, context, message) -> None:
        level = _LEVELS.get(mode, logging.INFO)
        location = ""
        if context is not None and context.file:
            location = f" ({context.file}:{context.line})"
        LOGGER.log(level, "Qt: %s%s", message, location)

    qInstallMessageHandler(handler)
