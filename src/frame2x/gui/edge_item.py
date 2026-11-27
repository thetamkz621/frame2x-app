"""Curved connection item drawn between two node ports."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPainterPathStroker, QPen
from PySide6.QtWidgets import QGraphicsItem, QGraphicsPathItem

from . import theme


class EdgeItem(QGraphicsPathItem):
    def __init__(self, edge, color: str) -> None:
        super().__init__()
        self.edge = edge
        self._color = QColor(color)
        self.setZValue(-1.0)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setAcceptHoverEvents(True)
        self._hover = False
        self._apply_pen()

    def _apply_pen(self) -> None:
        if self.isSelected():
            color = QColor(theme.NODE_SELECTED)
            width = 3.2
        elif self._hover:
            color = self._color.lighter(135)
            width = 3.0
        else:
            color = self._color
            width = 2.0
        self.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))

    def shape(self) -> QPainterPath:
        stroker = QPainterPathStroker()
        stroker.setWidth(14.0)
        return stroker.createStroke(self.path())

    def set_endpoints(self, start: QPointF, end: QPointF) -> None:
        path = QPainterPath(start)
        dx = abs(end.x() - start.x())
        offset = max(60.0, dx * 0.5)
        path.cubicTo(start + QPointF(offset, 0), end - QPointF(offset, 0), end)
        self.setPath(path)

    def hoverEnterEvent(self, event) -> None:
        self._hover = True
        self._apply_pen()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event) -> None:
        self._hover = False
        self._apply_pen()
        super().hoverLeaveEvent(event)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
            self._apply_pen()
        return super().itemChange(change, value)
