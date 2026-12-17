"""Single-line labels that elide text without widening their container."""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QLabel, QSizePolicy


class ElidedLabel(QLabel):
    """Elide text with an ellipsis and optionally expose it via tooltip."""

    def __init__(
        self,
        text: str = "",
        parent=None,
        *,
        mode: Qt.TextElideMode = Qt.TextElideMode.ElideRight,
        auto_tooltip: bool = False,
    ) -> None:
        super().__init__(parent)
        self._full_text = ""
        self._elide_mode = mode
        self._auto_tooltip = bool(auto_tooltip)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:
        self._full_text = str(text)
        self._refresh()

    def fullText(self) -> str:
        return self._full_text

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in {
            QEvent.Type.FontChange,
            QEvent.Type.StyleChange,
            QEvent.Type.LanguageChange,
        }:
            self._refresh()

    def _refresh(self) -> None:
        if not self._full_text:
            super().setText("")
            if self._auto_tooltip:
                self.setToolTip("")
            return
        width = self.width()
        if width <= 0:
            super().setText(self._full_text)
            if self._auto_tooltip:
                self.setToolTip(self._full_text)
            return
        elided = self.fontMetrics().elidedText(
            self._full_text, self._elide_mode, width
        )
        super().setText(elided)
        if self._auto_tooltip:
            self.setToolTip(self._full_text if elided != self._full_text else "")
