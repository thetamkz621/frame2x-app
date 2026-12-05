"""Clickable group-path breadcrumb overlaid on the canvas."""

from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel

from . import theme


class BreadcrumbLabel(QLabel):
    """Renders "根 / 外层 / 内层" with clickable ancestor segments."""

    activated = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("canvasBreadcrumb")
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setOpenExternalLinks(False)
        self.linkActivated.connect(self._on_link)
        self._segments: list[tuple[int, str]] = [(0, self.tr("根"))]
        self.set_segments(self._segments)

    def set_segments(self, segments: list[tuple[int, str]]) -> None:
        self._segments = list(segments)
        last = len(self._segments) - 1
        parts: list[str] = []
        for index, (target, label) in enumerate(self._segments):
            color = theme.TEXT_SOFT if index == last else theme.TEXT_MUTED
            text = escape(label)
            if index == last:
                parts.append(f'<span style="color:{color};">{text}</span>')
            else:
                parts.append(
                    f'<a href="{target}" style="color:{color}; '
                    f'text-decoration:none;">{text}</a>'
                )
        self.setText(self.tr("位置: ") + " / ".join(parts))
        self.adjustSize()

    def plain_text(self) -> str:
        return " / ".join(label for _, label in self._segments)

    def _on_link(self, href: str) -> None:
        try:
            self.activated.emit(int(href))
        except ValueError:
            return
