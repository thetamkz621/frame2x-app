"""Execution history storage and scheduler integration."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from frame2x.core.data import AudioData, FrameSequence, VideoData
from frame2x.core.executor import ExecutionContext, ExecutionError, NodeExecutor
from frame2x.core.graph import WorkflowGraph, new_workflow_id
from frame2x.core.history import (
    AVAILABLE,
    DELETED,
    MISSING,
    RELEASED,
    ArtifactInUseError,
    ArtifactRecord,
    ExecutionRecord,
    HistoryStore,
    RunHistory,
    artifact_for_output,
)
from frame2x.core.registry import (
    VIDEO,
    NodeDefinition,
    NodeRegistry,
    PortDef,
    ResourceSpec,
)
from frame2x.core.run_log import RunLogWriter, format_run_log
from frame2x.core.scheduler import NodeState, Scheduler


def make_artifact(path: Path, *, status: str = AVAILABLE, is_dir: bool = False) -> ArtifactRecord:
    path.parent.mkdir(parents=True, exist_ok=True)
    if is_dir:
        path.mkdir(exist_ok=True)
        size = 0
        mtime = path.stat().st_mtime_ns
    else:
        path.write_bytes(b"payload")
        stat = path.stat()
        size = stat.st_size
        mtime = stat.st_mtime_ns
    return ArtifactRecord(
        id=f"run:{path.name}",
        node_id="node",
        port="out",
        type="frame_sequence" if is_dir else "video",
        path=path,
        lifetime="temporary",
        status=status,
        size=size,
        mtime_ns=mtime,
        is_dir=is_dir,
    )


def make_run(run_id: str, artifact: ArtifactRecord, *, state: str = "succeeded") -> RunHistory:
    return RunHistory(
        run_id=run_id,
        state=state,
        started_at=100.0,
        ended_at=101.0,
        records=[
            ExecutionRecord(
                node_id="node",
                node_type="demo",
                label="Demo",
                state=state,
                parameters={"quality": 10},
                inputs={"in": {"node_id": "up", "port": "out"}},
                artifacts=[artifact],
            )
        ],
    )


def test_version_1_history_still_loads():
    loaded = RunHistory.from_dict(
        {
            "format": "frame2x.history",
            "version": 1,
            "run_id": "legacy",
            "state": "succeeded",
            "started_at": 1.0,
            "ended_at": 2.0,
            "records": [
                {
                    "node_id": "n",
                    "node_type": "task",
                    "label": "Task",
                    "state": "succeeded",
                }
            ],
        }
    )

    assert loaded is not None
    assert loaded.workflow_id == ""
    assert loaded.graph_digest == ""
    assert loaded.records[0].definition_version == 1
    assert loaded.records[0].variant == ""


def test_round_trip_and_filesystem_status(tmp_path):
    store = HistoryStore(tmp_path)
    path = tmp_path / "out.bin"
    history = make_run("r1", make_artifact(path))
    saved = store.save(history)
    assert saved.is_file()

    loaded = store.load("r1")
    assert loaded is not None
    assert loaded.records[0].parameters == {"quality": 10}
    assert loaded.records[0].inputs["in"]["node_id"] == "up"
    assert loaded.records[0].artifacts[0].status == AVAILABLE

    path.unlink()
    missing = store.load("r1")
    assert missing is not None
    assert missing.records[0].artifacts[0].status == MISSING


def test_explicit_release_and_delete_survive_missing_files(tmp_path):
    store = HistoryStore(tmp_path)
    for status in (RELEASED, DELETED):
        path = tmp_path / f"{status}.bin"
        artifact = make_artifact(path, status=status)
        path.unlink()
        store.save(make_run(f"run-{status}", artifact))
        loaded = store.load(f"run-{status}")
        assert loaded is not None
        assert loaded.records[0].artifacts[0].status == status


def test_modified_file_is_detected(tmp_path):
    store = HistoryStore(tmp_path)
    path = tmp_path / "out.bin"
    store.save(make_run("r1", make_artifact(path)))
    path.write_bytes(b"new content")
    loaded = store.load("r1")
    assert loaded is not None
    assert loaded.records[0].artifacts[0].status == MISSING


def test_new_run_marks_old_path_released(tmp_path):
    store = HistoryStore(tmp_path)
    path = tmp_path / "outputs" / "encoded.mp4"
    store.save(make_run("r1", make_artifact(path)))
    store.save(make_run("r2", make_artifact(path)))

    old = store.load("r1")
    new = store.load("r2")
    assert old is not None and new is not None
    assert old.records[0].artifacts[0].status == RELEASED
    assert old.records[0].artifacts[0].reason == "overwritten"
    assert new.records[0].artifacts[0].status == AVAILABLE


def test_cache_paths_are_not_marked_overwritten(tmp_path):
    store = HistoryStore(tmp_path)
    cached = tmp_path / "cache" / "key" / "products" / "out.bin"
    artifact = make_artifact(cached)
    store.save(make_run("r1", artifact))
    store.save(make_run("r2", artifact))
    runs = {run.run_id: run for run in store.load_all()}
    assert runs["r1"].records[0].artifacts[0].status == AVAILABLE
    assert runs["r2"].records[0].artifacts[0].status == AVAILABLE


def test_prune_keeps_the_newest_runs(tmp_path):
    store = HistoryStore(tmp_path, max_runs=2)
    for index in range(3):
        path = tmp_path / f"out{index}.bin"
        store.save(make_run(f"r{index}", make_artifact(path)))
    runs = store.load_all()
    assert [run.run_id for run in runs] == ["r2", "r1"]


def test_invalid_payload_is_ignored(tmp_path):
    store = HistoryStore(tmp_path)
    store.root.mkdir(parents=True)
    (store.root / "bad.json").write_text(json.dumps({"format": "other"}), encoding="utf-8")
    assert store.load("bad") is None
    assert store.load_all() == []


def test_artifact_for_typed_outputs(tmp_path):
    video_path = tmp_path / "video.mp4"
    video_path.write_bytes(b"video")
    audio_path = tmp_path / "audio.m4a"
    audio_path.write_bytes(b"audio")
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    definition = NodeDefinition(
        type="demo",
        label="Demo",
        lifetime="persistent",
    )
    video = artifact_for_output("run", "n", "video", definition, VideoData(video_path))
    audio = artifact_for_output("run", "n", "audio", definition, AudioData(audio_path))
    frames = artifact_for_output(
        "run",
        "n",
        "frames",
        definition,
        FrameSequence(directory=frames_dir, fps=12.0, width=8, height=8, frame_count=0),
    )
    assert video is not None and video.type == "video" and not video.is_dir
    assert audio is not None and audio.type == "audio"
    assert frames is not None and frames.type == "frame_sequence" and frames.is_dir
    assert video.lifetime == "persistent"


class FileExecutor(NodeExecutor):
    def __init__(self, calls, fail=False):
        self.calls = calls
        self.fail = fail

    def run(self, node, parameters, inputs, ctx: ExecutionContext) -> dict:
        if self.fail:
            raise ExecutionError("boom")
        target = ctx.work_dir / "out.bin"
        target.write_bytes(b"result")
        self.calls.append(node.id)
        return {"out": VideoData(path=target)}


def build_registry(calls, fail=False) -> NodeRegistry:
    registry = NodeRegistry()

    class Exec(FileExecutor):
        def __init__(self):
            super().__init__(calls, fail)

    definition = NodeDefinition(
        type="task",
        label="Task",
        inputs=(PortDef("in", "In", VIDEO, optional=True),),
        outputs=(PortDef("out", "Out", VIDEO),),
        executor=Exec,
        lifetime="temporary",
        resources=ResourceSpec(gpu_slots=1),
    )
    registry.register(definition)
    registry.register(replace(definition, version=2))
    return registry


def test_scheduler_writes_records_with_provenance_and_cache_paths(tmp_path):
    calls: list[str] = []
    registry = build_registry(calls)
    graph = WorkflowGraph()
    first_node = graph.add_node("task", node_id="a")
    first_node.definition_version = 2
    first_node.variant = "preview"
    graph.add_node("task", node_id="b")
    graph.connect("a", "out", "b", "in")

    report = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert report.history_path is not None
    store = HistoryStore(tmp_path)
    first = store.load(report.run_id)
    assert first is not None
    assert first.workflow_id == graph.workflow_id
    assert first.graph_digest == graph.digest()
    assert [record.state for record in first.records] == ["succeeded", "succeeded"]
    upstream = next(record for record in first.records if record.node_id == "a")
    assert upstream.definition_version == 2
    assert upstream.variant == "preview"
    assert upstream.execution_id == f"{report.run_id}:a"
    assert report.records["a"].execution_signature
    assert upstream.requested_resources["gpu_slots"] == 1
    assert upstream.actual_resources["gpu_slots"] == 1
    assert upstream.chunk is None
    assert first.workflow_snapshot is not None
    assert first.workflow_snapshot["workflow_id"] == graph.workflow_id
    assert first.execution_snapshot is not None
    assert {node["id"] for node in first.execution_snapshot["nodes"]} == {"a", "b"}
    assert upstream.outputs["out"]["value"]["$type"] == "VideoData"
    assert upstream.outputs["out"]["artifact_id"] == upstream.artifacts[0].id
    downstream = next(record for record in first.records if record.node_id == "b")
    assert downstream.inputs["in"]["node_id"] == "a"
    assert downstream.inputs["in"]["artifact_id"].startswith(report.run_id)
    assert all(record.artifacts for record in first.records)
    assert all(record.cache_key for record in first.records)
    log_entries = store.load_log(report.run_id)
    assert log_entries
    assert log_entries[0].label == "运行"
    assert log_entries[-1].message.startswith("运行结束: succeeded")
    assert format_run_log(log_entries).startswith("[")

    calls.clear()
    second = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert second.history_path is not None
    cached = store.load(second.run_id)
    assert cached is not None
    assert all(record.cached for record in cached.records)
    assert [record.cache_key for record in cached.records] == [
        record.cache_key for record in first.records
    ]
    assert all(record.artifacts[0].status == AVAILABLE for record in cached.records)

    restored = WorkflowGraph.from_dict(first.workflow_snapshot)
    restored.workflow_id = new_workflow_id()
    calls.clear()
    replayed = Scheduler(registry=registry, workspace=tmp_path).run(restored)
    assert replayed.records["a"].state is NodeState.CACHED
    assert replayed.records["b"].state is NodeState.CACHED
    assert calls == []


def test_scheduler_records_failure_and_can_disable_history(tmp_path):
    calls: list[str] = []
    registry = build_registry(calls, fail=True)
    graph = WorkflowGraph()
    graph.add_node("task", node_id="a")
    report = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert report.state == "failed"
    assert report.history_path is not None
    loaded = HistoryStore(tmp_path).load(report.run_id)
    assert loaded is not None
    assert loaded.state == "failed"
    assert loaded.records[0].state == NodeState.FAILED.value
    assert loaded.records[0].artifacts == []

    disabled = Scheduler(
        registry=registry, workspace=tmp_path / "disabled", record_history=False
    ).run(graph)
    assert disabled.history_path is None
    assert not (tmp_path / "disabled" / "history").exists()


def test_cancelled_run_is_recorded(tmp_path):
    calls: list[str] = []
    registry = build_registry(calls)
    graph = WorkflowGraph()
    graph.add_node("task", node_id="a")
    scheduler = Scheduler(registry=registry, workspace=tmp_path)
    scheduler.cancel()
    report = scheduler.run(graph)
    assert report.state == "cancelled"
    assert report.history_path is not None
    loaded = HistoryStore(tmp_path).load(report.run_id)
    assert loaded is not None
    assert loaded.state == "cancelled"
    assert loaded.records[0].state == NodeState.CANCELLED.value
    assert loaded.records[0].artifacts == []


def test_unwritable_history_does_not_fail_the_run(tmp_path):
    calls: list[str] = []
    registry = build_registry(calls)
    graph = WorkflowGraph()
    graph.add_node("task", node_id="a")
    (tmp_path / "history").write_text("not a directory", encoding="utf-8")

    report = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert report.state == "succeeded"
    assert report.history_path is None


def test_scheduler_keeps_only_recent_run_directories(tmp_path):
    calls: list[str] = []
    registry = build_registry(calls)
    graph = WorkflowGraph()
    graph.add_node("task", node_id="a")

    reports = [
        Scheduler(registry=registry, workspace=tmp_path, use_cache=False).run(graph)
        for _ in range(3)
    ]
    directories = sorted(path.name for path in (tmp_path / "runs").iterdir())
    assert len(directories) == 2
    assert reports[0].run_id not in directories

    store = HistoryStore(tmp_path)
    oldest = store.load(reports[0].run_id)
    assert oldest is not None
    assert oldest.records[0].artifacts[0].status == RELEASED
    assert oldest.records[0].artifacts[0].reason == "run-cleanup"


def test_mark_stale_running_history(tmp_path):
    store = HistoryStore(tmp_path)
    path = tmp_path / "out.bin"
    history = make_run("running-run", make_artifact(path), state="running")
    store.save(history, final=False)

    assert store.mark_stale_running() == 1

    loaded = store.load("running-run")
    assert loaded is not None
    assert loaded.state == "interrupted"
    assert loaded.error == "上次运行未正常结束"
    assert loaded.records[0].state == "running"
    assert loaded.records[0].artifacts[0].status == AVAILABLE


def test_scheduler_writes_running_history_before_final_save(tmp_path, monkeypatch):
    calls: list[str] = []
    registry = build_registry(calls)
    graph = WorkflowGraph()
    graph.add_node("task", node_id="a")
    states: list[tuple[str, bool]] = []
    original_save = HistoryStore.save

    def capture_save(self, history, *, final=True):
        states.append((history.state, final))
        return original_save(self, history, final=final)

    monkeypatch.setattr(HistoryStore, "save", capture_save)
    report = Scheduler(registry=registry, workspace=tmp_path).run(graph)

    assert ("running", False) in states
    assert states[-1][0] == "succeeded"
    assert states[-1][1] is True
    loaded = HistoryStore(tmp_path).load(report.run_id)
    assert loaded is not None and loaded.state == "succeeded"


def test_history_round_trips_resource_and_chunk_metadata(tmp_path):
    record = ExecutionRecord(
        node_id="node",
        node_type="chunked",
        label="Chunked",
        state="succeeded",
        requested_resources={"gpu_slots": 1, "gpu_device": "0"},
        actual_resources={"gpu_slots": 1, "gpu_device": "0"},
        chunk={"index": 1, "start_frame": 100, "end_frame": 200, "overlap": 1},
    )
    history = RunHistory(
        run_id="chunked-run",
        state="succeeded",
        started_at=1.0,
        ended_at=2.0,
        records=[record],
    )
    store = HistoryStore(tmp_path)
    store.save(history)

    loaded = store.load("chunked-run")

    assert loaded is not None
    assert loaded.records[0].requested_resources == {
        "gpu_slots": 1,
        "gpu_device": "0",
    }
    assert loaded.records[0].actual_resources == {
        "gpu_slots": 1,
        "gpu_device": "0",
    }
    assert loaded.records[0].chunk == {
        "index": 1,
        "start_frame": 100,
        "end_frame": 200,
        "overlap": 1,
    }


def test_run_log_sidecar_is_pruned_with_history(tmp_path):
    store = HistoryStore(tmp_path, max_runs=1)
    for run_id in ("first", "second"):
        path = tmp_path / f"{run_id}.bin"
        make_artifact(path)
        store.save(make_run(run_id, make_artifact(path)))
        writer = RunLogWriter(
            store.log_path(run_id),
            run_id,
            started_at=1.0,
        )
        writer.write("node", "节点", "日志正文")
        writer.finish("succeeded")
    assert not store.log_path("first").exists()
    entries = store.load_log("second")
    assert [entry.message for entry in entries] == ["日志正文", "运行结束: succeeded"]


def test_history_v3_resources_migrate_to_requested_and_actual(tmp_path):
    payload = {
        "format": "frame2x.history",
        "version": 3,
        "run_id": "v3",
        "state": "succeeded",
        "started_at": 1.0,
        "ended_at": 2.0,
        "records": [
            {
                "node_id": "n",
                "node_type": "gpu",
                "label": "GPU",
                "state": "succeeded",
                "resources": {"gpu_slots": 1},
            }
        ],
    }
    path = tmp_path / "history" / "v3.json"
    path.parent.mkdir()
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = HistoryStore(tmp_path).load("v3")

    assert loaded is not None
    assert loaded.records[0].requested_resources == {"gpu_slots": 1}
    assert loaded.records[0].actual_resources == {}


def test_version_5_history_migration_adds_snapshots_and_outputs():
    loaded = RunHistory.from_dict(
        {
            "format": "frame2x.history",
            "version": 5,
            "run_id": "legacy-v5",
            "state": "succeeded",
            "started_at": 1.0,
            "ended_at": 2.0,
            "records": [
                {
                    "node_id": "node-a",
                    "node_type": "task",
                    "label": "Task",
                    "state": "succeeded",
                }
            ],
        }
    )
    assert loaded is not None
    assert loaded.workflow_snapshot is None
    assert loaded.execution_snapshot is None
    assert loaded.records[0].outputs == {}


def test_version_4_history_migration_adds_execution_id():
    loaded = RunHistory.from_dict(
        {
            "format": "frame2x.history",
            "version": 4,
            "run_id": "legacy-v4",
            "state": "succeeded",
            "started_at": 1.0,
            "ended_at": 2.0,
            "records": [
                {
                    "node_id": "node-a",
                    "node_type": "task",
                    "label": "Task",
                    "state": "succeeded",
                }
            ],
        }
    )
    assert loaded is not None
    assert loaded.records[0].execution_id == "legacy-v4:node-a"


def test_legacy_tool_versions_are_ignored():
    loaded = RunHistory.from_dict(
        {
            "format": "frame2x.history",
            "version": 6,
            "run_id": "legacy-tool-versions",
            "state": "succeeded",
            "started_at": 1.0,
            "ended_at": 2.0,
            "records": [
                {
                    "node_id": "node-a",
                    "node_type": "task",
                    "label": "Task",
                    "state": "succeeded",
                    "tool_versions": {"ffmpeg": "ffmpeg version 7.0"},
                }
            ],
        }
    )

    assert loaded is not None
    assert "tool_versions" not in loaded.records[0].to_dict()


def test_delete_artifact_removes_file_and_marks_history(tmp_path):
    store = HistoryStore(tmp_path)
    path = tmp_path / "outputs" / "result.bin"
    artifact = make_artifact(path)
    store.save(make_run("r1", artifact))

    assert store.delete_artifact("r1", artifact.id)
    assert not path.exists()
    loaded = store.load("r1")
    assert loaded is not None
    assert loaded.records[0].artifacts[0].status == DELETED
    assert loaded.records[0].artifacts[0].reason == "user-delete"


def test_delete_artifact_rejects_a_shared_cache_reference(tmp_path):
    store = HistoryStore(tmp_path)
    path = tmp_path / "cache" / "key" / "products" / "out.bin"
    first = make_artifact(path)
    second = make_artifact(path)
    store.save(make_run("r1", first))
    store.save(make_run("r2", second))

    with pytest.raises(ArtifactInUseError):
        store.delete_artifact("r1", first.id)
    assert path.exists()


def test_delete_runs_removes_records_and_logs_but_keeps_artifacts(tmp_path):
    store = HistoryStore(tmp_path)
    path = tmp_path / "outputs" / "kept.bin"
    store.save(make_run("r1", make_artifact(path)))
    store.log_path("r1").write_text('{"message":"kept"}\n', encoding="utf-8")

    result = store.delete_runs(["r1"])

    assert result.deleted == 1
    assert not (store.root / "r1.json").exists()
    assert not store.log_path("r1").exists()
    assert path.exists()


def test_delete_runs_keeps_requested_ids(tmp_path):
    store = HistoryStore(tmp_path)
    store.save(make_run("r1", make_artifact(tmp_path / "outputs" / "kept.bin")))

    result = store.delete_runs(["r1"], keep_run_ids={"r1"})

    assert result.deleted == 0
    assert result.kept == 1
    assert store.load("r1") is not None


def test_clear_history_preserves_pinned_runs(tmp_path):
    store = HistoryStore(tmp_path)
    store.save(make_run("r1", make_artifact(tmp_path / "outputs" / "one.bin")))
    store.save(make_run("r2", make_artifact(tmp_path / "outputs" / "two.bin")))

    result = store.clear(keep_run_ids={"r2"})

    assert result.deleted == 1
    assert result.kept == 1
    assert store.load("r1") is None
    assert store.load("r2") is not None
