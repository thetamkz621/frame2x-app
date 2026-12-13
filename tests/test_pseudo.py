from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from frame2x.core.artifacts import cleanup_old_runs
from frame2x.core.cache import OutputCache, serialize_data_value
from frame2x.core.data import ImageItem, ImageSet, VideoData
from frame2x.core.executor import ExecutionContext, NodeExecutor
from frame2x.core.graph import (
    GROUP_OUTPUT_NODE,
    Edge,
    GroupDefinition,
    GroupEndpoint,
    NodeInstance,
    WorkflowGraph,
)
from frame2x.core.history import ExecutionRecord, RunHistory
from frame2x.core.pseudo import (
    PIN_ACTIVE,
    PIN_MISSING_ARTIFACT,
    PIN_ORPHAN,
    PIN_SESSION,
    PIN_UNVERIFIED,
    PSEUDO_EXTENSION_KEY,
    PSEUDO_NODE_TYPE,
    PSEUDO_PIN_VERSION,
    PseudoError,
    PseudoPinStore,
    PseudoSnapshot,
    pseudo_pin_owners,
)
from frame2x.core.registry import VIDEO, NodeDefinition, NodeRegistry, PortDef
from frame2x.core.scheduler import NodeState, Scheduler


def make_history(tmp_path: Path) -> tuple[RunHistory, Path]:
    source_path = tmp_path / "source.bin"
    source_path.write_bytes(b"history-video")
    graph = WorkflowGraph()
    graph.add_node("rife", node_id="upstream")
    graph.add_node("realcugan", node_id="target")
    graph.edges.append(Edge("upstream", "frames", "target", "frames"))
    payload = serialize_data_value(VideoData(path=source_path))
    run = RunHistory(
        run_id="run-pseudo",
        state="succeeded",
        started_at=1.0,
        ended_at=2.0,
        workflow_id=graph.workflow_id,
        workflow_revision=3,
        graph_digest=graph.digest(),
        workflow_snapshot=graph.to_dict(),
        execution_snapshot=graph.to_dict(),
        records=[
            ExecutionRecord(
                node_id="upstream",
                node_type="rife",
                label="RIFE",
                state="succeeded",
                parameters={"multiplier": "2"},
            ),
            ExecutionRecord(
                node_id="target",
                node_type="realcugan",
                label="Real-CUGAN",
                state="succeeded",
                cache_key="cache-key",
                parameters={"scale": 2},
                inputs={
                    "frames": {
                        "node_id": "upstream",
                        "label": "RIFE",
                        "port": "frames",
                        "type": "frame_sequence",
                    }
                },
                outputs={
                    "video": {
                        "label": "视频",
                        "type": VIDEO,
                        "optional": False,
                        "value": payload,
                        "artifact_id": "run-pseudo:target:video",
                    }
                },
            ),
        ],
    )
    return run, source_path


def make_snapshot(tmp_path: Path) -> PseudoSnapshot:
    run, _source_path = make_history(tmp_path)
    return PseudoSnapshot.from_run(run, "target", workspace=tmp_path)


class DownstreamExecutor(NodeExecutor):
    def __init__(self, calls: list[dict]) -> None:
        self.calls = calls

    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        self.calls.append(inputs)
        target = ctx.work_dir / "out.bin"
        target.write_bytes(b"downstream")
        return {"video": VideoData(path=target)}


def test_pseudo_snapshot_freezes_outputs_and_lineage(tmp_path):
    snapshot = make_snapshot(tmp_path)
    assert [output.port for output in snapshot.outputs] == ["video"]
    assert snapshot.output_values()["video"].path.name == "source.bin"
    lineage = WorkflowGraph.from_dict(snapshot.lineage_graph)
    assert set(lineage.nodes) == {"upstream", "target"}
    assert len(lineage.edges) == 1
    assert {record["node_id"] for record in snapshot.lineage_records} == {
        "upstream",
        "target",
    }
    with pytest.raises(PseudoError, match="工作区"):
        snapshot.validate_available(workspace=tmp_path / "other")


def test_scheduler_replays_pseudo_without_running_lineage(tmp_path):
    snapshot = make_snapshot(tmp_path)
    calls: list[dict] = []
    registry = NodeRegistry()
    registry.register(
        NodeDefinition(
            type="downstream",
            label="Downstream",
            inputs=(PortDef("video", "Video", VIDEO),),
            outputs=(PortDef("video", "Video", VIDEO),),
            executor=type("Exec", (DownstreamExecutor,), {"__init__": lambda self: DownstreamExecutor.__init__(self, calls)}),
        )
    )
    graph = WorkflowGraph()
    pseudo = graph.add_node(PSEUDO_NODE_TYPE, node_id="history")
    pseudo.extensions[PSEUDO_EXTENSION_KEY] = snapshot.to_dict()
    graph.add_node("downstream", node_id="sink")
    graph.connect("history", "video", "sink", "video", registry)

    report = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert report.records["history"].state is NodeState.REPLAYED
    assert report.records["sink"].state is NodeState.SUCCEEDED
    assert calls and calls[0]["video"].path.name == "source.bin"


def test_pseudo_inside_group_replays_as_a_group_source(tmp_path):
    snapshot = make_snapshot(tmp_path)
    calls: list[dict] = []
    registry = NodeRegistry()
    registry.register(
        NodeDefinition(
            type="downstream",
            label="Downstream",
            inputs=(PortDef("video", "Video", VIDEO),),
            outputs=(PortDef("video", "Video", VIDEO),),
            executor=type(
                "Exec",
                (DownstreamExecutor,),
                {"__init__": lambda self: DownstreamExecutor.__init__(self, calls)},
            ),
        )
    )
    graph = WorkflowGraph()
    pseudo = NodeInstance("inside", PSEUDO_NODE_TYPE)
    pseudo.extensions[PSEUDO_EXTENSION_KEY] = snapshot.to_dict()
    graph.groups["g1"] = GroupDefinition(
        id="g1",
        label="History group",
        outputs=(GroupEndpoint("out", "Video"),),
        nodes=(pseudo,),
        edges=(Edge("inside", "video", GROUP_OUTPUT_NODE, "out"),),
    )
    graph.add_node("g1", node_id="group")
    graph.add_node("downstream", node_id="sink")
    graph.connect("group", "out", "sink", "video", registry)

    report = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert report.records["group::inside"].state is NodeState.REPLAYED
    assert report.records["sink"].state is NodeState.SUCCEEDED
    assert calls


def test_missing_pseudo_artifact_fails_without_running_sources(tmp_path):
    run, source_path = make_history(tmp_path)
    snapshot = PseudoSnapshot.from_run(run, "target", workspace=tmp_path)
    source_path.unlink()
    graph = WorkflowGraph()
    node = graph.add_node(PSEUDO_NODE_TYPE, node_id="history")
    node.extensions[PSEUDO_EXTENSION_KEY] = snapshot.to_dict()
    report = Scheduler(workspace=tmp_path).run(graph)
    assert report.records["history"].state is NodeState.FAILED
    assert "不可用" in report.records["history"].message


def test_image_set_history_output_can_become_a_pseudo_node(tmp_path):
    output = tmp_path / "images"
    output.mkdir()
    first = output / "000001.png"
    second = output / "000002.png"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    images = ImageSet(
        items=(
            ImageItem(first, 8, 8, "one.png"),
            ImageItem(second, 8, 8, "two.png"),
        ),
        root=output,
    )
    graph = WorkflowGraph()
    node = graph.add_node("realcugan", node_id="upscale")
    node.variant = "images"
    run = RunHistory(
        run_id="image-run",
        state="succeeded",
        started_at=1.0,
        ended_at=2.0,
        workflow_id=graph.workflow_id,
        workflow_revision=1,
        graph_digest=graph.digest(),
        workflow_snapshot=graph.to_dict(),
        execution_snapshot=graph.to_dict(),
        records=[
            ExecutionRecord(
                node_id="upscale",
                node_type="realcugan",
                label="Real-CUGAN",
                state="succeeded",
                outputs={
                    "images": {
                        "label": "图片集",
                        "type": "image_set",
                        "optional": False,
                        "value": serialize_data_value(images),
                    }
                },
            )
        ],
    )

    snapshot = PseudoSnapshot.from_run(run, "upscale", workspace=tmp_path)

    assert snapshot.outputs[0].path == output.resolve()
    assert snapshot.output_values()["images"] == images


def test_pseudo_pins_protect_cache_and_run_cleanup(tmp_path):
    cache = OutputCache(tmp_path, limit_bytes=1)
    products = tmp_path / "cache" / "cache-key" / "products"
    products.mkdir(parents=True)
    (products / "out.bin").write_bytes(b"artifact")
    (tmp_path / "cache" / "cache-key" / "manifest.json").write_text("{}", encoding="utf-8")
    run_dir = tmp_path / "runs" / "old-run"
    run_dir.mkdir(parents=True)
    (run_dir / "out.bin").write_bytes(b"run")

    snapshot = make_snapshot(tmp_path)
    pinned_path = run_dir / "out.bin"
    snapshot = replace(
        snapshot,
        outputs=(
            replace(
                snapshot.outputs[0],
                path=pinned_path,
                value_payload=serialize_data_value(VideoData(path=pinned_path)),
            ),
        ),
    )
    graph = WorkflowGraph()
    node = graph.add_node(PSEUDO_NODE_TYPE, node_id="history")
    node.extensions[PSEUDO_EXTENSION_KEY] = snapshot.to_dict()
    store = PseudoPinStore(tmp_path)
    store.sync_workflow(graph.workflow_id, pseudo_pin_owners(graph))

    assert store.protected_cache_keys() == {"cache-key"}
    assert store.protected_run_ids() == {"run-pseudo"}
    assert cache.enforce_limit(protected_keys=store.protected_cache_keys()) == []
    result = cleanup_old_runs(
        tmp_path,
        keep=0,
        protected_paths=store.protected_paths(),
    )
    assert result.skipped_pinned or not result.removed


def test_pin_lifecycle_follows_graph_presence(tmp_path):
    snapshot = make_snapshot(tmp_path)
    graph = WorkflowGraph()
    node = graph.add_node(PSEUDO_NODE_TYPE, node_id="history")
    node.extensions[PSEUDO_EXTENSION_KEY] = snapshot.to_dict()
    store = PseudoPinStore(tmp_path)
    store.sync_workflow(graph.workflow_id, pseudo_pin_owners(graph))
    assert store.load()

    graph.remove_node(node.id)
    store.sync_workflow(graph.workflow_id, pseudo_pin_owners(graph))
    assert store.load() == {}


def test_saved_pin_owner_requires_matching_workflow_and_pin(tmp_path):
    snapshot = make_snapshot(tmp_path)
    graph = WorkflowGraph()
    node = graph.add_node(PSEUDO_NODE_TYPE, node_id="history")
    node.extensions[PSEUDO_EXTENSION_KEY] = snapshot.to_dict()
    workflow = tmp_path / "workflow.json"
    graph.save(workflow)
    store = PseudoPinStore(tmp_path)
    store.sync_workflow(
        graph.workflow_id,
        pseudo_pin_owners(graph),
        workflow_path=workflow,
    )

    entries = store.entries()
    assert [entry.status for entry in entries] == [PIN_ACTIVE]
    assert store.protected_run_ids() == {"run-pseudo"}

    graph.remove_node(node.id)
    graph.save(workflow)
    entries = store.entries()
    assert [entry.status for entry in entries] == [PIN_ORPHAN]
    assert store.protected_run_ids() == set()

    workflow.unlink()
    entries = store.entries()
    assert [entry.status for entry in entries] == [PIN_UNVERIFIED]
    assert store.protected_run_ids() == {"run-pseudo"}


def test_missing_pin_artifact_remains_owned_but_is_reported(tmp_path):
    snapshot = make_snapshot(tmp_path)
    graph = WorkflowGraph()
    node = graph.add_node(PSEUDO_NODE_TYPE, node_id="history")
    node.extensions[PSEUDO_EXTENSION_KEY] = snapshot.to_dict()
    workflow = tmp_path / "workflow.json"
    graph.save(workflow)
    store = PseudoPinStore(tmp_path)
    store.sync_workflow(
        graph.workflow_id,
        pseudo_pin_owners(graph),
        workflow_path=workflow,
    )

    snapshot.outputs[0].path.unlink()

    entries = store.entries()
    assert [entry.status for entry in entries] == [PIN_MISSING_ARTIFACT]
    assert store.protected_run_ids() == {"run-pseudo"}


def test_session_pin_owner_is_released_with_the_session(tmp_path):
    snapshot = make_snapshot(tmp_path)
    graph = WorkflowGraph()
    node = graph.add_node(PSEUDO_NODE_TYPE, node_id="history")
    node.extensions[PSEUDO_EXTENSION_KEY] = snapshot.to_dict()
    store = PseudoPinStore(tmp_path, session_id="session-a")
    store.sync_workflow(graph.workflow_id, pseudo_pin_owners(graph))

    assert [entry.status for entry in store.entries()] == [PIN_SESSION]
    assert store.protected_run_ids() == {"run-pseudo"}
    assert store.release_session("session-a") == 1
    assert store.load() == {}


def test_version_1_pin_owner_is_an_unprotected_orphan_candidate(tmp_path):
    snapshot = make_snapshot(tmp_path)
    owner = pseudo_pin_owners(
        WorkflowGraph(
            nodes={
                "history": NodeInstance(
                    "history",
                    PSEUDO_NODE_TYPE,
                    extensions={PSEUDO_EXTENSION_KEY: snapshot.to_dict()},
                )
            }
        )
    )[0]
    path = tmp_path / "pins.json"
    path.write_text(
        json.dumps(
            {
                "format": "frame2x.pseudo-pins",
                "version": 1,
                "owners": {"legacy": owner},
            }
        ),
        encoding="utf-8",
    )
    store = PseudoPinStore(tmp_path)

    entries = store.entries()

    assert [entry.status for entry in entries] == [PIN_ORPHAN]
    assert store.protected_run_ids() == set()
    store.sync_workflow("other", [])
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == PSEUDO_PIN_VERSION


def test_pseudo_descriptor_round_trip_through_workflow_json(tmp_path):
    snapshot = make_snapshot(tmp_path)
    graph = WorkflowGraph()
    node = graph.add_node(PSEUDO_NODE_TYPE, node_id="history")
    node.extensions[PSEUDO_EXTENSION_KEY] = snapshot.to_dict()
    payload = json.loads(json.dumps(graph.to_dict(), default=str))
    loaded = WorkflowGraph.from_dict(payload)
    from_disk = PseudoSnapshot.from_dict(
        loaded.nodes["history"].extensions[PSEUDO_EXTENSION_KEY]
    )
    assert from_disk.source_run_id == snapshot.source_run_id
    assert from_disk.digest() == snapshot.digest()
