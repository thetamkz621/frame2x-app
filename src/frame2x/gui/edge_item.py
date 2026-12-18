"""Curved connection item drawn between two node ports."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
)
from PySide6.QtWidgets import QGraphicsItem, QGraphicsPathItem

from . import theme


def _smoothstep(value: float) -> float:
    value = max(0.0, min(1.0, value))
    return value * value * (3.0 - 2.0 * value)


def edge_reach(start_dir: int, gap: float, rise: float = 0.0) -> float:
    """Control-point reach for a horizontal gap.

    Reversed connections extend their reach with the horizontal gap, using
    damped growth after the base reach so long edges keep some of their S
    shape. Their bend is strongest around a 45-degree diagonal and fades
    toward both horizontal and vertical alignment.
    """
    distance = abs(gap)
    reach = min(80.0, max(12.0, distance * 0.5))
    backwards = max(0.0, -start_dir * gap)
    reverse_blend = _smoothstep(backwards / 48.0)
    bend_span = distance**2 + rise**2
    diagonal_bend = 0.0 if bend_span == 0.0 else 2.0 * distance * abs(rise) / bend_span
    compensation = max(0.0, distance - 160.0) / 3.0
    reversed_reach = (min(160.0, distance) + compensation) * diagonal_bend
    return reach + (reversed_reach - reach) * reverse_blend


def edge_path(
    start: QPointF,
    end: QPointF,
    start_dir: int = 1,
    end_dir: int = -1,
) -> QPainterPath:
    """Build the cubic curve between two ports."""
    reach = edge_reach(
        start_dir,
        end.x() - start.x(),
        end.y() - start.y(),
    )
    path = QPainterPath(start)
    path.cubicTo(
        start + QPointF(start_dir * reach, 0.0),
        end + QPointF(end_dir * reach, 0.0),
        end,
    )
    return path


class EdgeItem(QGraphicsPathItem):
    STATE_ACTIVE = "active"
    STATE_INVALID = "invalid"
    STATE_INACTIVE = "inactive"
    ACTIVE_LINE_WIDTH = 2.4
    ACTIVE_LINE_WIDTH_HOVER = 2.8
    ACTIVE_LINE_WIDTH_SELECTED = 3.0
    ERROR_LINE_WIDTH = 2.8
    ERROR_LINE_WIDTH_HOVER = 3.2
    ERROR_LINE_WIDTH_SELECTED = 3.4
    SELECTION_HALO_WIDTH = 6.4
    ERROR_BADGE_RADIUS = 11.0

    def __init__(
        self,
        edge,
        color: str,
        *,
        state: str = STATE_ACTIVE,
        summary: str = "",
    ) -> None:
        super().__init__()
        if state not in {
            self.STATE_ACTIVE,
            self.STATE_INVALID,
            self.STATE_INACTIVE,
        }:
            raise ValueError(f"unknown edge state: {state}")
        self.edge = edge
        self._color = QColor(color)
        self._state = state
        self._summary = summary
        self._badge_overlay = None
        self.setZValue(-1.0)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setAcceptHoverEvents(True)
        self._hover = False
        if summary and state != self.STATE_ACTIVE:
            self.setToolTip(summary)
        self._apply_pen()

    @property
    def state(self) -> str:
        return self._state

    @property
    def summary(self) -> str:
        return self._summary

    def _base_color(self) -> QColor:
        if self._state == self.STATE_INVALID:
            return QColor(theme.ERROR)
        if self._state == self.STATE_INACTIVE:
            return QColor(theme.TEXT_MUTED)
        return QColor(self._color)

    @staticmethod
    def _contrast_variant(color: QColor, strength: int) -> QColor:
        result = QColor(color)
        if theme.current_mode() == "light":
            return result.darker(strength)
        return result.lighter(strength)

    def _selection_halo_pen(self) -> QPen:
        base = self._base_color()
        if theme.current_mode() == "light":
            color = QColor(self._contrast_variant(base, 112))
            color.setAlpha(74)
        else:
            color = QColor(self._contrast_variant(base, 148))
            color.setAlpha(88)
        return QPen(
            color,
            self.SELECTION_HALO_WIDTH,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
        )

    def _apply_pen(self) -> None:
        base = self._base_color()
        style = (
            Qt.PenStyle.SolidLine
            if self._state == self.STATE_ACTIVE
            else Qt.PenStyle.DashLine
        )
        if self.isSelected():
            color = self._contrast_variant(base, 135)
            width = (
                self.ERROR_LINE_WIDTH_SELECTED
                if self._state == self.STATE_INVALID
                else self.ACTIVE_LINE_WIDTH_SELECTED
            )
        elif self._hover:
            color = self._contrast_variant(base, 120)
            width = (
                self.ERROR_LINE_WIDTH_HOVER
                if self._state == self.STATE_INVALID
                else self.ACTIVE_LINE_WIDTH_HOVER
            )
        else:
            color = base
            width = (
                self.ERROR_LINE_WIDTH
                if self._state == self.STATE_INVALID
                else self.ACTIVE_LINE_WIDTH
            )
        self.setPen(QPen(color, width, style, Qt.PenCapStyle.RoundCap))

    def _badge_center(self) -> QPointF:
        if self.path().isEmpty():
            return QPointF()
        return self.path().pointAtPercent(0.5)

    def _refresh_badge_overlay(self) -> None:
        overlay = self._badge_overlay
        if overlay is None:
            return
        try:
            overlay.refresh()
        except RuntimeError:
            self._badge_overlay = None

    def _label_font(self) -> QFont:
        font = QFont()
        font.setPointSizeF(8.5)
        return font

    def _label_rect(self) -> QRectF:
        metrics = QFontMetrics(self._label_font())
        width = float(metrics.horizontalAdvance(self._summary) + 16)
        height = float(metrics.height() + 8)
        center = self._badge_center()
        return QRectF(
            center.x() - width / 2.0,
            center.y() - height - (self.ERROR_BADGE_RADIUS + 6.0),
            width,
            height,
        )

    def boundingRect(self) -> QRectF:
        rect = super().boundingRect()
        if self._state == self.STATE_INVALID and not self.path().isEmpty():
            center = self._badge_center()
            margin = self.ERROR_BADGE_RADIUS + 2.5
            rect = rect.united(
                QRectF(
                    center.x() - margin,
                    center.y() - margin,
                    margin * 2.0,
                    margin * 2.0,
                )
            )
        if self.isSelected() and self._summary:
            rect = rect.united(self._label_rect())
        return rect.adjusted(-2.0, -2.0, 2.0, 2.0)

    def shape(self) -> QPainterPath:
        stroker = QPainterPathStroker()
        stroker.setWidth(14.0)
        path = stroker.createStroke(self.path())
        if self._state == self.STATE_INVALID and not self.path().isEmpty():
            center = self._badge_center()
            radius = self.ERROR_BADGE_RADIUS + 1.5
            path.addEllipse(center, radius, radius)
        if self.isSelected() and self._summary:
            path.addRect(self._label_rect())
        return path

    def paint(self, painter: QPainter, option, widget=None) -> None:
        if self.path().isEmpty():
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self.isSelected() and self._state == self.STATE_ACTIVE:
            painter.setPen(self._selection_halo_pen())
            painter.drawPath(self.path())
        painter.setPen(self.pen())
        painter.drawPath(self.path())
        if (
            self._state != self.STATE_INVALID
            and self.isSelected()
            and self._summary
        ):
            self._draw_label(painter)
        painter.restore()

    def draw_badge(self, painter: QPainter) -> None:
        center = self._badge_center()
        color = QColor(theme.ERROR)
        if self.isSelected() or self._hover:
            color = color.lighter(125)
        radius = self.ERROR_BADGE_RADIUS
        painter.setPen(QPen(QColor(theme.BACKGROUND), 1.8))
        painter.setBrush(color)
        painter.drawEllipse(center, radius, radius)
        font = QFont()
        font.setBold(True)
        font.setPixelSize(14)
        painter.setFont(font)
        painter.setPen(QColor("#ffffff"))
        text_radius = radius - 1.0
        painter.drawText(
            QRectF(
                center.x() - text_radius,
                center.y() - text_radius,
                text_radius * 2.0,
                text_radius * 2.0,
            ),
            Qt.AlignmentFlag.AlignCenter,
            "!",
        )

    def _draw_label(self, painter: QPainter) -> None:
        rect = self._label_rect()
        border = (
            theme.ERROR if self._state == self.STATE_INVALID else theme.BORDER
        )
        painter.setPen(QPen(QColor(border), 1.0))
        painter.setBrush(QColor(theme.TOOLTIP_BG))
        painter.drawRoundedRect(rect, 4.0, 4.0)
        painter.setFont(self._label_font())
        painter.setPen(QColor(theme.TEXT))
        painter.drawText(
            rect.adjusted(8.0, 0.0, -8.0, 0.0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._summary,
        )

    def set_diagnostic(self, state: str, summary: str) -> None:
        if state == self._state and summary == self._summary:
            return
        self.prepareGeometryChange()
        self._state = state
        self._summary = summary
        self.setToolTip(summary if summary and state != self.STATE_ACTIVE else "")
        self._apply_pen()
        self._refresh_badge_overlay()
        self.update()

    def set_endpoints(self, start: QPointF, end: QPointF) -> None:
        self.setPath(edge_path(start, end))

    def hoverEnterEvent(self, event) -> None:
        self._hover = True
        self._apply_pen()
        self._refresh_badge_overlay()
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event) -> None:
        self._hover = False
        self._apply_pen()
        self._refresh_badge_overlay()
        self.update()
        super().hoverLeaveEvent(event)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
            self.prepareGeometryChange()
            self._apply_pen()
            self._refresh_badge_overlay()
            self.update()
        return super().itemChange(change, value)



class EdgeBadgeOverlay(QGraphicsItem):
    """Draw invalid-edge badges above nodes but below raised node popups."""

    Z_BADGE = 2.5

    def __init__(self, canvas) -> None:
        super().__init__()
        self.canvas = canvas
        self.setZValue(self.Z_BADGE)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setAcceptHoverEvents(False)

    def _invalid_edges(self):
        return [
            item
            for item in self.canvas.edge_items
            if item.state == EdgeItem.STATE_INVALID and not item.path().isEmpty()
        ]

    def boundingRect(self) -> QRectF:
        rect = QRectF()
        margin = EdgeItem.ERROR_BADGE_RADIUS + 3.5
        for item in self._invalid_edges():
            center = item._badge_center()
            rect = rect.united(
                QRectF(
                    center.x() - margin,
                    center.y() - margin,
                    margin * 2.0,
                    margin * 2.0,
                )
            )
            if item.isSelected() and item.summary:
                rect = rect.united(item._label_rect().adjusted(-2.0, -2.0, 2.0, 2.0))
        return rect

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        invalid = self._invalid_edges()
        for item in invalid:
            if item.isSelected() and item.summary:
                item._draw_label(painter)
        for item in invalid:
            item.draw_badge(painter)
        painter.restore()

    def refresh(self) -> None:
        self.prepareGeometryChange()
        self.update()
