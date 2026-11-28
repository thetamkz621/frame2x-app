"""Expansion of group nodes into plain built-in nodes.

The editor shows a group as one node, but the scheduler only understands
built-in node types. Before validating a run, group instances are flattened:
inner nodes get prefixed ids, boundary edges are rewired through the group's
port mappings, and nested groups are expanded recursively. A cycle between
group definitions is reported instead of recursing forever.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .graph import Edge, GraphError, NodeInstance, WorkflowGraph

SEPARATOR = "::"


@dataclass
class _Expanded:
    nodes: dict[str, NodeInstance] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    inputs: dict[str, tuple[str, str]] = field(default_factory=dict)
    outputs: dict[str, tuple[str, str]] = field(default_factory=dict)
    leaves: list[str] = field(default_factory=list)


def _clone(node: NodeInstance, prefix: str) -> NodeInstance:
    return NodeInstance(
        id=prefix + node.id,
        type=node.type,
        position=(float(node.position[0]), float(node.position[1])),
        parameters=dict(node.parameters),
    )


def _expand_group(
    graph: WorkflowGraph,
    node: NodeInstance,
    prefix: str,
    stack: tuple[str, ...],
) -> _Expanded:
    group = graph.groups.get(node.type)
    if group is None:
        raise GraphError(f"未知的节点组: {node.type}")
    if group.id in stack:
        chain = " → ".join([*stack, group.id])
        raise GraphError(f"节点组存在循环引用: {chain}")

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
            raise GraphError(f"节点组「{group.label}」引用了不存在的内部节点")
        if isinstance(target, str):
            return target, port_id
        try:
            return target.outputs[port_id]
        except KeyError as exc:
            raise GraphError(f"节点组「{group.label}」的输出端口未映射: {port_id}") from exc

    def input_of(local_id: str, port_id: str) -> tuple[str, str]:
        target = resolved.get(local_id)
        if target is None:
            raise GraphError(f"节点组「{group.label}」引用了不存在的内部节点")
        if isinstance(target, str):
            return target, port_id
        try:
            return target.inputs[port_id]
        except KeyError as exc:
            raise GraphError(f"节点组「{group.label}」的输入端口未映射: {port_id}") from exc

    for edge in group.edges:
        source_node, source_port = output_of(edge.source_node, edge.source_port)
        target_node, target_port = input_of(edge.target_node, edge.target_port)
        result.edges.append(Edge(source_node, source_port, target_node, target_port))

    result.inputs = {port.id: input_of(port.node_id, port.port_id) for port in group.inputs}
    result.outputs = {port.id: output_of(port.node_id, port.port_id) for port in group.outputs}

    sources = {edge.source_node for edge in result.edges}
    result.leaves = [node_id for node_id in result.nodes if node_id not in sources]
    return result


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

    for edge in graph.edges:
        source = top.get(edge.source_node)
        target = top.get(edge.target_node)
        if source is None or target is None:
            raise GraphError("连接引用了不存在的节点")
        if isinstance(source, str):
            source_node, source_port = source, edge.source_port
        else:
            try:
                source_node, source_port = source.outputs[edge.source_port]
            except KeyError as exc:
                raise GraphError(
                    f"节点组 {edge.source_node} 没有输出端口 {edge.source_port}"
                ) from exc
        if isinstance(target, str):
            target_node, target_port = target, edge.target_port
        else:
            try:
                target_node, target_port = target.inputs[edge.target_port]
            except KeyError as exc:
                raise GraphError(
                    f"节点组 {edge.target_node} 没有输入端口 {edge.target_port}"
                ) from exc
        edges.append(Edge(source_node, source_port, target_node, target_port))

    return WorkflowGraph(nodes=nodes, edges=edges), targets
