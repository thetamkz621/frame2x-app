from __future__ import annotations

from frame2x.core.edit_history import EditHistoryStore
from frame2x.core.graph import WorkflowGraph


def snapshot(graph: WorkflowGraph) -> dict:
    return {"path": [], "instance_path": [], "graph": graph.to_dict()}


def test_edit_history_records_changes_and_coalesces_merge_keys(tmp_path):
    store = EditHistoryStore(tmp_path)
    before_graph = WorkflowGraph()
    before = snapshot(before_graph)
    before_graph.add_node("rife", node_id="rife")
    first = snapshot(before_graph)
    before_graph.nodes["rife"].parameters["multiplier"] = "4"
    second = snapshot(before_graph)
    before_graph.nodes["rife"].parameters["multiplier"] = "2"
    third = snapshot(before_graph)

    event = store.record(
        workflow_id=before_graph.workflow_id,
        kind="edit",
        action="修改参数",
        before=before,
        after=first,
        merge_key="rife:multiplier",
        timestamp=10.0,
    )
    assert event.changed_nodes == ["rife"]

    store.record(
        workflow_id=before_graph.workflow_id,
        kind="edit",
        action="修改参数",
        before=first,
        after=second,
        merge_key="rife:multiplier",
        timestamp=10.5,
    )
    merged = store.record(
        workflow_id=before_graph.workflow_id,
        kind="edit",
        action="修改参数",
        before=second,
        after=third,
        merge_key="rife:multiplier",
        timestamp=11.0,
    )
    events = store.load(before_graph.workflow_id)
    assert len(events) == 1
    assert events[0].event_id == event.event_id
    assert merged.after["nodes"] == 1


def test_edit_history_keeps_undo_and_redo_as_separate_events(tmp_path):
    store = EditHistoryStore(tmp_path)
    graph = WorkflowGraph()
    before = snapshot(graph)
    graph.add_node("rife", node_id="rife")
    after = snapshot(graph)
    event = store.record(
        workflow_id=graph.workflow_id,
        kind="edit",
        action="添加节点",
        before=before,
        after=after,
        timestamp=20.0,
    )
    store.record(
        workflow_id=graph.workflow_id,
        kind="undo",
        action="添加节点",
        before=after,
        after=before,
        timestamp=21.0,
    )
    store.record(
        workflow_id=graph.workflow_id,
        kind="redo",
        action="添加节点",
        before=before,
        after=after,
        timestamp=22.0,
    )
    events = store.load_all()
    assert [item.kind for item in events] == ["edit", "undo", "redo"]
    assert events[0].event_id == event.event_id
