"""Versioned graph selections for the application clipboard.

The module is deliberately Qt-free.  The GUI owns the system clipboard and
passes bytes to these helpers; this keeps graph snapshot validation and ID
remepping testable without a display server.
"""

from __future__ import annotations

import copy
import json
import math
from dataclasses import dataclass, field
from typing import Any

from .graph import (
    GROUP_INPUT_NODE,
    GROUP_OUTPUT_NODE,
    Edge,
    GroupDefinition,
    GroupEndpoint,
    NodeInstance,
    WorkflowGraph,
    new_edge_id,
    new_group_id,
    new_node_id,
)
from .groups import collect_group_definitions
from .i18n import tr

NODE_CLIPBOARD_FORMAT = "frame2x.nodes"
NODE_CLIPBOARD_MIME = "application/x-frame2x-nodes+json"
NODE_CLIPBOARD_VERSION = 1
NODE_CLIPBOARD_MAX_BYTES = 16 * 1024 * 1024
NODE_CLIPBOARD_MAX_NODES = 1000
NODE_CLIPBOARD_MAX_EDGES = 8000
NODE_CLIPBOARD_MAX_GROUPS = 256

_RESERVED_NODE_IDS = {GROUP_INPUT_NODE, GROUP_OUTPUT_NODE}


class ClipboardError(ValueError):
    """A clipboard payload is malformed or unsafe to paste."""


@dataclass(frozen=True)
class SelectionClipboard:
    """An independent, serializable snapshot of a graph selection."""

    nodes: tuple[NodeInstance, ...]
    edges: tuple[Edge, ...]
    groups: tuple[GroupDefinition, ...] = ()
    source_workflow_id: str = ""
    source_context: tuple[str, ...] = ()


@dataclass(frozen=True)
class PasteResult:
    """Objects inserted by one paste operation."""

    nodes: tuple[NodeInstance, ...]
    edges: tuple[Edge, ...]
    groups: tuple[GroupDefinition, ...] = ()
    node_mapping: dict[str, str] = field(default_factory=dict)


def _clone_value(value: Any) -> Any:
    return copy.deepcopy(value)


def _clone_node(
    node: NodeInstance,
    identifier: str,
    *,
    group_mapping: dict[str, str],
) -> NodeInstance:
    return NodeInstance(
        id=identifier,
        type=group_mapping.get(node.type, node.type),
        position=(float(node.position[0]), float(node.position[1])),
        parameters=_clone_value(node.parameters),
        definition_version=max(1, int(node.definition_version)),
        variant=str(node.variant),
        variant_parameters={
            str(key): _clone_value(value)
            for key, value in node.variant_parameters.items()
        },
        metadata=_clone_value(node.metadata),
        extensions=_clone_value(node.extensions),
    )


def _clone_group(
    group: GroupDefinition,
    identifier: str,
    *,
    group_mapping: dict[str, str],
) -> GroupDefinition:
    node_mapping = {node.id: new_node_id() for node in group.nodes}
    nodes = tuple(
        _clone_node(
            node,
            node_mapping[node.id],
            group_mapping=group_mapping,
        )
        for node in group.nodes
    )
    edges = tuple(
        Edge(
            source_node=node_mapping.get(edge.source_node, edge.source_node),
            source_port=edge.source_port,
            target_node=node_mapping.get(edge.target_node, edge.target_node),
            target_port=edge.target_port,
            id=new_edge_id(),
            enabled=edge.enabled,
            variant=edge.variant,
            metadata=_clone_value(edge.metadata),
            extensions=_clone_value(edge.extensions),
        )
        for edge in group.edges
    )
    return GroupDefinition(
        id=identifier,
        label=group.label,
        description=group.description,
        color=group.color,
        inputs=tuple(
            GroupEndpoint(endpoint.id, endpoint.label) for endpoint in group.inputs
        ),
        outputs=tuple(
            GroupEndpoint(endpoint.id, endpoint.label) for endpoint in group.outputs
        ),
        nodes=nodes,
        edges=edges,
        version=max(1, int(group.version)),
        metadata=_clone_value(group.metadata),
        extensions=_clone_value(group.extensions),
    )


def capture_selection(
    graph: WorkflowGraph,
    node_ids: list[str] | tuple[str, ...],
    *,
    workflow_id: str = "",
    context_path: list[str] | tuple[str, ...] = (),
) -> SelectionClipboard:
    """Freeze selected nodes, their internal edges, and group definitions."""
    selected = {
        str(node_id)
        for node_id in node_ids
        if str(node_id) in graph.nodes and str(node_id) not in _RESERVED_NODE_IDS
    }
    if not selected:
        raise ClipboardError(tr("没有可复制的节点"))
    nodes = tuple(
        NodeInstance.from_dict(copy.deepcopy(graph.nodes[node_id].to_dict()))
        for node_id in sorted(selected)
    )
    edges = tuple(
        Edge.from_dict(copy.deepcopy(edge.to_dict()))
        for edge in graph.edges
        if edge.source_node in selected and edge.target_node in selected
    )
    groups: dict[str, GroupDefinition] = {}
    for node in nodes:
        if node.type in graph.groups:
            for group in collect_group_definitions(graph, node.type):
                groups.setdefault(
                    group.id,
                    GroupDefinition.from_dict(copy.deepcopy(group.to_dict())),
                )
    return SelectionClipboard(
        nodes=nodes,
        edges=edges,
        groups=tuple(groups.get(group_id) for group_id in sorted(groups)),
        source_workflow_id=str(workflow_id),
        source_context=tuple(str(item) for item in context_path),
    )


def selection_to_dict(selection: SelectionClipboard) -> dict[str, Any]:
    return {
        "format": NODE_CLIPBOARD_FORMAT,
        "version": NODE_CLIPBOARD_VERSION,
        "source": {
            "workflow_id": selection.source_workflow_id,
            "context": list(selection.source_context),
        },
        "nodes": [node.to_dict() for node in selection.nodes],
        "edges": [edge.to_dict() for edge in selection.edges],
        "groups": [group.to_dict() for group in selection.groups],
    }


def encode_clipboard(selection: SelectionClipboard) -> bytes:
    encoded = json.dumps(
        selection_to_dict(selection),
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    if len(encoded) > NODE_CLIPBOARD_MAX_BYTES:
        raise ClipboardError(tr("剪贴板内容超过 {} MiB 上限", 16))
    return encoded


def _finite_position(raw: Any, label: str) -> tuple[float, float]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        raise ClipboardError(tr("{}的位置无效", label))
    try:
        x, y = float(raw[0]), float(raw[1])
    except (TypeError, ValueError) as exc:
        raise ClipboardError(tr("{}的位置无效", label)) from exc
    if not math.isfinite(x) or not math.isfinite(y):
        raise ClipboardError(tr("{}的位置无效", label))
    return x, y


def _ensure_unique(values: list[str], label: str) -> None:
    if any(not value for value in values) or len(values) != len(set(values)):
        raise ClipboardError(tr("剪贴板中的{} ID 为空或重复", label))


def _validate_node(node: NodeInstance, *, top_level: bool) -> None:
    del top_level  # reserved IDs are invalid in every graph scope
    if not node.id or node.id in _RESERVED_NODE_IDS:
        raise ClipboardError(tr("剪贴板包含无效的节点 ID"))
    if not node.type or node.type in _RESERVED_NODE_IDS:
        raise ClipboardError(tr("剪贴板包含空节点类型"))
    if not isinstance(node.parameters, dict):
        raise ClipboardError(tr("节点参数必须是对象"))
    if not isinstance(node.metadata, dict) or not isinstance(node.extensions, dict):
        raise ClipboardError(tr("节点 metadata/extensions 必须是对象"))
    _finite_position(node.position, tr("节点 {}", node.id))


def _validate_group(group: GroupDefinition) -> None:
    if not isinstance(group.metadata, dict) or not isinstance(group.extensions, dict):
        raise ClipboardError(tr("节点组 metadata/extensions 必须是对象"))
    _ensure_unique([node.id for node in group.nodes], tr("组内节点"))
    _ensure_unique([edge.id for edge in group.edges], tr("组内边"))
    input_ids = [endpoint.id for endpoint in group.inputs]
    output_ids = [endpoint.id for endpoint in group.outputs]
    _ensure_unique(input_ids, tr("组输入"))
    _ensure_unique(output_ids, tr("组输出"))
    inner_ids = {node.id for node in group.nodes}
    for node in group.nodes:
        _validate_node(node, top_level=False)
    for endpoint in (*group.inputs, *group.outputs):
        if not endpoint.id or not endpoint.label:
            raise ClipboardError(tr("节点组端点 ID 或标签为空"))
    for edge in group.edges:
        if not edge.source_port or not edge.target_port:
            raise ClipboardError(tr("节点组连接端口为空"))
        source_inner = edge.source_node in inner_ids
        target_inner = edge.target_node in inner_ids
        if edge.source_node == GROUP_INPUT_NODE:
            source_inner = True
            if edge.source_port not in input_ids:
                raise ClipboardError(tr("节点组输入端点不存在: {}", edge.source_port))
        if edge.target_node == GROUP_OUTPUT_NODE:
            target_inner = True
            if edge.target_port not in output_ids:
                raise ClipboardError(tr("节点组输出端点不存在: {}", edge.target_port))
        if not source_inner or not target_inner:
            raise ClipboardError(tr("节点组内部连接引用了不存在或外部的节点"))
        if edge.source_node == GROUP_OUTPUT_NODE or edge.target_node == GROUP_INPUT_NODE:
            raise ClipboardError(tr("节点组哨兵连接方向无效"))


def decode_clipboard(data: bytes | str) -> SelectionClipboard:
    if isinstance(data, str):
        raw = data.encode("utf-8")
    elif isinstance(data, bytes):
        raw = data
    else:
        raise ClipboardError(tr("剪贴板内容类型无效"))
    if len(raw) > NODE_CLIPBOARD_MAX_BYTES:
        raise ClipboardError(tr("剪贴板内容超过 {} MiB 上限", 16))
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ClipboardError(tr("剪贴板内容不是有效 JSON")) from exc
    if not isinstance(payload, dict):
        raise ClipboardError(tr("剪贴板内容格式无效"))
    if payload.get("format") != NODE_CLIPBOARD_FORMAT:
        raise ClipboardError(tr("剪贴板格式不匹配"))
    try:
        version = int(payload.get("version"))
    except (TypeError, ValueError) as exc:
        raise ClipboardError(tr("剪贴板版本无效")) from exc
    if version != NODE_CLIPBOARD_VERSION:
        raise ClipboardError(tr("剪贴板版本不受支持: {}", version))
    source = payload.get("source") or {}
    if not isinstance(source, dict):
        raise ClipboardError(tr("剪贴板来源信息无效"))
    if not isinstance(source.get("workflow_id", ""), str):
        raise ClipboardError(tr("剪贴板来源信息无效"))
    raw_context = source.get("context") or []
    if not isinstance(raw_context, list) or not all(
        isinstance(item, str) for item in raw_context
    ):
        raise ClipboardError(tr("剪贴板来源信息无效"))
    raw_nodes = payload.get("nodes")
    raw_edges = payload.get("edges")
    raw_groups = payload.get("groups") or []
    if not isinstance(raw_nodes, list) or not isinstance(raw_edges, list) or not isinstance(raw_groups, list):
        raise ClipboardError(tr("剪贴板节点、边或组定义格式无效"))
    if len(raw_nodes) > NODE_CLIPBOARD_MAX_NODES:
        raise ClipboardError(tr("剪贴板节点数量过多"))
    if len(raw_edges) > NODE_CLIPBOARD_MAX_EDGES:
        raise ClipboardError(tr("剪贴板连接数量过多"))
    if len(raw_groups) > NODE_CLIPBOARD_MAX_GROUPS:
        raise ClipboardError(tr("剪贴板节点组数量过多"))
    try:
        nodes = tuple(NodeInstance.from_dict(item) for item in raw_nodes)
        edges = tuple(Edge.from_dict(item) for item in raw_edges)
        groups = tuple(GroupDefinition.from_dict(item) for item in raw_groups)
    except (KeyError, TypeError, ValueError) as exc:
        raise ClipboardError(tr("剪贴板节点或连接内容无效")) from exc
    node_ids = {node.id for node in nodes}
    _ensure_unique([node.id for node in nodes], tr("节点"))
    _ensure_unique([edge.id for edge in edges], tr("连接"))
    _ensure_unique([group.id for group in groups], tr("节点组"))
    for node in nodes:
        _validate_node(node, top_level=True)
    for edge in edges:
        if edge.source_node not in node_ids or edge.target_node not in node_ids:
            raise ClipboardError(tr("剪贴板连接引用了选区外的节点"))
        if not edge.source_port or not edge.target_port:
            raise ClipboardError(tr("连接端口为空"))
    total_nodes = len(nodes) + sum(len(group.nodes) for group in groups)
    total_edges = len(edges) + sum(len(group.edges) for group in groups)
    if total_nodes > NODE_CLIPBOARD_MAX_NODES:
        raise ClipboardError(tr("剪贴板节点数量过多"))
    if total_edges > NODE_CLIPBOARD_MAX_EDGES:
        raise ClipboardError(tr("剪贴板连接数量过多"))
    for group in groups:
        _validate_group(group)
    return SelectionClipboard(
        nodes=nodes,
        edges=edges,
        groups=groups,
        source_workflow_id=str(source.get("workflow_id", "")),
        source_context=tuple(str(item) for item in (source.get("context") or [])),
    )


def _group_mapping(groups: tuple[GroupDefinition, ...]) -> dict[str, str]:
    return {group.id: new_group_id() for group in groups}


def _clone_groups(
    groups: tuple[GroupDefinition, ...], mapping: dict[str, str]
) -> tuple[GroupDefinition, ...]:
    return tuple(
        _clone_group(
            group,
            mapping[group.id],
            group_mapping=mapping,
        )
        for group in groups
    )


def paste_selection(
    graph: WorkflowGraph,
    selection: SelectionClipboard,
    *,
    anchor: tuple[float, float] = (0.0, 0.0),
    offset: tuple[float, float] = (0.0, 0.0),
) -> PasteResult:
    """Insert a validated clipboard selection into *graph* with new IDs."""
    if not selection.nodes:
        raise ClipboardError(tr("剪贴板没有可粘贴的节点"))
    group_mapping = _group_mapping(selection.groups)
    cloned_groups = _clone_groups(selection.groups, group_mapping)
    for group in cloned_groups:
        if group.id in graph.groups:
            raise ClipboardError(tr("目标工作流存在节点组 ID 冲突"))
        graph.groups[group.id] = group
    node_mapping = {node.id: new_node_id() for node in selection.nodes}
    source_x = min(float(node.position[0]) for node in selection.nodes)
    source_y = min(float(node.position[1]) for node in selection.nodes)
    dx = float(anchor[0]) - source_x + float(offset[0])
    dy = float(anchor[1]) - source_y + float(offset[1])
    cloned_nodes: list[NodeInstance] = []
    for node in selection.nodes:
        clone = _clone_node(
            node,
            node_mapping[node.id],
            group_mapping=group_mapping,
        )
        clone.position = (
            float(node.position[0]) + dx,
            float(node.position[1]) + dy,
        )
        graph.nodes[clone.id] = clone
        cloned_nodes.append(clone)
    cloned_edges: list[Edge] = []
    for edge in selection.edges:
        clone = Edge(
            source_node=node_mapping[edge.source_node],
            source_port=edge.source_port,
            target_node=node_mapping[edge.target_node],
            target_port=edge.target_port,
            id=new_edge_id(),
            enabled=edge.enabled,
            variant=edge.variant,
            metadata=_clone_value(edge.metadata),
            extensions=_clone_value(edge.extensions),
        )
        graph.edges.append(clone)
        cloned_edges.append(clone)
    return PasteResult(
        nodes=tuple(cloned_nodes),
        edges=tuple(cloned_edges),
        groups=cloned_groups,
        node_mapping=node_mapping,
    )
