"""GUI entry point."""

from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from . import __version__, nodes  # noqa: F401  (registers built-in nodes)
from .gui import theme
from .gui.main_window import MainWindow


def main() -> int:
    # The custom dark theme cannot style native file dialogs, so use Qt's own
    # dialog implementation everywhere instead of mixing light and dark windows.
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, True)
    app = QApplication(sys.argv)
    theme.apply(app, theme.saved_mode())
    app.setApplicationName("frame2x-app")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("frame2x")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
