from __future__ import annotations

import pytest

from frame2x.core.executor import ExecutionContext, NodeExecutor
from frame2x.core.graph import (
    Edge,
    GraphError,
    GroupDefinition,
    GroupPort,
    NodeInstance,
    WorkflowGraph,
)
from frame2x.core.groups import (
    expand_workflow,
    load_group_preset,
    resolve_group_output,
    save_group_preset,
)
from frame2x.core.registry import VIDEO, NodeDefinition, NodeRegistry, ParamDef, PortDef
from frame2x.core.scheduler import Scheduler


def make_registry(calls=None) -> NodeRegistry:
    registry = NodeRegistry()

    class Exec(NodeExecutor):
        def run(self, node, parameters, inputs, ctx: ExecutionContext) -> dict:
            if calls is not None:
                calls.append(node.id)
            return {"out": node.id}

    registry.register(
        NodeDefinition(
            type="task",
            label="Task",
            inputs=(PortDef("in", "In", VIDEO, optional=True),),
            outputs=(PortDef("out", "Out", VIDEO),),
            params=(ParamDef("quality", "Quality", "int", 10),),
            executor=Exec,
        )
    )
    return registry


def inner_graph() -> tuple[NodeInstance, NodeInstance, Edge]:
    first = NodeInstance("n1", "task")
    second = NodeInstance("n2", "task")
    return first, second, Edge("n1", "out", "n2", "in")


def make_group(group_id="g1") -> GroupDefinition:
    first, second, edge = inner_graph()
    return GroupDefinition(
        id=group_id,
        label="链",
        inputs=(GroupPort("in", "输入", VIDEO, "n1", "in"),),
        outputs=(GroupPort("out", "输出", VIDEO, "n2", "out"),),
        nodes=(first, second),
        edges=(edge,),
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
    assert group.inputs[0].node_id == "n1"
    assert [edge.to_dict() for edge in group.edges] == [Edge("n1", "out", "n2", "in").to_dict()]


def test_group_preset_round_trip(tmp_path):
    group = make_group()
    path = save_group_preset(group, tmp_path / "preset.json")
    loaded = load_group_preset(path)
    assert loaded.to_dict() == group.to_dict()


def test_version_one_files_still_load(tmp_path):
    path = tmp_path / "old.json"
    path.write_text(
        '{"format": "frame2x.workflow", "version": 1, "nodes": [], "edges": []}',
        encoding="utf-8",
    )
    graph = WorkflowGraph.load(path)
    assert graph.groups == {}
    assert graph.to_dict()["version"] == 2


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


def test_group_output_resolves_to_the_inner_node():
    graph = make_outer()
    target = resolve_group_output(graph, "group", graph.groups["g1"], "out")
    assert target == ("group::n2", "out")
    assert resolve_group_output(graph, "group", graph.groups["g1"], "missing") is None


def test_nested_groups_expand_with_compound_ids():
    inner = make_group("g1")
    outer_group = GroupDefinition(
        id="g2",
        label="外层",
        inputs=(GroupPort("in", "输入", VIDEO, "n3", "in"),),
        outputs=(GroupPort("out", "输出", VIDEO, "n4", "out"),),
        nodes=(
            NodeInstance("n3", "g1"),
            NodeInstance("n4", "task"),
        ),
        edges=(Edge("n3", "out", "n4", "in"),),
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
        inputs=(GroupPort("in", "输入", VIDEO, "n1", "in"),),
        outputs=(GroupPort("out", "输出", VIDEO, "n1", "out"),),
        nodes=(NodeInstance("n1", "g1"),),
    )
    graph = WorkflowGraph()
    graph.groups = {"g1": cyclic}
    graph.add_node("g1", node_id="outer")
    with pytest.raises(GraphError, match="循环"):
        expand_workflow(graph)


def test_validation_accepts_group_ports():
    graph = make_outer()
    graph.check(make_registry())


def test_scheduler_executes_a_group(tmp_path):
    calls: list[str] = []
    registry = make_registry(calls)
    graph = make_outer()
    report = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert report.state == "succeeded"
    assert sorted(calls) == ["group::n1", "group::n2", "sink", "src"]
    assert "group::n2" in report.outputs
    assert "group" not in report.records  # the container itself has no record


def test_targets_inside_a_group_run_only_the_needed_part(tmp_path):
    calls: list[str] = []
    registry = make_registry(calls)
    graph = make_outer()
    report = Scheduler(registry=registry, workspace=tmp_path).run(graph, targets=["group"])
    assert report.state == "succeeded"
    # src is an ancestor of the group's exposed input, so it must run too
    assert sorted(calls) == ["group::n1", "group::n2", "src"]
