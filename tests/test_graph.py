from __future__ import annotations

import json

from frame2x import nodes  # noqa: F401
from frame2x.core.demo import demo_graph
from frame2x.core.graph import WorkflowGraph, check_connection
from frame2x.core.registry import REGISTRY


def test_demo_graph_is_valid():
    graph = demo_graph()
    assert len(graph.nodes) == 5
    assert len(graph.edges) == 5
    assert graph.validate(REGISTRY) == []


def test_roundtrip(tmp_path):
    graph = demo_graph()
    path = graph.save(tmp_path / "flow.json")
    loaded = WorkflowGraph.load(path)
    assert loaded.to_dict() == graph.to_dict()
    assert loaded.validate(REGISTRY) == []


def test_json_format_is_readable(tmp_path):
    graph = demo_graph()
    path = graph.save(tmp_path / "flow.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["format"] == "frame2x.workflow"
    assert data["version"] == 3
    assert isinstance(data["nodes"], list)
    assert isinstance(data["edges"], list)
    # groups are omitted when a workflow does not use them
    assert "groups" not in data


def test_connect_rejects_type_mismatch():
    graph = WorkflowGraph()
    source = graph.add_node("video_source")
    extract = graph.add_node("frame_extract")
    # video_source outputs video, frame_extract expects video: valid
    assert check_connection(graph, REGISTRY, source.id, "video", extract.id, "video") is None
    # encode expects frames on this port
    encode = graph.add_node("encode_video")
    error = check_connection(graph, REGISTRY, source.id, "video", encode.id, "frames")
    assert error is not None
    assert "类型" in error


def test_connect_rejects_cycles():
    graph = WorkflowGraph()
    a = graph.add_node("rife")
    b = graph.add_node("realcugan")
    graph.connect(a.id, "frames", b.id, "frames", REGISTRY)
    error = check_connection(graph, REGISTRY, b.id, "frames", a.id, "frames")
    assert error is not None
    assert "循环" in error


def test_remove_node_removes_edges():
    graph = demo_graph()
    node_id = next(iter(graph.nodes))
    graph.remove_node(node_id)
    assert all(e.source_node != node_id and e.target_node != node_id for e in graph.edges)


def test_missing_required_input_is_reported():
    graph = WorkflowGraph()
    graph.add_node("encode_video")
    errors = graph.validate(REGISTRY)
    assert any("缺少必需输入" in error for error in errors)


def test_input_port_accepts_single_edge():
    graph = WorkflowGraph()
    a = graph.add_node("frame_extract")
    b = graph.add_node("rife")
    c = graph.add_node("realcugan")
    graph.connect(a.id, "frames", c.id, "frames", REGISTRY)
    graph.connect(b.id, "frames", c.id, "frames", REGISTRY)
    assert len([e for e in graph.edges if e.target_node == c.id]) == 1


def test_topological_order_and_ancestors():
    graph = demo_graph()
    order = graph.topological_order()
    assert len(order) == len(graph.nodes)
    terminal = graph.terminal_nodes()
    assert len(terminal) == 1
    assert graph.ancestors(terminal) == set(graph.nodes)


def test_unknown_type_is_reported():
    graph = WorkflowGraph()
    graph.add_node("does_not_exist")
    assert any("未知的节点类型" in error for error in graph.validate(REGISTRY))
