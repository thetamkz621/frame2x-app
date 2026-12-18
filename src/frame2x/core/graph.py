"""GUI-independent workflow graph model.

The graph is intentionally plain Python: nodes are instances that reference a
node definition by type, edges are immutable records keyed by stable port ids.
Serialization only stores instances, positions, parameters and edges.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .data_types import DATA_TYPES
from .i18n import tr
from .media_formats import FormatRule, format_list, resolve_format_rule
from .migrations import (
    MigrationError,
    backup_if_older,
    identity,
    migrate,
    register_format,
)
from .registry import CATEGORY_COLORS, NodeDefinition, PortDef

FORMAT_NAME = "frame2x.workflow"
FORMAT_VERSION = 5


def _stable_legacy_id(prefix: str, payload: dict) -> str:
    encoded = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    )
    return prefix + hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:12]


def _legacy_edge_id(source: str, source_port: str, target: str, target_port: str) -> str:
    return _stable_legacy_id(
        "e",
        {
            "source_node": source,
            "source_port": source_port,
            "target_node": target,
            "target_port": target_port,
        },
    )


def _legacy_workflow_id(payload: dict) -> str:
    return _stable_legacy_id(
        "w",
        {
            "nodes": payload.get("nodes") or [],
            "edges": payload.get("edges") or [],
            "groups": payload.get("groups") or [],
        },
    )


def workflow_v3_to_v4(payload: dict) -> dict:
    """Add stable workflow, node envelope and edge identity fields."""
    result = dict(payload)
    if not isinstance(result.get("workflow_id"), str) or not result["workflow_id"]:
        result["workflow_id"] = _legacy_workflow_id(payload)
    result.setdefault("revision", 0)
    edges = []
    for raw in result.get("edges") or []:
        if not isinstance(raw, dict):
            edges.append(raw)
            continue
        edge = dict(raw)
        if not edge.get("id"):
            edge["id"] = _legacy_edge_id(
                str(edge.get("source_node", "")),
                str(edge.get("source_port", "")),
                str(edge.get("target_node", "")),
                str(edge.get("target_port", "")),
            )
        edges.append(edge)
    result["edges"] = edges
    groups = []
    for raw_group in result.get("groups") or []:
        if not isinstance(raw_group, dict):
            groups.append(raw_group)
            continue
        group = dict(raw_group)
        group.setdefault("version", 1)
        inner_edges = []
        for raw in group.get("edges") or []:
            if not isinstance(raw, dict):
                inner_edges.append(raw)
                continue
            edge = dict(raw)
            if not edge.get("id"):
                edge["id"] = _legacy_edge_id(
                    str(edge.get("source_node", "")),
                    str(edge.get("source_port", "")),
                    str(edge.get("target_node", "")),
                    str(edge.get("target_port", "")),
                )
            inner_edges.append(edge)
        group["edges"] = inner_edges
        groups.append(group)
    if groups:
        result["groups"] = groups
    return result


register_format(
    FORMAT_NAME,
    FORMAT_VERSION,
    {1: identity, 2: identity, 3: workflow_v3_to_v4, 4: identity},
    "工作流",
)

# Virtual nodes that only exist inside a group definition. Edges may use them
# as endpoints; they never appear in the graph and never execute.
GROUP_INPUT_NODE = "__group_input__"
GROUP_OUTPUT_NODE = "__group_output__"


class GraphError(RuntimeError):
    """Invalid graph structure or connection."""


def new_node_id() -> str:
    return "n" + uuid.uuid4().hex[:8]


def new_group_id() -> str:
    return "g" + uuid.uuid4().hex[:8]


def new_workflow_id() -> str:
    return "w" + uuid.uuid4().hex[:12]


def new_edge_id() -> str:
    return "e" + uuid.uuid4().hex[:12]


@dataclass
class NodeInstance:
    id: str
    type: str
    position: tuple[float, float] = (0.0, 0.0)
    parameters: dict[str, Any] = field(default_factory=dict)
    definition_version: int = 1
    variant: str = ""
    variant_parameters: dict[str, dict[str, Any]] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    extensions: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        data = {
            "id": self.id,
            "type": self.type,
            "position": [float(self.position[0]), float(self.position[1])],
            "parameters": dict(self.parameters),
        }
        if self.definition_version != 1:
            data["definition_version"] = int(self.definition_version)
        if self.variant:
            data["variant"] = self.variant
        if self.variant_parameters:
            data["variant_parameters"] = {
                key: dict(value) for key, value in self.variant_parameters.items()
            }
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        if self.extensions:
            data["extensions"] = dict(self.extensions)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> NodeInstance:
        position = data.get("position") or [0.0, 0.0]
        try:
            definition_version = int(data.get("definition_version", 1))
        except (TypeError, ValueError):
            definition_version = 1
        return cls(
            id=str(data["id"]),
            type=str(data["type"]),
            position=(float(position[0]), float(position[1])),
            parameters=dict(data.get("parameters") or {}),
            definition_version=max(1, definition_version),
            variant=str(data.get("variant", "")),
            variant_parameters={
                str(key): dict(value)
                for key, value in (data.get("variant_parameters") or {}).items()
                if isinstance(value, dict)
            },
            metadata=dict(data.get("metadata") or {}),
            extensions=dict(data.get("extensions") or {}),
        )


@dataclass(frozen=True)
class Edge:
    source_node: str
    source_port: str
    target_node: str
    target_port: str
    id: str = field(default_factory=new_edge_id)
    enabled: bool = True
    variant: str = ""
    metadata: dict[str, Any] = field(default_factory=dict, hash=False)
    extensions: dict[str, Any] = field(default_factory=dict, hash=False)

    def to_dict(self) -> dict:
        data = {
            "id": self.id,
            "source_node": self.source_node,
            "source_port": self.source_port,
            "target_node": self.target_node,
            "target_port": self.target_port,
        }
        if not self.enabled:
            data["enabled"] = False
        if self.variant:
            data["variant"] = self.variant
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        if self.extensions:
            data["extensions"] = dict(self.extensions)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> Edge:
        source_node = str(data["source_node"])
        source_port = str(data["source_port"])
        target_node = str(data["target_node"])
        target_port = str(data["target_port"])
        return cls(
            source_node=source_node,
            source_port=source_port,
            target_node=target_node,
            target_port=target_port,
            id=str(
                data.get("id")
                or _legacy_edge_id(source_node, source_port, target_node, target_port)
            ),
            enabled=bool(data.get("enabled", True)),
            variant=str(data.get("variant", "")),
            metadata=dict(data.get("metadata") or {}),
            extensions=dict(data.get("extensions") or {}),
        )


@dataclass(frozen=True)
class ConnectionDiagnostic:
    """Why an edge is invalid or inactive and whether it can be enabled safely."""

    edge: Edge
    reason: str
    can_enable: bool
    summary: str = ""
    code: str = ""


@dataclass(frozen=True)
class GroupEndpoint:
    """A socket on the group input/output node.

    The type is not stored: it is derived from the internal connections, so an
    unconnected endpoint simply does not appear on the outside of the group.
    """

    id: str
    label: str

    def to_dict(self) -> dict:
        return {"id": self.id, "label": self.label}

    @classmethod
    def from_dict(cls, data: dict) -> GroupEndpoint:
        return cls(id=str(data["id"]), label=str(data.get("label", data["id"])))


@dataclass
class GroupDefinition:
    """A reusable subgraph exposed as a single node type."""

    id: str
    label: str
    description: str = ""
    color: str = CATEGORY_COLORS["节点组"]
    inputs: tuple[GroupEndpoint, ...] = ()
    outputs: tuple[GroupEndpoint, ...] = ()
    nodes: tuple[NodeInstance, ...] = ()
    edges: tuple[Edge, ...] = ()
    version: int = 1
    metadata: dict[str, Any] = field(default_factory=dict)
    extensions: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        data = {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "color": self.color,
            "inputs": [endpoint.to_dict() for endpoint in self.inputs],
            "outputs": [endpoint.to_dict() for endpoint in self.outputs],
            "nodes": [node.to_dict() for node in self.nodes],
            "edges": [edge.to_dict() for edge in self.edges],
        }
        if self.version != 1:
            data["version"] = int(self.version)
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        if self.extensions:
            data["extensions"] = dict(self.extensions)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> GroupDefinition:
        return cls(
            id=str(data["id"]),
            label=str(data.get("label", data["id"])),
            description=str(data.get("description", "")),
            color=str(data.get("color", "#6f5f8f")),
            inputs=tuple(GroupEndpoint.from_dict(raw) for raw in data.get("inputs") or []),
            outputs=tuple(GroupEndpoint.from_dict(raw) for raw in data.get("outputs") or []),
            nodes=tuple(NodeInstance.from_dict(raw) for raw in data.get("nodes") or []),
            edges=tuple(Edge.from_dict(raw) for raw in data.get("edges") or []),
            version=max(1, int(data.get("version", 1) or 1)),
            metadata=dict(data.get("metadata") or {}),
            extensions=dict(data.get("extensions") or {}),
        )

    def active_edges(self) -> tuple[Edge, ...]:
        return tuple(edge for edge in self.edges if edge.enabled)

    def input_targets(self, endpoint_id: str) -> list[tuple[str, str]]:
        """Inner ports fed by one group input endpoint."""
        return [
            (edge.target_node, edge.target_port)
            for edge in self.active_edges()
            if edge.source_node == GROUP_INPUT_NODE and edge.source_port == endpoint_id
        ]

    def output_source(self, endpoint_id: str) -> tuple[str, str] | None:
        """Inner port that feeds one group output endpoint, if connected."""
        for edge in self.active_edges():
            if edge.target_node == GROUP_OUTPUT_NODE and edge.target_port == endpoint_id:
                return edge.source_node, edge.source_port
        return None


@dataclass
class WorkflowGraph:
    nodes: dict[str, NodeInstance] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    groups: dict[str, GroupDefinition] = field(default_factory=dict)
    workflow_id: str = field(default_factory=new_workflow_id)
    revision: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)
    extensions: dict[str, Any] = field(default_factory=dict)

    def active_edges(self) -> tuple[Edge, ...]:
        """Edges participating in the current graph execution/validation."""
        return tuple(edge for edge in self.edges if edge.enabled)

    def inactive_edges(self) -> tuple[Edge, ...]:
        return tuple(edge for edge in self.edges if not edge.enabled)

    @staticmethod
    def _definition_parameters(registry, definition, node) -> dict[str, Any]:
        if node is None:
            return {}
        current = getattr(registry, "current_parameters", None)
        if callable(current):
            try:
                return dict(current(definition, node))
            except (KeyError, TypeError, ValueError):
                pass
        return dict(getattr(node, "parameters", {}) or {})

    @staticmethod
    def _port_format_rule(port, parameters: dict[str, Any]) -> FormatRule:
        if port is None:
            return FormatRule()
        return resolve_format_rule(getattr(port, "formats", None), parameters)

    def _output_format_rule(
        self,
        node_id: str,
        port_id: str,
        registry,
        definitions: dict[str, NodeDefinition] | None = None,
        visiting: set[tuple[str, str]] | None = None,
    ) -> FormatRule:
        """Resolve an output's format rule through pass-through connections."""
        key = (node_id, port_id)
        seen = set() if visiting is None else visiting
        if key in seen:
            return FormatRule()
        seen.add(key)

        override = definitions or {}
        node = self.nodes.get(node_id)
        definition = override.get(node_id)
        if definition is None and node is not None:
            definition = self.definition_for(
                node.type, registry, node.definition_version, node=node
            )
        if definition is None or getattr(definition, "missing", False):
            return FormatRule()
        port = definition.output_port(
            port_id, node.variant if node is not None else ""
        )
        parameters = self._definition_parameters(registry, definition, node)
        rule = self._port_format_rule(port, parameters)
        if rule.formats is not None:
            return rule
        if rule.follows and node is not None:
            incoming = next(
                (
                    edge
                    for edge in self.active_edges()
                    if edge.target_node == node_id
                    and edge.target_port == rule.follows
                ),
                None,
            )
            if incoming is not None:
                return self._output_format_rule(
                    incoming.source_node,
                    incoming.source_port,
                    registry,
                    definitions,
                    seen,
                )
        return FormatRule()

    def output_formats(
        self,
        node_id: str,
        port_id: str,
        registry,
        definitions: dict[str, NodeDefinition] | None = None,
    ) -> frozenset[str] | None:
        """Return known possible formats for an output, or None if unknown."""
        return self._output_format_rule(
            node_id, port_id, registry, definitions
        ).formats

    def input_accepted_formats(
        self,
        node_id: str,
        port_id: str,
        registry,
        definitions: dict[str, NodeDefinition] | None = None,
    ) -> frozenset[str] | None:
        """Return formats accepted by an input port, or None if unconstrained."""
        override = definitions or {}
        node = self.nodes.get(node_id)
        definition = override.get(node_id)
        if definition is None and node is not None:
            definition = self.definition_for(
                node.type, registry, node.definition_version, node=node
            )
        if definition is None or getattr(definition, "missing", False):
            return None
        port = definition.input_port(
            port_id, node.variant if node is not None else ""
        )
        parameters = self._definition_parameters(registry, definition, node)
        rule = self._port_format_rule(port, parameters)
        return rule.formats

    def _format_conflict(
        self,
        source_node: str,
        source_port: str,
        target_node: str,
        target_port: str,
        registry,
        definitions: dict[str, NodeDefinition] | None = None,
    ) -> tuple[frozenset[str], frozenset[str], frozenset[str]] | None:
        produced = self.output_formats(
            source_node, source_port, registry, definitions
        )
        accepted = self.input_accepted_formats(
            target_node, target_port, registry, definitions
        )
        if produced is None or accepted is None:
            return None
        unsupported = produced - accepted
        if not unsupported:
            return None
        return produced, accepted, unsupported

    def input_format_error(
        self,
        node_id: str,
        values: dict[str, Any],
        registry,
        definitions: dict[str, NodeDefinition] | None = None,
    ) -> str | None:
        """Validate concrete image values against a node's accepted formats."""
        override = definitions or {}
        node = self.nodes.get(node_id)
        definition = override.get(node_id)
        if definition is None and node is not None:
            definition = self.definition_for(
                node.type, registry, node.definition_version, node=node
            )
        if definition is None or getattr(definition, "missing", False):
            return None
        parameters = self._definition_parameters(registry, definition, node)
        for port_id, value in values.items():
            port = definition.input_port(
                port_id, node.variant if node is not None else ""
            )
            accepted = self._port_format_rule(port, parameters).formats
            if accepted is None:
                continue
            spec = DATA_TYPES.for_value(value)
            actual = spec.concrete_formats(value) if spec is not None else None
            if actual is None:
                continue
            unsupported = actual - accepted
            if unsupported:
                return tr(
                    "{} 收到不支持的图片格式: {}（仅支持 {}）",
                    tr(definition.label),
                    format_list(unsupported),
                    format_list(accepted),
                )
        return None

    def edge_diagnostic(
        self,
        edge: Edge,
        registry,
        definitions: dict[str, NodeDefinition] | None = None,
    ) -> ConnectionDiagnostic:
        """Explain an edge's compatibility without mutating the graph.

        The optional *definitions* mapping lets editors resolve group endpoint
        sentinels using their own display rules. ``summary`` is the compact
        reason suitable for an edge badge/tooltip; ``reason`` is the detailed
        validation message.
        """
        override = definitions or {}
        source = self.nodes.get(edge.source_node)
        target = self.nodes.get(edge.target_node)
        if source is None and edge.source_node not in override:
            return ConnectionDiagnostic(
                edge,
                tr("连接引用了不存在的源节点"),
                False,
                tr("源节点不存在"),
                "missing_source",
            )
        if target is None and edge.target_node not in override:
            return ConnectionDiagnostic(
                edge,
                tr("连接引用了不存在的目标节点"),
                False,
                tr("目标节点不存在"),
                "missing_target",
            )
        source_def = override.get(edge.source_node)
        if source_def is None and source is not None:
            source_def = self.definition_for(
                source.type, registry, source.definition_version, node=source
            )
        target_def = override.get(edge.target_node)
        if target_def is None and target is not None:
            target_def = self.definition_for(
                target.type, registry, target.definition_version, node=target
            )
        if source_def is None or getattr(source_def, "missing", False):
            return ConnectionDiagnostic(
                edge,
                tr("源节点定义不可用: {}", source.type if source else edge.source_node),
                False,
                tr("节点定义缺失"),
                "missing_definition",
            )
        if target_def is None or getattr(target_def, "missing", False):
            return ConnectionDiagnostic(
                edge,
                tr("目标节点定义不可用: {}", target.type if target else edge.target_node),
                False,
                tr("节点定义缺失"),
                "missing_definition",
            )
        source_port = source_def.output_port(
            edge.source_port, source.variant if source else ""
        )
        target_port = target_def.input_port(
            edge.target_port, target.variant if target else ""
        )
        if source_port is None:
            return ConnectionDiagnostic(
                edge,
                tr("{}: 不存在的输出端口 {}", tr(source_def.label), edge.source_port),
                False,
                tr("输出端口不存在"),
                "missing_port",
            )
        if target_port is None:
            return ConnectionDiagnostic(
                edge,
                tr("{}: 不存在的输入端口 {}", tr(target_def.label), edge.target_port),
                False,
                tr("输入端口不存在"),
                "missing_port",
            )
        if source_port.type != target_port.type and "any" not in (
            source_port.type,
            target_port.type,
        ):
            return ConnectionDiagnostic(
                edge,
                tr(
                    "{} → {}: 端口类型不匹配 ({} → {})",
                    tr(source_def.label),
                    tr(target_def.label),
                    source_port.type,
                    target_port.type,
                ),
                False,
                tr("端口类型不匹配"),
                "port_type",
            )
        if not edge.enabled and any(
            other.id != edge.id
            and other.enabled
            and other.target_node == edge.target_node
            and other.target_port == edge.target_port
            for other in self.edges
        ):
            return ConnectionDiagnostic(
                edge,
                tr("目标输入端口已有活动连接: {}.{}", edge.target_node, edge.target_port),
                False,
                tr("输入端口已被占用"),
                "occupied",
            )
        conflict = self._format_conflict(
            edge.source_node,
            edge.source_port,
            edge.target_node,
            edge.target_port,
            registry,
            definitions,
        )
        if conflict is not None:
            produced, accepted, unsupported = conflict
            return ConnectionDiagnostic(
                edge,
                tr(
                    "{} → {}: 图片格式不兼容（上游可能输出 {}；下游仅接受 {}）",
                    tr(source_def.label),
                    tr(target_def.label),
                    format_list(produced),
                    format_list(accepted),
                ),
                False,
                tr(
                    "{} 不支持 {} 输入",
                    tr(target_def.label),
                    format_list(unsupported),
                ),
                "input_format",
            )
        return ConnectionDiagnostic(
            edge,
            "",
            True,
            "" if edge.enabled else tr("连接当前未启用"),
            "" if edge.enabled else "inactive",
        )

    def digest(self) -> str:
        """Stable digest of execution-relevant graph content."""
        payload = {
            "nodes": [self.nodes[key].to_dict() for key in sorted(self.nodes)],
            "edges": [
                edge.to_dict()
                for edge in sorted(
                    self.active_edges(),
                    key=lambda item: (
                        item.source_node,
                        item.source_port,
                        item.target_node,
                        item.target_port,
                        item.id,
                    ),
                )
            ],
            "groups": [
                {"id": key, **self.groups[key].to_dict()}
                for key in sorted(self.groups)
            ],
        }
        encoded = json.dumps(
            payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]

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
            raise GraphError(tr("节点 ID 重复: {}", identifier))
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
        *,
        definitions: dict[str, NodeDefinition] | None = None,
        resolver=None,
    ) -> Edge:
        """Add a connection, retaining type-incompatible edges as inactive.

        Structural problems still raise :class:`GraphError`. Type mismatch is
        a diagnostic state: the edge is retained with ``enabled=False`` so the
        editor can show it, while execution keeps using active edges only.
        """
        if registry is not None:
            error = check_connection(
                self,
                registry,
                source_node,
                source_port,
                target_node,
                target_port,
                resolver=resolver,
            )
            if error:
                raise GraphError(error)
        elif source_node not in self.nodes or target_node not in self.nodes:
            raise GraphError(tr("连接引用了不存在的节点"))
        candidate = Edge(source_node, source_port, target_node, target_port)
        compatible = True
        if registry is not None:
            diagnostic = self.edge_diagnostic(candidate, registry, definitions)
            compatible = not diagnostic.reason
            if not compatible and diagnostic.code != "input_format":
                candidate = replace(candidate, enabled=False)
        # Like ordinary connections, an input port has one connection record.
        # A new edge replaces the previous one even when the new edge is
        # incompatible; variant-specific ports retain their own records.
        self.edges = [
            e
            for e in self.edges
            if not (e.target_node == target_node and e.target_port == target_port)
        ]
        self.edges.append(candidate)
        return candidate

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
        return {
            e.target_port: e for e in self.active_edges() if e.target_node == node_id
        }

    def outgoing(self, node_id: str) -> list[Edge]:
        return [e for e in self.active_edges() if e.source_node == node_id]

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
            for edge in self.active_edges():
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
        for edge in self.active_edges():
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
            raise GraphError(tr("工作流中存在循环连接"))
        return order

    # ------------------------------------------------------------------ validation
    def definition_for(
        self,
        node_type: str,
        registry,
        definition_version: int | None = None,
        *,
        node: NodeInstance | None = None,
    ) -> NodeDefinition | None:
        return self._definition_for(
            node_type,
            registry,
            frozenset(),
            definition_version,
            node=node,
        )

    def _definition_for(
        self,
        node_type: str,
        registry,
        stack: frozenset[str],
        definition_version: int | None = None,
        *,
        node: NodeInstance | None = None,
    ) -> NodeDefinition | None:
        group = self.groups.get(node_type)
        if group is not None:
            if group.id in stack:
                return None
            return self._group_definition(group, registry, stack | {group.id})
        if node is not None:
            from .pseudo import PSEUDO_NODE_TYPE, pseudo_definition

            if node.type == PSEUDO_NODE_TYPE:
                return pseudo_definition(node)
        return registry.get(node_type, definition_version)

    def _group_definition(
        self, group: GroupDefinition, registry, stack: frozenset[str]
    ) -> NodeDefinition:
        """Build the external definition from typed endpoints and format rules.

        An endpoint is exposed only when its internal connections determine a
        single port type. Input endpoints intersect every known internal
        consumer constraint, following pass-through nodes. Output endpoints
        follow the internal producer, retaining a symbolic reference when the
        group itself is a pass-through.
        """

        def parameters_for(node, definition) -> dict[str, Any]:
            return self._definition_parameters(registry, definition, node)

        def definition_for(node):
            return self._definition_for(
                node.type,
                registry,
                stack,
                node.definition_version,
                node=node,
            )

        def internal_output_rule(
            node_id: str,
            port_id: str,
            visiting: set[tuple[str, str]] | None = None,
        ) -> FormatRule:
            key = (node_id, port_id)
            seen = set() if visiting is None else visiting
            if key in seen:
                return FormatRule()
            seen.add(key)
            if node_id == GROUP_INPUT_NODE:
                return FormatRule.follow(port_id)
            node = next((item for item in group.nodes if item.id == node_id), None)
            if node is None:
                return FormatRule()
            definition = definition_for(node)
            port = (
                definition.output_port(port_id, node.variant)
                if definition is not None
                else None
            )
            rule = self._port_format_rule(
                port, parameters_for(node, definition) if definition else {}
            )
            if rule.formats is not None:
                return rule
            if rule.follows:
                incoming = next(
                    (
                        edge
                        for edge in group.active_edges()
                        if edge.target_node == node_id
                        and edge.target_port == rule.follows
                    ),
                    None,
                )
                if incoming is not None:
                    return internal_output_rule(
                        incoming.source_node,
                        incoming.source_port,
                        seen,
                    )
            return FormatRule()

        def internal_input_formats(
            node_id: str,
            port_id: str,
            visiting: set[tuple[str, str]] | None = None,
        ) -> frozenset[str] | None:
            """Accepted formats for an internal input, including pass-through."""
            key = (node_id, port_id)
            seen = set() if visiting is None else visiting
            if key in seen:
                return None
            seen.add(key)
            node = next((item for item in group.nodes if item.id == node_id), None)
            if node is None:
                return None
            definition = definition_for(node)
            if definition is None:
                return None
            port = definition.input_port(port_id, node.variant)
            parameters = parameters_for(node, definition)
            constraints: list[frozenset[str]] = []
            accepted = self._port_format_rule(port, parameters).formats
            if accepted is not None:
                constraints.append(accepted)
            for edge in group.active_edges():
                if edge.source_node != node_id:
                    continue
                out_port = definition.output_port(edge.source_port, node.variant)
                out_rule = self._port_format_rule(out_port, parameters)
                if out_rule.follows != port_id:
                    continue
                if edge.target_node == GROUP_OUTPUT_NODE:
                    continue
                downstream = internal_input_formats(
                    edge.target_node,
                    edge.target_port,
                    seen,
                )
                if downstream is not None:
                    constraints.append(downstream)
            if not constraints:
                return None
            return frozenset.intersection(*constraints)

        inputs: list[PortDef] = []
        for endpoint in group.inputs:
            types: set[str] = set()
            accepted: list[frozenset[str]] = []
            for node_id, port_id in group.input_targets(endpoint.id):
                node = next((node for node in group.nodes if node.id == node_id), None)
                if node is None:
                    continue
                definition = definition_for(node)
                port = (
                    definition.input_port(port_id, node.variant)
                    if definition is not None
                    else None
                )
                if port is not None:
                    types.add(port.type)
                    constraint = internal_input_formats(node_id, port_id)
                    if constraint is not None:
                        accepted.append(constraint)
            if len(types) != 1:
                continue
            if accepted:
                allowed = frozenset.intersection(*accepted)
                format_rule: FormatRule | None = FormatRule.known(allowed)
            else:
                format_rule = None
            inputs.append(
                PortDef(
                    endpoint.id,
                    endpoint.label,
                    types.pop(),
                    formats=format_rule,
                )
            )
        outputs: list[PortDef] = []
        for endpoint in group.outputs:
            source = group.output_source(endpoint.id)
            if source is None:
                continue
            node = next((node for node in group.nodes if node.id == source[0]), None)
            if node is None:
                continue
            definition = definition_for(node)
            port = (
                definition.output_port(source[1], node.variant)
                if definition is not None
                else None
            )
            if port is not None:
                rule = internal_output_rule(source[0], source[1])
                format_rule = (
                    rule if rule.formats is not None or rule.follows else None
                )
                outputs.append(
                    PortDef(
                        endpoint.id,
                        endpoint.label,
                        port.type,
                        formats=format_rule,
                    )
                )
        return NodeDefinition(
            type=group.id,
            label=group.label,
            category="节点组",
            description=group.description,
            inputs=tuple(inputs),
            outputs=tuple(outputs),
            color=group.color,
            lifetime="temporary",
            version=max(1, int(group.version)),
        )

    def validate(self, registry) -> list[str]:
        errors: list[str] = []
        for node in self.nodes.values():
            if self.definition_for(
                node.type, registry, node.definition_version, node=node
            ) is None:
                errors.append(tr("未知的节点类型: {}", node.type))
        for group in self.groups.values():
            errors.extend(self._validate_group(group, registry))
        for edge in self.active_edges():
            diagnostic = self.edge_diagnostic(edge, registry)
            if diagnostic.reason:
                errors.append(diagnostic.reason)
        seen_inputs: set[tuple[str, str]] = set()
        for edge in self.active_edges():
            key = (edge.target_node, edge.target_port)
            if key in seen_inputs:
                errors.append(
                    tr(
                        "输入端口被重复连接: {}.{}",
                        edge.target_node,
                        edge.target_port,
                    )
                )
            seen_inputs.add(key)
        for node in self.nodes.values():
            definition = self.definition_for(
                node.type, registry, node.definition_version, node=node
            )
            if definition is None:
                continue
            incoming = self.incoming(node.id)
            interface = definition.interface(node.variant)
            for port in interface.inputs:
                if not port.optional and port.id not in incoming:
                    errors.append(
                        tr(
                            "{}({}): 缺少必需输入「{}」",
                            tr(definition.label),
                            node.id,
                            tr(port.label),
                        )
                    )
            effective = (
                registry.current_parameters(definition, node)
                if hasattr(registry, "current_parameters")
                else dict(node.parameters)
            )
            for message in definition.validation_errors(
                effective, incoming, node.variant
            ):
                errors.append(
                    tr(
                        "{}({}): {}",
                        tr(definition.label),
                        node.id,
                        message,
                    )
                )
        try:
            self.topological_order()
        except GraphError as exc:
            errors.append(str(exc))
        return errors

    def _validate_group(self, group: GroupDefinition, registry) -> list[str]:
        errors: list[str] = []
        name = tr("节点组「{}」", group.label)
        inner_ids = {node.id for node in group.nodes}
        input_ids = [endpoint.id for endpoint in group.inputs]
        output_ids = [endpoint.id for endpoint in group.outputs]
        for label, ids in (("输入", input_ids), ("输出", output_ids)):
            if len(set(ids)) != len(ids):
                errors.append(tr("{}{}端点 ID 重复", name, tr(label)))
        if GROUP_INPUT_NODE in inner_ids or GROUP_OUTPUT_NODE in inner_ids:
            errors.append(tr("{}使用了保留节点 ID", name))
        for node in group.nodes:
            if self._definition_for(
                node.type,
                registry,
                frozenset({group.id}),
                node.definition_version,
                node=node,
            ) is None:
                errors.append(tr("{}包含未知节点类型: {}", name, node.type))

        input_types: dict[str, set[str]] = {endpoint_id: set() for endpoint_id in input_ids}
        output_types: dict[str, set[str]] = {endpoint_id: set() for endpoint_id in output_ids}
        output_edges: dict[str, int] = {}
        for edge in group.active_edges():
            source_sentinel = edge.source_node == GROUP_INPUT_NODE
            target_sentinel = edge.target_node == GROUP_OUTPUT_NODE
            if source_sentinel:
                if edge.source_port not in input_types:
                    errors.append(
                        tr("{}引用了不存在的输入端点: {}", name, edge.source_port)
                    )
                    continue
            elif edge.source_node not in inner_ids:
                errors.append(
                        tr(
                            "{}的内部连接引用了不存在的节点: {}",
                            name,
                            edge.source_node,
                        )
                    )
                continue
            if target_sentinel:
                if edge.target_port not in output_types:
                    errors.append(
                        tr("{}引用了不存在的输出端点: {}", name, edge.target_port)
                    )
                    continue
                output_edges[edge.target_port] = output_edges.get(edge.target_port, 0) + 1
            elif edge.target_node not in inner_ids:
                errors.append(
                        tr(
                            "{}的内部连接引用了不存在的节点: {}",
                            name,
                            edge.target_node,
                        )
                    )
                continue

            source_def = target_def = None
            source_port = target_port = None
            if not source_sentinel:
                source_node = next(node for node in group.nodes if node.id == edge.source_node)
                source_def = self._definition_for(
                    source_node.type,
                    registry,
                    frozenset({group.id}),
                    source_node.definition_version,
                    node=source_node,
                )
                if source_def is not None:
                    source_port = source_def.output_port(
                        edge.source_port, source_node.variant
                    )
                    if source_port is None:
                        errors.append(tr("{}: 不存在的输出端口 {}", name, edge.source_port))
                        continue
                    if target_sentinel:
                        output_types[edge.target_port].add(source_port.type)
            if not target_sentinel:
                target_node = next(node for node in group.nodes if node.id == edge.target_node)
                target_def = self._definition_for(
                    target_node.type,
                    registry,
                    frozenset({group.id}),
                    target_node.definition_version,
                    node=target_node,
                )
                if target_def is not None:
                    target_port = target_def.input_port(
                        edge.target_port, target_node.variant
                    )
                    if target_port is None:
                        errors.append(tr("{}: 不存在的输入端口 {}", name, edge.target_port))
                        continue
                    if source_sentinel:
                        input_types[edge.source_port].add(target_port.type)
            if (
                source_port is not None
                and target_port is not None
                and source_port.type != target_port.type
            ):
                errors.append(
                    tr(
                        "{}: 内部端口类型不匹配 ({} → {})",
                        name,
                        source_port.type,
                        target_port.type,
                    )
                )

        for endpoint_id, types in input_types.items():
            if len(types) > 1:
                errors.append(
                    tr("{}: 输入端点 {} 连接了不同类型的端口", name, endpoint_id)
                )
        for endpoint_id, types in output_types.items():
            if len(types) > 1:
                errors.append(
                    tr("{}: 输出端点 {} 连接了不同类型的端口", name, endpoint_id)
                )
            if output_edges.get(endpoint_id, 0) > 1:
                errors.append(
                    tr("{}: 输出端点 {} 只能连接一条内部连线", name, endpoint_id)
                )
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
            "workflow_id": self.workflow_id,
            "nodes": [node.to_dict() for node in self.nodes.values()],
            "edges": [edge.to_dict() for edge in self.edges],
        }
        if self.revision:
            data["revision"] = int(self.revision)
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        if self.extensions:
            data["extensions"] = dict(self.extensions)
        if self.groups:
            data["groups"] = [
                group.to_dict() for _, group in sorted(self.groups.items())
            ]
        return data

    @classmethod
    def from_dict(cls, data: dict) -> WorkflowGraph:
        if not isinstance(data, dict):
            raise GraphError(tr("工作流内容不是对象"))
        if data.get("format") is None:
            data = {**data, "format": FORMAT_NAME}
        try:
            data = migrate(data, FORMAT_NAME)
        except MigrationError as exc:
            raise GraphError(str(exc)) from exc
        graph = cls(
            workflow_id=str(data.get("workflow_id") or new_workflow_id()),
            revision=max(0, int(data.get("revision", 0) or 0)),
            metadata=dict(data.get("metadata") or {}),
            extensions=dict(data.get("extensions") or {}),
        )
        for raw in data.get("nodes") or []:
            node = NodeInstance.from_dict(raw)
            graph.nodes[node.id] = node
        for raw in data.get("edges") or []:
            edge = Edge.from_dict(raw)
            graph.edges.append(edge)
        for raw in data.get("groups") or []:
            group = GroupDefinition.from_dict(raw)
            if group.id in graph.groups:
                raise GraphError(tr("节点组 ID 重复: {}", group.id))
            graph.groups[group.id] = group
        return graph

    def save(self, path: str | Path) -> Path:
        target = Path(path).expanduser().resolve()
        previous_revision = 0
        previous_digest: str | None = None
        if target.is_file():
            try:
                previous = WorkflowGraph.from_dict(
                    json.loads(target.read_text(encoding="utf-8"))
                )
            except (OSError, ValueError, GraphError):
                pass
            else:
                previous_revision = previous.revision
                previous_digest = previous.digest()
        current_digest = self.digest()
        if previous_digest is None:
            if self.revision <= 0:
                self.revision = 1
        elif current_digest != previous_digest:
            self.revision = max(self.revision, previous_revision) + 1
        else:
            self.revision = max(self.revision, previous_revision)
        backup_if_older(target, FORMAT_VERSION)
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
    resolver=None,
) -> str | None:
    """Return a structural error when a connection cannot be stored.

    Type compatibility is intentionally not a blocker: mismatched edges are
    retained as inactive edges and explained by :meth:`edge_diagnostic`.
    Resolver lets the canvas supply an instance-aware definition for dynamic
    and editor-only nodes such as Pseudo sources and group input/output
    boundaries.
    """
    source = graph.nodes.get(source_node)
    target = graph.nodes.get(target_node)
    if source is None or target is None:
        return tr("连接引用了不存在的节点")
    if source_node == target_node:
        return tr("节点不能连接到自身")
    if resolver is not None:
        source_def = resolver(source)
        target_def = resolver(target)
    else:
        source_def = graph.definition_for(
            source.type, registry, source.definition_version, node=source
        )
        target_def = graph.definition_for(
            target.type, registry, target.definition_version, node=target
        )
    if source_def is None or target_def is None:
        return tr("节点类型未注册")
    out_port = source_def.output_port(source_port, source.variant)
    in_port = target_def.input_port(target_port, target.variant)
    if out_port is None:
        return tr("不存在的输出端口: {}", source_port)
    if in_port is None:
        return tr("不存在的输入端口: {}", target_port)
    if graph.would_create_cycle(source_node, target_node):
        return tr("连接会形成循环")
    return None
