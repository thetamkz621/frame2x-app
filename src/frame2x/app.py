"""GUI entry point."""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from . import __version__, nodes  # noqa: F401  (registers built-in nodes)
from .core.logging import LOGGER, install_excepthooks, setup_logging
from .core.settings import load_quiet
from .gui import theme
from .gui.main_window import MainWindow
from .gui.qt_logging import install_qt_message_handler
from .gui.translations import install_translator


def main() -> int:
    setup_logging()
    install_excepthooks()
    # The custom dark theme cannot style native file dialogs, so use Qt's own
    # dialog implementation everywhere instead of mixing light and dark windows.
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, True)
    app = QApplication(sys.argv)
    install_qt_message_handler()
    install_translator(app, load_quiet().ui.language)
    theme.apply(app, theme.saved_mode())
    app.setApplicationName("frame2x-app")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("frame2x")
    window = MainWindow()
    window.show()
    code = app.exec()
    LOGGER.info("frame2x-app exiting with %s", code)
    return code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
