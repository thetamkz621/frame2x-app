"""Failure markers stored with cache entries and their effect on reuse."""

from __future__ import annotations

import json
import shutil

from frame2x.core.cache import OutputCache
from frame2x.core.data import VideoData
from frame2x.core.executor import ExecutionContext, ExecutionError, NodeExecutor
from frame2x.core.failures import migrate_legacy_failures
from frame2x.core.graph import WorkflowGraph
from frame2x.core.registry import VIDEO, NodeDefinition, NodeRegistry, PortDef
from frame2x.core.scheduler import NodeState, Scheduler


def make_manifest(workspace, key="key"):
    directory = workspace / "cache" / key
    directory.mkdir(parents=True)
    (directory / "manifest.json").write_text("{}", encoding="utf-8")
    return directory


def test_failure_marker_round_trip_and_clear(tmp_path):
    cache = OutputCache(tmp_path)
    assert not cache.mark_failed("missing", "node", "Node", "boom")
    assert cache.failure("missing") is None

    directory = make_manifest(tmp_path)
    assert cache.mark_failed("key", "node", "Node", "boom", run_id="run")
    failure = cache.failure("key")
    assert failure is not None
    assert failure.node_id == "node"
    assert failure.label == "Node"
    assert failure.reason == "boom"
    assert failure.run_id == "run"
    assert cache.failed_count() == 1

    assert cache.clear_failed("key") is True
    assert cache.failure("key") is None
    assert cache.clear_failed("key") is False
    assert directory.is_dir()


def test_failure_markers_disappear_with_their_cache_entry(tmp_path):
    cache = OutputCache(tmp_path)
    make_manifest(tmp_path, "live")
    make_manifest(tmp_path, "other")
    cache.mark_failed("live", "a", "A", "boom")
    cache.mark_failed("other", "b", "B", "boom")
    assert cache.failed_count() == 2

    shutil.rmtree(tmp_path / "cache" / "live")
    assert cache.failed_count() == 1
    assert set(cache.failed_entries()) == {"other"}

    assert cache.clear_all_failed() == 1
    assert cache.failed_count() == 0


def test_migrate_legacy_failures_keeps_only_live_entries(tmp_path):
    make_manifest(tmp_path, "live")
    path = tmp_path / "state" / "failures.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "format": "frame2x.failures",
                "version": 1,
                "entries": {
                    "live": {
                        "node_id": "node-a",
                        "label": "A",
                        "reason": "boom",
                        "created_at": 1.0,
                    },
                    "dead": {
                        "node_id": "node-b",
                        "label": "B",
                        "reason": "boom",
                        "created_at": 2.0,
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    assert migrate_legacy_failures(tmp_path) == 1
    cache = OutputCache(tmp_path)
    assert set(cache.failed_entries()) == {"live"}
    assert cache.failure("live").node_id == "node-a"
    assert not path.exists()


def test_migrate_legacy_failures_ignores_foreign_or_corrupt_files(tmp_path):
    path = tmp_path / "state" / "failures.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"format": "other", "version": 1, "entries": {}}),
        encoding="utf-8",
    )
    assert migrate_legacy_failures(tmp_path) == 0
    assert path.exists()

    path.write_text("not json", encoding="utf-8")
    assert migrate_legacy_failures(tmp_path) == 0
    assert path.exists()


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
    assert OutputCache(tmp_path).failed_count() == 1

    # A normal run must not fall back to the older successful manifest.
    blocked = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert blocked.state == "failed"
    assert FlakyExecutor.calls == 3
    assert blocked.records["a"].state is NodeState.FAILED

    # Clearing the failure restores the old output, without re-running.
    assert OutputCache(tmp_path).clear_all_failed() == 1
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
    assert OutputCache(tmp_path).failed_count() == 1

    FlakyExecutor.fail = False
    recovered = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert recovered.state == "succeeded"
    assert recovered.records["a"].state is NodeState.SUCCEEDED
    assert FlakyExecutor.calls == 3
    assert OutputCache(tmp_path).failed_count() == 0

    cached = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert cached.records["a"].state is NodeState.CACHED
    assert FlakyExecutor.calls == 3


def test_failed_cache_write_keeps_the_failure_marker(tmp_path, monkeypatch):
    FlakyExecutor.calls = 0
    FlakyExecutor.fail = False
    registry = build_registry()
    graph = build_graph()
    Scheduler(registry=registry, workspace=tmp_path).run(graph)

    FlakyExecutor.fail = True
    Scheduler(registry=registry, workspace=tmp_path).run(graph, force=["a"])
    assert OutputCache(tmp_path).failed_count() == 1

    def broken_store(*args, **kwargs):
        raise OSError("disk full")

    FlakyExecutor.fail = False
    monkeypatch.setattr(OutputCache, "store", broken_store)
    recovered = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert recovered.state == "succeeded"
    # The old result must not become valid again when the new result was not
    # written to the cache.
    assert OutputCache(tmp_path).failed_count() == 1

    monkeypatch.undo()
    cached = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert cached.state == "succeeded"
    assert OutputCache(tmp_path).failed_count() == 0
