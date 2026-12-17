"""Read-only provenance canvas for a Pseudo Node."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QDialog,
    QGraphicsPathItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.graph import GraphError, WorkflowGraph
from ..core.pseudo import (
    PIN_ACTIVE,
    PIN_MISSING_ARTIFACT,
    PIN_ORPHAN,
    PIN_SESSION,
    PIN_UNVERIFIED,
    PseudoError,
    PseudoPinEntry,
    PseudoPinStore,
    PseudoSnapshot,
)
from ..core.registry import REGISTRY, NodeDefinition
from . import node_text, theme
from .edge_item import edge_path
from .formatting import format_bytes
from .layout import fit_dialog_to_screen
from .node_item import NodeItem


class _ProvenanceView(QGraphicsView):
    """Read-only graph view with wheel zoom and middle-button panning."""

    def __init__(self, scene: QGraphicsScene, parent=None) -> None:
        super().__init__(scene, parent)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self._panning = False
        self._pan_origin = QPointF()
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setBackgroundBrush(QColor(theme.BACKGROUND))
        self.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning = True
            self._pan_origin = event.position().toPoint()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._panning:
            delta = event.position().toPoint() - self._pan_origin
            self._pan_origin = event.position().toPoint()
            self.horizontalScrollBar().setValue(
                self.horizontalScrollBar().value() - delta.x()
            )
            self.verticalScrollBar().setValue(
                self.verticalScrollBar().value() - delta.y()
            )
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton and self._panning:
            self._panning = False
            self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y()
        if not delta:
            return
        factor = 1.15 if delta > 0 else 1.0 / 1.15
        current = self.transform().m11()
        target = current * factor
        if target < 0.25 or target > 3.0:
            event.accept()
            return
        self.scale(factor, factor)
        event.accept()


class _ProvenanceCanvas:
    """Minimal canvas adapter used by the real NodeItem widgets."""

    def __init__(
        self,
        view: QGraphicsView,
        graph: WorkflowGraph,
        workspace: Path,
    ) -> None:
        self.view = view
        self.graph = graph
        self.root_graph = graph
        self.workspace = workspace
        self.node_states: dict[str, tuple[str, str]] = {}

    @property
    def link_active(self) -> bool:
        return False

    def viewport(self):
        return self.view.viewport()

    def begin_parameter_edit(self, node_id: str, param_id: str) -> None:
        return None

    def on_node_parameters_changed(self, node_id: str) -> None:
        return None

    def set_node_variant(self, node_id: str, variant: str) -> None:
        return None

    def begin_link(self, item, port_id: str, is_input: bool) -> None:
        return None

    def update_link(self, scene_pos: QPointF) -> None:
        return None

    def finish_link(self, scene_pos: QPointF) -> None:
        return None

    def begin_move(self) -> None:
        return None

    def finish_move(self) -> None:
        return None

    def update_edges(self) -> None:
        return None

    def request_pseudo_source(self, node_id: str) -> None:
        return None

    def enter_group(self, node_id: str) -> None:
        return None

    def open_output(self, node_id: str) -> None:
        return None

    def copy_selection(self) -> None:
        return None

    def request_run_node(self, node_id: str) -> None:
        return None

    def request_rerun_node(self, node_id: str) -> None:
        return None

    def request_retry_branch(self, node_id: str) -> None:
        return None

    def request_reset_failure(self, node_id: str) -> None:
        return None

    def delete_nodes(self, node_ids: list[str]) -> None:
        return None

    def ungroup(self, node_ids: list[str]) -> None:
        return None

    def add_endpoint(self, node_type: str):
        return None

    def delete_endpoint(self, node_type: str, endpoint_id: str) -> None:
        return None

    def rename_endpoint(self, node_type: str, endpoint_id: str, label: str) -> None:
        return None

    def move_endpoint(self, node_type: str, endpoint_id: str, direction: int) -> None:
        return None


class _ProvenanceNodeItem(NodeItem):
    """Real workflow node rendered in read-only provenance mode."""

    def __init__(
        self,
        dialog: PseudoProvenanceDialog,
        node,
        definition: NodeDefinition,
        canvas: _ProvenanceCanvas,
        record: dict,
        source: bool,
    ) -> None:
        super().__init__(node, definition, canvas)
        self.dialog = dialog
        self.node_id = node.id
        self.display_title = node_text.translate(definition.label)
        self.source = source
        self.setFlag(NodeItem.GraphicsItemFlag.ItemIsMovable, False)
        self.setFlag(NodeItem.GraphicsItemFlag.ItemSendsGeometryChanges, False)
        self.setAcceptHoverEvents(False)
        for proxy in self._param_proxies:
            proxy.setEnabled(False)
        if self._variant_combo is not None:
            self._variant_combo.setEnabled(False)
        if self._info_proxy is not None:
            self._info_proxy.setEnabled(False)
        state = str(record.get("state") or "idle")
        message = str(record.get("message") or "")
        if source:
            message = self.tr("历史来源节点") + (f" · {message}" if message else "")
        self.set_status(state, message)

    def mousePressEvent(self, event) -> None:
        self.dialog.select_node(self.node_id)
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:
        self.dialog.select_node(self.node_id)
        event.accept()

    def contextMenuEvent(self, event) -> None:
        self.dialog.select_node(self.node_id)
        event.accept()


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
        self.node_items: dict[str, _ProvenanceNodeItem] = {}
        self._fitted = False
        self.setWindowTitle(
            self.tr("历史节点来源 · {}").format(snapshot.source_run_id)
        )
        layout = QVBoxLayout(self)
        heading = QLabel(
            self.tr("来源节点: {} · 运行 {}").format(
                snapshot.source_label,
                snapshot.source_run_id,
            )
        )
        heading.setObjectName("hintLabel")
        heading.setWordWrap(True)
        layout.addWidget(heading)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        graph_panel = QWidget()
        graph_layout = QVBoxLayout(graph_panel)
        graph_toolbar = QHBoxLayout()
        zoom_in = QPushButton(self.tr("放大"))
        zoom_in.clicked.connect(lambda: self._zoom(1.2))
        zoom_out = QPushButton(self.tr("缩小"))
        zoom_out.clicked.connect(lambda: self._zoom(1.0 / 1.2))
        fit = QPushButton(self.tr("适应视图"))
        fit.clicked.connect(self.fit_graph)
        graph_toolbar.addWidget(zoom_in)
        graph_toolbar.addWidget(zoom_out)
        graph_toolbar.addWidget(fit)
        graph_toolbar.addStretch(1)
        graph_layout.addLayout(graph_toolbar)
        self.scene = QGraphicsScene(self)
        self.view = _ProvenanceView(self.scene, self)
        graph_layout.addWidget(self.view, 1)
        splitter.addWidget(graph_panel)

        detail_panel = QWidget()
        detail_layout = QVBoxLayout(detail_panel)
        detail_layout.addWidget(QLabel(self.tr("节点详情")))
        self.details = QPlainTextEdit()
        self.details.setFont(theme.editor_font())
        self.details.setReadOnly(True)
        detail_layout.addWidget(self.details, 1)
        splitter.addWidget(detail_panel)
        layout.addWidget(splitter, 1)

        close = QPushButton(self.tr("关闭"))
        close.clicked.connect(self.accept)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(close)
        layout.addLayout(footer)
        fit_dialog_to_screen(self, (1120, 720), minimum=(720, 480))
        splitter.setSizes(
            [max(420, int(self.width() * 0.72)), max(220, int(self.width() * 0.28))]
        )
        self._build_graph()
        self.select_node(snapshot.source_node_id)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._fitted:
            self._fitted = True
            QTimer.singleShot(0, self.fit_graph)

    def _definition_for(self, graph: WorkflowGraph, node) -> NodeDefinition:
        definition = graph.definition_for(
            node.type,
            REGISTRY,
            node.definition_version,
            node=node,
        )
        if definition is None:
            return REGISTRY.missing_definition(
                node.type,
                node.definition_version,
            )
        return definition

    def _build_graph(self) -> None:
        try:
            graph = WorkflowGraph.from_dict(self.snapshot.lineage_graph)
        except (GraphError, PseudoError, TypeError, ValueError, KeyError) as exc:
            self.details.setPlainText(str(exc))
            return
        workspace = Path(self.snapshot.source_workspace).expanduser().resolve()
        canvas = _ProvenanceCanvas(self.view, graph, workspace)
        for node_id in graph.topological_order():
            node = graph.nodes[node_id]
            definition = self._definition_for(graph, node)
            record = self.records.get(node_id, {})
            item = _ProvenanceNodeItem(
                self,
                node,
                definition,
                canvas,
                record,
                node_id == self.snapshot.source_node_id,
            )
            item.setPos(QPointF(*node.position))
            self.scene.addItem(item)
            self.node_items[node_id] = item
            canvas.node_states[node_id] = (
                str(record.get("state") or "idle"),
                str(record.get("message") or ""),
            )

        for edge in graph.active_edges():
            source_item = self.node_items.get(edge.source_node)
            target_item = self.node_items.get(edge.target_node)
            if source_item is None or target_item is None:
                continue
            start_port = source_item.port_center(edge.source_port, False)
            end_port = target_item.port_center(edge.target_port, True)
            if start_port is None or end_port is None:
                continue
            start = source_item.mapToScene(start_port)
            end = target_item.mapToScene(end_port)
            path = edge_path(start, end)
            path.moveTo(end)
            path.lineTo(end + QPointF(9.0, -5.0))
            path.moveTo(end)
            path.lineTo(end + QPointF(9.0, 5.0))
            edge_item = QGraphicsPathItem(path)
            edge_item.setPen(
                QPen(
                    QColor(theme.TEXT_MUTED),
                    1.6,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            edge_item.setZValue(-1.0)
            self.scene.addItem(edge_item)

        rect = self.scene.itemsBoundingRect()
        self.scene.setSceneRect(rect.adjusted(-40.0, -40.0, 40.0, 40.0))

    def _zoom(self, factor: float) -> None:
        current = self.view.transform().m11()
        target = current * factor
        if 0.25 <= target <= 3.0:
            self.view.scale(factor, factor)

    def fit_graph(self) -> None:
        rect = self.scene.itemsBoundingRect()
        if rect.isEmpty():
            return
        self.view.fitInView(
            rect.adjusted(-35.0, -35.0, 35.0, 35.0),
            Qt.AspectRatioMode.KeepAspectRatio,
        )

    def select_node(self, node_id: str) -> None:
        for key, item in self.node_items.items():
            item.setSelected(key == node_id)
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
        lines = [
            self.tr("节点: {}").format(
                record.get("label") or (node_data or {}).get("type", node_id)
            ),
            self.tr("ID: {}").format(node_id),
            self.tr("类型: {}").format((node_data or {}).get("type", "")),
            self.tr("状态: {}").format(record.get("state", "-")),
            "",
            self.tr("参数:"),
        ]
        parameters = (node_data or {}).get("parameters") or {}
        lines.append(
            json.dumps(parameters, ensure_ascii=False, indent=2, default=str)
        )
        inputs = record.get("inputs") or {}
        if inputs:
            lines.extend(("", self.tr("输入来源:")))
            for port, source in inputs.items():
                if not isinstance(source, dict):
                    continue
                lines.append(
                    self.tr("  {} ← {} ({}·{})").format(
                        port,
                        source.get("label", ""),
                        source.get("node_id", ""),
                        source.get("port", ""),
                    )
                )
        artifacts = record.get("artifacts") or []
        if artifacts:
            lines.extend(("", self.tr("产物:")))
            for artifact in artifacts:
                if not isinstance(artifact, dict):
                    continue
                lines.append(
                    f"  {artifact.get('port', '')} · "
                    f"{artifact.get('status', '')} · "
                    f"{artifact.get('path', '')}"
                )
        self.details.setPlainText("\n".join(lines))


class PseudoPinManagerDialog(QDialog):
    """Inspect and clean Pseudo pin owners for the current workspace."""

    locate_requested = Signal(str, str, str)

    def __init__(self, store: PseudoPinStore, parent=None) -> None:
        super().__init__(parent)
        self.store = store
        self.entries: list[PseudoPinEntry] = []
        self.setWindowTitle(self.tr("历史产物固定"))

        layout = QVBoxLayout(self)
        self.summary = QLabel("")
        self.summary.setObjectName("hintLabel")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(self.tr("搜索工作流、节点或产物…"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._render)
        filters.addWidget(self.search, 1)
        refresh = QPushButton(self.tr("刷新"))
        refresh.clicked.connect(self.reload)
        filters.addWidget(refresh)
        layout.addLayout(filters)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(6)
        self.tree.setHeaderLabels(
            [
                self.tr("状态"),
                self.tr("工作流"),
                self.tr("历史节点"),
                self.tr("来源运行"),
                self.tr("产物"),
                self.tr("大小"),
            ]
        )
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSortingEnabled(True)
        self.tree.currentItemChanged.connect(self._sync_buttons)
        layout.addWidget(self.tree, 1)

        buttons = QHBoxLayout()
        self.locate_button = QPushButton(self.tr("定位节点"))
        self.locate_button.clicked.connect(self._locate)
        self.clear_button = QPushButton(self.tr("清理选中孤立项"))
        self.clear_button.clicked.connect(self._clear_selected)
        self.clear_orphans_button = QPushButton(self.tr("清理全部孤立项…"))
        self.clear_orphans_button.clicked.connect(self._clear_orphans)
        close = QPushButton(self.tr("关闭"))
        close.clicked.connect(self.accept)
        buttons.addWidget(self.locate_button)
        buttons.addWidget(self.clear_button)
        buttons.addWidget(self.clear_orphans_button)
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        fit_dialog_to_screen(self, (1100, 620), minimum=(760, 460))
        self.reload()

    def reload(self) -> None:
        self.entries = self.store.entries()
        self._render()

    @staticmethod
    def _status_label(entry: PseudoPinEntry) -> str:
        return {
            PIN_ACTIVE: QCoreApplication.translate("PseudoPinManagerDialog", "活跃"),
            PIN_SESSION: QCoreApplication.translate(
                "PseudoPinManagerDialog", "当前会话"
            ),
            PIN_MISSING_ARTIFACT: QCoreApplication.translate(
                "PseudoPinManagerDialog", "产物缺失"
            ),
            PIN_UNVERIFIED: QCoreApplication.translate(
                "PseudoPinManagerDialog", "未验证"
            ),
            PIN_ORPHAN: QCoreApplication.translate(
                "PseudoPinManagerDialog", "孤立"
            ),
        }.get(entry.status, entry.status)


    def _visible_entries(self) -> list[PseudoPinEntry]:
        needle = self.search.text().strip().lower()
        if not needle:
            return self.entries
        result: list[PseudoPinEntry] = []
        for entry in self.entries:
            owner = entry.owner
            values = (
                self._status_label(entry),
                owner.get("workflow_title", ""),
                owner.get("workflow_path", ""),
                owner.get("node_label", ""),
                owner.get("node_id", ""),
                owner.get("source_run_id", ""),
                owner.get("workflow_id", ""),
                " ".join(str(item) for item in owner.get("paths") or []),
            )
            if needle in "\n".join(str(value) for value in values if value).lower():
                result.append(entry)
        return result

    def _render(self, *_args) -> None:
        self.tree.setSortingEnabled(False)
        self.tree.clear()
        for entry in self._visible_entries():
            owner = entry.owner
            paths = [str(path) for path in owner.get("paths") or []]
            outputs = owner.get("outputs") or []
            if outputs:
                output_text = ", ".join(
                    str(item.get("port", ""))
                    for item in outputs
                    if isinstance(item, dict)
                )
            else:
                output_text = self.tr("{} 个路径").format(len(paths))
            values = [
                self._status_label(entry),
                str(owner.get("workflow_title") or owner.get("workflow_id", "")),
                str(owner.get("node_label") or owner.get("node_id", "")),
                str(owner.get("source_run_id", "")),
                output_text,
                format_bytes(entry.size),
            ]
            item = QTreeWidgetItem(values)
            item.setData(0, Qt.ItemDataRole.UserRole, entry)
            for column, value in enumerate(values):
                item.setToolTip(column, value)
            item.setToolTip(
                0,
                entry.reason or str(owner.get("workflow_path", "")),
            )
            item.setToolTip(4, "\n".join(paths))
            self.tree.addTopLevelItem(item)
        self.tree.setSortingEnabled(True)
        orphan_count = sum(1 for entry in self.entries if entry.orphan)
        self.summary.setText(
            self.tr("共 {} 个固定记录 · {} 个孤立候选 · {}").format(
                len(self.entries),
                orphan_count,
                self.store.path,
            )
        )
        self._sync_buttons()

    def _selected(self) -> PseudoPinEntry | None:
        item = self.tree.currentItem()
        if item is None:
            return None
        value = item.data(0, Qt.ItemDataRole.UserRole)
        return value if isinstance(value, PseudoPinEntry) else None

    def _sync_buttons(self, *_args) -> None:
        entry = self._selected()
        self.locate_button.setEnabled(
            entry is not None
            and entry.active
            and (
                (
                    bool(entry.owner.get("workflow_path"))
                    and Path(str(entry.owner.get("workflow_path"))).is_file()
                )
                or entry.owner.get("workflow_id") == self.store.workflow_id
            )
        )
        self.clear_button.setEnabled(entry is not None and entry.orphan)
        self.clear_orphans_button.setEnabled(
            any(entry.orphan for entry in self.entries)
        )

    def _locate(self) -> None:
        entry = self._selected()
        if entry is None:
            return
        self.locate_requested.emit(
            str(entry.owner.get("workflow_path", "")),
            str(entry.owner.get("node_id", "")),
            str(entry.owner.get("scope", "root")),
        )
        self.reload()

    def _clear_selected(self) -> None:
        entry = self._selected()
        if entry is None or not entry.orphan:
            return
        answer = QMessageBox.warning(
            self,
            self.tr("清理孤立固定记录"),
            self.tr(
                "将移除该孤立固定记录。\n\n"
                "这不会删除产物、缓存、运行目录或执行历史。是否继续？"
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.store.remove_owners([entry.key])
            self.reload()

    def _clear_orphans(self) -> None:
        keys = [entry.key for entry in self.entries if entry.orphan]
        if not keys:
            return
        answer = QMessageBox.warning(
            self,
            self.tr("清理全部孤立固定记录"),
            self.tr(
                "将移除 {} 个孤立固定记录。\n\n"
                "这不会删除产物、缓存、运行目录或执行历史。是否继续？"
            ).format(len(keys)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.store.remove_owners(keys)
            self.reload()
