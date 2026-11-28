"""GUI-independent workflow graph model.

The graph is intentionally plain Python: nodes are instances that reference a
node definition by type, edges are immutable records keyed by stable port ids.
Serialization only stores instances, positions, parameters and edges.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .registry import NodeDefinition, PortDef

FORMAT_NAME = "frame2x.workflow"
FORMAT_VERSION = 2


class GraphError(RuntimeError):
    """Invalid graph structure or connection."""


def new_node_id() -> str:
    return "n" + uuid.uuid4().hex[:8]


def new_group_id() -> str:
    return "g" + uuid.uuid4().hex[:8]


@dataclass
class NodeInstance:
    id: str
    type: str
    position: tuple[float, float] = (0.0, 0.0)
    parameters: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type,
            "position": [float(self.position[0]), float(self.position[1])],
            "parameters": dict(self.parameters),
        }

    @classmethod
    def from_dict(cls, data: dict) -> NodeInstance:
        position = data.get("position") or [0.0, 0.0]
        return cls(
            id=str(data["id"]),
            type=str(data["type"]),
            position=(float(position[0]), float(position[1])),
            parameters=dict(data.get("parameters") or {}),
        )


@dataclass(frozen=True)
class Edge:
    source_node: str
    source_port: str
    target_node: str
    target_port: str

    def to_dict(self) -> dict:
        return {
            "source_node": self.source_node,
            "source_port": self.source_port,
            "target_node": self.target_node,
            "target_port": self.target_port,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Edge:
        return cls(
            source_node=str(data["source_node"]),
            source_port=str(data["source_port"]),
            target_node=str(data["target_node"]),
            target_port=str(data["target_port"]),
        )


@dataclass(frozen=True)
class GroupPort:
    """One exposed port of a group, mapped to an inner node port."""

    id: str
    label: str
    type: str
    node_id: str
    port_id: str

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "type": self.type,
            "node_id": self.node_id,
            "port_id": self.port_id,
        }

    @classmethod
    def from_dict(cls, data: dict) -> GroupPort:
        return cls(
            id=str(data["id"]),
            label=str(data.get("label", data["id"])),
            type=str(data["type"]),
            node_id=str(data["node_id"]),
            port_id=str(data["port_id"]),
        )


@dataclass
class GroupDefinition:
    """A reusable subgraph exposed as a single node type."""

    id: str
    label: str
    description: str = ""
    color: str = "#6f5f8f"
    inputs: tuple[GroupPort, ...] = ()
    outputs: tuple[GroupPort, ...] = ()
    nodes: tuple[NodeInstance, ...] = ()
    edges: tuple[Edge, ...] = ()

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "color": self.color,
            "inputs": [port.to_dict() for port in self.inputs],
            "outputs": [port.to_dict() for port in self.outputs],
            "nodes": [node.to_dict() for node in self.nodes],
            "edges": [edge.to_dict() for edge in self.edges],
        }

    @classmethod
    def from_dict(cls, data: dict) -> GroupDefinition:
        return cls(
            id=str(data["id"]),
            label=str(data.get("label", data["id"])),
            description=str(data.get("description", "")),
            color=str(data.get("color", "#6f5f8f")),
            inputs=tuple(GroupPort.from_dict(raw) for raw in data.get("inputs") or []),
            outputs=tuple(GroupPort.from_dict(raw) for raw in data.get("outputs") or []),
            nodes=tuple(NodeInstance.from_dict(raw) for raw in data.get("nodes") or []),
            edges=tuple(Edge.from_dict(raw) for raw in data.get("edges") or []),
        )

    def as_definition(self) -> NodeDefinition:
        """Present the group to the editor like a built-in node definition."""
        return NodeDefinition(
            type=self.id,
            label=self.label,
            category="节点组",
            description=self.description,
            inputs=tuple(PortDef(p.id, p.label, p.type) for p in self.inputs),
            outputs=tuple(PortDef(p.id, p.label, p.type) for p in self.outputs),
            color=self.color,
            lifetime="temporary",
        )


@dataclass
class WorkflowGraph:
    nodes: dict[str, NodeInstance] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    groups: dict[str, GroupDefinition] = field(default_factory=dict)

    # ------------------------------------------------------------------ edit
    def add_node(
        self,
        node_type: str,
        position: tuple[float, float] = (0.0, 0.0),
        parameters: dict[str, Any] | None = None,
        node_id: str | None = None,
    ) -> NodeInstance:
        identifier = node_id or new_node_id()
        if identifier in self.nodes:
            raise GraphError(f"节点 ID 重复: {identifier}")
        node = NodeInstance(identifier, node_type, (float(position[0]), float(position[1])), dict(parameters or {}))
        self.nodes[identifier] = node
        return node

    def remove_node(self, node_id: str) -> None:
        if node_id not in self.nodes:
            return
        del self.nodes[node_id]
        self.edges = [e for e in self.edges if e.source_node != node_id and e.target_node != node_id]

    def connect(
        self,
        source_node: str,
        source_port: str,
        target_node: str,
        target_port: str,
        registry=None,
    ) -> Edge:
        if registry is not None:
            error = check_connection(self, registry, source_node, source_port, target_node, target_port)
            if error:
                raise GraphError(error)
        elif source_node not in self.nodes or target_node not in self.nodes:
            raise GraphError("连接引用了不存在的节点")
        # one edge per input port: a new connection replaces the old one
        self.edges = [
            e for e in self.edges if not (e.target_node == target_node and e.target_port == target_port)
        ]
        edge = Edge(source_node, source_port, target_node, target_port)
        self.edges.append(edge)
        return edge

    def disconnect(self, edge: Edge) -> None:
        if edge in self.edges:
            self.edges.remove(edge)

    def remove_connection(self, target_node: str, target_port: str) -> Edge | None:
        for edge in list(self.edges):
            if edge.target_node == target_node and edge.target_port == target_port:
                self.edges.remove(edge)
                return edge
        return None

    def incoming(self, node_id: str) -> dict[str, Edge]:
        return {e.target_port: e for e in self.edges if e.target_node == node_id}

    def outgoing(self, node_id: str) -> list[Edge]:
        return [e for e in self.edges if e.source_node == node_id]

    def terminal_nodes(self) -> list[str]:
        return [node_id for node_id in self.nodes if not self.outgoing(node_id)]

    # ------------------------------------------------------------------ queries
    def ancestors(self, targets: Iterable[str]) -> set[str]:
        """All nodes needed to produce *targets* (targets included)."""
        result: set[str] = set()
        stack = [t for t in targets if t in self.nodes]
        while stack:
            current = stack.pop()
            if current in result:
                continue
            result.add(current)
            for edge in self.edges:
                if edge.target_node == current and edge.source_node not in result:
                    stack.append(edge.source_node)
        return result

    def would_create_cycle(self, source_node: str, target_node: str) -> bool:
        if source_node == target_node:
            return True
        # adding source -> target is cyclic when target already reaches source
        stack = [target_node]
        seen: set[str] = set()
        while stack:
            current = stack.pop()
            if current == source_node:
                return True
            if current in seen:
                continue
            seen.add(current)
            for edge in self.edges:
                if edge.source_node == current:
                    stack.append(edge.target_node)
        return False

    def topological_order(self, node_ids: Iterable[str] | None = None) -> list[str]:
        """Kahn topological sort; raises GraphError on cycles."""
        selected = set(node_ids) if node_ids is not None else set(self.nodes)
        indegree = {node_id: 0 for node_id in selected}
        outgoing: dict[str, list[str]] = {node_id: [] for node_id in selected}
        for edge in self.edges:
            if edge.source_node in selected and edge.target_node in selected:
                indegree[edge.target_node] += 1
                outgoing[edge.source_node].append(edge.target_node)
        queue = [node_id for node_id in selected if indegree[node_id] == 0]
        order: list[str] = []
        while queue:
            queue.sort()
            current = queue.pop(0)
            order.append(current)
            for nxt in outgoing[current]:
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    queue.append(nxt)
        if len(order) != len(selected):
            raise GraphError("工作流中存在循环连接")
        return order

    # ------------------------------------------------------------------ validation
    def definition_for(self, node_type: str, registry) -> NodeDefinition | None:
        group = self.groups.get(node_type)
        if group is not None:
            return group.as_definition()
        return registry.get(node_type)

    def validate(self, registry) -> list[str]:
        errors: list[str] = []
        for node in self.nodes.values():
            if self.definition_for(node.type, registry) is None:
                errors.append(f"未知的节点类型: {node.type}")
        for group in self.groups.values():
            errors.extend(self._validate_group(group, registry))
        for edge in self.edges:
            source = self.nodes.get(edge.source_node)
            target = self.nodes.get(edge.target_node)
            if source is None or target is None:
                errors.append("连接引用了不存在的节点")
                continue
            source_def = self.definition_for(source.type, registry)
            target_def = self.definition_for(target.type, registry)
            if source_def is None or target_def is None:
                continue
            source_port = source_def.output_port(edge.source_port)
            target_port = target_def.input_port(edge.target_port)
            if source_port is None:
                errors.append(f"{source_def.label}: 不存在的输出端口 {edge.source_port}")
                continue
            if target_port is None:
                errors.append(f"{target_def.label}: 不存在的输入端口 {edge.target_port}")
                continue
            if source_port.type != target_port.type:
                errors.append(
                    f"{source_def.label} → {target_def.label}: 端口类型不匹配 "
                    f"({source_port.type} → {target_port.type})"
                )
        seen_inputs: set[tuple[str, str]] = set()
        for edge in self.edges:
            key = (edge.target_node, edge.target_port)
            if key in seen_inputs:
                errors.append(f"输入端口被重复连接: {edge.target_node}.{edge.target_port}")
            seen_inputs.add(key)
        for node in self.nodes.values():
            definition = self.definition_for(node.type, registry)
            if definition is None:
                continue
            incoming = self.incoming(node.id)
            for port in definition.inputs:
                if not port.optional and port.id not in incoming:
                    errors.append(f"{definition.label}({node.id}): 缺少必需输入「{port.label}」")
        try:
            self.topological_order()
        except GraphError as exc:
            errors.append(str(exc))
        return errors

    def _validate_group(self, group: GroupDefinition, registry) -> list[str]:
        errors: list[str] = []
        inner = {node.id for node in group.nodes}
        for port in (*group.inputs, *group.outputs):
            if port.node_id not in inner:
                errors.append(f"节点组「{group.label}」的端口 {port.id} 引用了不存在的内部节点")
                continue
            node = next(node for node in group.nodes if node.id == port.node_id)
            definition = self.definition_for(node.type, registry)
            if definition is None:
                errors.append(f"节点组「{group.label}」包含未知节点类型: {node.type}")
                continue
            mapped = (
                definition.input_port(port.port_id)
                if port in group.inputs
                else definition.output_port(port.port_id)
            )
            if mapped is None:
                errors.append(f"节点组「{group.label}」的端口 {port.id} 映射到不存在的端口")
            elif mapped.type != port.type:
                errors.append(f"节点组「{group.label}」的端口 {port.id} 类型不一致")
        for node in group.nodes:
            if self.definition_for(node.type, registry) is None:
                errors.append(f"节点组「{group.label}」包含未知节点类型: {node.type}")
        return errors

    def check(self, registry) -> None:
        errors = self.validate(registry)
        if errors:
            raise GraphError("\n".join(errors))

    # ------------------------------------------------------------------ io
    def to_dict(self) -> dict:
        data = {
            "format": FORMAT_NAME,
            "version": FORMAT_VERSION,
            "nodes": [node.to_dict() for node in self.nodes.values()],
            "edges": [edge.to_dict() for edge in self.edges],
        }
        if self.groups:
            data["groups"] = [
                group.to_dict() for _, group in sorted(self.groups.items())
            ]
        return data

    @classmethod
    def from_dict(cls, data: dict) -> WorkflowGraph:
        if data.get("format") not in (None, FORMAT_NAME):
            raise GraphError("不是 frame2x-app 工作流文件")
        version = int(data.get("version", 1))
        if version > FORMAT_VERSION:
            raise GraphError(f"工作流版本 {version} 高于当前程序支持的版本 {FORMAT_VERSION}")
        graph = cls()
        for raw in data.get("nodes") or []:
            node = NodeInstance.from_dict(raw)
            graph.nodes[node.id] = node
        for raw in data.get("edges") or []:
            edge = Edge.from_dict(raw)
            graph.edges.append(edge)
        for raw in data.get("groups") or []:
            group = GroupDefinition.from_dict(raw)
            if group.id in graph.groups:
                raise GraphError(f"节点组 ID 重复: {group.id}")
            graph.groups[group.id] = group
        return graph

    def save(self, path: str | Path) -> Path:
        target = Path(path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return target

    @classmethod
    def load(cls, path: str | Path) -> WorkflowGraph:
        raw = Path(path).expanduser().read_text(encoding="utf-8")
        return cls.from_dict(json.loads(raw))


def check_connection(
    graph: WorkflowGraph,
    registry,
    source_node: str,
    source_port: str,
    target_node: str,
    target_port: str,
) -> str | None:
    """Return an error message when a connection is not allowed."""
    source = graph.nodes.get(source_node)
    target = graph.nodes.get(target_node)
    if source is None or target is None:
        return "连接引用了不存在的节点"
    if source_node == target_node:
        return "节点不能连接到自身"
    source_def = graph.definition_for(source.type, registry)
    target_def = graph.definition_for(target.type, registry)
    if source_def is None or target_def is None:
        return "节点类型未注册"
    out_port = source_def.output_port(source_port)
    in_port = target_def.input_port(target_port)
    if out_port is None:
        return f"不存在的输出端口: {source_port}"
    if in_port is None:
        return f"不存在的输入端口: {target_port}"
    if out_port.type != in_port.type:
        return f"端口类型不匹配: {out_port.type} → {in_port.type}"
    if graph.would_create_cycle(source_node, target_node):
        return "连接会形成循环"
    return None
