from __future__ import annotations

from frame2x.core.execution_signature import execution_signatures
from frame2x.core.graph import WorkflowGraph
from frame2x.core.registry import (
    VIDEO,
    NodeDefinition,
    NodeRegistry,
    ParamDef,
    PortDef,
)


def make_registry() -> NodeRegistry:
    registry = NodeRegistry()
    registry.register(
        NodeDefinition(
            type="task",
            label="Task",
            inputs=(PortDef("in", "In", VIDEO, optional=True),),
            outputs=(PortDef("out", "Out", VIDEO),),
            params=(
                ParamDef("quality", "Quality", "int", 10),
                ParamDef("tuning", "Tuning", "int", 0, affects_cache=False),
            ),
        )
    )
    return registry


def make_graph() -> WorkflowGraph:
    graph = WorkflowGraph()
    graph.add_node("task", node_id="a", parameters={"quality": 10, "tuning": 0})
    graph.add_node("task", node_id="b", parameters={"quality": 20, "tuning": 0})
    graph.add_node("task", node_id="c", parameters={"quality": 30, "tuning": 0})
    graph.connect("a", "out", "b", "in")
    graph.connect("b", "out", "c", "in")
    return graph


def test_upstream_parameter_changes_invalidate_descendants_and_revert_cleanly():
    registry = make_registry()
    graph = make_graph()
    baseline = execution_signatures(graph, registry)

    graph.nodes["a"].parameters["quality"] = 11
    changed = execution_signatures(graph, registry)
    assert changed["a"] != baseline["a"]
    assert changed["b"] != baseline["b"]
    assert changed["c"] != baseline["c"]

    graph.nodes["a"].parameters["quality"] = 10
    assert execution_signatures(graph, registry) == baseline


def test_non_cache_upstream_parameter_does_not_invalidate():
    registry = make_registry()
    graph = make_graph()
    baseline = execution_signatures(graph, registry)
    graph.nodes["a"].parameters["tuning"] = 99
    assert execution_signatures(graph, registry) == baseline


def test_connection_change_invalidates_only_affected_subgraph():
    registry = make_registry()
    graph = make_graph()
    graph.add_node("task", node_id="d", parameters={"quality": 40, "tuning": 0})
    baseline = execution_signatures(graph, registry)
    graph.edges = [edge for edge in graph.edges if edge.target_node != "b"]
    graph.connect("d", "out", "b", "in")
    changed = execution_signatures(graph, registry)
    assert changed["a"] == baseline["a"]
    assert changed["d"] == baseline["d"]
    assert changed["b"] != baseline["b"]
    assert changed["c"] != baseline["c"]
