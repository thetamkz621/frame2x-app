"""Free-form node canvas (QGraphicsView based)."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Collection
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import (
    QByteArray,
    QLineF,
    QMimeData,
    QPointF,
    QRectF,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QCursor,
    QDesktopServices,
    QKeySequence,
    QPainter,
    QPen,
    QTransform,
    QUndoStack,
)
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QFrame,
    QGraphicsPathItem,
    QGraphicsProxyWidget,
    QGraphicsView,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QTextEdit,
)

from ..core.clipboard import (
    NODE_CLIPBOARD_MIME,
    ClipboardError,
    capture_selection,
    decode_clipboard,
    encode_clipboard,
    paste_selection,
)
from ..core.data_types import DATA_TYPES
from ..core.execution_signature import execution_signatures
from ..core.graph import (
    GROUP_INPUT_NODE,
    GROUP_OUTPUT_NODE,
    Edge,
    GraphError,
    GroupDefinition,
    GroupEndpoint,
    NodeInstance,
    WorkflowGraph,
    new_group_id,
    new_node_id,
)
from ..core.groups import (
    SEPARATOR,
    GroupPreset,
    clone_preset,
    discover_group_presets,
    expand_workflow,
    prune_group_edges,
    resolve_group_output,
)
from ..core.logging import LOGGER
from ..core.pseudo import (
    PSEUDO_EXTENSION_KEY,
    PSEUDO_NODE_TYPE,
    PseudoError,
    PseudoSnapshot,
    pseudo_snapshot,
)
from ..core.registry import (
    ANY,
    CATEGORY_COLORS,
    REGISTRY,
    NodeDefinition,
    NodeRegistry,
    PortDef,
)
from . import node_text, theme
from .breadcrumb import BreadcrumbLabel
from .commands import GraphSnapshotCommand
from .edge_item import EdgeBadgeOverlay, EdgeItem, edge_path
from .node_item import NodeItem
from .node_tooltip import NodeTooltipFilter


class NodeCanvas(QGraphicsView):
    NODE_STACK_MIN = NodeItem.Z_BASE
    NODE_STACK_MAX = 1.9

    graph_changed = Signal()
    clipboard_changed = Signal()
    pseudo_source_requested = Signal(str)
    status_message = Signal(str, str)
    context_changed = Signal(str)
    run_node_requested = Signal(str)
    rerun_node_requested = Signal(str)
    retry_branch_requested = Signal(str)
    reset_failure_requested = Signal(str)
    source_selection_changed = Signal(str)
    node_search_requested = Signal(object)

    def __init__(
        self,
        graph: WorkflowGraph,
        registry: NodeRegistry = REGISTRY,
        parent=None,
        workspace: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self._root = graph
        self._path: tuple[str, ...] = ()
        self._instance_path: tuple[str, ...] = ()
        self._graph = graph
        self._registry = registry
        self.workspace = Path(workspace) if workspace is not None else Path.cwd()
        self.node_items: dict[str, NodeItem] = {}
        self.edge_items: list[EdgeItem] = []
        self._badge_overlay: EdgeBadgeOverlay | None = None
        self.node_states: dict[str, tuple[str, str]] = {}
        self.node_progress: dict[str, float | None] = {}
        self.node_outputs: dict[str, dict] = {}
        self._link: dict | None = None
        self._link_item: QGraphicsPathItem | None = None
        self._link_start = QPointF()
        self._active_popup = None
        self._panning = False
        self._pan_origin = QPointF()
        self.undo_stack = QUndoStack(self)
        self._param_edit: tuple[dict, str] | None = None
        self._move_before: dict | None = None
        self._link_before: dict | None = None
        self._last_scene_pos: QPointF | None = None
        self._last_clipboard_payload: bytes | None = None
        self._paste_count = 0
        self._execution_signatures: dict[str, str] = {}
        self._execution_states: dict[str, tuple[str, str]] = {}
        self._run_locked = False
        self._snap_enabled = True
        self._snap_x: float | None = None
        self._snap_y: float | None = None
        self._snap_x_target: NodeItem | None = None
        self._snap_y_target: NodeItem | None = None
        self._snap_x_line: int | None = None
        self._snap_y_line: int | None = None
        self._snap_selection_rect: QRectF | None = None
        self._node_stack_orders: dict[tuple[str, ...], list[str]] = {}
        self._layers_suspended = False
        self._selected_node_ids: set[str] = set()
        self._stack_promotion_scheduled = False
        self._selection_generation = 0

        from PySide6.QtWidgets import QGraphicsScene

        self._scene = QGraphicsScene(self)
        self._scene.setSceneRect(-20000.0, -20000.0, 40000.0, 40000.0)
        self.setScene(self._scene)
        self._tooltip_filter = NodeTooltipFilter(self)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self._tooltip_filter)
        self.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setBackgroundBrush(QColor(theme.BACKGROUND))
        self.breadcrumb_label = BreadcrumbLabel(self)
        self.breadcrumb_label.activated.connect(self.jump_to)
        self.context_changed.connect(self._sync_breadcrumb)
        self._sync_breadcrumb()
        self.rebuild()

    # -------------------------------------------------------------- breadcrumb
    def _sync_breadcrumb(self) -> None:
        label = getattr(self, "breadcrumb_label", None)
        if label is None:
            return
        label.set_segments(self.breadcrumb_segments())
        label.move(12, 10)
        label.raise_()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_breadcrumb()

    # ------------------------------------------------------------------ graph
    @property
    def graph(self) -> WorkflowGraph:
        """Graph of the current context (root workflow or one group)."""
        return self._graph

    @property
    def root_graph(self) -> WorkflowGraph:
        return self._root

    @property
    def path(self) -> tuple[str, ...]:
        return self._path

    @property
    def run_locked(self) -> bool:
        return self._run_locked

    @property
    def snap_enabled(self) -> bool:
        return self._snap_enabled

    def set_snap_enabled(self, enabled: bool) -> None:
        self._snap_enabled = bool(enabled)
        if not self._snap_enabled:
            self.clear_snap_guides()

    def set_popup_active(self, source, active: bool) -> None:
        if active:
            self._active_popup = source
        elif self._active_popup is source:
            self._active_popup = None

    def close_active_popup(self) -> None:
        """Close a detached combo popup before its owner node is destroyed."""
        source = self._active_popup
        self._active_popup = None
        if source is None:
            return
        LOGGER.info("closing active node popup source=%s", type(source).__name__)
        try:
            source.hidePopup()
        except RuntimeError:
            pass

    def set_run_locked(self, locked: bool) -> None:
        """Switch the canvas between editable and run-time read-only modes."""
        locked = bool(locked)
        if self._run_locked == locked:
            return
        if locked:
            self.cancel_link(record=False)
            self._param_edit = None
            self._move_before = None
            self._link_before = None
        self._run_locked = locked
        for item in self.node_items.values():
            item.set_run_locked(locked)
        self.viewport().update()

    def _edit_allowed(self) -> bool:
        if not self._run_locked:
            return True
        self.status_message.emit(
            self.tr("运行期间画布为只读，不能修改"), "warning"
        )
        return False

    def _instance_prefix(self) -> str:
        """Expanded id prefix of the group instance chain being edited."""
        prefix = ""
        nodes: dict = self._root.nodes
        for instance_id in self._instance_path:
            instance = nodes.get(instance_id)
            if instance is None:
                return ""
            prefix += f"{instance.id}{SEPARATOR}"
            group = self._root.groups.get(instance.type)
            nodes = {node.id: node for node in group.nodes} if group is not None else {}
        return prefix

    def expanded_node_id(self, node_id: str) -> str:
        """Map an editor node id to the id used by the last run's outputs."""
        prefix = self._instance_prefix()
        return f"{prefix}{node_id}" if prefix else node_id

    def breadcrumb(self) -> str:
        return " / ".join(label for _, label in self.breadcrumb_segments())

    def breadcrumb_segments(self) -> list[tuple[int, str]]:
        """(path index, label) pairs; index 0 is the root workflow."""
        segments = [(0, self.tr("根"))]
        for index, group_id in enumerate(self._path, start=1):
            group = self._root.groups.get(group_id)
            segments.append(
                (
                    index,
                    node_text.translate(group.label) if group is not None else group_id,
                )
            )
        return segments

    def jump_to(self, index: int) -> bool:
        """Jump to an ancestor level from the breadcrumb (0 = root)."""
        if index < 0 or index >= len(self._path):
            return False
        self._path = self._path[:index]
        self._instance_path = self._instance_path[:index]
        self._graph = self._build_view()
        self.rebuild()
        self._refresh_execution_states()
        self.fit_view()
        self.context_changed.emit(self.breadcrumb())
        return True

    def _build_view(self) -> WorkflowGraph:
        if not self._path:
            return self._root
        group = self._root.groups.get(self._path[-1])
        if group is None:
            self._path = ()
            self._instance_path = ()
            return self._root
        nodes = {
            node.id: replace(
                node,
                position=(float(node.position[0]), float(node.position[1])),
                parameters=dict(node.parameters),
                variant_parameters={
                    key: dict(value) for key, value in node.variant_parameters.items()
                },
            )
            for node in group.nodes
        }
        xs = [node.position[0] for node in nodes.values()] or [0.0]
        ys = [node.position[1] for node in nodes.values()] or [0.0]
        center_y = (min(ys) + max(ys)) / 2.0
        nodes[GROUP_INPUT_NODE] = NodeInstance(
            GROUP_INPUT_NODE, GROUP_INPUT_NODE, (min(xs) - 360.0, center_y - 80.0)
        )
        nodes[GROUP_OUTPUT_NODE] = NodeInstance(
            GROUP_OUTPUT_NODE, GROUP_OUTPUT_NODE, (max(xs) + 360.0, center_y - 80.0)
        )
        return WorkflowGraph(nodes=nodes, edges=list(group.edges), groups=self._root.groups)

    def _commit_view(self) -> None:
        if not self._path:
            return
        group = self._root.groups.get(self._path[-1])
        if group is None:
            return
        nodes = tuple(
            replace(
                node,
                position=(float(node.position[0]), float(node.position[1])),
                parameters=dict(node.parameters),
                variant_parameters={
                    key: dict(value) for key, value in node.variant_parameters.items()
                },
            )
            for node in self._graph.nodes.values()
            if node.id not in (GROUP_INPUT_NODE, GROUP_OUTPUT_NODE)
        )
        self._root.groups[group.id] = replace(group, nodes=nodes, edges=tuple(self._graph.edges))

    def enter_group(self, node_id: str) -> bool:
        node = self._graph.nodes.get(node_id)
        if node is None or node.type not in self._root.groups:
            return False
        if node.type in self._path:
            self.status_message.emit(self.tr("不能进入正在编辑的节点组"), "warning")
            return False
        self._path = (*self._path, node.type)
        self._instance_path = (*self._instance_path, node.id)
        self._graph = self._build_view()
        self.rebuild()
        self._refresh_execution_states()
        self.fit_view()
        self.context_changed.emit(self.breadcrumb())
        return True

    def exit_group(self) -> bool:
        if not self._path:
            return False
        self._path = self._path[:-1]
        self._instance_path = self._instance_path[:-1]
        self._graph = self._build_view()
        self.rebuild()
        self._refresh_execution_states()
        self.fit_view()
        self.context_changed.emit(self.breadcrumb())
        return True

    # --------------------------------------------------------- group endpoints
    def _current_group(self):
        if not self._path:
            return None
        return self._root.groups.get(self._path[-1])

    @staticmethod
    def _next_endpoint_id(prefix: str, endpoints) -> str:
        used = {endpoint.id for endpoint in endpoints}
        index = 1
        while f"{prefix}{index}" in used:
            index += 1
        return f"{prefix}{index}"

    @staticmethod
    def _next_endpoint_label(prefix: str, endpoints) -> str:
        used = {endpoint.label for endpoint in endpoints}
        index = 1
        while f"{prefix} {index}" in used:
            index += 1
        return f"{prefix} {index}"

    def add_endpoint(self, node_type: str) -> str | None:
        if not self._edit_allowed():
            return
        group = self._current_group()
        if group is None:
            return None
        before = self.snapshot()
        if node_type == GROUP_INPUT_NODE:
            endpoint = GroupEndpoint(
                self._next_endpoint_id("in", group.inputs),
                self._next_endpoint_label(self.tr("输入"), group.inputs),
            )
            updated = replace(group, inputs=(*group.inputs, endpoint))
            text = self.tr("添加输入端点")
        elif node_type == GROUP_OUTPUT_NODE:
            endpoint = GroupEndpoint(
                self._next_endpoint_id("out", group.outputs),
                self._next_endpoint_label(self.tr("输出"), group.outputs),
            )
            updated = replace(group, outputs=(*group.outputs, endpoint))
            text = self.tr("添加输出端点")
        else:
            return None
        self._root.groups[group.id] = updated
        self._graph = self._build_view()
        self.rebuild()
        self._push_edit(before, text)
        return endpoint.id

    def move_endpoint(self, node_type: str, endpoint_id: str, offset: int) -> bool:
        if not self._edit_allowed():
            return False
        group = self._current_group()
        if group is None or offset == 0:
            return False
        if node_type == GROUP_INPUT_NODE:
            endpoints = list(group.inputs)
            field = "inputs"
        elif node_type == GROUP_OUTPUT_NODE:
            endpoints = list(group.outputs)
            field = "outputs"
        else:
            return False
        index = next(
            (position for position, endpoint in enumerate(endpoints) if endpoint.id == endpoint_id),
            None,
        )
        if index is None:
            return False
        target = index + offset
        if target < 0 or target >= len(endpoints):
            self.status_message.emit(self.tr("端点已经在边界"), "info")
            return False
        endpoints[index], endpoints[target] = endpoints[target], endpoints[index]
        before = self.snapshot()
        updated = replace(group, **{field: tuple(endpoints)})
        self._root.groups[group.id] = updated
        self._graph = self._build_view()
        self.rebuild()
        self._push_edit(before, self.tr("调整端点顺序"))
        return True

    def rename_endpoint(self, node_type: str, endpoint_id: str, label: str) -> bool:
        if not self._edit_allowed():
            return False
        group = self._current_group()
        if group is None:
            return False
        before = self.snapshot()
        if node_type == GROUP_INPUT_NODE:
            endpoints = tuple(
                replace(endpoint, label=label) if endpoint.id == endpoint_id else endpoint
                for endpoint in group.inputs
            )
            updated = replace(group, inputs=endpoints)
        elif node_type == GROUP_OUTPUT_NODE:
            endpoints = tuple(
                replace(endpoint, label=label) if endpoint.id == endpoint_id else endpoint
                for endpoint in group.outputs
            )
            updated = replace(group, outputs=endpoints)
        else:
            return False
        if updated == group:
            return False
        self._root.groups[group.id] = updated
        self._graph = self._build_view()
        self.rebuild()
        self._push_edit(before, self.tr("重命名端点"))
        return True

    def delete_endpoint(self, node_type: str, endpoint_id: str) -> bool:
        if not self._edit_allowed():
            return False
        group = self._current_group()
        if group is None:
            return False
        if node_type == GROUP_INPUT_NODE:
            endpoints = tuple(e for e in group.inputs if e.id != endpoint_id)
        elif node_type == GROUP_OUTPUT_NODE:
            endpoints = tuple(e for e in group.outputs if e.id != endpoint_id)
        else:
            return False
        if endpoints == (group.inputs if node_type == GROUP_INPUT_NODE else group.outputs):
            return False
        before = self.snapshot()
        edges = tuple(
            edge
            for edge in group.edges
            if not (
                (edge.source_node == node_type and edge.source_port == endpoint_id)
                or (edge.target_node == node_type and edge.target_port == endpoint_id)
            )
        )
        if node_type == GROUP_INPUT_NODE:
            updated = replace(group, inputs=endpoints, edges=edges)
        else:
            updated = replace(group, outputs=endpoints, edges=edges)
        self._root.groups[group.id] = updated
        self._graph = self._build_view()
        self.rebuild()
        self._push_edit(before, self.tr("删除端点"))
        return True

    def _endpoint_signature(self) -> tuple:
        if not self._path:
            return ()
        input_definition = self.definition_for(GROUP_INPUT_NODE)
        output_definition = self.definition_for(GROUP_OUTPUT_NODE)
        return tuple((port.id, port.type) for port in input_definition.outputs) + tuple(
            (port.id, port.type) for port in output_definition.inputs
        )

    def _refresh_boundaries(self) -> None:
        if not self._path:
            return
        was_suspended = self._layers_suspended
        self._layers_suspended = True
        try:
            for node_id in (GROUP_INPUT_NODE, GROUP_OUTPUT_NODE):
                item = self.node_items.get(node_id)
                if item is None:
                    continue
                position = item.pos()
                selected = item.isSelected()
                self._scene.removeItem(item)
                fresh = NodeItem(item.node, self.definition_for(node_id), self)
                fresh.setPos(position)
                self._scene.addItem(fresh)
                self.node_items[node_id] = fresh
                fresh.setSelected(selected)
            self._apply_node_stack_order()
            self._selected_node_ids = {
                node_id
                for node_id, item in self.node_items.items()
                if item.isSelected()
            }
            self._rebuild_edges()
            self._boundary_signature = self._endpoint_signature()
        finally:
            self._layers_suspended = was_suspended

    def refresh_theme(self) -> None:
        self.setBackgroundBrush(QColor(theme.BACKGROUND))
        self.rebuild()
        self._sync_breadcrumb()
        self.viewport().update()

    def retranslate_ui(self) -> None:
        """Refresh canvas-owned text without recreating nodes or edges."""
        for item in tuple(self.node_items.values()):
            item.retranslate_ui()
        self._sync_breadcrumb()
        self._refresh_edge_diagnostics()
        self.update_edges()
        self.viewport().update()

    def refresh_runtime_choices(
        self, node_types: Collection[str] | None = None
    ) -> None:
        """Refresh choices that depend on asynchronously probed hardware.

        When *node_types* is given, only matching nodes are refreshed so one
        tool probe cannot synchronously trigger another tool's probe.
        """
        allowed = set(node_types) if node_types is not None else None
        changed: list[str] = []
        for node_id, item in self.node_items.items():
            if allowed is not None and item.node.type not in allowed:
                continue
            if item.refresh_dynamic_ui():
                changed.append(node_id)
        for node_id in changed:
            self.on_node_parameters_changed(node_id)
        self.viewport().update()

    def set_graph(self, graph: WorkflowGraph) -> None:
        if not self._edit_allowed():
            return
        self._root = graph
        self._path = ()
        self._instance_path = ()
        self._graph = graph
        self.clear_execution_snapshots()
        self.undo_stack.clear()
        self.node_states.clear()
        self.node_progress.clear()
        self.node_outputs.clear()
        self._node_stack_orders.clear()
        self.rebuild()
        self.fit_view()
        self.context_changed.emit(self.breadcrumb())

    def _activate_node_variant_parameters(
        self, node: NodeInstance, definition
    ) -> None:
        interface_id = definition.interface(node.variant).id
        defaults = NodeRegistry.default_parameters(definition, node.variant)
        stored = node.variant_parameters.get(interface_id)
        defaults.update(stored if stored is not None else node.parameters)
        node.parameters = defaults
        node.variant_parameters[interface_id] = dict(defaults)

    # ------------------------------------------------------------ node stack
    def _node_stack_key(self) -> tuple[str, ...]:
        return tuple(self._instance_path)

    def _node_stack_order(self) -> list[str]:
        key = self._node_stack_key()
        live = set(self.node_items)
        order = [
            node_id
            for node_id in self._node_stack_orders.get(key, ())
            if node_id in live
        ]
        seen = set(order)
        for node_id in self._graph.nodes:
            if node_id in live and node_id not in seen:
                order.append(node_id)
                seen.add(node_id)
        for node_id in self.node_items:
            if node_id not in seen:
                order.append(node_id)
        self._node_stack_orders[key] = order
        return order

    def _apply_node_stack_order(self) -> None:
        order = self._node_stack_order()
        count = len(order)
        span = self.NODE_STACK_MAX - self.NODE_STACK_MIN
        for rank, node_id in enumerate(order):
            item = self.node_items.get(node_id)
            if item is None:
                continue
            ratio = 0.0 if count <= 1 else rank / (count - 1)
            item.setZValue(self.NODE_STACK_MIN + span * ratio)

    def _move_node_ids_to_top(self, node_ids: set[str]) -> None:
        if not node_ids:
            return
        order = self._node_stack_order()
        remaining = [node_id for node_id in order if node_id not in node_ids]
        raised = [node_id for node_id in order if node_id in node_ids]
        promoted = remaining + raised
        if promoted != order:
            self._node_stack_orders[self._node_stack_key()] = promoted
        self._apply_node_stack_order()

    def _normalize_selected_node_stack(self, generation: int) -> None:
        if generation != self._selection_generation:
            return
        self._stack_promotion_scheduled = False
        if self._layers_suspended or not self.node_items:
            return
        selected = {
            node_id
            for node_id, item in self.node_items.items()
            if item.isSelected()
        }
        self._selected_node_ids = selected
        self._move_node_ids_to_top(selected)

    def _schedule_node_stack_normalization(self) -> None:
        if self._stack_promotion_scheduled:
            return
        self._stack_promotion_scheduled = True
        generation = self._selection_generation
        QTimer.singleShot(
            0,
            lambda: self._normalize_selected_node_stack(generation),
        )

    def promote_selected_nodes(self) -> None:
        """Raise newly selected nodes now and settle multi-item changes later."""
        if self._layers_suspended or not self.node_items:
            return
        selected = {
            node_id
            for node_id, item in self.node_items.items()
            if item.isSelected()
        }
        added = selected - self._selected_node_ids
        self._selected_node_ids = selected
        if added:
            self._move_node_ids_to_top(selected)
        if selected:
            self._schedule_node_stack_normalization()

    def rebuild(self) -> None:
        was_suspended = self._layers_suspended
        self._layers_suspended = True
        self._selection_generation += 1
        self._selected_node_ids.clear()
        self._stack_promotion_scheduled = False
        try:
            self.close_active_popup()
            self.cancel_link(record=False)
            self.clear_snap_guides()
            self.node_items.clear()
            self.edge_items.clear()
            self._badge_overlay = None
            self._scene.clear()
            for node in self._graph.nodes.values():
                definition = self.definition_for_node(node)
                if definition is None:
                    continue
                self._activate_node_variant_parameters(node, definition)
                item = NodeItem(node, definition, self)
                item.set_run_locked(self._run_locked)
                item.setPos(QPointF(*node.position))
                self._scene.addItem(item)
                self.node_items[node.id] = item
                state = self.node_states.get(node.id)
                if state is not None:
                    item.set_status(state[0], state[1])
                if definition.missing:
                    item.set_status("missing", definition.description)
                elif node.type == PSEUDO_NODE_TYPE and state is None:
                    snapshot = pseudo_snapshot(node)
                    try:
                        if snapshot is None:
                            raise PseudoError(self.tr("历史节点描述无效"))
                        snapshot.validate_available(workspace=self.workspace)
                    except PseudoError as exc:
                        item.set_status("missing", str(exc))
            self._apply_node_stack_order()
            self._rebuild_edges()
            self._boundary_signature = self._endpoint_signature()
        finally:
            self._layers_suspended = was_suspended

    def definition_for(self, node_type: str, definition_version: int | None = None):
        if node_type in (GROUP_INPUT_NODE, GROUP_OUTPUT_NODE):
            return self._group_io_definition(node_type)
        return self._root.definition_for(
            node_type, self._registry, definition_version
        )

    def definition_for_node(self, node: NodeInstance):
        if node.type in (GROUP_INPUT_NODE, GROUP_OUTPUT_NODE):
            definition = self.definition_for(node.type)
        else:
            definition = self._root.definition_for(
                node.type,
                self._registry,
                node.definition_version,
                node=node,
            )
        if definition is None:
            return self._registry.missing_definition(
                node.type, node.definition_version
            )
        return definition

    def _edge_definitions(self) -> dict[str, NodeDefinition]:
        return {
            node_id: item.definition for node_id, item in self.node_items.items()
        }

    def restore_connection(self, edge_id: str) -> tuple[bool, str]:
        if not self._edit_allowed():
            return (False, self.tr("运行期间画布为只读，不能修改"))
        edge = next((item for item in self._graph.edges if item.id == edge_id), None)
        if edge is None:
            return False, self.tr("连接不存在")
        diagnostic = self._graph.edge_diagnostic(
            edge, self._registry, self._edge_definitions()
        )
        if not diagnostic.can_enable:
            return False, diagnostic.reason or self.tr("该连接当前不可恢复")
        before = self.snapshot()
        self._graph.edges = [
            replace(item, enabled=True, variant="")
            if item.id == edge_id
            else item
            for item in self._graph.edges
        ]
        self.rebuild()
        self._push_edit(before, self.tr("启用连接"))
        return True, ""

    def _enable_connection(self, edge_id: str) -> None:
        ok, reason = self.restore_connection(edge_id)
        if not ok:
            self.status_message.emit(
                reason or self.tr("该连接当前不可恢复"), "warning"
            )

    def delete_connection(self, edge_id: str) -> bool:
        if not self._edit_allowed():
            return False
        edge = next((item for item in self._graph.edges if item.id == edge_id), None)
        if edge is None:
            return False
        before = self.snapshot()
        self._graph.disconnect(edge)
        self.rebuild()
        self._push_edit(before, self.tr("删除连接"))
        return True

    def _group_io_definition(self, node_type: str) -> NodeDefinition:
        group = self._root.groups.get(self._path[-1]) if self._path else None
        input_ports: tuple[PortDef, ...] = ()
        output_ports: tuple[PortDef, ...] = ()
        if group is not None:
            derived = self._root.definition_for(group.id, self._registry)
            typed = {port.id: port.type for port in derived.inputs} if derived else {}
            input_ports = tuple(
                PortDef(endpoint.id, endpoint.label, typed.get(endpoint.id, ANY))
                for endpoint in group.inputs
            )
            typed_out = {port.id: port.type for port in derived.outputs} if derived else {}
            output_ports = tuple(
                PortDef(endpoint.id, endpoint.label, typed_out.get(endpoint.id, ANY))
                for endpoint in group.outputs
            )
        if node_type == GROUP_INPUT_NODE:
            return NodeDefinition(
                type=GROUP_INPUT_NODE,
                label=self.tr("组输入"),
                category=self.tr("节点组"),
                description=self.tr("组的外部输入；端点对应组外输入端口"),
                outputs=input_ports,
                color=CATEGORY_COLORS["节点组"],
                lifetime="temporary",
            )
        return NodeDefinition(
            type=GROUP_OUTPUT_NODE,
            label=self.tr("组输出"),
            category=self.tr("节点组"),
            description=self.tr("组的外部输出；端点对应组外输出端口"),
            inputs=output_ports,
            color=CATEGORY_COLORS["节点组"],
            lifetime="temporary",
        )

    def add_node(self, node_type: str) -> str | None:
        return self.add_node_at(node_type)

    def add_node_at(
        self,
        node_type: str,
        scene_pos: QPointF | None = None,
    ) -> str | None:
        if not self._edit_allowed():
            return
        definition = self.definition_for(node_type)
        if definition is None:
            self.status_message.emit(
                self.tr("未知的节点类型: {}").format(node_type), "error"
            )
            return None
        before = self.snapshot()
        anchor = (
            scene_pos
            if scene_pos is not None
            else self.mapToScene(self.viewport().rect().center())
        )
        offset = (len(self.node_items) % 6) * 24.0
        position = (
            anchor.x() - NodeItem.WIDTH / 2 + offset,
            anchor.y() - 80.0 + offset,
        )
        node = self._graph.add_node(
            node_type,
            position=position,
            parameters=self._registry.default_parameters(definition),
        )
        item = NodeItem(node, definition, self)
        item.setPos(QPointF(*position))
        self._scene.addItem(item)
        self.node_items[node.id] = item
        for existing in self._scene.selectedItems():
            existing.setSelected(False)
        item.setSelected(True)
        self.centerOn(item)
        self._push_edit(before, self.tr("添加节点"))
        return node.id

    def add_pseudo_node(self, snapshot: PseudoSnapshot) -> str | None:
        """Instantiate a read-only history source into the current context."""
        if not self._edit_allowed():
            return
        try:
            source_workspace = Path(snapshot.source_workspace).expanduser().resolve()
        except (OSError, ValueError):
            source_workspace = Path("")
        if source_workspace != self.workspace.expanduser().resolve():
            self.status_message.emit(
                self.tr("历史节点不能从其他工作区实例化"), "warning"
            )
            return None
        try:
            snapshot.validate_available(workspace=self.workspace)
        except PseudoError as exc:
            self.status_message.emit(str(exc), "warning")
            return None
        before = self.snapshot()
        center = self.mapToScene(self.viewport().rect().center())
        position = (
            center.x() - NodeItem.WIDTH / 2,
            center.y() - 80.0,
        )
        node = self._graph.add_node(
            PSEUDO_NODE_TYPE,
            position=position,
            parameters={},
        )
        node.extensions[PSEUDO_EXTENSION_KEY] = snapshot.to_dict()
        self.rebuild()
        for item in self._scene.selectedItems():
            item.setSelected(False)
        item = self.node_items.get(node.id)
        if item is not None:
            item.setSelected(True)
            self.centerOn(item)
        self._push_edit(before, self.tr("实例化历史节点"))
        self.status_message.emit(self.tr("已实例化历史节点"), "success")
        return node.id

    def request_pseudo_source(self, node_id: str) -> None:
        self.pseudo_source_requested.emit(node_id)

    def delete_nodes(self, node_ids: list[str]) -> None:
        if not self._edit_allowed():
            return
        node_ids = [
            node_id
            for node_id in node_ids
            if node_id not in (GROUP_INPUT_NODE, GROUP_OUTPUT_NODE)
        ]
        before = self.snapshot()
        LOGGER.info("delete_nodes requested nodes=%s", node_ids)
        changed = False
        for node_id in node_ids:
            if node_id in self._graph.nodes:
                self._graph.remove_node(node_id)
                changed = True
        if not changed:
            return
        for node_id in node_ids:
            self.node_states.pop(node_id, None)
            self.node_progress.pop(node_id, None)
            self.node_outputs.pop(node_id, None)
        self.rebuild()
        self._push_edit(before, self.tr("删除节点"))
        LOGGER.info("delete_nodes completed nodes=%s", node_ids)

    def delete_selected(self) -> None:
        if not self._edit_allowed():
            return
        before = self.snapshot()
        node_ids = [
            item.node.id
            for item in self._scene.selectedItems()
            if isinstance(item, NodeItem)
            and item.node.id not in (GROUP_INPUT_NODE, GROUP_OUTPUT_NODE)
        ]
        edges = [item.edge for item in self._scene.selectedItems() if isinstance(item, EdgeItem)]
        if not node_ids and not edges:
            return
        LOGGER.info(
            "delete_selected requested nodes=%s edges=%d popup=%s",
            node_ids,
            len(edges),
            type(self._active_popup).__name__ if self._active_popup is not None else "-",
        )
        for edge in edges:
            self._graph.disconnect(edge)
        for node_id in node_ids:
            self._graph.remove_node(node_id)
        if edges and not node_ids:
            self._rebuild_edges()
        else:
            for node_id in node_ids:
                self.node_states.pop(node_id, None)
                self.node_progress.pop(node_id, None)
                self.node_outputs.pop(node_id, None)
            self.rebuild()
        self._push_edit(
            before,
            self.tr("删除") if edges and not node_ids else self.tr("删除节点"),
        )
        LOGGER.info("delete_selected completed nodes=%s edges=%d", node_ids, len(edges))

    # --------------------------------------------------------------- clipboard
    def copy_selection(self) -> bool:
        """Copy selected graph nodes as an app-private clipboard snapshot."""
        if not self._edit_allowed():
            return False
        node_ids = self.selected_node_ids()
        if not node_ids:
            self.status_message.emit(self.tr("没有可复制的节点"), "warning")
            return False
        try:
            selection = capture_selection(
                self._graph,
                node_ids,
                workflow_id=self._root.workflow_id,
                context_path=self._instance_path,
            )
            payload = encode_clipboard(selection)
        except ClipboardError as exc:
            self.status_message.emit(str(exc), "warning")
            return False
        mime = QMimeData()
        mime.setData(NODE_CLIPBOARD_MIME, QByteArray(payload))
        clipboard = QApplication.clipboard()
        if clipboard is None:
            self.status_message.emit(self.tr("系统剪贴板不可用"), "error")
            return False
        clipboard.setMimeData(mime)
        self._last_clipboard_payload = payload
        self._paste_count = 0
        self.clipboard_changed.emit()
        self.status_message.emit(
            self.tr("已复制 {} 个节点").format(len(selection.nodes)), "success"
        )
        return True

    def has_clipboard_payload(self) -> bool:
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return False
        mime = clipboard.mimeData()
        return bool(mime is not None and mime.hasFormat(NODE_CLIPBOARD_MIME))

    def paste_clipboard(self, anchor: tuple[float, float] | None = None) -> bool:
        """Paste the current app-private graph selection into this canvas."""
        if not self._edit_allowed():
            return False
        clipboard = QApplication.clipboard()
        if clipboard is None:
            self.status_message.emit(self.tr("系统剪贴板不可用"), "error")
            return False
        mime = clipboard.mimeData()
        if mime is None or not mime.hasFormat(NODE_CLIPBOARD_MIME):
            self.status_message.emit(self.tr("剪贴板中没有可粘贴的节点"), "warning")
            return False
        payload = bytes(mime.data(NODE_CLIPBOARD_MIME))
        try:
            selection = decode_clipboard(payload)
        except ClipboardError as exc:
            self.status_message.emit(str(exc), "warning")
            return False
        if self._last_clipboard_payload != payload:
            self._last_clipboard_payload = payload
            self._paste_count = 0
        candidates = list(selection.nodes)
        for group in selection.groups:
            candidates.extend(group.nodes)
        for node in candidates:
            if node.type != PSEUDO_NODE_TYPE:
                continue
            raw = node.extensions.get(PSEUDO_EXTENSION_KEY)
            try:
                snapshot = PseudoSnapshot.from_dict(raw) if isinstance(raw, dict) else None
            except PseudoError:
                snapshot = None
            if (
                snapshot is None
                or Path(snapshot.source_workspace).expanduser().resolve()
                != self.workspace.expanduser().resolve()
            ):
                self.status_message.emit(
                    self.tr("历史节点不能粘贴到其他工作区"), "warning"
                )
                return False
        if anchor is None:
            anchor_point = self._paste_anchor()
            anchor = (anchor_point.x(), anchor_point.y())
        offset = (24.0 * self._paste_count, 24.0 * self._paste_count)
        before = self.snapshot()
        try:
            result = paste_selection(
                self._graph,
                selection,
                anchor=anchor,
                offset=offset,
            )
        except ClipboardError as exc:
            self.status_message.emit(str(exc), "warning")
            return False
        self.rebuild()
        for item in self._scene.selectedItems():
            item.setSelected(False)
        for node in result.nodes:
            item = self.node_items.get(node.id)
            if item is not None:
                item.setSelected(True)
        self._paste_count += 1
        self._push_edit(before, self.tr("粘贴节点"))
        self.status_message.emit(
            self.tr("已粘贴 {} 个节点").format(len(result.nodes)), "success"
        )
        return True

    def _paste_anchor(self) -> QPointF:
        if self._last_scene_pos is not None:
            viewport_point = self.mapFromScene(self._last_scene_pos)
            if self.viewport().rect().contains(viewport_point):
                return self._last_scene_pos
        return self.mapToScene(self.viewport().rect().center())

    # -------------------------------------------------------------- group edit
    def selected_node_ids(self) -> list[str]:
        return [
            item.node.id
            for item in self._scene.selectedItems()
            if isinstance(item, NodeItem)
        ]

    def create_group(self, label: str, node_ids: list[str] | None = None) -> str | None:
        """Wrap the selected nodes into a group instance on the canvas."""
        if not self._edit_allowed():
            return
        chosen = [
            node_id
            for node_id in dict.fromkeys(node_ids or self.selected_node_ids())
            if node_id in self._graph.nodes
        ]
        if not chosen:
            return None
        before = self.snapshot()
        selected = set(chosen)
        graph = self._graph
        inner_nodes = tuple(
            replace(
                node,
                position=(float(node.position[0]), float(node.position[1])),
                parameters=dict(node.parameters),
                variant_parameters={
                    key: dict(value) for key, value in node.variant_parameters.items()
                },
                metadata=dict(node.metadata),
                extensions=dict(node.extensions),
            )
            for node in (graph.nodes[node_id] for node_id in chosen)
        )
        inner_edges = tuple(
            edge
            for edge in graph.active_edges()
            if edge.source_node in selected and edge.target_node in selected
        )
        incoming = [
            edge
            for edge in graph.active_edges()
            if edge.target_node in selected and edge.source_node not in selected
        ]
        outgoing = [
            edge
            for edge in graph.active_edges()
            if edge.source_node in selected and edge.target_node not in selected
        ]

        inputs: list[GroupEndpoint] = []
        input_edges: list[Edge] = []
        endpoint_edges: list[Edge] = list(inner_edges)
        for index, edge in enumerate(incoming):
            definition = self.definition_for_node(graph.nodes[edge.target_node])
            port = (
                definition.input_port(edge.target_port, graph.nodes[edge.target_node].variant)
                if definition
                else None
            )
            if port is None:
                continue
            endpoint = GroupEndpoint(f"in{index}", port.label)
            inputs.append(endpoint)
            input_edges.append(edge)
            endpoint_edges.append(
                Edge(GROUP_INPUT_NODE, endpoint.id, edge.target_node, edge.target_port)
            )

        outputs: list[GroupEndpoint] = []
        seen: set[tuple[str, str]] = set()
        for edge in outgoing:
            key = (edge.source_node, edge.source_port)
            if key in seen:
                continue
            seen.add(key)
            definition = self.definition_for_node(graph.nodes[edge.source_node])
            port = (
                definition.output_port(edge.source_port, graph.nodes[edge.source_node].variant)
                if definition
                else None
            )
            if port is None:
                continue
            endpoint = GroupEndpoint(f"out{len(outputs)}", port.label)
            outputs.append(endpoint)
            endpoint_edges.append(
                Edge(edge.source_node, edge.source_port, GROUP_OUTPUT_NODE, endpoint.id)
            )

        positions = [graph.nodes[node_id].position for node_id in chosen]
        center_x = sum(position[0] for position in positions) / len(positions)
        center_y = sum(position[1] for position in positions) / len(positions)
        group_id = new_group_id()
        graph.groups[group_id] = GroupDefinition(
            id=group_id,
            label=label or self.tr("节点组"),
            description=self.tr("包含 {} 个节点").format(len(chosen)),
            inputs=tuple(inputs),
            outputs=tuple(outputs),
            nodes=inner_nodes,
            edges=tuple(endpoint_edges),
        )
        node = graph.add_node(group_id, position=(center_x, center_y))
        for node_id in chosen:
            graph.remove_node(node_id)
        for port, edge in zip(inputs, input_edges):
            graph.edges.append(Edge(edge.source_node, edge.source_port, node.id, port.id))
        for edge in outgoing:
            endpoint = next(
                (
                    endpoint
                    for endpoint in outputs
                    if graph.groups[group_id].output_source(endpoint.id)
                    == (edge.source_node, edge.source_port)
                ),
                None,
            )
            if endpoint is not None:
                graph.edges.append(Edge(node.id, endpoint.id, edge.target_node, edge.target_port))

        self.rebuild()
        item = self.node_items.get(node.id)
        if item is not None:
            item.setSelected(True)
        self._push_edit(before, self.tr("创建节点组"))
        return node.id

    def available_presets(self) -> list[tuple[Path, GroupPreset]]:
        return discover_group_presets(self.workspace)

    def instantiate_preset(self, preset: GroupPreset) -> str | None:
        """Add a private copy of a preset; later edits never touch the preset."""
        if not self._edit_allowed():
            return
        if not preset.groups:
            return None
        before = self.snapshot()
        definitions, root_id = clone_preset(preset)
        self._root.groups.update(definitions)
        center = self.mapToScene(self.viewport().rect().center())
        node = self._graph.add_node(
            root_id,
            position=(center.x() - NodeItem.WIDTH / 2, center.y() - 80.0),
        )
        self.rebuild()
        item = self.node_items.get(node.id)
        if item is not None:
            item.setSelected(True)
        self._push_edit(before, self.tr("添加节点组预设"))
        return node.id

    def ungroup(self, node_ids: list[str] | None = None) -> int:
        """Replace group instances with their inner nodes and edges."""
        if not self._edit_allowed():
            return 0
        chosen = [
            node_id
            for node_id in dict.fromkeys(node_ids or self.selected_node_ids())
            if node_id in self._graph.nodes
            and self._graph.nodes[node_id].type in self._graph.groups
        ]
        if not chosen:
            return 0
        before = self.snapshot()
        ungrouped = 0
        for group_node_id in chosen:
            node = self._graph.nodes[group_node_id]
            group = self._graph.groups[node.type]
            incoming = [e for e in self._graph.edges if e.target_node == group_node_id]
            outgoing = [e for e in self._graph.edges if e.source_node == group_node_id]
            inner_positions = [inner.position for inner in group.nodes] or [(0.0, 0.0)]
            center_x = sum(position[0] for position in inner_positions) / len(inner_positions)
            center_y = sum(position[1] for position in inner_positions) / len(inner_positions)
            offset_x = node.position[0] - center_x
            offset_y = node.position[1] - center_y

            id_map: dict[str, str] = {}
            for inner in group.nodes:
                new_id = new_node_id()
                id_map[inner.id] = new_id
                self._graph.nodes[new_id] = replace(
                    inner,
                    id=new_id,
                    position=(
                        inner.position[0] + offset_x,
                        inner.position[1] + offset_y,
                    ),
                    parameters=dict(inner.parameters),
                    variant_parameters={
                        key: dict(value)
                        for key, value in inner.variant_parameters.items()
                    },
                    metadata=dict(inner.metadata),
                    extensions=dict(inner.extensions),
                )
            for edge in group.edges:
                if edge.source_node == GROUP_INPUT_NODE or edge.target_node == GROUP_OUTPUT_NODE:
                    continue
                self._graph.edges.append(
                    Edge(
                        id_map[edge.source_node],
                        edge.source_port,
                        id_map[edge.target_node],
                        edge.target_port,
                    )
                )
            for edge in incoming:
                for local_id, local_port in group.input_targets(edge.target_port):
                    if local_id in id_map:
                        self._graph.edges.append(
                            Edge(
                                edge.source_node,
                                edge.source_port,
                                id_map[local_id],
                                local_port,
                            )
                        )
            for edge in outgoing:
                source = group.output_source(edge.source_port)
                if source is not None and source[0] in id_map:
                    self._graph.edges.append(
                        Edge(
                            id_map[source[0]],
                            source[1],
                            edge.target_node,
                            edge.target_port,
                        )
                    )
            self._graph.remove_node(group_node_id)
            ungrouped += 1
        self.rebuild()
        self._push_edit(before, self.tr("解散节点组"))
        return ungrouped

    def connect_ports(
        self,
        source_node: str,
        source_port: str,
        target_node: str,
        target_port: str,
        _before: dict | None = None,
        _text: str = "",
    ) -> str | None:
        if not self._edit_allowed():
            return
        before = _before if _before is not None else self.snapshot()
        try:
            self._graph.connect(
                source_node,
                source_port,
                target_node,
                target_port,
                registry=self._registry,
                definitions=self._edge_definitions(),
                resolver=self.definition_for_node,
            )
        except GraphError as exc:
            error = str(exc)
            self.status_message.emit(error, "warning")
            # a rewire already removed the old edge before this attempt
            self._push_edit(_before, self.tr("断开连接"))
            return error
        self._rebuild_edges()
        self._push_edit(before, _text or self.tr("连接"))
        return None

    def record_execution_snapshots(self, records) -> None:
        """Remember signatures and terminal states from the latest run."""
        self._execution_signatures = {
            str(node_id): str(record.execution_signature)
            for node_id, record in records.items()
            if getattr(record, "execution_signature", "")
        }
        self._execution_states = {
            str(node_id): (
                record.state.value if hasattr(record.state, "value") else str(record.state),
                str(record.message),
            )
            for node_id, record in records.items()
        }

    def clear_execution_snapshots(self) -> None:
        self._execution_signatures.clear()
        self._execution_states.clear()

    def _current_execution_signatures(self) -> dict[str, str]:
        self._commit_view()
        graph = self._root
        if graph.groups:
            graph, _targets = expand_workflow(graph)
        return execution_signatures(graph, self._registry)

    def _visible_signature(
        self, node_id: str, signatures: dict[str, str]
    ) -> str | None:
        node = self._graph.nodes.get(node_id)
        if node is None:
            return None
        expanded = self.expanded_node_id(node_id)
        if node.type in self._root.groups:
            parts = sorted(
                value
                for key, value in signatures.items()
                if key == expanded or key.startswith(f"{expanded}::")
            )
            if not parts:
                return None
            return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:32]
        return signatures.get(expanded)

    def _visible_snapshot_state(self, node_id: str) -> tuple[str, str] | None:
        node = self._graph.nodes.get(node_id)
        if node is None:
            return None
        expanded = self.expanded_node_id(node_id)
        if node.type not in self._root.groups:
            return self._execution_states.get(expanded)
        records = [
            (key, state)
            for key, state in self._execution_states.items()
            if key == expanded or key.startswith(f"{expanded}::")
        ]
        if not records:
            return None
        states = {state for _key, (state, _message) in records}
        if "failed" in states:
            return next(
                (state for _key, state in records if state[0] == "failed"),
                ("failed", ""),
            )
        if "cancelling" in states:
            return ("cancelling", self.tr("正在取消…"))
        if "cancelled" in states:
            return ("cancelled", self.tr("已取消"))
        if "blocked" in states:
            return ("blocked", self.tr("上游失败，已阻断"))
        if states == {"skipped"}:
            return ("skipped", self.tr("已跳过"))
        if states & {"succeeded", "cached", "replayed"}:
            return (
                "succeeded",
                self.tr("{} 个内部节点完成").format(len(records)),
            )
        return ("idle", "")

    def _refresh_execution_states(self) -> None:
        if not self._execution_signatures:
            return
        try:
            signatures = self._current_execution_signatures()
        except (GraphError, KeyError, ValueError):
            return
        for node_id in list(self.node_items):
            if node_id in (GROUP_INPUT_NODE, GROUP_OUTPUT_NODE):
                continue
            current = self.node_states.get(node_id)
            if current is None or current[0] in {
                "queued",
                "running",
                "cancelling",
            }:
                continue
            current_signature = self._visible_signature(node_id, signatures)
            previous_signature = self._visible_signature(
                node_id, self._execution_signatures
            )
            if current_signature is None or previous_signature is None:
                continue
            if current_signature == previous_signature:
                if current[0] == "stale":
                    snapshot = self._visible_snapshot_state(node_id)
                    if snapshot is not None:
                        self.set_node_state(node_id, *snapshot)
                continue
            if current[0] in {
                "succeeded",
                "cached",
                "replayed",
                "failed",
                "cancelled",
                "skipped",
                "stale",
            }:
                self.set_node_state(
                    node_id,
                    "stale",
                    self.tr("参数或输入已修改，需重新运行"),
                )

    def selected_layout_items(self) -> list[NodeItem]:
        return [
            item
            for item in self._scene.selectedItems()
            if isinstance(item, NodeItem)
            and item.node.id not in (GROUP_INPUT_NODE, GROUP_OUTPUT_NODE)
        ]

    def align_selected(self, mode: str) -> bool:
        """Align selected nodes to a shared edge or center line."""
        if not self._edit_allowed():
            return False
        items = self.selected_layout_items()
        if len(items) < 2:
            self.status_message.emit(
                self.tr("请选择至少两个节点进行对齐"), "warning"
            )
            return False
        rects = {item: item.sceneBoundingRect() for item in items}
        left = min(rect.left() for rect in rects.values())
        right = max(rect.right() for rect in rects.values())
        top = min(rect.top() for rect in rects.values())
        bottom = max(rect.bottom() for rect in rects.values())
        targets = {
            "left": left,
            "hcenter": (left + right) / 2.0,
            "right": right,
            "top": top,
            "vcenter": (top + bottom) / 2.0,
            "bottom": bottom,
        }
        if mode not in targets:
            return False
        before = self.snapshot()
        target = targets[mode]
        for item, rect in rects.items():
            if mode == "left":
                offset = QPointF(target - rect.left(), 0.0)
            elif mode == "hcenter":
                offset = QPointF(target - rect.center().x(), 0.0)
            elif mode == "right":
                offset = QPointF(target - rect.right(), 0.0)
            elif mode == "top":
                offset = QPointF(0.0, target - rect.top())
            elif mode == "vcenter":
                offset = QPointF(0.0, target - rect.center().y())
            else:
                offset = QPointF(0.0, target - rect.bottom())
            item.setPos(item.pos() + offset)
        self.update_edges()
        labels = {
            "left": self.tr("左对齐"),
            "hcenter": self.tr("水平居中"),
            "right": self.tr("右对齐"),
            "top": self.tr("上对齐"),
            "vcenter": self.tr("垂直居中"),
            "bottom": self.tr("下对齐"),
        }
        self._push_edit(before, labels[mode])
        return True

    def distribute_selected(self, axis: str) -> bool:
        """Distribute selected nodes with equal gaps between their bounds."""
        if not self._edit_allowed():
            return False
        items = self.selected_layout_items()
        if len(items) < 3:
            self.status_message.emit(
                self.tr("请选择至少三个节点进行等距分布"), "warning"
            )
            return False
        if axis not in {"horizontal", "vertical"}:
            return False
        before = self.snapshot()
        rects = {item: item.sceneBoundingRect() for item in items}
        if axis == "horizontal":
            ordered = sorted(items, key=lambda item: rects[item].center().x())
            first = rects[ordered[0]]
            last = rects[ordered[-1]]
            total_width = sum(rect.width() for rect in rects.values())
            gap = (
                last.right() - first.left() - total_width
            ) / (len(ordered) - 1)
            cursor = first.right()
            for item in ordered[1:-1]:
                target_left = cursor + gap
                item.setPos(
                    item.pos()
                    + QPointF(target_left - rects[item].left(), 0.0)
                )
                cursor = target_left + rects[item].width()
        else:
            ordered = sorted(items, key=lambda item: rects[item].center().y())
            first = rects[ordered[0]]
            last = rects[ordered[-1]]
            total_height = sum(rect.height() for rect in rects.values())
            gap = (
                last.bottom() - first.top() - total_height
            ) / (len(ordered) - 1)
            cursor = first.bottom()
            for item in ordered[1:-1]:
                target_top = cursor + gap
                item.setPos(
                    item.pos()
                    + QPointF(0.0, target_top - rects[item].top())
                )
                cursor = target_top + rects[item].height()
        self.update_edges()
        self._push_edit(
            before,
            self.tr("水平等距") if axis == "horizontal" else self.tr("垂直等距"),
        )
        return True

    def on_source_selection_changed(self, node_id: str) -> None:
        """Refresh previews without marking the graph as edited."""
        self.source_selection_changed.emit(node_id)

    def on_node_parameters_changed(self, node_id: str) -> None:
        if not self._edit_allowed():
            return
        self._refresh_execution_states()
        self._refresh_edge_diagnostics()
        current = self.node_states.get(node_id)
        if (
            current is not None
            and current[0] in {"succeeded", "cached", "failed", "cancelled"}
            and self._visible_signature(node_id, self._execution_signatures) is None
        ):
            self.set_node_state(
                node_id, "stale", self.tr("参数已修改，需重新运行")
            )
        pending = self._param_edit
        self._param_edit = None
        if pending is not None and pending[1].startswith(f"{node_id}:"):
            self._push_edit(pending[0], self.tr("修改参数"), merge_key=pending[1])
        else:
            self.on_graph_changed()

    def set_node_variant(self, node_id: str, variant: str) -> None:
        if not self._edit_allowed():
            return
        node = self._graph.nodes.get(node_id)
        if node is None:
            return
        definition = self.definition_for_node(node)
        if definition is None or not definition.interfaces:
            return
        allowed = {interface.id for interface in definition.interfaces}
        if variant not in allowed or variant == node.variant:
            return

        before = self.snapshot()
        old_variant = node.variant
        old_interface_id = definition.interface(old_variant).id
        new_interface_id = definition.interface(variant).id
        node.variant_parameters[old_interface_id] = dict(node.parameters)
        incident_ids = {
            edge.id
            for edge in self._graph.edges
            if edge.source_node == node_id or edge.target_node == node_id
        }
        active_ids = {
            edge.id
            for edge in self._graph.edges
            if edge.id in incident_ids and edge.enabled
        }
        for index, edge in enumerate(self._graph.edges):
            if edge.id in incident_ids and edge.enabled:
                self._graph.edges[index] = replace(
                    edge, enabled=False, variant=old_interface_id
                )

        node.variant = variant
        self._activate_node_variant_parameters(node, definition)
        claimed_inputs = {
            (edge.target_node, edge.target_port)
            for edge in self._graph.edges
            if edge.enabled and edge.id not in incident_ids
        }
        ordered_indices = sorted(
            (
                index
                for index, edge in enumerate(self._graph.edges)
                if edge.id in incident_ids
            ),
            key=lambda index: (
                self._graph.edges[index].id not in active_ids,
                self._graph.edges[index].id,
            ),
        )
        for index in ordered_indices:
            edge = self._graph.edges[index]
            source = self._graph.nodes.get(edge.source_node)
            target = self._graph.nodes.get(edge.target_node)
            if source is None or target is None:
                continue
            source_def = self.definition_for_node(source)
            target_def = self.definition_for_node(target)
            source_port = (
                source_def.output_port(edge.source_port, source.variant)
                if source_def is not None
                else None
            )
            target_port = (
                target_def.input_port(edge.target_port, target.variant)
                if target_def is not None
                else None
            )
            compatible = (
                source_port is not None
                and target_port is not None
                and (
                    source_port.type == target_port.type
                    or "any" in (source_port.type, target_port.type)
                )
            )
            restore = (
                edge.id in active_ids
                or edge.variant == new_interface_id
                or edge.variant == ""
            )
            key = (edge.target_node, edge.target_port)
            if compatible and restore and key not in claimed_inputs:
                self._graph.edges[index] = replace(
                    edge, enabled=True, variant=""
                )
                claimed_inputs.add(key)
        self.rebuild()
        self._push_edit(before, self.tr("切换输入模式"))
        self.on_node_parameters_changed(node_id)

    def begin_parameter_edit(self, node_id: str, param_id: str) -> None:
        if not self._edit_allowed():
            return
        self._param_edit = (self.snapshot(), f"{node_id}:{param_id}")

    # ----------------------------------------------------------------- history
    def snapshot(self) -> dict:
        self._commit_view()
        return {
            "path": list(self._path),
            "instance_path": list(self._instance_path),
            "graph": self._root.to_dict(),
        }

    def _push_edit(
        self, before: dict | None, text: str, merge_key: str = ""
    ) -> None:
        if before is None:
            return
        self._commit_view()
        if self._root.groups:
            prune_group_edges(self._root, self._registry)
        after = self.snapshot()
        if after == before:
            return
        self.undo_stack.push(GraphSnapshotCommand(self, before, after, text, merge_key))
        if self._path and self._endpoint_signature() != self._boundary_signature:
            self._refresh_boundaries()
        self.on_graph_changed()

    def apply_history(self, data: dict) -> None:
        if not self._edit_allowed():
            return
        self._root = WorkflowGraph.from_dict(data["graph"])
        path = tuple(data.get("path") or ())
        self._path = path if path and path[-1] in self._root.groups else ()
        instance_path = tuple(data.get("instance_path") or ())
        self._instance_path = instance_path[: len(self._path)]
        self._graph = self._build_view()
        self.node_states.clear()
        self.node_progress.clear()
        self.rebuild()
        self.context_changed.emit(self.breadcrumb())
        self.on_graph_changed()

    def clear_snap_guides(self) -> None:
        self._snap_x = None
        self._snap_y = None
        self._snap_x_target = None
        self._snap_y_target = None
        self._snap_x_line = None
        self._snap_y_line = None
        self._snap_selection_rect = None
        self.viewport().update()

    def snap_node_positions(
        self,
        proposed: dict[NodeItem, QPointF],
        *,
        invert_enabled: bool = False,
    ) -> dict[NodeItem, QPointF]:
        """Snap a dragged node group to other node edges and centers.

        ``invert_enabled`` temporarily reverses the current snap setting while
        the group is moving. A snap is latched until the group moves beyond a
        larger release threshold, avoiding guide flicker when several
        candidates are close. Same-kind edge/center matches win ties over
        cross-kind matches.
        """
        selected = list(proposed)
        snapping = self._snap_enabled != invert_enabled
        if not snapping or not selected:
            self.clear_snap_guides()
            return dict(proposed)
        others = [
            item for item in self.node_items.values() if item not in proposed
        ]
        if not others:
            self.clear_snap_guides()
            return dict(proposed)

        selected_rect = QRectF()
        for item in selected:
            rect = item.boundingRect().translated(proposed[item])
            selected_rect = (
                rect if selected_rect.isNull() else selected_rect.united(rect)
            )

        scale = max(self.transform().m11(), 0.01)
        activate = 6.0 / scale
        release = 10.0 / scale
        x_lines = (
            selected_rect.left(),
            selected_rect.center().x(),
            selected_rect.right(),
        )
        y_lines = (
            selected_rect.top(),
            selected_rect.center().y(),
            selected_rect.bottom(),
        )

        def keep_latched(
            lines: tuple[float, float, float],
            target: NodeItem | None,
            target_coord: float | None,
            line_index: int | None,
        ):
            if (
                target is None
                or target not in others
                or target_coord is None
                or line_index is None
            ):
                return None
            distance = abs(target_coord - lines[line_index])
            if distance > release:
                return None
            return target_coord - lines[line_index], target_coord, target, line_index

        x_match = keep_latched(
            x_lines,
            self._snap_x_target,
            self._snap_x,
            self._snap_x_line,
        )
        y_match = keep_latched(
            y_lines,
            self._snap_y_target,
            self._snap_y,
            self._snap_y_line,
        )

        x_candidates = []
        y_candidates = []
        for item in others:
            rect = item.sceneBoundingRect()
            x_targets = (rect.left(), rect.center().x(), rect.right())
            y_targets = (rect.top(), rect.center().y(), rect.bottom())
            for line_index, line in enumerate(x_lines):
                for target_index, target in enumerate(x_targets):
                    distance = abs(target - line)
                    if distance > activate:
                        continue
                    score = distance + (0.0 if line_index == target_index else activate * 0.35)
                    x_candidates.append(
                        (score, distance, target - line, target, item, line_index)
                    )
            for line_index, line in enumerate(y_lines):
                for target_index, target in enumerate(y_targets):
                    distance = abs(target - line)
                    if distance > activate:
                        continue
                    score = distance + (0.0 if line_index == target_index else activate * 0.35)
                    y_candidates.append(
                        (score, distance, target - line, target, item, line_index)
                    )

        if x_match is None and x_candidates:
            _score, _distance, dx, target, item, line_index = min(
                x_candidates, key=lambda candidate: (candidate[0], candidate[1])
            )
            x_match = (dx, target, item, line_index)
        if y_match is None and y_candidates:
            _score, _distance, dy, target, item, line_index = min(
                y_candidates, key=lambda candidate: (candidate[0], candidate[1])
            )
            y_match = (dy, target, item, line_index)

        if x_match is None:
            self._snap_x = None
            self._snap_x_target = None
            self._snap_x_line = None
        else:
            dx, self._snap_x, self._snap_x_target, self._snap_x_line = x_match
        if y_match is None:
            self._snap_y = None
            self._snap_y_target = None
            self._snap_y_line = None
        else:
            dy, self._snap_y, self._snap_y_target, self._snap_y_line = y_match

        offset = QPointF(
            x_match[0] if x_match is not None else 0.0,
            y_match[0] if y_match is not None else 0.0,
        )
        self._snap_selection_rect = selected_rect.translated(offset)
        self.viewport().update()
        if x_match is None and y_match is None:
            return dict(proposed)
        return {
            item: position + offset for item, position in proposed.items()
        }

    def begin_move(self) -> None:
        if not self._edit_allowed():
            return
        self.clear_snap_guides()
        self._move_before = self.snapshot()

    def finish_move(self) -> None:
        self.clear_snap_guides()
        if not self._edit_allowed():
            return
        before = self._move_before
        self._move_before = None
        self._push_edit(before, self.tr("移动节点"))

    def on_graph_changed(self) -> None:
        self._refresh_execution_states()
        self.graph_changed.emit()

    # ------------------------------------------------------------------ edges
    def _edge_points(self, edge: Edge) -> tuple[QPointF, QPointF] | None:
        source_item = self.node_items.get(edge.source_node)
        target_item = self.node_items.get(edge.target_node)
        if source_item is None or target_item is None:
            return None
        source_port = source_item.port_center(edge.source_port, False)
        target_port = target_item.port_center(edge.target_port, True)
        if source_port is None or target_port is None:
            return None
        return (
            source_item.mapToScene(source_port),
            target_item.mapToScene(target_port),
        )

    def _rebuild_edges(self) -> None:
        if self._badge_overlay is not None:
            self._scene.removeItem(self._badge_overlay)
            self._badge_overlay = None
        for item in self.edge_items:
            self._scene.removeItem(item)
        self.edge_items.clear()
        definitions = self._edge_definitions()
        has_invalid = False
        for edge in self._graph.edges:
            points = self._edge_points(edge)
            if points is None:
                continue
            start, end = points
            diagnostic = self._graph.edge_diagnostic(
                edge, self._registry, definitions
            )
            if diagnostic.reason:
                state = EdgeItem.STATE_INVALID
                summary = diagnostic.summary or diagnostic.reason
                has_invalid = True
            elif not edge.enabled:
                state = EdgeItem.STATE_INACTIVE
                summary = diagnostic.summary or self.tr("连接当前未启用")
            else:
                state = EdgeItem.STATE_ACTIVE
                summary = ""
            item = EdgeItem(
                edge,
                self._edge_color(edge),
                state=state,
                summary=summary,
            )
            self._scene.addItem(item)
            item.set_endpoints(start, end)
            self.edge_items.append(item)
        if has_invalid:
            overlay = EdgeBadgeOverlay(self)
            self._scene.addItem(overlay)
            self._badge_overlay = overlay
            for item in self.edge_items:
                item._badge_overlay = overlay

    def _edge_color(self, edge: Edge) -> str:
        node = self._graph.nodes.get(edge.source_node)
        if node is None:
            return theme.TEXT_MUTED
        definition = self.definition_for_node(node)
        if definition is None:
            return theme.TEXT_MUTED
        port = definition.output_port(edge.source_port, node.variant)
        if port is None:
            return theme.TEXT_MUTED
        spec = DATA_TYPES.get(port.type)
        color_key = spec.color_key if spec is not None else port.type
        return theme.PORT_COLORS.get(color_key, theme.TEXT_MUTED)

    def _refresh_edge_diagnostics(self) -> None:
        """Re-evaluate parameter-dependent diagnostics without rebuilding items."""
        definitions = self._edge_definitions()
        has_invalid = False
        for item in self.edge_items:
            diagnostic = self._graph.edge_diagnostic(
                item.edge, self._registry, definitions
            )
            if diagnostic.reason:
                state = EdgeItem.STATE_INVALID
                summary = diagnostic.summary or diagnostic.reason
                has_invalid = True
            elif not item.edge.enabled:
                state = EdgeItem.STATE_INACTIVE
                summary = diagnostic.summary or self.tr("连接当前未启用")
            else:
                state = EdgeItem.STATE_ACTIVE
                summary = ""
            item.set_diagnostic(state, summary)
        if has_invalid:
            if self._badge_overlay is None:
                overlay = EdgeBadgeOverlay(self)
                self._scene.addItem(overlay)
                self._badge_overlay = overlay
            for item in self.edge_items:
                item._badge_overlay = self._badge_overlay
            self._badge_overlay.refresh()
        elif self._badge_overlay is not None:
            self._scene.removeItem(self._badge_overlay)
            self._badge_overlay = None
            for item in self.edge_items:
                item._badge_overlay = None

    def update_edges(self) -> None:
        for item in self.edge_items:
            points = self._edge_points(item.edge)
            if points is None:
                continue
            start, end = points
            item.set_endpoints(start, end)
        if self._badge_overlay is not None:
            self._badge_overlay.refresh()

    # ------------------------------------------------------------------- link
    @property
    def link_active(self) -> bool:
        return self._link is not None

    def begin_link(self, item: NodeItem, port_id: str, is_input: bool) -> None:
        if not self._edit_allowed():
            return
        self.cancel_link()
        if is_input:
            existing = [
                edge
                for edge in self._graph.edges
                if edge.target_node == item.node.id and edge.target_port == port_id
            ]
            if existing:
                self._link_before = self.snapshot()
                for edge in existing:
                    self._graph.disconnect(edge)
                self._rebuild_edges()
                source_item = None
                source_port = ""
                for edge in existing:
                    candidate = self.node_items.get(edge.source_node)
                    if candidate is None:
                        continue
                    if (
                        candidate.definition.output_port(
                            edge.source_port, candidate.node.variant
                        )
                        is not None
                    ):
                        source_item = candidate
                        source_port = edge.source_port
                        break
                if source_item is None:
                    self._push_edit(self._link_before, self.tr("断开连接"))
                    self._link_before = None
                    return
                item = source_item
                port_id = source_port
                is_input = False
                self.on_graph_changed()
        definition = item.definition
        port = (
            definition.input_port(port_id, item.node.variant)
            if is_input
            else definition.output_port(port_id, item.node.variant)
        )
        if port is None:
            return
        spec = DATA_TYPES.get(port.type)
        color_key = spec.color_key if spec is not None else port.type
        color = QColor(theme.PORT_COLORS.get(color_key, theme.NODE_SELECTED))
        self._link = {
            "item": item,
            "port": port_id,
            "is_input": is_input,
            "type": port.type,
            "color": color,
        }
        start = item.mapToScene(item.port_center(port_id, is_input))
        self._link_start = start
        self._link_item = QGraphicsPathItem()
        self._link_item.setZValue(5.0)
        self._scene.addItem(self._link_item)
        self._set_link_preview_pen(False)
        self._update_link_path(start)
        self.viewport().setCursor(Qt.CursorShape.CrossCursor)

    def _set_link_preview_pen(self, incompatible: bool) -> None:
        if self._link_item is None or self._link is None:
            return
        color = QColor(theme.ERROR) if incompatible else self._link["color"]
        self._link_item.setPen(
            QPen(
                color,
                2.0,
                Qt.PenStyle.DashLine,
                Qt.PenCapStyle.RoundCap,
            )
        )

    def _update_link_path(self, end: QPointF) -> None:
        if self._link_item is None:
            return
        start_dir = -1 if self._link and self._link["is_input"] else 1
        path = edge_path(self._link_start, end, start_dir, -start_dir)
        self._link_item.setPath(path)

    def update_link(self, scene_pos: QPointF) -> None:
        if self._link is None:
            return
        target = self._find_port(scene_pos)
        if target is None:
            self._set_link_preview_pen(False)
            self._update_link_path(scene_pos)
            return
        item, port_id, is_input = target
        if is_input == self._link["is_input"]:
            self._set_link_preview_pen(False)
            self._update_link_path(scene_pos)
            return
        definition = item.definition
        port = (
            definition.input_port(port_id, item.node.variant)
            if is_input
            else definition.output_port(port_id, item.node.variant)
        )
        if port is None:
            self._set_link_preview_pen(False)
            self._update_link_path(scene_pos)
            return
        incompatible = (
            port.type != self._link["type"]
            and "any" not in (port.type, self._link["type"])
        )
        self._set_link_preview_pen(incompatible)
        center = item.port_center(port_id, is_input)
        if center is not None:
            self._update_link_path(item.mapToScene(center))
        if not incompatible:
            self.status_message.emit(self.tr("松开以连接"), "info")

    def _find_port(self, scene_pos: QPointF) -> tuple[NodeItem, str, bool] | None:
        best: tuple[NodeItem, str, bool] | None = None
        best_distance = float("inf")
        for item in self.node_items.values():
            local = item.mapFromScene(scene_pos)
            hit = item.port_at(local)
            if hit is None:
                continue
            center = item.port_center(hit[0], hit[1])
            if center is None:
                continue
            distance = scene_pos - item.mapToScene(center)
            distance_squared = distance.x() ** 2 + distance.y() ** 2
            if distance_squared < best_distance:
                best = (item, hit[0], hit[1])
                best_distance = distance_squared
        return best

    def finish_link(self, scene_pos: QPointF) -> None:
        if not self._edit_allowed():
            return
        link = self._link
        if link is None:
            return
        target = self._find_port(scene_pos)
        if target is None:
            self.cancel_link()
            return
        item, port_id, is_input = target
        if is_input == link["is_input"]:
            self.cancel_link()
            self.status_message.emit(
                self.tr("请将输出端口与输入端口相连"), "warning"
            )
            return
        if link["is_input"]:
            source_node, source_port = item.node.id, port_id
            target_node, target_port = link["item"].node.id, link["port"]
        else:
            source_node, source_port = link["item"].node.id, link["port"]
            target_node, target_port = item.node.id, port_id
        rewired = self._link_before
        self._link_before = None
        self.cancel_link()
        self.connect_ports(
            source_node,
            source_port,
            target_node,
            target_port,
            _before=rewired,
            _text=self.tr("改线") if rewired else self.tr("连接"),
        )

    def cancel_link(self, record: bool = True) -> None:
        if self._link_item is not None:
            self._scene.removeItem(self._link_item)
            self._link_item = None
        self._link = None
        self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        before = self._link_before
        self._link_before = None
        if record:
            self._push_edit(before, self.tr("断开连接"))

    # --------------------------------------------------------------- statuses
    def reset_states(self) -> None:
        self.node_states.clear()
        self.node_progress.clear()
        for item in self.node_items.values():
            item.set_status("idle", "")

    def set_node_state(self, node_id: str, state: str, message: str = "") -> None:
        self.node_states[node_id] = (state, message)
        item = self.node_items.get(node_id)
        if item is not None:
            item.set_status(state, message)

    def set_node_progress(self, node_id: str, value: float | None) -> None:
        self.node_progress[node_id] = value
        item = self.node_items.get(node_id)
        if item is not None:
            item.set_progress(value)

    def set_node_progress_text(self, node_id: str, text: str) -> None:
        item = self.node_items.get(node_id)
        if item is not None:
            item.set_progress_detail(text)

    def set_outputs(self, outputs: dict[str, dict]) -> None:
        self.node_outputs = dict(outputs)

    def available_outputs(self, node_id: str) -> dict:
        node = self._graph.nodes.get(node_id)
        if node is not None and node.type == PSEUDO_NODE_TYPE:
            snapshot = pseudo_snapshot(node)
            if snapshot is not None:
                try:
                    return snapshot.output_values()
                except PseudoError:
                    return {}
        return dict(self.node_outputs.get(node_id) or {})

    def open_output(self, node_id: str) -> None:
        outputs = self.available_outputs(node_id)
        node = self._graph.nodes.get(node_id)
        group = self._graph.groups.get(node.type) if node is not None else None
        if not outputs and group is not None:
            for port in group.outputs:
                target = resolve_group_output(self._graph, node_id, group, port.id)
                value = self.node_outputs.get(target[0], {}).get(target[1]) if target else None
                if value is not None:
                    outputs[port.id] = value
        if not outputs:
            self.status_message.emit(self.tr("该节点还没有可打开的输出"), "info")
            return
        for value in outputs.values():
            if self._open_value(value):
                return
        self.status_message.emit(self.tr("该节点的输出无法直接打开"), "warning")

    @staticmethod
    def _open_value(value) -> bool:
        spec = DATA_TYPES.for_value(value)
        path = spec.open_target(value) if spec is not None else None
        if path is None:
            return False
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        return True

    def request_run_node(self, node_id: str) -> None:
        self.run_node_requested.emit(node_id)

    def request_rerun_node(self, node_id: str) -> None:
        self.rerun_node_requested.emit(node_id)

    def request_retry_branch(self, node_id: str) -> None:
        self.retry_branch_requested.emit(node_id)

    def request_reset_failure(self, node_id: str) -> None:
        self.reset_failure_requested.emit(node_id)

    # ------------------------------------------------------------------ view
    def visible_scene_rect(self) -> QRectF:
        """Return the visible viewport area in scene coordinates."""
        return self.mapToScene(self.viewport().rect()).boundingRect()

    def fit_view(self) -> None:
        rect = self._scene.itemsBoundingRect()
        if rect.isEmpty():
            return
        self.fitInView(rect.adjusted(-90.0, -90.0, 90.0, 90.0), Qt.AspectRatioMode.KeepAspectRatio)
        if self.transform().m11() > 1.0:
            self.setTransform(QTransform())
            self.centerOn(rect.center())

    def zoom_in(self) -> None:
        self.scale(1.2, 1.2)

    def zoom_out(self) -> None:
        self.scale(1 / 1.2, 1 / 1.2)

    def wheelEvent(self, event) -> None:
        target = self._wheel_target(event)
        if target is not None:
            QApplication.sendEvent(target, event)
            event.accept()
            return
        if self._embedded_control_active():
            event.accept()
            return
        factor = 1.0015 ** event.angleDelta().y()
        new_scale = self.transform().m11() * factor
        if new_scale < 0.15 or new_scale > 3.5:
            return
        self.scale(factor, factor)

    def _embedded_control_active(self) -> bool:
        popup_active = False
        if self._active_popup is not None:
            try:
                popup_active = self._active_popup.view().isVisible()
            except RuntimeError:
                self._active_popup = None
        focus_item = self.scene().focusItem()
        return popup_active or isinstance(
            focus_item, QGraphicsProxyWidget
        )

    def _wheel_target(self, event):
        """The embedded control under the cursor, if any.

        Qt sends wheel events to the view before the embedded widget, so the
        canvas would otherwise zoom while the user is trying to interact with
        an input, popup menu, or scrollable parameter widget.
        """
        proxy = self.itemAt(event.position().toPoint())
        if not isinstance(proxy, QGraphicsProxyWidget):
            return None
        container = proxy.widget()
        if container is None:
            return None
        local = proxy.mapFromScene(self.mapToScene(event.position().toPoint()))
        widget = container.childAt(local.toPoint())
        while widget is not None and widget is not container:
            if isinstance(widget, QAbstractScrollArea):
                return widget.viewport()
            if isinstance(widget, (QComboBox, QLineEdit, QAbstractSpinBox)):
                return widget
            widget = widget.parentWidget()
        return None

    def mousePressEvent(self, event) -> None:
        if not isinstance(self.itemAt(event.position().toPoint()), QGraphicsProxyWidget):
            self.setFocus(Qt.FocusReason.MouseFocusReason)
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning = True
            self._pan_origin = event.position().toPoint()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        self._last_scene_pos = self.mapToScene(event.position().toPoint())
        if self._panning:
            delta = event.position().toPoint() - self._pan_origin
            self._pan_origin = event.position().toPoint()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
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

    def keyPressEvent(self, event) -> None:
        # An embedded editor owns the keyboard while it has focus: Delete must
        # remove text, not the selected node.
        if isinstance(self.scene().focusItem(), QGraphicsProxyWidget):
            super().keyPressEvent(event)
            return
        if (
            event.key() == Qt.Key.Key_K
            and event.modifiers() == Qt.KeyboardModifier.ControlModifier
        ):
            cursor_pos = self.viewport().mapFromGlobal(QCursor.pos())
            scene_pos = (
                self.mapToScene(cursor_pos)
                if self.viewport().rect().contains(cursor_pos)
                else None
            )
            self.node_search_requested.emit(scene_pos)
            event.accept()
            return
        if event.key() in {
            Qt.Key.Key_Left,
            Qt.Key.Key_Right,
            Qt.Key.Key_Up,
            Qt.Key.Key_Down,
        }:
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_selection()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Paste):
            self.paste_clipboard()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.cancel_link()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Delete:
            self.delete_selected()
            event.accept()
            return
        if event.key() == Qt.Key.Key_0 and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.fit_view()
            event.accept()
            return
        super().keyPressEvent(event)

    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:
        super().drawForeground(painter, rect)
        if self._snap_x is None and self._snap_y is None:
            return
        selected = self._snap_selection_rect
        if selected is None:
            return
        live_items = tuple(self.node_items.values())
        targets = (self._snap_x_target, self._snap_y_target)
        if any(
            target is not None
            and not any(target is item for item in live_items)
            for target in targets
        ):
            self.clear_snap_guides()
            return
        color = QColor(theme.NODE_SELECTED)
        guide_pen = QPen(color, 1.3, Qt.PenStyle.DashLine)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        if self._snap_x is not None and self._snap_x_target is not None:
            target_rect = self._snap_x_target.sceneBoundingRect()
            top = min(selected.top(), target_rect.top())
            bottom = max(selected.bottom(), target_rect.bottom())
            painter.setPen(guide_pen)
            painter.drawLine(QLineF(self._snap_x, top, self._snap_x, bottom))

        if self._snap_y is not None and self._snap_y_target is not None:
            target_rect = self._snap_y_target.sceneBoundingRect()
            left = min(selected.left(), target_rect.left())
            right = max(selected.right(), target_rect.right())
            painter.setPen(guide_pen)
            painter.drawLine(QLineF(left, self._snap_y, right, self._snap_y))

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:
        painter.fillRect(rect, QColor(theme.BACKGROUND))
        scale = self.transform().m11()
        step = 20.0
        if scale < 0.4:
            step = 100.0
        elif scale < 0.75:
            step = 50.0
        left = math.floor(rect.left() / step) * step
        top = math.floor(rect.top() / step) * step
        minor_lines: list[QLineF] = []
        major_lines: list[QLineF] = []
        x = left
        while x < rect.right():
            line = QLineF(x, rect.top(), x, rect.bottom())
            if round(x / step) % 5 == 0:
                major_lines.append(line)
            else:
                minor_lines.append(line)
            x += step
        y = top
        while y < rect.bottom():
            line = QLineF(rect.left(), y, rect.right(), y)
            if round(y / step) % 5 == 0:
                major_lines.append(line)
            else:
                minor_lines.append(line)
            y += step
        if minor_lines:
            painter.setPen(QPen(QColor(theme.GRID_MINOR), 1.0))
            painter.drawLines(minor_lines)
        if major_lines:
            painter.setPen(QPen(QColor(theme.GRID_MAJOR), 1.0))
            painter.drawLines(major_lines)

    # ------------------------------------------------------------------ menus
    def _build_blank_menu(
        self, scene_pos: QPointF | None = None
    ) -> QMenu:
        menu = QMenu(self)
        if not self._run_locked:
            search = menu.addAction(self.tr("搜索节点…"))
            search.triggered.connect(
                lambda _checked=False: self.node_search_requested.emit(scene_pos)
            )
            menu.addSeparator()
        if self._path:
            back = menu.addAction(self.tr("退出节点组"))
            back.setToolTip("Alt+Up")
            back.triggered.connect(self.exit_group)
            menu.addSeparator()
        if self._run_locked:
            fit = menu.addAction(self.tr("适应视图"))
            fit.triggered.connect(self.fit_view)
            return menu
        self._build_add_menu(menu)
        menu.addSeparator()
        paste = menu.addAction(self.tr("粘贴节点"))
        paste.setEnabled(self.has_clipboard_payload())
        paste.triggered.connect(lambda: self.paste_clipboard())
        menu.addSeparator()
        fit = menu.addAction(self.tr("适应视图"))
        fit.triggered.connect(self.fit_view)
        return menu

    def _build_add_menu(self, menu: QMenu) -> None:
        for category, definitions in self._registry.by_category().items():
            submenu = menu.addMenu(node_text.translate(category))
            for definition in definitions:
                action = submenu.addAction(node_text.translate(definition.label))
                action.setToolTip(node_text.translate(definition.description))
                action.triggered.connect(
                    lambda _checked=False, node_type=definition.type: self.add_node(node_type)
                )
        presets = self.available_presets()
        submenu = menu.addMenu(self.tr("节点组预设"))
        if not presets:
            empty = submenu.addAction(self.tr("暂无节点组预设"))
            empty.setEnabled(False)
        else:
            for path, preset in presets:
                action = submenu.addAction(node_text.translate(preset.label))
                action.setToolTip(str(path))
                action.triggered.connect(
                    lambda _checked=False, item=preset: self.instantiate_preset(item)
                )

    @staticmethod
    def _owner_node_item(item):
        current = item
        while current is not None:
            if isinstance(current, NodeItem):
                return current
            current = current.parentItem()
        return None

    def _popup_owner_node_item(self, item):
        source = self._active_popup
        if source is None:
            return None
        try:
            popup = source._popup_proxy
            owner_proxy = source._owner_proxy()
        except (AttributeError, RuntimeError):
            return None
        if item is not popup or owner_proxy is None:
            return None
        return self._owner_node_item(owner_proxy)

    def _context_input_widget(self, proxy, event):
        container = proxy.widget()
        if container is None:
            return None
        local = proxy.mapFromScene(self.mapToScene(event.pos()))
        widget = container.childAt(local.toPoint())
        while widget is not None:
            if isinstance(widget, (QLineEdit, QPlainTextEdit, QTextEdit)):
                return widget
            if isinstance(widget, QComboBox) and widget.isEditable():
                return widget.lineEdit()
            if isinstance(widget, QAbstractSpinBox):
                return widget.lineEdit() or widget
            if widget is container:
                break
            widget = widget.parentWidget()
        return None

    def _forward_context_menu(self, widget, event) -> None:
        global_pos = event.globalPos()
        source_menu = self._standard_input_context_menu(widget)
        if source_menu is not None:
            widget.setFocus(Qt.FocusReason.MouseFocusReason)
            menu = self._top_level_input_menu(source_menu)
            highlight_widgets = self._context_highlight_widgets(widget)
            for target in highlight_widgets:
                target.setProperty("contextMenuActive", True)
                self._repolish_widget(target)
            try:
                menu.exec(global_pos)
            finally:
                for target in highlight_widgets:
                    target.setProperty("contextMenuActive", False)
                    self._repolish_widget(target)
                widget.setFocus(Qt.FocusReason.OtherFocusReason)
                menu.deleteLater()
                source_menu.deleteLater()
            return
        forwarded = QContextMenuEvent(
            event.reason(),
            widget.mapFromGlobal(global_pos),
            global_pos,
            event.modifiers(),
        )
        QApplication.sendEvent(widget, forwarded)

    @staticmethod
    def _standard_input_context_menu(widget):
        factory = getattr(widget, "createStandardContextMenu", None)
        return factory() if callable(factory) else None

    def _top_level_input_menu(self, source_menu: QMenu) -> QMenu:
        menu = QMenu(self.window())
        menu.setToolTipsVisible(source_menu.toolTipsVisible())
        for action in source_menu.actions():
            menu.addAction(action)
        return menu

    @staticmethod
    def _repolish_widget(widget) -> None:
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)

    @staticmethod
    def _context_highlight_widgets(widget) -> tuple[object, ...]:
        widgets = [widget]
        parent = widget.parentWidget()
        while parent is not None:
            if isinstance(parent, (QAbstractSpinBox, QComboBox)):
                widgets.append(parent)
                break
            parent = parent.parentWidget()
        return tuple(widgets)

    def contextMenuEvent(self, event) -> None:
        item = self.itemAt(event.pos())
        if isinstance(item, QGraphicsProxyWidget):
            input_widget = self._context_input_widget(item, event)
            if input_widget is not None:
                self._forward_context_menu(input_widget, event)
                event.accept()
                return
            owner = self._owner_node_item(item) or self._popup_owner_node_item(item)
            if owner is not None:
                self.close_active_popup()
                event.accept()
                owner.show_context_menu(event.globalPos())
                return
        if isinstance(item, NodeItem):
            # NodeItem handles its own menu; this path is rarely reached.
            super().contextMenuEvent(event)
            return
        if isinstance(item, EdgeItem):
            if self._run_locked:
                event.accept()
                return
            self._build_edge_menu(item).exec(event.globalPos())
            return
        self._build_blank_menu(self.mapToScene(event.pos())).exec(event.globalPos())

    def _build_edge_menu(self, item: EdgeItem) -> QMenu:
        menu = QMenu(self)
        diagnostic = self._graph.edge_diagnostic(
            item.edge, self._registry, self._edge_definitions()
        )
        if not item.edge.enabled and diagnostic.can_enable:
            enable_action = menu.addAction(self.tr("启用连接"))
            enable_action.triggered.connect(
                lambda _checked=False, edge_id=item.edge.id: self._enable_connection(
                    edge_id
                )
            )
        action = menu.addAction(self.tr("删除连线"))
        action.triggered.connect(lambda: self._delete_edge(item.edge))
        return menu

    def _delete_edge(self, edge: Edge) -> None:
        if not self._edit_allowed():
            return
        before = self.snapshot()
        self._graph.disconnect(edge)
        self._rebuild_edges()
        self._push_edit(before, self.tr("删除连线"))
