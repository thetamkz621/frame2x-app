"""Dark theme shared by the editor widgets."""

from __future__ import annotations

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
QMainWindow, QDialog { background: #1b1c1f; }
QWidget { color: #e6e7e9; font-size: 13px; }
QMenuBar { background: #202226; padding: 2px; }
QMenuBar::item { padding: 6px 10px; background: transparent; border-radius: 4px; }
QMenuBar::item:selected { background: #2d3035; }
QMenu { background: #202226; border: 1px solid #34373c; padding: 4px; }
QMenu::item { padding: 6px 28px 6px 20px; border-radius: 4px; }
QMenu::item:selected { background: #3a4652; }
QMenu::separator { height: 1px; background: #2f3237; margin: 4px 8px; }
QToolBar { background: #202226; border: none; border-bottom: 1px solid #2e3035; padding: 4px; spacing: 4px; }
QToolBar::separator { width: 1px; background: #33363b; margin: 4px 6px; }
QToolButton { padding: 5px 10px; border-radius: 4px; background: transparent; }
QToolButton:hover { background: #2d3035; }
QToolButton:pressed { background: #363a40; }
QToolButton:disabled { color: #6b7078; }
QPlainTextEdit { background: #161719; color: #cfd3d8; border: 1px solid #2b2e33; font-family: "JetBrains Mono", "Cascadia Mono", monospace; font-size: 12px; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background: #1e2023; border: 1px solid #34373c; border-radius: 3px; padding: 3px 5px;
    selection-background-color: #4a5a6a;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus { border-color: #5b7f9f; }
QComboBox QAbstractItemView { background: #1e2023; selection-background-color: #3a4a5a; }
QSpinBox::up-button, QDoubleSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::down-button { width: 14px; background: #2a2d31; }
QCheckBox { spacing: 6px; }
QPushButton { background: #2c3036; border: 1px solid #3a3e44; border-radius: 4px; padding: 5px 10px; }
QPushButton:hover { background: #363b42; }
QStatusBar { background: #202226; border-top: 1px solid #2e3035; }
QStatusBar::item { border: none; }
QProgressBar { background: #26282c; border: 1px solid #34373c; border-radius: 3px; text-align: center; }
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
