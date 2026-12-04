"""Persistent failure markers and their effect on cache reuse."""

from __future__ import annotations

from frame2x.core.data import VideoData
from frame2x.core.executor import ExecutionContext, ExecutionError, NodeExecutor
from frame2x.core.failures import FailureStore
from frame2x.core.graph import WorkflowGraph
from frame2x.core.registry import VIDEO, NodeDefinition, NodeRegistry, PortDef
from frame2x.core.scheduler import NodeState, Scheduler


def test_failure_store_round_trip_and_clear(tmp_path):
    store = FailureStore(tmp_path)
    assert store.count() == 0
    store.mark("key-a", "node-a", "A", "boom")
    store.mark("key-b", "node-b", "B", "boom")
    assert store.keys() == {"key-a", "key-b"}
    assert store.is_failed("key-a")
    assert store.clear_keys(["key-a"]) == 1
    assert store.keys() == {"key-b"}
    assert store.clear_nodes(["node-b"]) == 1
    assert store.count() == 0

    store.mark("key-c", "node-c", "C")
    assert store.clear_all() == 1
    assert store.count() == 0


def test_failure_store_ignores_foreign_or_corrupt_files(tmp_path):
    path = tmp_path / "state" / "failures.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"format": "other", "version": 1, "entries": {}}', encoding="utf-8")
    assert FailureStore(tmp_path).count() == 0
    path.write_text("not json", encoding="utf-8")
    assert FailureStore(tmp_path).count() == 0


def test_prune_drops_markers_without_a_valid_cache_entry(tmp_path):
    store = FailureStore(tmp_path)
    store.mark("live", "a", "A")
    store.mark("dead", "b", "B")
    store.mark("no-manifest", "c", "C")
    cache = tmp_path / "cache"
    live = cache / "live"
    live.mkdir(parents=True)
    (live / "manifest.json").write_text("{}", encoding="utf-8")
    (cache / "no-manifest").mkdir()
    (cache / "no-manifest" / "products").mkdir()

    assert store.prune() == 2
    assert store.keys() == {"live"}


class FlakyExecutor(NodeExecutor):
    fail = False
    calls = 0

    def run(self, node, parameters, inputs, ctx: ExecutionContext) -> dict:
        type(self).calls += 1
        if type(self).fail:
            raise ExecutionError("boom")
        target = ctx.work_dir / "out.bin"
        target.write_bytes(b"result")
        return {"out": VideoData(path=target)}


def build_registry() -> NodeRegistry:
    registry = NodeRegistry()
    registry.register(
        NodeDefinition(
            type="flaky",
            label="Flaky",
            outputs=(PortDef("out", "Out", VIDEO),),
            executor=FlakyExecutor,
            lifetime="temporary",
        )
    )
    return registry


def build_graph() -> WorkflowGraph:
    graph = WorkflowGraph()
    graph.add_node("flaky", node_id="a")
    return graph


def test_failed_key_blocks_old_cache_until_cleared(tmp_path):
    FlakyExecutor.calls = 0
    FlakyExecutor.fail = False
    registry = build_registry()
    graph = build_graph()

    first = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert first.state == "succeeded"
    assert FlakyExecutor.calls == 1

    FlakyExecutor.fail = True
    failed = Scheduler(registry=registry, workspace=tmp_path).run(graph, force=["a"])
    assert failed.state == "failed"
    assert FlakyExecutor.calls == 2
    assert FailureStore(tmp_path).count() == 1

    # A normal run must not fall back to the older successful manifest.
    blocked = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert blocked.state == "failed"
    assert FlakyExecutor.calls == 3
    assert blocked.records["a"].state is NodeState.FAILED

    # Clearing the failure restores the old output, without re-running.
    assert FailureStore(tmp_path).clear_all() == 1
    restored = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert restored.state == "succeeded"
    assert restored.records["a"].state is NodeState.CACHED
    assert FlakyExecutor.calls == 3


def test_success_clears_the_failure_marker(tmp_path):
    FlakyExecutor.calls = 0
    FlakyExecutor.fail = False
    registry = build_registry()
    graph = build_graph()
    Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert FlakyExecutor.calls == 1

    FlakyExecutor.fail = True
    Scheduler(registry=registry, workspace=tmp_path).run(graph, force=["a"])
    assert FailureStore(tmp_path).count() == 1

    FlakyExecutor.fail = False
    recovered = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert recovered.state == "succeeded"
    assert recovered.records["a"].state is NodeState.SUCCEEDED
    assert FlakyExecutor.calls == 3
    assert FailureStore(tmp_path).count() == 0

    cached = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert cached.records["a"].state is NodeState.CACHED
    assert FlakyExecutor.calls == 3
