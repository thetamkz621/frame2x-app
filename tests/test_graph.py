from __future__ import annotations

import json
from dataclasses import replace

from frame2x import nodes  # noqa: F401
from frame2x.core.demo import demo_graph
from frame2x.core.graph import Edge, WorkflowGraph, check_connection
from frame2x.core.registry import (
    REGISTRY,
    VIDEO,
    InputConstraint,
    NodeDefinition,
    NodeRegistry,
    ParamDef,
    PortDef,
    ResourceSpec,
)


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
    assert data["version"] == 5
    assert data["workflow_id"].startswith("w")
    assert all(edge["id"].startswith("e") for edge in data["edges"])
    assert isinstance(data["nodes"], list)
    assert isinstance(data["edges"], list)
    # groups are omitted when a workflow does not use them
    assert "groups" not in data


def test_connect_retains_type_mismatch_as_inactive_edge():
    graph = WorkflowGraph()
    source = graph.add_node("video_source")
    extract = graph.add_node("frame_extract")
    # video_source outputs video, frame_extract expects video: valid
    assert check_connection(graph, REGISTRY, source.id, "video", extract.id, "video") is None
    # encode expects frames on this port; mismatches are diagnostics, not blockers
    encode = graph.add_node("encode_video")
    assert check_connection(graph, REGISTRY, source.id, "video", encode.id, "frames") is None
    edge = graph.connect(source.id, "video", encode.id, "frames", REGISTRY)
    diagnostic = graph.edge_diagnostic(edge, REGISTRY)
    assert not edge.enabled
    assert diagnostic.summary == "端口类型不匹配"
    assert "类型不匹配" in diagnostic.reason


def test_connect_replaces_existing_input_edge_even_when_incompatible():
    graph = WorkflowGraph()
    video = graph.add_node("video_source", node_id="video")
    frames = graph.add_node("frame_extract", node_id="frames")
    encode = graph.add_node("encode_video", node_id="encode")
    active = graph.connect(frames.id, "frames", encode.id, "frames", REGISTRY)
    rejected = graph.connect(video.id, "video", encode.id, "frames", REGISTRY)

    assert active.enabled
    assert not rejected.enabled
    connections = [
        edge
        for edge in graph.edges
        if edge.target_node == encode.id and edge.target_port == "frames"
    ]
    assert connections == [rejected]
    assert graph.incoming(encode.id) == {}
    assert graph.edge_diagnostic(rejected, REGISTRY).summary == "端口类型不匹配"


def test_repeated_incompatible_connect_keeps_one_edge():
    graph = WorkflowGraph()
    video = graph.add_node("video_source", node_id="video")
    encode = graph.add_node("encode_video", node_id="encode")
    first = graph.connect(video.id, "video", encode.id, "frames", REGISTRY)
    second = graph.connect(video.id, "video", encode.id, "frames", REGISTRY)

    assert first.id != second.id
    assert graph.edges == [second]


def test_connect_rejects_cycles():
    graph = WorkflowGraph()
    a = graph.add_node("rife")
    b = graph.add_node("realcugan")
    graph.connect(a.id, "frames", b.id, "frames", REGISTRY)
    error = check_connection(graph, REGISTRY, b.id, "frames", a.id, "frames")
    assert error is not None
    assert "循环" in error


def test_cycle_check_includes_inactive_edges():
    graph = WorkflowGraph()
    a = graph.add_node("rife", node_id="a")
    b = graph.add_node("realcugan", node_id="b")
    graph.edges.append(Edge(b.id, "frames", a.id, "frames", enabled=False))
    error = check_connection(graph, REGISTRY, a.id, "frames", b.id, "frames")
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


def test_v3_migration_adds_stable_workflow_and_edge_ids():
    payload = {
        "format": "frame2x.workflow",
        "version": 3,
        "nodes": [{"id": "a", "type": "task", "position": [0, 0], "parameters": {}}],
        "edges": [
            {
                "source_node": "a",
                "source_port": "out",
                "target_node": "b",
                "target_port": "in",
            }
        ],
    }

    first = WorkflowGraph.from_dict(payload)
    second = WorkflowGraph.from_dict(payload)

    assert first.workflow_id == second.workflow_id
    assert first.edges[0].id == second.edges[0].id
    assert first.nodes["a"].definition_version == 1
    assert first.nodes["a"].variant == ""
    assert first.to_dict()["version"] == 5


def test_identity_envelope_round_trips():
    graph = WorkflowGraph()
    node = graph.add_node("task", parameters={"quality": 1})
    node.definition_version = 2
    node.variant = "preview"
    node.variant_parameters = {
        "preview": {"quality": 2},
        "default": {"quality": 1},
    }
    node.metadata = {"collapsed": True}
    node.extensions = {"vendor.example": {"x": 1}}
    edge = Edge(
        node.id,
        "out",
        node.id,
        "in",
        enabled=False,
        variant="preview",
        metadata={"hidden": True},
        extensions={"vendor.example": {"y": 2}},
    )
    graph.edges.append(edge)
    graph.revision = 7
    graph.metadata = {"author": "test"}
    graph.extensions = {"plugin": {"flag": True}}
    graph.workflow_id = "wfixed"

    loaded = WorkflowGraph.from_dict(graph.to_dict())

    assert loaded.workflow_id == "wfixed"
    assert loaded.revision == 7
    assert loaded.metadata == {"author": "test"}
    assert loaded.extensions == {"plugin": {"flag": True}}
    assert loaded.nodes[node.id].definition_version == 2
    assert loaded.nodes[node.id].variant == "preview"
    assert loaded.nodes[node.id].variant_parameters == {
        "preview": {"quality": 2},
        "default": {"quality": 1},
    }
    assert loaded.nodes[node.id].metadata == {"collapsed": True}
    assert loaded.nodes[node.id].extensions == {"vendor.example": {"x": 1}}
    assert loaded.edges[0].id == edge.id
    assert loaded.edges[0].enabled is False
    assert loaded.edges[0].variant == "preview"
    assert loaded.edges[0].metadata == {"hidden": True}
    assert loaded.edges[0].extensions == {"vendor.example": {"y": 2}}


def test_graph_digest_is_stable_and_tracks_parameters():
    graph = WorkflowGraph()
    node = graph.add_node("task", parameters={"quality": 1})
    first = graph.digest()
    assert WorkflowGraph.from_dict(graph.to_dict()).digest() == first

    node.parameters["quality"] = 2
    assert graph.digest() != first


def test_node_definition_validation_hook_runs_from_graph():
    registry = NodeRegistry()
    registry.register(
        NodeDefinition(
            type="validated",
            label="Validated",
            outputs=(PortDef("out", "Out", VIDEO),),
            params=(ParamDef("quality", "Quality", "int", 0),),
            validator=lambda parameters, _inputs: (
                ["quality must be positive"] if parameters.get("quality", 0) <= 0 else []
            ),
        )
    )
    graph = WorkflowGraph()
    node = graph.add_node("validated", parameters={"quality": 0})

    assert any("quality must be positive" in error for error in graph.validate(registry))

    node.parameters["quality"] = 1
    assert graph.validate(registry) == []


def test_node_definition_interface_digest_tracks_contract_changes():
    base = NodeDefinition(
        type="digest",
        label="Digest",
        inputs=(PortDef("in", "In", VIDEO),),
        outputs=(PortDef("out", "Out", VIDEO),),
        params=(ParamDef("quality", "Quality", "int", 1),),
    )
    same = NodeDefinition(
        type="digest",
        label="Digest",
        inputs=(PortDef("in", "In", VIDEO),),
        outputs=(PortDef("out", "Out", VIDEO),),
        params=(ParamDef("quality", "Quality", "int", 1),),
    )
    changed = NodeDefinition(
        type="digest",
        label="Digest",
        version=2,
        inputs=(PortDef("in", "In", VIDEO),),
        outputs=(PortDef("out", "Out", VIDEO),),
        params=(ParamDef("quality", "Quality", "int", 1),),
    )

    assert base.interface_digest() == same.interface_digest()
    assert base.interface_digest() != changed.interface_digest()


def test_gpu_nodes_declare_resource_requirements():
    assert REGISTRY.require("rife").resources.gpu_slots == 1
    assert REGISTRY.require("realcugan").resources.gpu_slots == 1
    assert NodeDefinition(type="cpu", label="CPU").resources == ResourceSpec()


def test_disabled_edges_are_excluded_and_replaced_on_reconnect():
    registry = NodeRegistry()
    definition = NodeDefinition(
        type="passthrough",
        label="Passthrough",
        inputs=(PortDef("in", "In", VIDEO, optional=True),),
        outputs=(PortDef("out", "Out", VIDEO),),
    )
    registry.register(definition)
    graph = WorkflowGraph()
    a = graph.add_node("passthrough")
    b = graph.add_node("passthrough")
    disabled = Edge(a.id, "out", b.id, "in", enabled=False)
    graph.edges.append(disabled)

    assert graph.incoming(b.id) == {}
    assert graph.outgoing(a.id) == []
    assert graph.inactive_edges() == (disabled,)
    assert graph.ancestors([b.id]) == {b.id}
    assert graph.validate(registry) == []
    assert disabled in graph.edges

    active = graph.connect(a.id, "out", b.id, "in")
    assert disabled not in graph.edges
    assert graph.incoming(b.id)["in"].id == active.id
    assert len(graph.edges) == 1


def test_definition_versions_resolve_exact_registered_contracts():
    registry = NodeRegistry()
    v1 = NodeDefinition(
        type="versioned",
        label="Versioned",
        version=1,
        outputs=(PortDef("out", "Out", VIDEO),),
        params=(ParamDef("quality", "Quality", "int", 1),),
    )
    v2 = NodeDefinition(
        type="versioned",
        label="Versioned",
        version=2,
        outputs=(PortDef("out", "Out", VIDEO),),
        params=(ParamDef("quality", "Quality", "int", 2),),
    )
    registry.register(v1)
    registry.register(v2)

    assert registry.require("versioned") is v2
    assert registry.require("versioned", 1) is v1
    assert registry.require("versioned", 2) is v2
    assert registry.versions("versioned") == (1, 2)

    graph = WorkflowGraph()
    node = graph.add_node("versioned")
    node.definition_version = 1
    assert graph.definition_for("versioned", registry, node.definition_version) is v1
    node.definition_version = 3
    assert graph.validate(registry)


def test_save_increments_revision_only_when_execution_graph_changes(tmp_path):
    graph = WorkflowGraph()
    node = graph.add_node("task", parameters={"quality": 1})
    path = tmp_path / "workflow.json"

    graph.save(path)
    assert graph.revision == 1

    graph.save(path)
    assert graph.revision == 1

    node.parameters["quality"] = 2
    graph.save(path)
    assert graph.revision == 2

    loaded = WorkflowGraph.load(path)
    assert loaded.revision == 2


def test_encode_variants_validate_their_own_ports():
    graph = WorkflowGraph()
    source = graph.add_node("video_source")
    encode = graph.add_node("encode_video")
    encode.variant = "video"
    graph.connect(source.id, "video", encode.id, "video", REGISTRY)

    assert graph.validate(REGISTRY) == []

    encode.variant = "frames"
    errors = graph.validate(REGISTRY)
    assert any("不存在的输入端口 video" in error for error in errors)


def test_param_and_input_constraints_are_checked_by_graph():
    registry = NodeRegistry()
    registry.register(
        NodeDefinition(
            type="constrained",
            label="Constrained",
            inputs=(
                PortDef("a", "A", VIDEO, optional=True),
                PortDef("b", "B", VIDEO, optional=True),
            ),
            outputs=(PortDef("out", "Out", VIDEO),),
            params=(
                ParamDef(
                    "quality",
                    "Quality",
                    "int",
                    0,
                    minimum=1,
                    maximum=3,
                    required=True,
                ),
                ParamDef(
                    "mode",
                    "Mode",
                    "choice",
                    "a",
                    choices=(("A", "a"), ("B", "b")),
                ),
            ),
            input_constraints=(InputConstraint(("a", "b"), "exactly_one"),),
        )
    )
    graph = WorkflowGraph()
    node = graph.add_node("constrained", parameters={"quality": 0, "mode": "z"})
    errors = graph.validate(registry)
    assert any("不能小于" in error for error in errors)
    assert any("值无效" in error for error in errors)
    assert any("只能连接一个输入" in error for error in errors)

    node.parameters["quality"] = 2
    node.parameters["mode"] = "a"
    other = graph.add_node("constrained", node_id="other")
    other.parameters = {"quality": 2, "mode": "a"}
    assert not any("参数" in error for error in graph.validate(registry))


def test_inactive_edge_diagnostic_and_restore_state():
    graph = WorkflowGraph()
    source = graph.add_node("video_source", node_id="source")
    encode = graph.add_node("encode_video", node_id="encode")
    encode.variant = "video"
    edge = graph.connect(source.id, "video", encode.id, "video", REGISTRY)
    edge = replace(edge, enabled=False)
    graph.edges[0] = edge
    diagnostic = graph.edge_diagnostic(edge, REGISTRY)
    assert diagnostic.can_enable
    assert diagnostic.reason == ""
    assert diagnostic.summary == "连接当前未启用"

    encode.variant = "frames"
    diagnostic = graph.edge_diagnostic(edge, REGISTRY)
    assert not diagnostic.can_enable
    assert "不存在的输入端口" in diagnostic.reason
    assert diagnostic.summary == "输入端口不存在"
