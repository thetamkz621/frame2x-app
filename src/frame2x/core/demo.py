"""The starter workflow shown when the application opens."""

from __future__ import annotations

from itertools import pairwise

from .graph import Edge, WorkflowGraph
from .registry import REGISTRY


def demo_graph() -> WorkflowGraph:
    graph = WorkflowGraph()
    # RIFE / Real-CUGAN sit lower so the audio bypass edge is visible above them.
    chain = [
        ("video_source", 0.0, 0.0),
        ("frame_extract", 300.0, 0.0),
        ("rife", 600.0, 150.0),
        ("realcugan", 900.0, 150.0),
        ("encode_video", 1200.0, 0.0),
        ("video_output", 1500.0, 0.0),
    ]
    created: list[str] = []
    for node_type, x, y in chain:
        definition = REGISTRY.get(node_type)
        if definition is None:
            continue
        parameters = REGISTRY.default_parameters(definition)
        node = graph.add_node(node_type, position=(x, y), parameters=parameters)
        created.append(node.id)
    for source, target in pairwise(created):
        source_type = graph.nodes[source].type
        target_type = graph.nodes[target].type
        output_port = REGISTRY.require(source_type).outputs[0]
        target_def = REGISTRY.require(target_type)
        input_port = target_def.inputs[0]
        if output_port.type == input_port.type:
            graph.edges.append(Edge(source, output_port.id, target, input_port.id))
    # keep the demo audible: video split -> encode audio input
    split_id = next((n for n in created if graph.nodes[n].type == "frame_extract"), None)
    encode_id = next((n for n in created if graph.nodes[n].type == "encode_video"), None)
    if split_id and encode_id:
        graph.edges.append(Edge(split_id, "audio", encode_id, "audio"))
    return graph
