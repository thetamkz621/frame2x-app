"""Tooltip placement for widgets embedded in the node canvas."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QHelpEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QGraphicsProxyWidget,
    QGraphicsView,
    QToolTip,
    QWidget,
)


class NodeTooltipFilter(QObject):
    """Show proxy-widget tooltips through the canvas viewport.

    Qt forwards tooltip events to widgets embedded in a QGraphicsProxyWidget.
    Showing QToolTip from that embedded widget inherits its local stylesheet
    and uses a window that is not the real top-level window, which can place
    the tooltip at the window origin. Using the canvas viewport as the anchor
    keeps every embedded tooltip on the cursor with the global tooltip style.
    """

    def __init__(self, canvas: QGraphicsView) -> None:
        super().__init__(canvas)
        self._canvas = canvas

    def eventFilter(self, watched, event) -> bool:
        if (
            event.type() != QEvent.Type.ToolTip
            or not isinstance(watched, QWidget)
            or not isinstance(event, QHelpEvent)
        ):
            return False
        proxy = self._proxy_for(watched)
        if proxy is None:
            return False
        try:
            if proxy.scene() is not self._canvas.scene():
                return False
        except RuntimeError:
            return False

        text = self._item_tooltip(watched, event) or self._widget_tooltip(
            watched, proxy.widget()
        )
        if not text:
            return False
        QToolTip.showText(event.globalPos(), text, self._canvas.viewport())
        return True

    @staticmethod
    def _proxy_for(widget: QWidget) -> QGraphicsProxyWidget | None:
        current: QWidget | None = widget
        while current is not None:
            proxy = current.graphicsProxyWidget()
            if proxy is not None:
                return proxy
            current = current.parentWidget()
        return None

    @staticmethod
    def _item_tooltip(widget: QWidget, event: QHelpEvent) -> str:
        view: QAbstractItemView | None = None
        pos = event.pos()
        if isinstance(widget, QAbstractItemView):
            view = widget
            pos = view.viewport().mapFrom(view, pos)
        else:
            parent = widget.parentWidget()
            if isinstance(parent, QAbstractItemView) and widget is parent.viewport():
                view = parent
        if view is None:
            return ""
        index = view.indexAt(pos)
        if not index.isValid():
            return ""
        value = view.model().data(index, Qt.ItemDataRole.ToolTipRole)
        return value if isinstance(value, str) else ""

    @staticmethod
    def _widget_tooltip(widget: QWidget, root: QWidget | None) -> str:
        current: QWidget | None = widget
        while current is not None:
            text = current.toolTip()
            if text:
                return text
            if current is root:
                break
            current = current.parentWidget()
        return ""
