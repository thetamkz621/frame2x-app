"""Dark and light themes shared by the editor widgets."""

from __future__ import annotations

import sys

from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

from ..core.settings import Settings, SettingsError, SettingsStore

MODES = ("dark", "light")
DEFAULT_MODE = "dark"
MODE_LABELS = {"dark": "深色", "light": "浅色"}

_SETTINGS_ORG = "frame2x"
_SETTINGS_APP = "frame2x"
_SETTINGS_KEY = "appearance/mode"

_THEMES: dict[str, dict] = {
    "dark": {
        "colors": {
            "background": "#1b1c1f",
            "grid_minor": "#232529",
            "grid_major": "#2b2e33",
            "panel": "#202226",
            "surface": "#202226",
            "surface_hover": "#2d3035",
            "surface_pressed": "#363a40",
            "node_body": "#26282c",
            "node_border": "#3a3d42",
            "node_selected": "#d8a657",
            "text": "#e6e7e9",
            "text_muted": "#9aa1a9",
            "text_soft": "#cfd3d8",
            "info_bg": "#1d2025",
            "info_border": "#30353c",
            "error": "#e06c75",
            "success": "#57b37a",
            "warning": "#e0a34a",
            "border": "#34373c",
            "field_bg": "#1e2023",
            "field_border": "#34373c",
            "selection_bg": "#3a4a5a",
            "selection_text": "#ffffff",
            "disabled_text": "#6b7078",
            "focus_border": "#5b7f9f",
            "button_bg": "#2c3036",
            "button_border": "#3a3e44",
            "button_hover": "#363b42",
            "button_pressed": "#3f454d",
            "log_bg": "#161719",
            "log_text": "#cfd3d8",
            "alternate_base": "#232529",
            "header_bg": "#26282c",
            "scroll_handle": "#3a3e44",
            "tooltip_bg": "#2b2f35",
            "tooltip_border": "#3a3e44",
            "progress_bg": "#26282c",
            "progress_track": "#3a3e44",
            "progress_chunk": "#4f9a78",
            "header_text": "#f4f4f5",
            "port_ring": "#101113",
            "port_label": "#b9c0c7",
            "light": "#3d4147",
            "midlight": "#34373c",
            "mid": "#2b2e33",
            "dark": "#161719",
            "shadow": "#101113",
        },
        "ports": {
            "video": "#c58bd8",
            "frame_sequence": "#5fc4b4",
            "image_set": "#d19a66",
            "audio": "#e5c07b",
            "any": "#9aa1a9",
        },
        "status": {
            "idle": "#6b7280",
            "queued": "#5b8bd0",
            "running": "#e0a34a",
            "cancelling": "#c19a54",
            "skipped": "#7f8792",
            "succeeded": "#57b37a",
            "cached": "#5fa8a0",
            "replayed": "#8a78c2",
            "failed": "#d9534f",
            "cancelled": "#8a8f98",
            "blocked": "#a05a5a",
            "stale": "#c9a227",
            "missing": "#a33f3f",
        },
    },
    "light": {
        "colors": {
            "background": "#f2f3f5",
            "grid_minor": "#e8ebef",
            "grid_major": "#dbe0e6",
            "panel": "#eceef2",
            "surface": "#eceef2",
            "surface_hover": "#e0e4e9",
            "surface_pressed": "#d4d9e0",
            "node_body": "#ffffff",
            "node_border": "#c6cbd3",
            "node_selected": "#b45309",
            "text": "#1f2328",
            "text_muted": "#5f6670",
            "text_soft": "#3b4149",
            "info_bg": "#f7f8fa",
            "info_border": "#d3d8df",
            "error": "#c0392b",
            "success": "#2f7d4f",
            "warning": "#b46a00",
            "border": "#d3d8df",
            "field_bg": "#ffffff",
            "field_border": "#c4cad2",
            "selection_bg": "#cfe2f5",
            "selection_text": "#10233a",
            "disabled_text": "#9aa0a6",
            "focus_border": "#4a7fb5",
            "button_bg": "#ffffff",
            "button_border": "#c4cad2",
            "button_hover": "#f0f2f5",
            "button_pressed": "#e4e8ed",
            "log_bg": "#fbfbfc",
            "log_text": "#2b3037",
            "alternate_base": "#f3f5f8",
            "header_bg": "#eceef2",
            "scroll_handle": "#c1c7d0",
            "tooltip_bg": "#ffffff",
            "tooltip_border": "#c4cad2",
            "progress_bg": "#e4e8ed",
            "progress_track": "#d8dce2",
            "progress_chunk": "#3f8f68",
            "header_text": "#ffffff",
            "port_ring": "#7a828c",
            "port_label": "#4a515b",
            "light": "#ffffff",
            "midlight": "#eef1f5",
            "mid": "#d7dce3",
            "dark": "#b3bac4",
            "shadow": "#98a1ac",
        },
        "ports": {
            "video": "#8e44ad",
            "frame_sequence": "#0f8a7a",
            "image_set": "#b45309",
            "audio": "#a86b00",
            "any": "#707780",
        },
        "status": {
            "idle": "#8a919b",
            "queued": "#2f6fb0",
            "running": "#b46a00",
            "cancelling": "#9b7023",
            "skipped": "#68717c",
            "succeeded": "#2f7d4f",
            "cached": "#2b7f78",
            "failed": "#b3382f",
            "cancelled": "#7a828c",
            "blocked": "#96403a",
            "stale": "#a07800",
            "missing": "#8f2f2f",
        },
    },
}

_STYLE_TEMPLATE = """
QMainWindow, QDialog, QMessageBox { background: @background; }
QWidget { color: @text; font-size: 13px; }
QWidget:disabled { color: @disabled_text; }
QMenuBar { background: @surface; padding: 2px; }
QMenuBar::item { padding: 6px 10px; background: transparent; border-radius: 4px; }
QMenuBar::item:selected { background: @surface_hover; }
QMenu { background: @surface; border: 1px solid @border; padding: 4px; }
QMenu::item { padding: 6px 28px 6px 20px; border-radius: 4px; color: @text; }
QMenu::item:selected { background: @selection_bg; color: @selection_text; }
QMenu::item:disabled { color: @disabled_text; }
QMenu::separator { height: 1px; background: @border; margin: 4px 8px; }
QToolBar { background: @surface; border: none; border-bottom: 1px solid @border; padding: 4px; spacing: 4px; }
QToolBar::separator { width: 1px; background: @border; margin: 4px 6px; }
QToolButton { padding: 5px 10px; border-radius: 4px; background: transparent; color: @text; }
QToolButton:hover { background: @surface_hover; }
QToolButton:pressed { background: @surface_pressed; }
QToolButton:disabled { color: @disabled_text; }
QPlainTextEdit, QTextEdit {
    background: @log_bg; color: @log_text; border: 1px solid @border; border-radius: 3px;
    font-size: 12px;
}
/* Spin boxes are deliberately left to the Fusion style: a border/background
   rule on QSpinBox makes its step arrows disappear inside QGraphicsProxyWidget. */
QLineEdit, QComboBox {
    background: @field_bg; color: @text; border: 1px solid @field_border; border-radius: 3px;
    padding: 3px 5px; selection-background-color: @selection_bg; selection-color: @selection_text;
}
QLineEdit:focus, QLineEdit[contextMenuActive="true"],
QComboBox:focus, QComboBox[contextMenuActive="true"],
QPlainTextEdit:focus, QPlainTextEdit[contextMenuActive="true"],
QTextEdit:focus, QTextEdit[contextMenuActive="true"] {
    border-color: @focus_border;
}
QSpinBox[contextMenuActive="true"], QDoubleSpinBox[contextMenuActive="true"] {
    border: 1px solid @focus_border; border-radius: 3px;
}
QLineEdit:disabled, QLineEdit:disabled[contextMenuActive="true"],
QComboBox:disabled, QComboBox:disabled[contextMenuActive="true"],
QPlainTextEdit:disabled, QPlainTextEdit:disabled[contextMenuActive="true"],
QTextEdit:disabled, QTextEdit:disabled[contextMenuActive="true"] {
    color: @disabled_text; background: @panel; border-color: @field_border;
}
QScrollArea#gpuDeviceList {
    background: @field_bg; border: 1px solid @field_border; border-radius: 3px;
}
QScrollArea#gpuDeviceList > QWidget > QWidget { background: transparent; }
QScrollArea#gpuDeviceList QScrollBar:vertical {
    background: @field_bg; width: 10px; margin: 2px 1px 2px 0;
}
QScrollArea#gpuDeviceList QScrollBar::handle:vertical {
    background: @scroll_handle; min-height: 24px; border-radius: 4px;
}
QComboBox QAbstractItemView {
    background: @field_bg; color: @text; border: 1px solid @field_border; outline: 0;
    selection-background-color: @selection_bg; selection-color: @selection_text;
}
QComboBox QAbstractItemView::item { min-height: 22px; padding: 2px 6px; color: @text; }
QComboBox QAbstractItemView::item:selected { background: @selection_bg; color: @selection_text; }
QAbstractItemView#comboBoxPopupView QScrollBar:vertical {
    background: @field_bg; width: 10px; margin: 2px 1px 2px 0;
}
QAbstractItemView#comboBoxPopupView QScrollBar::handle:vertical {
    background: @scroll_handle; min-height: 24px; border-radius: 4px;
}
QAbstractItemView#comboBoxPopupView QScrollBar::add-line:vertical,
QAbstractItemView#comboBoxPopupView QScrollBar::sub-line:vertical { height: 0; }
QAbstractItemView#comboBoxPopupView QScrollBar::add-page:vertical,
QAbstractItemView#comboBoxPopupView QScrollBar::sub-page:vertical { background: transparent; }
QAbstractItemView {
    background: @field_bg; color: @text; border: 1px solid @border;
    selection-background-color: @selection_bg; selection-color: @selection_text;
    alternate-background-color: @alternate_base;
}
QAbstractItemView::item { padding: 2px 4px; }
QAbstractItemView::item:selected { background: @selection_bg; color: @selection_text; }
QHeaderView::section {
    background: @header_bg; color: @text_soft; border: 0; border-right: 1px solid @border;
    border-bottom: 1px solid @border; padding: 4px 6px;
}
QCheckBox { spacing: 6px; color: @text; }
QPushButton { background: @button_bg; border: 1px solid @button_border; border-radius: 4px; padding: 5px 10px; color: @text; }
QPushButton:hover { background: @button_hover; }
QPushButton:pressed { background: @button_pressed; }
QPushButton:disabled { color: @disabled_text; background: @panel; border-color: @border; }
QPushButton#pathBrowse { padding: 0; font-size: 15px; }
QPushButton[iconOnly="true"] { padding: 2px; }
QPushButton[iconOnly="true"]:checked { background: @surface_pressed; border-color: @focus_border; }
QStatusBar { background: @surface; border-top: 1px solid @border; }
QStatusBar::item { border: none; }
QProgressBar { background: @progress_bg; border: 1px solid @border; border-radius: 3px; text-align: center; color: @text; }
QProgressBar::chunk { background: @progress_chunk; border-radius: 2px; }
QDockWidget { color: @text_soft; }
QDockWidget::title { background: @surface; padding: 6px; }
QLabel { background: transparent; }
QLabel#workspaceLabel { color: @text_muted; }
QLabel#canvasBreadcrumb {
    background: @surface; color: @text_muted; border: 1px solid @border;
    border-radius: 4px; padding: 3px 8px;
}
QLabel#hintLabel { color: @text_muted; }
QLabel#hintLabel[state="error"] { color: @error; }
QLabel#runStatus { color: @text_soft; }
QLabel#runStatus[state="success"] { color: @success; }
QLabel#runStatus[state="error"] { color: @error; }
QFrame#toast {
    background: @surface; border: 1px solid @border; border-left: 3px solid @focus_border;
    border-radius: 5px;
}
QFrame#toast[level="success"] { border-left-color: @success; }
QFrame#toast[level="warning"] { border-left-color: @warning; }
QFrame#toast[level="error"] { border-left-color: @error; }
QLabel#toastText { color: @text_soft; }
QLabel#toastText[level="error"] { color: @error; }
QToolButton#toastClose, QToolButton#toastAction {
    background: transparent; border: none; color: @text_muted; padding: 0 4px;
}
QToolButton#toastClose:hover, QToolButton#toastAction:hover { color: @text; }
QToolButton#toastAction { color: @focus_border; }
QScrollBar:vertical { background: @background; width: 12px; margin: 0; }
QScrollBar::handle:vertical { background: @scroll_handle; min-height: 24px; border-radius: 6px; }
QScrollBar:horizontal { background: @background; height: 12px; margin: 0; }
QScrollBar::handle:horizontal { background: @scroll_handle; min-width: 24px; border-radius: 6px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QToolTip { background: @tooltip_bg; color: @text; border: 1px solid @tooltip_border; padding: 4px; }
"""


def editor_font(pixel_size: int = 12) -> QFont:
    """Return the font for plain-text log and command editors.

    Qt on Windows spends several seconds resolving CJK fallbacks for a
    Latin-only fixed-width font, while hard-coding a CJK font risks wrong
    glyph variants on other locales.  Use the locale-appropriate Windows UI
    font (Microsoft YaHei UI on Chinese Windows, for example) and keep the
    native fixed-width font on other platforms.
    """

    app = QApplication.instance()
    if app is None:
        font = QFont()
    elif sys.platform == "win32":
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)
    else:
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    font.setPixelSize(int(pixel_size))
    return font


def _stylesheet(colors: dict) -> str:
    text = _STYLE_TEMPLATE
    for token, value in sorted(
        ((f"@{key}", value) for key, value in colors.items()),
        key=lambda item: len(item[0]),
        reverse=True,
    ):
        text = text.replace(token, value)
    return text


def _palette(theme: dict) -> QPalette:
    colors = theme["colors"]
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(colors["background"]))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(colors["text"]))
    palette.setColor(QPalette.ColorRole.Base, QColor(colors["field_bg"]))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(colors["alternate_base"]))
    palette.setColor(QPalette.ColorRole.Text, QColor(colors["text"]))
    palette.setColor(QPalette.ColorRole.Button, QColor(colors["button_bg"]))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(colors["text"]))
    palette.setColor(QPalette.ColorRole.BrightText, QColor("#ffffff"))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(colors["tooltip_bg"]))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(colors["text"]))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(colors["selection_bg"]))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(colors["selection_text"]))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(colors["text_muted"]))
    palette.setColor(QPalette.ColorRole.Link, QColor(colors["focus_border"]))
    # Fusion uses these for frames and bevels.
    palette.setColor(QPalette.ColorRole.Light, QColor(colors["light"]))
    palette.setColor(QPalette.ColorRole.Midlight, QColor(colors["midlight"]))
    palette.setColor(QPalette.ColorRole.Mid, QColor(colors["mid"]))
    palette.setColor(QPalette.ColorRole.Dark, QColor(colors["dark"]))
    palette.setColor(QPalette.ColorRole.Shadow, QColor(colors["shadow"]))

    disabled = QPalette.ColorGroup.Disabled
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        palette.setColor(disabled, role, QColor(colors["disabled_text"]))
    palette.setColor(disabled, QPalette.ColorRole.Base, QColor(colors["panel"]))
    palette.setColor(disabled, QPalette.ColorRole.Button, QColor(colors["panel"]))
    palette.setColor(disabled, QPalette.ColorRole.Highlight, QColor(colors["border"]))
    palette.setColor(disabled, QPalette.ColorRole.HighlightedText, QColor(colors["text_muted"]))
    return palette


def _install_globals(theme: dict) -> None:
    global PORT_COLORS, STATUS_COLORS
    for key, value in theme["colors"].items():
        globals()[key.upper()] = value
    PORT_COLORS = dict(theme["ports"])
    STATUS_COLORS = dict(theme["status"])


_MODE = DEFAULT_MODE
_install_globals(_THEMES[_MODE])
STYLESHEET = _stylesheet(_THEMES[_MODE]["colors"])


def current_mode() -> str:
    return _MODE


def _save_settings_mode(mode: str) -> None:
    store = SettingsStore()
    try:
        try:
            settings = store.load()
        except SettingsError:
            settings = Settings()
        settings.ui.theme = mode
        store.save(settings)
    except OSError:
        pass


def saved_mode() -> str:
    store = SettingsStore()
    if store.path.exists():
        try:
            settings = store.load()
        except SettingsError:
            settings = None
        if settings is not None and settings.ui.theme in MODES:
            return settings.ui.theme
        value = QSettings(_SETTINGS_ORG, _SETTINGS_APP).value(_SETTINGS_KEY, DEFAULT_MODE)
        return value if value in MODES else DEFAULT_MODE

    value = QSettings(_SETTINGS_ORG, _SETTINGS_APP).value(_SETTINGS_KEY, DEFAULT_MODE)
    if value in MODES:
        _save_settings_mode(value)
        return value
    return DEFAULT_MODE


def save_mode(mode: str) -> None:
    if mode not in MODES:
        return
    _save_settings_mode(mode)
    QSettings(_SETTINGS_ORG, _SETTINGS_APP).setValue(_SETTINGS_KEY, mode)


def apply(app: QApplication, mode: str | None = None) -> None:
    """Apply a palette and style sheet to the whole application."""

    global _MODE, STYLESHEET
    selected = mode if mode in MODES else _MODE
    _MODE = selected
    theme = _THEMES[selected]
    _install_globals(theme)
    STYLESHEET = _stylesheet(theme["colors"])
    app.setStyle("Fusion")
    app.setPalette(_palette(theme))
    app.setStyleSheet(STYLESHEET)
