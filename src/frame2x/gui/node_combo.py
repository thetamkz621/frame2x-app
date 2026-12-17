"""Combo box that raises its owning node while the popup is open."""

from __future__ import annotations

from PySide6.QtWidgets import QComboBox, QGraphicsProxyWidget, QSizePolicy


class NodeComboBox(QComboBox):
    """Keep a proxy combo popup above every sibling node."""

    def __init__(self) -> None:
        super().__init__()
        self.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.setMinimumContentsLength(0)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.currentTextChanged.connect(self.setToolTip)
        self._popup_proxy: QGraphicsProxyWidget | None = None
        self._popup_parent = None
        self._popup_parent_pos = None
        self._popup_previous_z = 0.0
        self._canvas_popup_active = False

    def _owner_proxy(self):
        widget = self.parentWidget()
        while widget is not None:
            proxy = widget.graphicsProxyWidget()
            if proxy is not None:
                return proxy
            widget = widget.parentWidget()
        return None

    def _set_canvas_popup_active(self, active: bool) -> None:
        proxy = self._owner_proxy()
        owner = proxy.parentItem() if proxy is not None else None
        canvas = getattr(owner, "canvas", None)
        setter = getattr(canvas, "set_popup_active", None)
        if callable(setter):
            setter(self, active)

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

    def showPopup(self) -> None:
        super().showPopup()
        self._set_canvas_popup_active(True)
        self._canvas_popup_active = True
        self._raise_popup()

    def hidePopup(self) -> None:
        if self._canvas_popup_active:
            self._set_canvas_popup_active(False)
            self._canvas_popup_active = False
        self._restore_popup_parent()
        super().hidePopup()
