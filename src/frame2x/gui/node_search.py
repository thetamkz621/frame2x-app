"""Searchable node picker shown as a top-level popup."""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QInputMethodEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QLabel,
    QLineEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from ..core.node_search import NodeSearchEntry, search_nodes


class _SearchLineEdit(QLineEdit):
    navigate_requested = Signal(int)
    submit_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._composing = False

    def inputMethodEvent(self, event: QInputMethodEvent) -> None:
        self._composing = bool(event.preeditString())
        super().inputMethodEvent(event)

    def keyPressEvent(self, event) -> None:
        if self._composing:
            super().keyPressEvent(event)
            return
        if event.key() in {Qt.Key.Key_Up, Qt.Key.Key_Down}:
            self.navigate_requested.emit(
                1 if event.key() == Qt.Key.Key_Down else -1
            )
            event.accept()
            return
        if event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter}:
            self.submit_requested.emit()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.cancel_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class NodeSearchPopup(QDialog):
    """Filter registered nodes and emit the selected node type."""

    node_selected = Signal(str)

    def __init__(
        self,
        entries: Iterable[NodeSearchEntry],
        parent=None,
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint,
        )
        self._entries = tuple(entries)
        self._results: list[NodeSearchEntry] = []
        self.setObjectName("nodeSearchPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 9, 9, 9)
        layout.setSpacing(6)

        self.search = _SearchLineEdit()
        self.search.setPlaceholderText(self.tr("搜索节点…"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._refresh)
        self.search.navigate_requested.connect(self._move_selection)
        self.search.submit_requested.connect(self._accept_current)
        self.search.cancel_requested.connect(self.reject)
        layout.addWidget(self.search)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.tree.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tree.header().setStretchLastSection(True)
        self.tree.itemDoubleClicked.connect(
            lambda _item, _column: self._accept_current()
        )
        layout.addWidget(self.tree, 1)

        self.empty_label = QLabel(self.tr("未找到匹配的节点"))
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setMinimumHeight(120)
        layout.addWidget(self.empty_label, 1)

        self._refresh("")

    def _refresh(self, query: str) -> None:
        self._results = search_nodes(self._entries, query)
        self.tree.clear()
        for entry in self._results:
            item = QTreeWidgetItem(
                (entry.name, entry.category, entry.description)
            )
            item.setData(0, Qt.ItemDataRole.UserRole, entry.type_id)
            item.setToolTip(0, entry.name)
            item.setToolTip(1, entry.category)
            item.setToolTip(2, entry.description)
            self.tree.addTopLevelItem(item)
        has_results = bool(self._results)
        self.tree.setVisible(has_results)
        self.empty_label.setVisible(not has_results)
        if has_results:
            self.tree.setCurrentItem(self.tree.topLevelItem(0))

    def _move_selection(self, delta: int) -> None:
        count = self.tree.topLevelItemCount()
        if count <= 0:
            return
        row = self.tree.currentItem()
        current = self.tree.indexOfTopLevelItem(row) if row is not None else -1
        target = max(0, min(count - 1, current + delta))
        self.tree.setCurrentItem(self.tree.topLevelItem(target))

    def _accept_current(self) -> None:
        item = self.tree.currentItem()
        if item is None or not self.tree.isVisible():
            return
        node_type = str(item.data(0, Qt.ItemDataRole.UserRole) or "")
        if not node_type:
            return
        self.node_selected.emit(node_type)
        self.close()

    def show_near(self, anchor: QRect) -> None:
        screen = QApplication.screenAt(anchor.center()) or QApplication.primaryScreen()
        available = screen.availableGeometry() if screen is not None else QRect()
        width = 620
        height = 420
        if not available.isEmpty():
            width = min(width, max(120, available.width() - 16))
            height = min(height, max(120, available.height() - 16))
        self.resize(width, height)
        if available.isEmpty():
            self.move(anchor.left(), anchor.bottom() + 6)
        else:
            x = max(
                available.left() + 8,
                min(anchor.left(), available.right() - width - 7),
            )
            below = anchor.bottom() + 6
            above = anchor.top() - height - 6
            if below + height - 1 <= available.bottom():
                y = below
            elif above >= available.top():
                y = above
            else:
                y = max(
                    available.top() + 8,
                    available.bottom() - height - 7,
                )
            self.move(QPoint(x, y))
        self.show()
        self.raise_()
        self.activateWindow()
        self.search.setFocus(Qt.FocusReason.PopupFocusReason)
