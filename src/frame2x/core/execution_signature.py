"""Graph-level signatures used to detect stale UI execution state.

The signature is intentionally lightweight: it describes the graph inputs that
can change a node's output without probing files, tools, or the output cache.
The scheduler remains the authority for actual cache hits.
"""

from __future__ import annotations

import hashlib
import json

from .graph import GraphError, WorkflowGraph
from .registry import NodeRegistry


def execution_signatures(
    graph: WorkflowGraph, registry: NodeRegistry
) -> dict[str, str]:
    """Return one dependency-aware signature per node.

    A node's signature contains its output-affecting parameters, interface and
    definition identity, plus the signatures of its active upstream nodes.
    Tuning-only parameters (``affects_cache=False``) are deliberately omitted.
    """
    signatures: dict[str, str] = {}
    for node_id in graph.topological_order():
        node = graph.nodes[node_id]
        definition = graph.definition_for(
            node.type,
            registry,
            node.definition_version,
            node=node,
        )
        if definition is None:
            raise GraphError(f"unknown node definition: {node.type}")
        parameters = registry.current_parameters(definition, node)
        cache_parameters = {
            param.id: parameters.get(param.id, param.default)
            for param in definition.params_for(node.variant)
            if param.affects_cache
        }
        inputs = []
        for edge in graph.active_edges():
            if edge.target_node != node_id:
                continue
            inputs.append(
                (
                    edge.target_port,
                    edge.source_port,
                    signatures.get(edge.source_node, ""),
                )
            )
        payload = {
            "type": definition.type,
            "definition_version": max(node.definition_version, definition.version),
            "variant": node.variant,
            "interface": definition.interface(node.variant).id,
            "interface_digest": definition.interface_digest(),
            "parameters": cache_parameters,
            "inputs": sorted(inputs),
        }
        from .pseudo import PSEUDO_NODE_TYPE, pseudo_signature_payload

        if node.type == PSEUDO_NODE_TYPE:
            payload["pseudo"] = pseudo_signature_payload(node)
        encoded = json.dumps(
            payload,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )
        signatures[node_id] = hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]
    return signatures
