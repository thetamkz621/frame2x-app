"""Dark theme shared by the editor widgets."""

from __future__ import annotations

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

BACKGROUND = "#1b1c1f"
GRID_MINOR = "#232529"
GRID_MAJOR = "#2b2e33"
PANEL = "#202226"
NODE_BODY = "#26282c"
NODE_BORDER = "#3a3d42"
NODE_SELECTED = "#d8a657"
TEXT = "#e6e7e9"
TEXT_MUTED = "#9aa1a9"
INFO_BG = "#1d2025"
INFO_BORDER = "#30353c"
ERROR = "#e06c75"

FIELD_BG = "#1e2023"
FIELD_BORDER = "#34373c"
SELECTION_BG = "#3a4a5a"
SELECTION_TEXT = "#ffffff"
DISABLED_TEXT = "#6b7078"

VIDEO_COLOR = "#c58bd8"
FRAME_COLOR = "#5fc4b4"
AUDIO_COLOR = "#e5c07b"
PORT_COLORS = {"video": VIDEO_COLOR, "frame_sequence": FRAME_COLOR, "audio": AUDIO_COLOR}

STATUS_COLORS = {
    "idle": "#6b7280",
    "queued": "#5b8bd0",
    "running": "#e0a34a",
    "succeeded": "#57b37a",
    "failed": "#d9534f",
    "cancelled": "#8a8f98",
    "blocked": "#a05a5a",
    "stale": "#c9a227",
}

STYLESHEET = """
QMainWindow, QDialog, QMessageBox { background: #1b1c1f; }
QWidget { color: #e6e7e9; font-size: 13px; }
QWidget:disabled { color: #6b7078; }
QMenuBar { background: #202226; padding: 2px; }
QMenuBar::item { padding: 6px 10px; background: transparent; border-radius: 4px; }
QMenuBar::item:selected { background: #2d3035; }
QMenu { background: #202226; border: 1px solid #34373c; padding: 4px; }
QMenu::item { padding: 6px 28px 6px 20px; border-radius: 4px; color: #e6e7e9; }
QMenu::item:selected { background: #3a4a5a; color: #ffffff; }
QMenu::item:disabled { color: #6b7078; }
QMenu::separator { height: 1px; background: #2f3237; margin: 4px 8px; }
QToolBar { background: #202226; border: none; border-bottom: 1px solid #2e3035; padding: 4px; spacing: 4px; }
QToolBar::separator { width: 1px; background: #33363b; margin: 4px 6px; }
QToolButton { padding: 5px 10px; border-radius: 4px; background: transparent; color: #e6e7e9; }
QToolButton:hover { background: #2d3035; }
QToolButton:pressed { background: #363a40; }
QToolButton:disabled { color: #6b7078; }
QPlainTextEdit { background: #161719; color: #cfd3d8; border: 1px solid #2b2e33; font-family: "JetBrains Mono", "Cascadia Mono", monospace; font-size: 12px; }
/* Spin boxes are deliberately left to the Fusion style: a border/background
   rule on QSpinBox makes its step arrows disappear inside QGraphicsProxyWidget. */
QLineEdit, QComboBox {
    background: #1e2023; color: #e6e7e9; border: 1px solid #34373c; border-radius: 3px;
    padding: 3px 5px; selection-background-color: #3a4a5a; selection-color: #ffffff;
}
QLineEdit:disabled, QComboBox:disabled { color: #6b7078; background: #202226; }
QLineEdit:focus, QComboBox:focus { border-color: #5b7f9f; }
QComboBox QAbstractItemView {
    background: #1e2023; color: #e6e7e9; border: 1px solid #34373c; outline: 0;
    selection-background-color: #3a4a5a; selection-color: #ffffff;
}
QComboBox QAbstractItemView::item { min-height: 22px; padding: 2px 6px; color: #e6e7e9; }
QComboBox QAbstractItemView::item:selected { background: #3a4a5a; color: #ffffff; }
QAbstractItemView {
    background: #1e2023; color: #e6e7e9; border: 1px solid #2b2e33;
    selection-background-color: #3a4a5a; selection-color: #ffffff;
    alternate-background-color: #232529;
}
QAbstractItemView::item { padding: 2px 4px; }
QAbstractItemView::item:selected { background: #3a4a5a; color: #ffffff; }
QHeaderView::section {
    background: #26282c; color: #cfd3d8; border: 0; border-right: 1px solid #34373c;
    border-bottom: 1px solid #34373c; padding: 4px 6px;
}
QCheckBox { spacing: 6px; color: #e6e7e9; }
QPushButton { background: #2c3036; border: 1px solid #3a3e44; border-radius: 4px; padding: 5px 10px; color: #e6e7e9; }
QPushButton:hover { background: #363b42; }
QPushButton:pressed { background: #3f454d; }
QPushButton:disabled { color: #6b7078; background: #26282c; border-color: #34373c; }
QPushButton#pathBrowse { padding: 0; font-size: 15px; }
QStatusBar { background: #202226; border-top: 1px solid #2e3035; }
QStatusBar::item { border: none; }
QProgressBar { background: #26282c; border: 1px solid #34373c; border-radius: 3px; text-align: center; color: #e6e7e9; }
QProgressBar::chunk { background: #4f9a78; border-radius: 2px; }
QDockWidget { color: #cfd3d8; }
QDockWidget::title { background: #202226; padding: 6px; }
QLabel { background: transparent; }
QScrollBar:vertical { background: #1b1c1f; width: 12px; margin: 0; }
QScrollBar::handle:vertical { background: #3a3e44; min-height: 24px; border-radius: 6px; }
QScrollBar:horizontal { background: #1b1c1f; height: 12px; margin: 0; }
QScrollBar::handle:horizontal { background: #3a3e44; min-width: 24px; border-radius: 6px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QToolTip { background: #2b2f35; color: #e6e7e9; border: 1px solid #3a3e44; padding: 4px; }
"""


def dark_palette() -> QPalette:
    """Return a palette that keeps widget-drawn parts dark.

    A style sheet alone does not cover everything: the Fusion style still
    draws arrows, check indicators, item-view backgrounds and drop-down
    popups from the palette.  The default palette is light, which showed up
    as dark text in fields and light combo popups.
    """

    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(BACKGROUND))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Base, QColor(FIELD_BG))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#232529"))
    palette.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Button, QColor("#2c3036"))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.BrightText, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor("#2b2f35"))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(SELECTION_BG))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(SELECTION_TEXT))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(TEXT_MUTED))
    palette.setColor(QPalette.ColorRole.Link, QColor("#6fa8dc"))
    # Fusion uses these for frames and bevels; the defaults are light grays
    # that would outline spin boxes and view frames in near-white.
    palette.setColor(QPalette.ColorRole.Light, QColor("#3d4147"))
    palette.setColor(QPalette.ColorRole.Midlight, QColor("#34373c"))
    palette.setColor(QPalette.ColorRole.Mid, QColor("#2b2e33"))
    palette.setColor(QPalette.ColorRole.Dark, QColor("#161719"))
    palette.setColor(QPalette.ColorRole.Shadow, QColor("#101113"))

    disabled = QPalette.ColorGroup.Disabled
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        palette.setColor(disabled, role, QColor(DISABLED_TEXT))
    palette.setColor(disabled, QPalette.ColorRole.Base, QColor(PANEL))
    palette.setColor(disabled, QPalette.ColorRole.Button, QColor("#26282c"))
    palette.setColor(disabled, QPalette.ColorRole.Highlight, QColor("#33373c"))
    palette.setColor(disabled, QPalette.ColorRole.HighlightedText, QColor("#8a8f98"))
    return palette


def apply(app: QApplication) -> None:
    """Apply the dark palette and style sheet to the whole application."""

    app.setStyle("Fusion")
    app.setPalette(dark_palette())
    app.setStyleSheet(STYLESHEET)
