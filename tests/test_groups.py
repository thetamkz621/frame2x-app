from __future__ import annotations

from dataclasses import replace

import pytest

from frame2x.core.executor import ExecutionContext, NodeExecutor
from frame2x.core.graph import (
    GROUP_INPUT_NODE,
    GROUP_OUTPUT_NODE,
    Edge,
    GraphError,
    GroupDefinition,
    GroupEndpoint,
    NodeInstance,
    WorkflowGraph,
)
from frame2x.core.groups import (
    clone_preset,
    discover_group_presets,
    expand_workflow,
    load_group_preset,
    prune_group_edges,
    resolve_group_output,
    save_group_preset,
)
from frame2x.core.registry import (
    FRAME_SEQUENCE,
    VIDEO,
    NodeDefinition,
    NodeRegistry,
    ParamDef,
    PortDef,
)
from frame2x.core.scheduler import Scheduler


def make_registry(calls=None) -> NodeRegistry:
    registry = NodeRegistry()

    class Exec(NodeExecutor):
        def run(self, node, parameters, inputs, ctx: ExecutionContext) -> dict:
            if calls is not None:
                calls.append(node.id)
            return {"out": node.id}

    for node_type, port_type in (("task", VIDEO), ("frame_task", FRAME_SEQUENCE)):
        registry.register(
            NodeDefinition(
                type=node_type,
                label=node_type,
                inputs=(PortDef("in", "In", port_type, optional=True),),
                outputs=(PortDef("out", "Out", port_type),),
                params=(ParamDef("quality", "Quality", "int", 10),),
                executor=Exec,
            )
        )
    return registry


def make_group(group_id="g1") -> GroupDefinition:
    first = NodeInstance("n1", "task")
    second = NodeInstance("n2", "task")
    return GroupDefinition(
        id=group_id,
        label="链",
        inputs=(GroupEndpoint("in", "输入"),),
        outputs=(GroupEndpoint("out", "输出"),),
        nodes=(first, second),
        edges=(
            Edge(GROUP_INPUT_NODE, "in", "n1", "in"),
            Edge("n1", "out", "n2", "in"),
            Edge("n2", "out", GROUP_OUTPUT_NODE, "out"),
        ),
    )


def make_outer() -> WorkflowGraph:
    graph = WorkflowGraph()
    graph.add_node("task", node_id="src")
    graph.add_node("g1", node_id="group")
    graph.add_node("task", node_id="sink")
    graph.groups["g1"] = make_group()
    graph.edges.extend(
        [
            Edge("src", "out", "group", "in"),
            Edge("group", "out", "sink", "in"),
        ]
    )
    return graph


def test_group_json_round_trip(tmp_path):
    graph = make_outer()
    path = graph.save(tmp_path / "group.json")
    loaded = WorkflowGraph.load(path)
    assert loaded.to_dict() == graph.to_dict()
    group = loaded.groups["g1"]
    assert group.label == "链"
    assert [endpoint.id for endpoint in group.inputs] == ["in"]
    assert group.output_source("out") == ("n2", "out")
    assert group.input_targets("in") == [("n1", "in")]


def test_plain_version_one_file_still_loads(tmp_path):
    path = tmp_path / "old.json"
    path.write_text(
        '{"format": "frame2x.workflow", "version": 1, "nodes": [], "edges": []}',
        encoding="utf-8",
    )
    graph = WorkflowGraph.load(path)
    assert graph.groups == {}
    assert graph.to_dict()["version"] == 5


def test_expansion_rewires_boundary_edges():
    graph = make_outer()
    expanded, targets = expand_workflow(graph)
    assert set(expanded.nodes) == {"src", "group::n1", "group::n2", "sink"}
    assert expanded.groups == {}
    pairs = {
        (edge.source_node, edge.source_port, edge.target_node, edge.target_port)
        for edge in expanded.edges
    }
    assert pairs == {
        ("src", "out", "group::n1", "in"),
        ("group::n1", "out", "group::n2", "in"),
        ("group::n2", "out", "sink", "in"),
    }
    assert targets["group"] == ["group::n2"]


def test_expansion_preserves_node_envelope():
    graph = WorkflowGraph()
    graph.groups["g1"] = GroupDefinition(
        id="g1",
        label="封装",
        nodes=(
            NodeInstance(
                "inside",
                "task",
                variant="frames",
                variant_parameters={"frames": {"amount": 2}},
                metadata={"note": "keep"},
                extensions={"vendor.example": {"flag": True}},
            ),
        ),
    )
    graph.add_node("g1", node_id="group")

    expanded, _ = expand_workflow(graph)
    clone = expanded.nodes["group::inside"]
    assert clone.variant == "frames"
    assert clone.variant_parameters == {"frames": {"amount": 2}}
    assert clone.metadata == {"note": "keep"}
    assert clone.extensions == {"vendor.example": {"flag": True}}


def test_input_endpoint_can_feed_several_inner_nodes():
    split = NodeInstance("n1", "task")
    copy = NodeInstance("n2", "task")
    group = GroupDefinition(
        id="g1",
        label="扇出",
        inputs=(GroupEndpoint("in", "输入"),),
        outputs=(
            GroupEndpoint("a", "A"),
            GroupEndpoint("b", "B"),
        ),
        nodes=(split, copy),
        edges=(
            Edge(GROUP_INPUT_NODE, "in", "n1", "in"),
            Edge(GROUP_INPUT_NODE, "in", "n2", "in"),
            Edge("n1", "out", GROUP_OUTPUT_NODE, "a"),
            Edge("n2", "out", GROUP_OUTPUT_NODE, "b"),
        ),
    )
    graph = WorkflowGraph()
    graph.add_node("task", node_id="src")
    graph.add_node("g1", node_id="group")
    graph.groups["g1"] = group
    graph.edges.append(Edge("src", "out", "group", "in"))

    expanded, _ = expand_workflow(graph)
    pairs = {
        (edge.source_node, edge.source_port, edge.target_node, edge.target_port)
        for edge in expanded.edges
    }
    assert pairs == {
        ("src", "out", "group::n1", "in"),
        ("src", "out", "group::n2", "in"),
    }


def test_unconnected_endpoint_is_not_exposed():
    group = GroupDefinition(
        id="g1",
        label="空",
        inputs=(GroupEndpoint("in", "输入"),),
        outputs=(GroupEndpoint("out", "输出"),),
        nodes=(),
        edges=(),
    )
    graph = WorkflowGraph()
    graph.groups["g1"] = group
    definition = graph.definition_for("g1", make_registry())
    assert definition is not None
    assert definition.inputs == ()
    assert definition.outputs == ()


def test_nested_groups_expand_with_compound_ids():
    inner = make_group("g1")
    outer_group = GroupDefinition(
        id="g2",
        label="外层",
        inputs=(GroupEndpoint("in", "输入"),),
        outputs=(GroupEndpoint("out", "输出"),),
        nodes=(
            NodeInstance("n3", "g1"),
            NodeInstance("n4", "task"),
        ),
        edges=(
            Edge(GROUP_INPUT_NODE, "in", "n3", "in"),
            Edge("n3", "out", "n4", "in"),
            Edge("n4", "out", GROUP_OUTPUT_NODE, "out"),
        ),
    )
    graph = WorkflowGraph()
    graph.groups = {"g1": inner, "g2": outer_group}
    graph.add_node("g2", node_id="outer")

    expanded, targets = expand_workflow(graph)
    assert set(expanded.nodes) == {
        "outer::n3::n1",
        "outer::n3::n2",
        "outer::n4",
    }
    assert targets["outer"] == ["outer::n4"]
    pairs = {
        (edge.source_node, edge.source_port, edge.target_node, edge.target_port)
        for edge in expanded.edges
    }
    assert pairs == {
        ("outer::n3::n1", "out", "outer::n3::n2", "in"),
        ("outer::n3::n2", "out", "outer::n4", "in"),
    }


def test_group_cycle_is_rejected():
    cyclic = GroupDefinition(
        id="g1",
        label="环",
        inputs=(GroupEndpoint("in", "输入"),),
        outputs=(GroupEndpoint("out", "输出"),),
        nodes=(NodeInstance("n1", "g1"),),
        edges=(
            Edge(GROUP_INPUT_NODE, "in", "n1", "in"),
            Edge("n1", "out", GROUP_OUTPUT_NODE, "out"),
        ),
    )
    graph = WorkflowGraph()
    graph.groups = {"g1": cyclic}
    graph.add_node("g1", node_id="outer")
    with pytest.raises(GraphError, match="循环"):
        expand_workflow(graph)


def test_validation_accepts_group_ports():
    graph = make_outer()
    graph.check(make_registry())


def test_mixed_endpoint_types_are_rejected():
    group = GroupDefinition(
        id="g1",
        label="混合",
        inputs=(GroupEndpoint("in", "输入"),),
        nodes=(
            NodeInstance("n1", "task"),
            NodeInstance("n2", "frame_task"),
        ),
        edges=(
            Edge(GROUP_INPUT_NODE, "in", "n1", "in"),
            Edge(GROUP_INPUT_NODE, "in", "n2", "in"),
        ),
    )
    graph = WorkflowGraph()
    graph.groups["g1"] = group
    errors = graph.validate(make_registry())
    assert any("不同类型的端口" in error for error in errors)


def test_unconnected_endpoint_drops_outer_edges():
    graph = make_outer()
    group = graph.groups["g1"]
    graph.groups["g1"] = replace(
        group,
        edges=tuple(
            edge
            for edge in group.edges
            if not (edge.source_node == GROUP_INPUT_NODE and edge.source_port == "in")
        ),
    )
    dropped = prune_group_edges(graph, make_registry())
    assert dropped == 1
    incoming = [edge for edge in graph.edges if edge.target_node == "group"]
    assert len(incoming) == 1
    assert not incoming[0].enabled
    # the output side is still valid and active
    assert any(edge.source_node == "group" and edge.enabled for edge in graph.edges)


def test_retyped_endpoint_drops_incompatible_outer_edges():
    graph = WorkflowGraph()
    graph.groups["g1"] = GroupDefinition(
        id="g1",
        label="类型",
        inputs=(GroupEndpoint("in", "输入"),),
        nodes=(NodeInstance("n1", "frame_task"),),
        edges=(Edge(GROUP_INPUT_NODE, "in", "n1", "in"),),
    )
    graph.add_node("task", node_id="src")
    graph.add_node("g1", node_id="group")
    graph.edges.append(Edge("src", "out", "group", "in"))

    # the endpoint is frame_sequence, the external producer is video
    dropped = prune_group_edges(graph, make_registry())
    assert dropped == 1
    assert len(graph.edges) == 1
    assert not graph.edges[0].enabled

    graph.groups["g1"] = replace(
        graph.groups["g1"], nodes=(NodeInstance("n1", "task"),)
    )
    assert prune_group_edges(graph, make_registry()) == 0
    assert graph.edges[0].enabled


def test_scheduler_executes_a_group(tmp_path):
    calls: list[str] = []
    registry = make_registry(calls)
    graph = make_outer()
    report = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert report.state == "succeeded"
    assert sorted(calls) == ["group::n1", "group::n2", "sink", "src"]
    assert "group::n2" in report.outputs
    assert "group" not in report.records


def test_targets_inside_a_group_run_only_the_needed_part(tmp_path):
    calls: list[str] = []
    registry = make_registry(calls)
    graph = make_outer()
    report = Scheduler(registry=registry, workspace=tmp_path).run(graph, targets=["group"])
    assert report.state == "succeeded"
    # src is an ancestor of the group's exposed input, so it must run too
    assert sorted(calls) == ["group::n1", "group::n2", "src"]


def test_group_output_resolves_to_the_inner_node():
    graph = make_outer()
    target = resolve_group_output(graph, "group", graph.groups["g1"], "out")
    assert target == ("group::n2", "out")
    assert resolve_group_output(graph, "group", graph.groups["g1"], "missing") is None


def test_group_preset_round_trip(tmp_path):
    graph = WorkflowGraph()
    group = make_group()
    graph.groups[group.id] = group
    path = save_group_preset(graph, group.id, tmp_path / "preset.json")
    preset = load_group_preset(path)
    assert preset.root == "g1"
    assert preset.label == "链"
    assert [item.to_dict() for item in preset.groups] == [group.to_dict()]


def test_preset_bundle_includes_nested_groups(tmp_path):
    inner = make_group("g1")
    outer = GroupDefinition(
        id="g2",
        label="外层",
        inputs=(GroupEndpoint("in", "输入"),),
        outputs=(GroupEndpoint("out", "输出"),),
        nodes=(NodeInstance("n3", "g1"),),
        edges=(
            Edge(GROUP_INPUT_NODE, "in", "n3", "in"),
            Edge("n3", "out", GROUP_OUTPUT_NODE, "out"),
        ),
    )
    graph = WorkflowGraph()
    graph.groups = {"g1": inner, "g2": outer}
    path = save_group_preset(graph, "g2", tmp_path / "nested.json")
    preset = load_group_preset(path)
    assert {group.id for group in preset.groups} == {"g1", "g2"}

    cloned, root_id = clone_preset(preset)
    assert root_id != "g2"
    assert set(cloned) == {root_id, next(iter(set(cloned) - {root_id}))}
    assert all(group.id not in {"g1", "g2"} for group in cloned.values())
    cloned_outer = cloned[root_id]
    inner_type = cloned_outer.nodes[0].type
    assert inner_type in cloned
    assert inner_type != "g1"
    # edges and endpoint ids are preserved inside the copy
    assert cloned_outer.output_source("out") == ("n3", "out")


def test_preset_discovery_reads_user_directory(tmp_path):
    graph = WorkflowGraph()
    graph.groups["g1"] = GroupDefinition(id="g1", label="本地预设")
    directory = tmp_path / "groups"
    save_group_preset(graph, "g1", directory / "local.json")

    found = discover_group_presets(tmp_path)
    labels = {preset.label for _, preset in found}
    assert "本地预设" in labels
    assert {"拆分并编码", "插帧 + 超分"} <= labels


def test_preset_discovery_finds_frozen_resource_presets(tmp_path, monkeypatch):
    import sys

    from frame2x.core import groups as groups_mod

    dist_dir = tmp_path / "dist"
    internal_dir = dist_dir / "_internal"
    dist_dir.mkdir()
    internal_dir.mkdir()
    fake_exe = dist_dir / "frame2x-app"
    fake_exe.write_text("", encoding="utf-8")

    graph = WorkflowGraph()
    graph.groups["g1"] = GroupDefinition(id="g1", label="打包内置预设")
    save_group_preset(graph, "g1", internal_dir / "presets" / "groups" / "bundled.json")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal_dir), raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    monkeypatch.setattr(groups_mod, "APP_ROOT", dist_dir)

    found = discover_group_presets(tmp_path / "workspace")
    labels = {preset.label for _, preset in found}
    assert "打包内置预设" in labels
