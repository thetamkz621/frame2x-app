"""Combo box with a deterministic, scrollable in-canvas popup."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QGraphicsProxyWidget,
    QSizePolicy,
)

POPUP_VIEW_OBJECT_NAME = "comboBoxPopupView"
POPUP_GAP = 2.0
POPUP_VIEWPORT_MARGIN = 2.0


@dataclass(frozen=True)
class PopupPlacement:
    """Final scene-space popup rectangle and whether it opened upwards."""

    rect: QRectF
    above: bool


def _clamp(value: float, lower: float, upper: float) -> float:
    if upper < lower:
        return lower
    return max(lower, min(value, upper))


def place_popup(
    anchor: QRectF,
    viewport: QRectF,
    desired_height: float,
    minimum_height: float,
    *,
    gap: float = POPUP_GAP,
    margin: float = POPUP_VIEWPORT_MARGIN,
) -> PopupPlacement:
    """Place a combo popup in one direction inside the visible canvas.

    The popup prefers the space below the control, then flips as one block to
    the space above.  It never grows in both directions.  If neither side can
    hold even one useful row, the popup is clamped inside the viewport and may
    overlap the control.
    """
    if viewport.isEmpty() or anchor.isEmpty():
        return PopupPlacement(QRectF(), False)
    inner = viewport.adjusted(margin, margin, -margin, -margin)
    if inner.width() <= 0 or inner.height() <= 0:
        inner = QRectF(viewport)

    width = min(anchor.width(), inner.width())
    x = _clamp(
        anchor.left(),
        inner.left(),
        inner.left() + inner.width() - width,
    )
    desired = min(max(0.0, float(desired_height)), inner.height())
    minimum = min(max(0.0, float(minimum_height)), desired)

    below_top = anchor.bottom() + gap
    above_bottom = anchor.top() - gap
    below_space = max(0.0, inner.bottom() - below_top)
    above_space = max(0.0, above_bottom - inner.top())

    if below_space >= desired:
        return PopupPlacement(
            QRectF(x, below_top, width, desired),
            False,
        )
    if above_space >= desired:
        return PopupPlacement(
            QRectF(x, above_bottom - desired, width, desired),
            True,
        )

    above = above_space > below_space
    available = above_space if above else below_space
    if available >= minimum:
        height = min(desired, available)
        y = above_bottom - height if above else below_top
        return PopupPlacement(QRectF(x, y, width, height), above)

    height = min(desired, inner.height())
    preferred_y = above_bottom - height if above else below_top
    y = _clamp(
        preferred_y,
        inner.top(),
        inner.top() + inner.height() - height,
    )
    return PopupPlacement(QRectF(x, y, width, height), above)


class NodeComboBox(QComboBox):
    """Keep a proxy combo popup above siblings and inside the visible canvas."""

    def __init__(self) -> None:
        super().__init__()
        self.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.setMinimumContentsLength(0)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._help_tooltip = ""
        self.currentTextChanged.connect(self._refresh_tooltip)
        self.view().setObjectName(POPUP_VIEW_OBJECT_NAME)
        self.view().setUniformItemSizes(True)
        self._popup_proxy: QGraphicsProxyWidget | None = None
        self._popup_parent = None
        self._popup_parent_pos = None
        self._popup_previous_z = 0.0
        self._canvas_popup_active = False
        self._watched_viewport = None
        self._popup_generation = 0

    def set_help(self, text: str) -> None:
        """Set parameter help while retaining the full selected option text."""
        self._help_tooltip = str(text or "")
        self._refresh_tooltip()

    def _refresh_tooltip(self, *_args) -> None:
        current = self.currentText()
        self.setToolTip(
            "\n".join(part for part in (self._help_tooltip, current) if part)
        )

    def _owner_proxy(self):
        widget = self.parentWidget()
        while widget is not None:
            proxy = widget.graphicsProxyWidget()
            if proxy is not None:
                return proxy
            widget = widget.parentWidget()
        return None

    def _canvas(self):
        proxy = self._owner_proxy()
        item = proxy.parentItem() if proxy is not None else None
        while item is not None:
            canvas = getattr(item, "canvas", None)
            if canvas is not None:
                return canvas
            item = item.parentItem()
        return None

    def _set_canvas_popup_active(self, active: bool) -> None:
        canvas = self._canvas()
        setter = getattr(canvas, "set_popup_active", None)
        if callable(setter):
            setter(self, active)

    def _scene_anchor_rect(self) -> QRectF:
        proxy = self._owner_proxy()
        if proxy is None:
            return QRectF()
        root = proxy.widget()
        if root is None:
            return QRectF()
        try:
            top_left = proxy.mapToScene(
                QPointF(self.mapTo(root, QPoint(0, 0)))
            )
            bottom_right = proxy.mapToScene(
                QPointF(self.mapTo(root, QPoint(self.width(), self.height())))
            )
        except (RuntimeError, TypeError):
            return QRectF()
        return QRectF(top_left, bottom_right).normalized()

    def _popup_proxy_for(self, owner_proxy):
        scene = owner_proxy.scene()
        popup_window = self.view().window()
        if self._popup_proxy is not None:
            try:
                if (
                    self._popup_proxy.scene() is scene
                    and self._popup_proxy.widget() is popup_window
                ):
                    return self._popup_proxy
            except RuntimeError:
                self._popup_proxy = None
        return next(
            (
                item
                for item in scene.items()
                if isinstance(item, QGraphicsProxyWidget)
                and item.widget() is popup_window
            ),
            None,
        )

    def _raise_popup(self) -> None:
        proxy = self._owner_proxy()
        if proxy is None or proxy.scene() is None:
            return
        popup = self._popup_proxy_for(proxy)
        if popup is None:
            return
        if popup.parentItem() is not None:
            self._popup_parent = popup.parentItem()
            self._popup_parent_pos = popup.pos()
            self._popup_previous_z = popup.zValue()
            scene_pos = popup.scenePos()
            popup.setParentItem(None)
            popup.setPos(scene_pos)
        popup.setZValue(
            max(
                (
                    item.zValue()
                    for item in proxy.scene().items()
                    if item is not popup
                ),
                default=0.0,
            )
            + 1.0
        )
        self._popup_proxy = popup

    def _restore_popup_parent(self) -> None:
        popup = self._popup_proxy
        if popup is None or self._popup_parent is None:
            return
        try:
            popup.setParentItem(self._popup_parent)
            if self._popup_parent_pos is not None:
                popup.setPos(self._popup_parent_pos)
            popup.setZValue(self._popup_previous_z)
        except RuntimeError:
            self._popup_proxy = None
        finally:
            self._popup_parent = None
            self._popup_parent_pos = None

    def _configure_popup_view(self) -> None:
        view = self.view()
        view.setObjectName(POPUP_VIEW_OBJECT_NAME)
        view.setUniformItemSizes(True)
        view.setVerticalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel
        )
        view.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )

    def _layout_popup(self, *, ensure_visible: bool = False) -> bool:
        canvas = self._canvas()
        popup = self._popup_proxy
        if canvas is None or popup is None:
            return False
        try:
            if popup.parentItem() is not None:
                return False
            view = self.view()
            container = view.window()
            viewport = canvas.visible_scene_rect()
        except (AttributeError, RuntimeError):
            return False
        if not viewport.isValid() or viewport.isEmpty() or self.count() <= 0:
            return False

        # The native container supplies its own frame and shadow around the
        # view.  Preserve that chrome while capping only the viewport rows.
        row_height = float(view.sizeHintForRow(0))
        if row_height <= 0.0:
            row_height = float(self.fontMetrics().height() + 4)
        chrome = max(0.0, float(container.height() - view.viewport().height()))
        visible_rows = min(self.count(), max(1, int(self.maxVisibleItems())))
        desired_height = visible_rows * row_height + chrome
        minimum_height = row_height + chrome

        anchor = self._scene_anchor_rect()
        if anchor.isEmpty():
            return False
        placement = place_popup(
            anchor,
            viewport,
            desired_height,
            minimum_height,
        )
        if placement.rect.isEmpty():
            return False
        integer_rect = QRect(
            round(placement.rect.x()),
            round(placement.rect.y()),
            max(1, round(placement.rect.width())),
            max(1, round(placement.rect.height())),
        )
        container.setFixedSize(integer_rect.size())
        container.move(integer_rect.topLeft())
        if ensure_visible and 0 <= self.currentIndex() < self.count():
            view.scrollTo(
                self.model().index(self.currentIndex(), 0),
                QAbstractItemView.ScrollHint.EnsureVisible,
            )
        popup.update()
        return True

    def _run_scheduled_layout(
        self, generation: int, *, ensure_visible: bool = False
    ) -> None:
        if generation != self._popup_generation or not self._canvas_popup_active:
            return
        try:
            self._layout_popup(ensure_visible=ensure_visible)
        except RuntimeError:
            return

    def _schedule_layout(self, *, ensure_visible: bool = False) -> None:
        generation = self._popup_generation
        QTimer.singleShot(
            0,
            lambda gen=generation: self._run_scheduled_layout(
                gen, ensure_visible=ensure_visible
            ),
        )

    def _watch_canvas_viewport(self) -> None:
        self._unwatch_canvas_viewport()
        canvas = self._canvas()
        viewport = canvas.viewport() if canvas is not None else None
        if viewport is None:
            return
        viewport.installEventFilter(self)
        self._watched_viewport = viewport

    def _unwatch_canvas_viewport(self) -> None:
        viewport = self._watched_viewport
        self._watched_viewport = None
        if viewport is None:
            return
        try:
            viewport.removeEventFilter(self)
        except RuntimeError:
            pass

    def eventFilter(self, watched, event) -> bool:
        if (
            watched is self._watched_viewport
            and event.type() == QEvent.Type.Resize
            and self._canvas_popup_active
        ):
            self._schedule_layout()
        return super().eventFilter(watched, event)

    def showPopup(self) -> None:
        if not self.isEnabled() or self.count() <= 0:
            return
        super().showPopup()
        self._popup_generation += 1
        self._set_canvas_popup_active(True)
        self._canvas_popup_active = True
        self._watch_canvas_viewport()
        self._configure_popup_view()
        self._raise_popup()
        self._layout_popup(ensure_visible=True)
        self._schedule_layout()

    def hidePopup(self) -> None:
        self._popup_generation += 1
        if self._canvas_popup_active:
            self._set_canvas_popup_active(False)
            self._canvas_popup_active = False
        self._unwatch_canvas_viewport()
        self._restore_popup_parent()
        super().hidePopup()
