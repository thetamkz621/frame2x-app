"""Expansion of group nodes into plain built-in nodes.

The editor shows a group as one node, but the scheduler only understands
built-in node types. Before validating a run, group instances are flattened:
inner nodes get prefixed ids, boundary edges are rewired through the group's
port mappings, and nested groups are expanded recursively. A cycle between
group definitions is reported instead of recursing forever.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..paths import resource_root
from ..tools import APP_ROOT
from .graph import (
    GROUP_INPUT_NODE,
    GROUP_OUTPUT_NODE,
    Edge,
    GraphError,
    GroupDefinition,
    NodeInstance,
    WorkflowGraph,
    new_group_id,
)
from .i18n import tr
from .migrations import (
    MigrationError,
    backup_if_older,
    group_v1_to_v2,
    migrate,
    register_format,
)

SEPARATOR = "::"
PRESET_FORMAT = "frame2x.group"
PRESET_VERSION = 2
register_format(
    PRESET_FORMAT,
    PRESET_VERSION,
    {1: group_v1_to_v2},
    "节点组预设",
)


@dataclass(frozen=True)
class GroupPreset:
    """A saved group plus every nested group definition it needs."""

    root: str
    groups: tuple[GroupDefinition, ...] = ()
    source: Path | None = None

    @property
    def label(self) -> str:
        for group in self.groups:
            if group.id == self.root:
                return group.label
        return self.root


@dataclass
class _Expanded:
    nodes: dict[str, NodeInstance] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    inputs: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    outputs: dict[str, tuple[str, str]] = field(default_factory=dict)
    leaves: list[str] = field(default_factory=list)


def _clone(node: NodeInstance, prefix: str) -> NodeInstance:
    return replace(
        node,
        id=prefix + node.id,
        position=(float(node.position[0]), float(node.position[1])),
        parameters=dict(node.parameters),
        variant_parameters={
            key: dict(value) for key, value in node.variant_parameters.items()
        },
        metadata=dict(node.metadata),
        extensions=dict(node.extensions),
    )


def _expand_group(
    graph: WorkflowGraph,
    node: NodeInstance,
    prefix: str,
    stack: tuple[str, ...],
) -> _Expanded:
    group = graph.groups.get(node.type)
    if group is None:
        raise GraphError(tr("未知的节点组: {}", node.type))
    if group.id in stack:
        chain = " → ".join([*stack, group.id])
        raise GraphError(tr("节点组存在循环引用: {}", chain))

    result = _Expanded()
    inner_prefix = f"{prefix}{node.id}{SEPARATOR}"
    resolved: dict[str, str | _Expanded] = {}
    for inner in group.nodes:
        if inner.type in graph.groups:
            nested = _expand_group(graph, inner, inner_prefix, (*stack, group.id))
            result.nodes.update(nested.nodes)
            result.edges.extend(nested.edges)
            resolved[inner.id] = nested
        else:
            clone = _clone(inner, inner_prefix)
            result.nodes[clone.id] = clone
            resolved[inner.id] = clone.id

    def output_of(local_id: str, port_id: str) -> tuple[str, str]:
        target = resolved.get(local_id)
        if target is None:
            raise GraphError(tr("节点组「{}」引用了不存在的内部节点", group.label))
        if isinstance(target, str):
            return target, port_id
        try:
            return target.outputs[port_id]
        except KeyError as exc:
            raise GraphError(
                    tr("节点组「{}」的输出端口未映射: {}", group.label, port_id)
                ) from exc

    def input_of(local_id: str, port_id: str) -> list[tuple[str, str]]:
        target = resolved.get(local_id)
        if target is None:
            raise GraphError(tr("节点组「{}」引用了不存在的内部节点", group.label))
        if isinstance(target, str):
            return [(target, port_id)]
        try:
            return target.inputs[port_id]
        except KeyError as exc:
            raise GraphError(
                    tr("节点组「{}」的输入端口未映射: {}", group.label, port_id)
                ) from exc

    for edge in group.active_edges():
        if edge.source_node == GROUP_INPUT_NODE or edge.target_node == GROUP_OUTPUT_NODE:
            continue
        source_node, source_port = output_of(edge.source_node, edge.source_port)
        for target_node, target_port in input_of(edge.target_node, edge.target_port):
            result.edges.append(Edge(source_node, source_port, target_node, target_port))

    for endpoint in group.inputs:
        consumers: list[tuple[str, str]] = []
        for local_id, port_id in group.input_targets(endpoint.id):
            consumers.extend(input_of(local_id, port_id))
        result.inputs[endpoint.id] = consumers
    for endpoint in group.outputs:
        source = group.output_source(endpoint.id)
        if source is not None:
            result.outputs[endpoint.id] = output_of(*source)

    sources = {edge.source_node for edge in result.edges}
    result.leaves = [node_id for node_id in result.nodes if node_id not in sources]
    return result


def collect_group_definitions(
    graph: WorkflowGraph, group_id: str
) -> tuple[GroupDefinition, ...]:
    """A group and every group definition nested inside it."""
    collected: list[GroupDefinition] = []
    seen: set[str] = set()

    def visit(identifier: str) -> None:
        if identifier in seen:
            return
        seen.add(identifier)
        group = graph.groups.get(identifier)
        if group is None:
            raise GraphError(tr("节点组定义不存在: {}", identifier))
        for node in group.nodes:
            if node.type in graph.groups:
                visit(node.type)
        collected.append(group)

    visit(group_id)
    return tuple(collected)


def save_group_preset(graph: WorkflowGraph, group_id: str, path: str | Path) -> Path:
    target = Path(path).expanduser().resolve()
    backup_if_older(target, PRESET_VERSION)
    target.parent.mkdir(parents=True, exist_ok=True)
    groups = collect_group_definitions(graph, group_id)
    payload = {
        "format": PRESET_FORMAT,
        "version": PRESET_VERSION,
        "root": group_id,
        "groups": [group.to_dict() for group in groups],
    }
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def load_group_preset(path: str | Path) -> GroupPreset:
    source = Path(path).expanduser().resolve()
    data = json.loads(source.read_text(encoding="utf-8"))
    try:
        data = migrate(data, PRESET_FORMAT)
    except MigrationError as exc:
        raise GraphError(str(exc)) from exc
    raw_groups = data.get("groups")
    root = data.get("root")
    if not isinstance(raw_groups, list) or not isinstance(root, str):
        raise GraphError(tr("节点组预设缺少 groups 或 root"))
    groups = tuple(GroupDefinition.from_dict(raw) for raw in raw_groups)
    if len({group.id for group in groups}) != len(groups):
        raise GraphError(tr("节点组预设包含重复的组 ID"))
    if root not in {group.id for group in groups}:
        raise GraphError(tr("节点组预设的 root 不在 groups 中"))
    return GroupPreset(root=root, groups=groups, source=source)


def clone_preset(preset: GroupPreset) -> tuple[dict[str, GroupDefinition], str]:
    """Copy a preset into fresh definitions so edits stay per instance."""
    mapping = {group.id: new_group_id() for group in preset.groups}
    cloned: dict[str, GroupDefinition] = {}
    for group in preset.groups:
        nodes = tuple(
            replace(node, type=mapping.get(node.type, node.type)) for node in group.nodes
        )
        identifier = mapping[group.id]
        cloned[identifier] = replace(group, id=identifier, nodes=nodes)
    return cloned, mapping[preset.root]


def preset_directories(workspace: str | Path) -> list[Path]:
    roots: list[Path] = []
    env_root = os.environ.get("FRAME2X_GROUP_PRESETS")
    if env_root:
        roots.append(Path(env_root).expanduser())
    roots.append(resource_root() / "presets" / "groups")
    roots.append(APP_ROOT / "presets" / "groups")
    roots.append(Path(workspace) / "groups")
    unique: list[Path] = []
    for root in roots:
        resolved = root.resolve()
        if resolved not in unique:
            unique.append(resolved)
    return unique


def discover_group_presets(workspace: str | Path) -> list[tuple[Path, GroupPreset]]:
    found: list[tuple[Path, GroupPreset]] = []
    for directory in preset_directories(workspace):
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json")):
            try:
                found.append((path, load_group_preset(path)))
            except (OSError, GraphError, ValueError, KeyError):
                continue
    return found


def resolve_group_output(
    graph: WorkflowGraph,
    instance_id: str,
    group: GroupDefinition,
    port_id: str,
) -> tuple[str, str] | None:
    """Map a group output port to the flattened node id and port that produce it."""
    source = group.output_source(port_id)
    if source is None:
        return None
    inner = next((node for node in group.nodes if node.id == source[0]), None)
    if inner is None:
        return None
    flat_id = f"{instance_id}{SEPARATOR}{inner.id}"
    nested = graph.groups.get(inner.type)
    if nested is None:
        return flat_id, source[1]
    return resolve_group_output(graph, flat_id, nested, source[1])


def prune_group_edges(graph: WorkflowGraph, registry) -> int:
    """Update connections whose group-derived endpoints changed.

    Endpoint types are derived, so an edit inside a group can invalidate an
    outer connection. The same pass runs over every group definition because
    nested groups expose ports too. Compatible inactive group connections are
    restored when their target input is free. Returns the number of newly
    disabled edges.
    """
    dropped_total = 0
    for _ in range(32):
        dropped = 0
        definitions = {
            group_id: graph.definition_for(group_id, registry) for group_id in graph.groups
        }

        def node_definition(node, defs=definitions):
            return defs.get(node.type) or registry.get(
                node.type, node.definition_version
            )

        def keep(edges, nodes, defs=definitions):
            nonlocal dropped
            pending = []
            claimed_inputs: set[tuple[str, str]] = set()
            for edge in edges:
                source = nodes.get(edge.source_node)
                target = nodes.get(edge.target_node)
                compatible: bool | None = None
                if (
                    source is not None
                    and target is not None
                    and (
                        source.type in graph.groups
                        or target.type in graph.groups
                    )
                ):
                    source_def = node_definition(source, defs)
                    target_def = node_definition(target, defs)
                    if source_def is not None and target_def is not None:
                        source_port = source_def.output_port(edge.source_port)
                        target_port = target_def.input_port(edge.target_port)
                        compatible = (
                            source_port is not None
                            and target_port is not None
                            and (
                                source_port.type == target_port.type
                                or "any" in (source_port.type, target_port.type)
                            )
                        )
                        if not compatible and edge.enabled:
                            dropped += 1
                            edge = replace(edge, enabled=False)
                if edge.enabled:
                    claimed_inputs.add((edge.target_node, edge.target_port))
                pending.append((edge, compatible))
            kept = []
            for edge, compatible in pending:
                key = (edge.target_node, edge.target_port)
                if (
                    compatible
                    and not edge.enabled
                    and edge.variant == ""
                    and key not in claimed_inputs
                ):
                    edge = replace(edge, enabled=True)
                    claimed_inputs.add(key)
                kept.append(edge)
            return kept

        graph.edges = keep(graph.edges, graph.nodes)
        for group_id, group in list(graph.groups.items()):
            nodes = {node.id: node for node in group.nodes}
            edges = keep(list(group.edges), nodes)
            if edges != list(group.edges):
                graph.groups[group_id] = replace(group, edges=tuple(edges))
        dropped_total += dropped
        if dropped == 0:
            break
    return dropped_total


def expand_workflow(graph: WorkflowGraph) -> tuple[WorkflowGraph, dict[str, list[str]]]:
    """Flatten group nodes and return the run targets for every top-level node."""
    if not graph.groups:
        return graph, {}

    nodes: dict[str, NodeInstance] = {}
    edges: list[Edge] = []
    top: dict[str, str | _Expanded] = {}
    targets: dict[str, list[str]] = {}

    for node in graph.nodes.values():
        if node.type in graph.groups:
            expanded = _expand_group(graph, node, "", ())
            nodes.update(expanded.nodes)
            edges.extend(expanded.edges)
            top[node.id] = expanded
            endpoints = [node_id for node_id, _ in expanded.outputs.values()]
            targets[node.id] = sorted(set(endpoints)) or list(expanded.leaves)
        else:
            standalone = _clone(node, "")
            nodes[standalone.id] = standalone
            top[node.id] = standalone.id
            targets[node.id] = [standalone.id]

    for edge in graph.active_edges():
        source = top.get(edge.source_node)
        target = top.get(edge.target_node)
        if source is None or target is None:
            raise GraphError(tr("连接引用了不存在的节点"))
        if isinstance(source, str):
            source_node, source_port = source, edge.source_port
        else:
            try:
                source_node, source_port = source.outputs[edge.source_port]
            except KeyError as exc:
                raise GraphError(
                    tr(
                        "节点组 {} 没有输出端口 {}",
                        edge.source_node,
                        edge.source_port,
                    )
                ) from exc
        if isinstance(target, str):
            consumers = [(target, edge.target_port)]
        else:
            try:
                consumers = target.inputs[edge.target_port]
            except KeyError as exc:
                raise GraphError(
                    tr(
                        "节点组 {} 没有输入端口 {}",
                        edge.target_node,
                        edge.target_port,
                    )
                ) from exc
        if not consumers:
            raise GraphError(
                tr("节点组 {} 的输入端口没有内部连接", edge.target_node)
            )
        for target_node, target_port in consumers:
            edges.append(Edge(source_node, source_port, target_node, target_port))

    return WorkflowGraph(nodes=nodes, edges=edges), targets
