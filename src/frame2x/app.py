"""GUI entry point."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from . import __version__, nodes  # noqa: F401  (registers built-in nodes)
from .gui.main_window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("frame2x")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("frame2x")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
