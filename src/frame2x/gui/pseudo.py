"""Read-only provenance view for a Pseudo Node."""

from __future__ import annotations

import json

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog,
    QGraphicsPathItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsTextItem,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..core.graph import GraphError, WorkflowGraph
from ..core.pseudo import PseudoError, PseudoSnapshot
from . import theme


class _ProvenanceNodeItem(QGraphicsRectItem):
    def __init__(self, dialog: PseudoProvenanceDialog, node_id: str, title: str, source: bool):
        super().__init__(QRectF(0.0, 0.0, 190.0, 70.0))
        self.dialog = dialog
        self.node_id = node_id
        self.setBrush(
            QColor("#4e3b78") if source else QColor(theme.NODE_BODY)
        )
        self.setPen(QPen(QColor("#b69be8" if source else theme.NODE_BORDER), 2.0))
        label = QGraphicsTextItem(title, self)
        label.setTextWidth(174.0)
        label.setPos(8.0, 8.0)
        label.setDefaultTextColor(QColor(theme.TEXT))
        if source:
            badge = QGraphicsTextItem("HIST", self)
            badge.setPos(148.0, 48.0)
            badge.setDefaultTextColor(QColor("#d9c9ff"))
            font = QFont()
            font.setPointSizeF(7.5)
            font.setBold(True)
            badge.setFont(font)

    def mousePressEvent(self, event) -> None:
        self.dialog.select_node(self.node_id)
        super().mousePressEvent(event)


class PseudoProvenanceDialog(QDialog):
    """Shows the executed ancestor subgraph stored by one Pseudo node."""

    def __init__(self, snapshot: PseudoSnapshot, parent=None) -> None:
        super().__init__(parent)
        self.snapshot = snapshot
        self.records = {
            str(record.get("node_id", "")): record
            for record in snapshot.lineage_records
            if isinstance(record, dict)
        }
        self.setWindowTitle(
            self.tr("历史节点来源 · {}").format(snapshot.source_run_id)
        )
        self.resize(1040, 620)
        layout = QVBoxLayout(self)
        heading = QLabel(
            self.tr("来源节点: {} · 运行 {}").format(
                snapshot.source_label,
                snapshot.source_run_id,
            )
        )
        heading.setObjectName("hintLabel")
        layout.addWidget(heading)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.scene = QGraphicsScene(self)
        self.view = QGraphicsView(self.scene)
        self.view.setRenderHints(self.view.renderHints())
        self.view.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        splitter.addWidget(self.view)
        detail_panel = QWidget()
        detail_layout = QVBoxLayout(detail_panel)
        detail_layout.addWidget(QLabel(self.tr("节点详情")))
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        detail_layout.addWidget(self.details, 1)
        splitter.addWidget(detail_panel)
        splitter.setSizes([720, 300])
        layout.addWidget(splitter, 1)

        close = QPushButton(self.tr("关闭"))
        close.clicked.connect(self.accept)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(close)
        layout.addLayout(footer)
        self._build_graph()
        self.select_node(snapshot.source_node_id)

    def _build_graph(self) -> None:
        try:
            graph = WorkflowGraph.from_dict(self.snapshot.lineage_graph)
        except (GraphError, PseudoError, TypeError, ValueError, KeyError) as exc:
            self.details.setPlainText(str(exc))
            return
        incoming: dict[str, list[str]] = {node_id: [] for node_id in graph.nodes}
        for edge in graph.active_edges():
            incoming.setdefault(edge.target_node, []).append(edge.source_node)
        depth: dict[str, int] = {}
        for node_id in graph.topological_order():
            parents = incoming.get(node_id, [])
            depth[node_id] = max((depth.get(parent, 0) + 1 for parent in parents), default=0)
        levels: dict[int, list[str]] = {}
        for node_id, level in depth.items():
            levels.setdefault(level, []).append(node_id)
        positions: dict[str, QPointF] = {}
        for level, node_ids in sorted(levels.items()):
            for index, node_id in enumerate(sorted(node_ids)):
                positions[node_id] = QPointF(level * 250.0, index * 105.0)

        for edge in graph.active_edges():
            start_pos = positions.get(edge.source_node)
            end_pos = positions.get(edge.target_node)
            if start_pos is None or end_pos is None:
                continue
            start = start_pos + QPointF(190.0, 35.0)
            end = end_pos + QPointF(0.0, 35.0)
            path = QPainterPath(start)
            middle = (start.x() + end.x()) / 2.0
            path.cubicTo(
                QPointF(middle, start.y()),
                QPointF(middle, end.y()),
                end,
            )
            edge_item = QGraphicsPathItem(path)
            edge_item.setPen(QPen(QColor(theme.TEXT_MUTED), 1.5))
            self.scene.addItem(edge_item)

        for level, node_ids in levels.items():
            for node_id in sorted(node_ids):
                node = graph.nodes[node_id]
                record = self.records.get(node_id, {})
                title = str(record.get("label", node.type)) + f"\n{node.type}"
                item = _ProvenanceNodeItem(
                    self,
                    node_id,
                    title,
                    node_id == self.snapshot.source_node_id,
                )
                item.setPos(positions[node_id])
                self.scene.addItem(item)
                label = QGraphicsTextItem(node_id, item)
                label.setPos(8.0, 45.0)
                label.setDefaultTextColor(QColor(theme.TEXT_MUTED))
        self.scene.setSceneRect(self.scene.itemsBoundingRect().adjusted(-30, -30, 30, 30))

    def select_node(self, node_id: str) -> None:
        record = self.records.get(node_id, {})
        node_data = None
        try:
            graph = WorkflowGraph.from_dict(self.snapshot.lineage_graph)
        except (GraphError, PseudoError, TypeError, ValueError, KeyError):
            graph = None
        if graph is not None:
            node = graph.nodes.get(node_id)
            if node is not None:
                node_data = node.to_dict()
        payload = {
            "node_id": node_id,
            "execution": record,
            "configuration": node_data,
        }
        self.details.setPlainText(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str)
        )
