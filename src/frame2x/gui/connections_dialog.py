"""Inspect and manage hidden workflow connections."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from . import node_text
from .layout import fit_dialog_to_screen


class ConnectionsDialog(QDialog):
    """List inactive connections with a reason and safe actions."""

    def __init__(self, canvas, parent=None) -> None:
        super().__init__(parent)
        self.canvas = canvas
        self.setWindowTitle(self.tr("隐藏连接"))
        layout = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(
            [self.tr("源"), self.tr("目标"), self.tr("原因"), self.tr("可恢复")]
        )
        self.tree.currentItemChanged.connect(self._sync_buttons)
        layout.addWidget(self.tree, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.restore_button = QPushButton(self.tr("恢复连接"))
        self.delete_button = QPushButton(self.tr("删除连接"))
        buttons.addButton(self.restore_button, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(self.delete_button, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.rejected.connect(self.reject)
        self.restore_button.clicked.connect(self.restore_selected)
        self.delete_button.clicked.connect(self.delete_selected)
        layout.addWidget(buttons)
        fit_dialog_to_screen(self, (760, 460), minimum=(520, 320))
        self.reload()

    def reload(self) -> None:
        self.tree.clear()
        diagnostics = self.canvas.inactive_connection_diagnostics()
        for diagnostic in diagnostics:
            edge = diagnostic.edge
            source = self.canvas.node_items.get(edge.source_node)
            target = self.canvas.node_items.get(edge.target_node)
            source_label = (
                node_text.translate(source.definition.label)
                if source is not None
                else edge.source_node
            )
            target_label = (
                node_text.translate(target.definition.label)
                if target is not None
                else edge.target_node
            )
            values = [
                f"{source_label}.{edge.source_port}",
                f"{target_label}.{edge.target_port}",
                diagnostic.reason or self.tr("当前输入模式不可用"),
                self.tr("是") if diagnostic.can_enable else self.tr("否"),
            ]
            item = QTreeWidgetItem(values)
            for column, value in enumerate(values):
                item.setToolTip(column, value)
            item.setData(0, Qt.ItemDataRole.UserRole, edge.id)
            item.setData(3, Qt.ItemDataRole.UserRole, diagnostic.can_enable)
            self.tree.addTopLevelItem(item)
        self.summary.setText(
            self.tr("共 {} 条隐藏连接；恢复前会再次检查端口和类型。").format(
                len(diagnostics)
            )
        )
        if diagnostics:
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
        self._sync_buttons()

    def _selected(self):
        item = self.tree.currentItem()
        if item is None:
            return None, False
        return item.data(0, Qt.ItemDataRole.UserRole), bool(
            item.data(3, Qt.ItemDataRole.UserRole)
        )

    def _sync_buttons(self, *_args) -> None:
        _edge_id, can_restore = self._selected()
        self.restore_button.setEnabled(can_restore)
        self.delete_button.setEnabled(_edge_id is not None)

    def restore_selected(self) -> None:
        edge_id, _can_restore = self._selected()
        if edge_id is None:
            return
        ok, reason = self.canvas.restore_connection(edge_id)
        if not ok:
            QMessageBox.warning(self, self.tr("无法恢复连接"), reason)
        self.reload()

    def delete_selected(self) -> None:
        edge_id, _can_restore = self._selected()
        if edge_id is None:
            return
        answer = QMessageBox.question(
            self,
            self.tr("删除连接"),
            self.tr("删除后该连接无法从隐藏连接中恢复。确定删除？"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.canvas.delete_connection(edge_id)
        self.reload()
