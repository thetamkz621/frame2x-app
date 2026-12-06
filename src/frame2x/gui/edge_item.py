"""Curved connection item drawn between two node ports."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPainterPathStroker, QPen
from PySide6.QtWidgets import QGraphicsItem, QGraphicsPathItem

from . import theme


def edge_reach(start_dir: int, gap: float) -> float:
    """Control-point reach for a horizontal gap.

    The reach grows with the gap and doubles once the ports swap sides, so a
    reversed connection loops outside instead of kinking. Both terms stay
    continuous across gap == 0, otherwise dragging one port past the other
    would make the curve jump.
    """
    distance = abs(gap)
    reach = min(80.0, max(12.0, distance * 0.5))
    if start_dir * gap <= 0:
        reach = min(80.0, reach + distance * 0.5)
    return reach


def edge_path(
    start: QPointF,
    end: QPointF,
    start_dir: int = 1,
    end_dir: int = -1,
) -> QPainterPath:
    """Build the cubic curve between two ports."""
    start_x = start.x()
    end_x = end.x()
    reach = edge_reach(start_dir, end_x - start_x)
    path = QPainterPath(start)
    path.cubicTo(
        start + QPointF(start_dir * reach, 0.0),
        end + QPointF(end_dir * reach, 0.0),
        end,
    )
    return path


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
        self.setPath(edge_path(start, end))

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
