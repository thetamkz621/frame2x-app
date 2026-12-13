"""GUI entry point."""

from __future__ import annotations

import ctypes
import os
import sys

from .vulkan import PROBE_FLAG

_WINDOWS_APP_ID = "frame2x.frame2x-app"


def _detach_gui_stdio() -> None:
    """Disconnect the GUI process from inherited terminal streams.

    Hardware probes and Qt diagnostics are handled by the application log and
    captured subprocess pipes. Keeping terminal descriptors would let a
    background launch receive SIGTTOU/SIGTTIN as soon as a dependency writes
    to the controlling TTY.
    """
    try:
        devnull = os.open(os.devnull, os.O_RDWR)
    except OSError:
        return
    try:
        for descriptor in (0, 1, 2):
            try:
                os.dup2(devnull, descriptor)
            except OSError:
                continue
    finally:
        try:
            os.close(devnull)
        except OSError:
            pass


def _set_windows_app_id() -> None:
    """Ensure Windows taskbar groups and pins the app under its own identity."""
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(_WINDOWS_APP_ID)
    except (AttributeError, OSError):
        pass


def main(argv: list[str] | None = None) -> int:
    raw_args = sys.argv[1:] if argv is None else argv
    if PROBE_FLAG in raw_args:
        from .vulkan import _main as probe_vulkan_main

        return probe_vulkan_main()

    _detach_gui_stdio()

    from pathlib import Path

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from . import __version__, nodes  # noqa: F401  (registers built-in nodes)
    from .core.logging import LOGGER, install_excepthooks, reset_logging, setup_logging
    from .core.plugins import load_configured_plugins
    from .core.settings import load_quiet
    from .gui import theme
    from .gui.main_window import MainWindow
    from .gui.qt_logging import install_qt_message_handler
    from .gui.translations import install_translator

    setup_logging()
    install_excepthooks()
    plugin_report = load_configured_plugins()
    for problem in plugin_report.errors:
        LOGGER.warning("plugin: %s", problem)
    _set_windows_app_id()
    # The custom dark theme cannot style native file dialogs, so use Qt's own
    # dialog implementation everywhere instead of mixing light and dark windows.
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, True)
    qt_argv = sys.argv if argv is None else [sys.argv[0], *argv]
    app = QApplication(qt_argv)
    install_qt_message_handler()
    install_translator(app, load_quiet().ui.language)
    theme.apply(app, theme.saved_mode())
    app.setApplicationName("frame2x-app")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("frame2x")
    icon_path = Path(__file__).resolve().parent / "gui" / "assets" / "frame2x.png"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))
    window = MainWindow()
    window.show()
    code = app.exec()
    LOGGER.info("frame2x-app exiting with %s", code)
    reset_logging()
    return code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
