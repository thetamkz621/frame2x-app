from __future__ import annotations

import copy
import json

import pytest

from frame2x import nodes  # noqa: F401
from frame2x.core.clipboard import (
    ClipboardError,
    capture_selection,
    decode_clipboard,
    encode_clipboard,
    paste_selection,
)
from frame2x.core.graph import (
    GROUP_INPUT_NODE,
    GROUP_OUTPUT_NODE,
    Edge,
    GroupDefinition,
    GroupEndpoint,
    NodeInstance,
    WorkflowGraph,
)
from frame2x.core.registry import REGISTRY


def make_two_node_graph() -> WorkflowGraph:
    graph = WorkflowGraph()
    first = graph.add_node(
        "rife",
        position=(0.0, 0.0),
        node_id="first",
        parameters={"multiplier": "2", "model": "rife-model"},
    )
    first.variant = "frames"
    first.variant_parameters = {"frames": {"multiplier": "2", "model": "rife-model"}}
    first.metadata = {"note": "keep"}
    graph.add_node(
        "realcugan",
        position=(120.0, 40.0),
        node_id="second",
        parameters={"scale": 2, "denoise": -1},
    )
    graph.connect("first", "frames", "second", "frames", REGISTRY)
    graph.edges[0] = Edge(
        **{**graph.edges[0].__dict__, "enabled": False}
    )
    # An edge leaving the selected pair must not be copied.
    graph.add_node("encode_video", position=(240.0, 0.0), node_id="third")
    graph.edges.append(Edge("second", "frames", "third", "frames"))
    return graph


def test_clipboard_round_trip_preserves_internal_edge_state():
    graph = make_two_node_graph()
    selection = capture_selection(
        graph,
        ["first", "second"],
        workflow_id=graph.workflow_id,
        context_path=["group"],
    )
    decoded = decode_clipboard(encode_clipboard(selection))

    assert len(decoded.nodes) == 2
    assert len(decoded.edges) == 1
    assert decoded.edges[0].enabled is False
    assert decoded.source_workflow_id == graph.workflow_id
    assert decoded.source_context == ("group",)
    assert decoded.nodes[0].metadata == {"note": "keep"}
    graph.nodes["first"].metadata["note"] = "changed"
    assert decoded.nodes[0].metadata["note"] == "keep"


def test_paste_remaps_ids_and_preserves_relative_positions():
    graph = make_two_node_graph()
    selection = decode_clipboard(
        encode_clipboard(capture_selection(graph, ["first", "second"]))
    )
    target = WorkflowGraph()
    result = paste_selection(
        target,
        selection,
        anchor=(100.0, 200.0),
        offset=(8.0, 12.0),
    )

    assert len(target.nodes) == 2
    assert len(target.edges) == 1
    assert result.node_mapping["first"] != "first"
    assert target.edges[0].source_node == result.node_mapping["first"]
    assert target.edges[0].target_node == result.node_mapping["second"]
    assert target.edges[0].enabled is False
    assert target.nodes[result.node_mapping["first"]].position == (108.0, 212.0)
    assert target.nodes[result.node_mapping["second"]].position[0] > 108.0


def test_paste_clones_group_definitions():
    graph = WorkflowGraph()
    graph.groups["g1"] = GroupDefinition(
        id="g1",
        label="Group",
        inputs=(GroupEndpoint("video", "Video"),),
        outputs=(GroupEndpoint("frames", "Frames"),),
        nodes=(
            NodeInstance("inside", "frame_extract", position=(20, 30)),
        ),
        edges=(
            Edge(GROUP_INPUT_NODE, "video", "inside", "video"),
            Edge("inside", "frames", GROUP_OUTPUT_NODE, "frames"),
        ),
    )
    group_node = graph.add_node("g1", node_id="group-instance")
    selection = decode_clipboard(
        encode_clipboard(capture_selection(graph, [group_node.id]))
    )
    target = WorkflowGraph()
    result = paste_selection(target, selection, anchor=(10, 20))

    new_group_id = target.nodes[result.nodes[0].id].type
    assert new_group_id != "g1"
    assert new_group_id in target.groups
    new_group = target.groups[new_group_id]
    assert new_group.nodes[0].id != "inside"
    assert new_group.edges[0].source_node == GROUP_INPUT_NODE
    assert new_group.edges[1].target_node == GROUP_OUTPUT_NODE


def test_clipboard_rejects_external_edges_and_duplicate_ids():
    graph = make_two_node_graph()
    payload = json.loads(encode_clipboard(capture_selection(graph, ["first"])))
    payload["edges"] = [
        {
            "source_node": "first",
            "source_port": "frames",
            "target_node": "outside",
            "target_port": "frames",
        }
    ]
    with pytest.raises(ClipboardError):
        decode_clipboard(json.dumps(payload))

    payload = json.loads(encode_clipboard(capture_selection(graph, ["first"])))
    payload["nodes"].append(copy.deepcopy(payload["nodes"][0]))
    with pytest.raises(ClipboardError):
        decode_clipboard(json.dumps(payload))


def test_clipboard_rejects_unknown_version():
    graph = make_two_node_graph()
    payload = json.loads(encode_clipboard(capture_selection(graph, ["first"])))
    payload["version"] = 999
    with pytest.raises(ClipboardError):
        decode_clipboard(json.dumps(payload))
