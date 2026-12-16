from __future__ import annotations

import threading
import time

import pytest

from frame2x.core.data import VideoData
from frame2x.core.executor import (
    ExecutionContext,
    ExecutionError,
    NodeCancelled,
    NodeExecutor,
)
from frame2x.core.graph import Edge, GraphError, WorkflowGraph
from frame2x.core.registry import VIDEO, NodeDefinition, NodeRegistry, ParamDef, PortDef
from frame2x.core.scheduler import NodeState, Scheduler, SchedulerHooks


class RecordingExecutor(NodeExecutor):
    def __init__(self, timeline, lock):
        self.timeline = timeline
        self.lock = lock
        self.gpu = False

    def run(self, node, parameters, inputs, ctx: ExecutionContext) -> dict:
        delay = float(parameters.get("delay", 0.0))
        with self.lock:
            self.timeline.append(("start", node.id))
        deadline = time.monotonic() + delay
        while time.monotonic() < deadline:
            if ctx.cancelled:
                raise NodeCancelled()
            time.sleep(0.01)
        if parameters.get("fail"):
            raise ExecutionError("boom")
        ctx.progress(1.0)
        with self.lock:
            self.timeline.append(("end", node.id))
        return {"out": node.id}


def build_registry(timeline, lock) -> NodeRegistry:
    registry = NodeRegistry()

    class Exec(RecordingExecutor):
        def __init__(self):
            super().__init__(timeline, lock)

    registry.register(
        NodeDefinition(
            type="task",
            label="Task",
            inputs=(PortDef("in", "In", VIDEO, optional=True),),
            outputs=(PortDef("out", "Out", VIDEO),),
            params=(
                ParamDef("delay", "Delay", "float", 0.0),
                ParamDef("fail", "Fail", "bool", False),
            ),
            executor=Exec,
        )
    )
    return registry


def make_graph(ids, edges):
    graph = WorkflowGraph()
    for node_id in ids:
        node = graph.add_node("task", node_id=node_id)
        node.parameters = {}
    for source, target in edges:
        graph.connect(source, "out", target, "in")
    return graph


def test_linear_execution_and_outputs(tmp_path):
    timeline, lock = [], threading.Lock()
    registry = build_registry(timeline, lock)
    graph = make_graph(["a", "b", "c"], [("a", "b"), ("b", "c")])
    states = []
    hooks = SchedulerHooks(node_state=lambda n, s, m: states.append((n, s)))
    report = Scheduler(registry=registry, workspace=tmp_path, hooks=hooks).run(graph)
    assert report.state == "succeeded"
    assert [entry for entry in timeline if entry[0] == "start"] == [
        ("start", "a"),
        ("start", "b"),
        ("start", "c"),
    ]
    assert report.records["c"].state == NodeState.SUCCEEDED
    assert report.outputs["a"] == {"out": "a"}
    assert ("a", "succeeded") in states


def test_failure_blocks_downstream_but_not_independent_branch(tmp_path):
    timeline, lock = [], threading.Lock()
    registry = build_registry(timeline, lock)
    graph = make_graph(
        ["a", "b", "c", "d"],
        [("a", "b"), ("b", "c")],
    )
    graph.nodes["a"].parameters = {"fail": True}
    report = Scheduler(registry=registry, workspace=tmp_path, max_workers=2).run(graph)
    assert report.state == "failed"
    assert report.records["a"].state == NodeState.FAILED
    assert report.records["b"].state == NodeState.BLOCKED
    assert report.records["c"].state == NodeState.BLOCKED
    assert report.records["d"].state == NodeState.SUCCEEDED
    assert "b" not in report.outputs
    assert "d" in report.outputs


def test_cancel_running_node(tmp_path):
    timeline, lock = [], threading.Lock()
    registry = build_registry(timeline, lock)
    graph = make_graph(["a", "b"], [("a", "b")])
    graph.nodes["a"].parameters = {"delay": 5.0}
    states = []
    scheduler = Scheduler(
        registry=registry,
        workspace=tmp_path,
        hooks=SchedulerHooks(
            node_state=lambda n, s, m: states.append((n, s))
        ),
    )
    result = {}

    def run():
        result["report"] = scheduler.run(graph)

    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(0.3)
    scheduler.cancel()
    thread.join(timeout=5)
    assert not thread.is_alive()
    report = result["report"]
    assert report.state == "cancelled"
    assert report.records["a"].state == NodeState.CANCELLED
    assert report.records["b"].state == NodeState.CANCELLED
    assert ("a", "cancelling") in states


def test_skip_marks_node_and_blocks_dependents(tmp_path):
    timeline, lock = [], threading.Lock()
    registry = build_registry(timeline, lock)
    graph = make_graph(["a", "b", "c"], [("a", "b")])
    report = Scheduler(registry=registry, workspace=tmp_path).run(
        graph, skip={"a"}
    )
    assert report.records["a"].state == NodeState.SKIPPED
    assert report.records["b"].state == NodeState.BLOCKED
    assert report.records["c"].state == NodeState.SUCCEEDED
    assert report.state == "failed"


def test_cancel_cleans_fresh_partial_work_directory(tmp_path):
    class Writer(NodeExecutor):
        def run(self, node, parameters, inputs, ctx):
            (ctx.work_dir / "partial.bin").write_bytes(b"partial")
            while not ctx.cancelled:
                time.sleep(0.01)
            raise NodeCancelled()

    registry = NodeRegistry()
    registry.register(
        NodeDefinition(
            type="writer",
            label="Writer",
            outputs=(PortDef("out", "Out", VIDEO),),
            executor=Writer,
        )
    )
    graph = WorkflowGraph()
    graph.add_node("writer", node_id="writer")
    scheduler = Scheduler(registry=registry, workspace=tmp_path)
    result = {}

    def run():
        result["report"] = scheduler.run(graph)

    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(0.2)
    scheduler.cancel()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert result["report"].records["writer"].state == NodeState.CANCELLED
    assert not (result["report"].run_dir / "writer" / "partial.bin").exists()


def test_invalid_graph_raises_before_starting(tmp_path):
    registry = build_registry([], threading.Lock())
    graph = WorkflowGraph()
    graph.add_node("missing")
    with pytest.raises(GraphError):
        Scheduler(registry=registry, workspace=tmp_path).run(graph)


def test_dangling_edge_is_rejected(tmp_path):
    registry = build_registry([], threading.Lock())
    graph = WorkflowGraph()
    node = graph.add_node("task")
    graph.edges.append(Edge(node.id, "out", "ghost", "in"))
    with pytest.raises(GraphError):
        Scheduler(registry=registry, workspace=tmp_path).run(graph)


def test_scheduler_rejects_a_second_concurrent_run(tmp_path):
    registry = build_registry([], threading.Lock())
    graph = make_graph(["a"], [])
    scheduler = Scheduler(registry=registry, workspace=tmp_path)
    scheduler._active = True
    with pytest.raises(GraphError, match="已在运行"):
        scheduler.run(graph)
    scheduler._active = False


def test_scheduler_ignores_disabled_edges(tmp_path):
    calls: list[str] = []

    class Exec(NodeExecutor):
        def run(self, node, parameters, inputs, ctx):
            calls.append(node.id)
            target = ctx.work_dir / "out.bin"
            target.write_bytes(b"x")
            return {"out": VideoData(path=target)}

    registry = NodeRegistry()
    registry.register(
        NodeDefinition(
            type="edge-task",
            label="Task",
            inputs=(PortDef("in", "In", VIDEO, optional=True),),
            outputs=(PortDef("out", "Out", VIDEO),),
            executor=Exec,
        )
    )
    graph = WorkflowGraph()
    graph.add_node("edge-task", node_id="a")
    graph.add_node("edge-task", node_id="b")
    graph.edges.append(Edge("a", "out", "b", "in", enabled=False))

    report = Scheduler(registry=registry, workspace=tmp_path).run(graph, targets=["b"])

    assert report.state == "succeeded"
    assert calls == ["b"]


def test_scheduler_publishes_preview_streams_and_immediate_outputs(tmp_path):
    from frame2x.core.executor import PreviewStream

    streams: list[PreviewStream] = []
    outputs: list[tuple[str, dict]] = []
    events: list[str] = []
    lock = threading.Lock()

    class PreviewWriter(NodeExecutor):
        def run(self, node, parameters, inputs, ctx):
            directory = ctx.fresh_dir("out")
            ctx.preview_stream(
                "images",
                directory,
                expected_count=2,
                stage="working",
                fps=12.0,
            )
            return {"out": f"{node.id}-done"}

    registry = NodeRegistry()
    registry.register(
        NodeDefinition(
            type="preview-writer",
            label="Preview writer",
            outputs=(PortDef("out", "Out", VIDEO),),
            executor=PreviewWriter,
        )
    )
    graph = WorkflowGraph()
    graph.add_node("preview-writer", node_id="writer")

    def on_preview(stream):
        with lock:
            streams.append(stream)
            events.append("preview")

    def on_output(node_id, values):
        with lock:
            outputs.append((node_id, values))
            events.append("output")

    hooks = SchedulerHooks(
        preview=on_preview,
        output=on_output,
        node_state=lambda node_id, state, _message: events.append(
            f"state:{node_id}:{state}"
        ),
    )
    report = Scheduler(
        registry=registry, workspace=tmp_path, hooks=hooks
    ).run(graph)

    assert report.state == "succeeded"
    assert report.outputs == {"writer": {"out": "writer-done"}}
    assert len(streams) == 1
    stream = streams[0]
    assert stream.node_id == "writer"
    assert stream.kind == "images"
    assert stream.expected_count == 2
    assert stream.stage == "working"
    assert stream.fps == 12.0
    assert stream.operation_id
    assert outputs == [("writer", {"out": "writer-done"})]
    assert events.index("preview") < events.index("output")
    assert events.index("output") < events.index("state:writer:succeeded")
    assert isinstance(report.outputs, dict)
    assert "preview" not in report.outputs["writer"]

    # A cache hit publishes the finished output immediately, but never a
    # stale in-progress stream from a previous execution.
    streams.clear()
    outputs.clear()
    events.clear()
    second = Scheduler(registry=registry, workspace=tmp_path, hooks=hooks).run(graph)
    assert second.state == "succeeded"
    assert second.records["writer"].state == NodeState.CACHED
    assert streams == []
    assert outputs == [("writer", {"out": "writer-done"})]
    assert events.index("output") < events.index("state:writer:cached")


def test_preview_callback_failure_cannot_fail_a_node(tmp_path):
    class PreviewWriter(NodeExecutor):
        def run(self, node, parameters, inputs, ctx):
            ctx.preview_stream("frames", ctx.work_dir)
            return {"out": "ok"}

    registry = NodeRegistry()
    registry.register(
        NodeDefinition(
            type="preview-failure",
            label="Preview failure",
            outputs=(PortDef("out", "Out", VIDEO),),
            executor=PreviewWriter,
        )
    )
    graph = WorkflowGraph()
    graph.add_node("preview-failure", node_id="writer")

    def broken_preview(_stream):
        raise RuntimeError("preview consumer crashed")

    report = Scheduler(
        registry=registry,
        workspace=tmp_path,
        hooks=SchedulerHooks(preview=broken_preview),
    ).run(graph)

    assert report.state == "succeeded"
    assert report.records["writer"].state == NodeState.SUCCEEDED
    assert report.outputs["writer"] == {"out": "ok"}
