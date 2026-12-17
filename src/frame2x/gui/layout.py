"""Small helpers for making dialogs fit the active screen."""

from __future__ import annotations

from PySide6.QtWidgets import QApplication, QWidget


def available_screen_size(widget: QWidget | None = None) -> tuple[int, int] | None:
    screen = widget.screen() if widget is not None else None
    screen = screen or QApplication.primaryScreen()
    if screen is None:
        return None
    available = screen.availableGeometry()
    if not available.isValid():
        return None
    return available.width(), available.height()


def fit_dialog_to_screen(
    dialog: QWidget,
    preferred: tuple[int, int],
    *,
    minimum: tuple[int, int] = (360, 240),
    margin: int = 32,
) -> None:
    """Resize *dialog* to its preferred size, bounded by the screen work area."""
    available = available_screen_size(dialog)
    if available is None:
        dialog.resize(*preferred)
        return
    max_width = max(1, available[0] - margin)
    max_height = max(1, available[1] - margin)
    floor_width = min(minimum[0], max_width)
    floor_height = min(minimum[1], max_height)
    width = max(floor_width, min(preferred[0], max_width))
    height = max(floor_height, min(preferred[1], max_height))
    dialog.resize(int(width), int(height))
