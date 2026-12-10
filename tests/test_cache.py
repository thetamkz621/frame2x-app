from __future__ import annotations

import json
import os
import shutil

from frame2x.core import cache as cache_module
from frame2x.core.cache import OutputCache, fingerprint
from frame2x.core.data import (
    AudioData,
    ChunkPlan,
    ChunkRef,
    FrameSequence,
    FrameTimeline,
    VideoData,
)
from frame2x.core.executor import ExecutionContext, ExecutionError, NodeExecutor
from frame2x.core.graph import WorkflowGraph
from frame2x.core.registry import (
    VIDEO,
    NodeDefinition,
    NodeRegistry,
    ParamDef,
    PortDef,
)
from frame2x.core.scheduler import NodeState, Scheduler


def make_definition(**overrides) -> NodeDefinition:
    values = {
        "type": "demo",
        "label": "Demo",
        "outputs": (PortDef("out", "Out", VIDEO),),
        "params": (
            ParamDef("source", "Source", "path", "", path_mode="open_file"),
            ParamDef("output", "Output", "path", "outputs/out.mp4", path_mode="save_file"),
            ParamDef("quality", "Quality", "int", 10),
            ParamDef("model", "Model", "choice", "auto", choices=(("Auto", "auto"),)),
        ),
    }
    values.update(overrides)
    return NodeDefinition(**values)


def make_frames(directory, count=2) -> FrameSequence:
    directory.mkdir(parents=True, exist_ok=True)
    for number in range(1, count + 1):
        (directory / f"frame_{number:08d}.png").write_bytes(b"png")
    return FrameSequence(
        directory=directory,
        fps=12.0,
        width=64,
        height=32,
        frame_count=count,
        pattern="frame_%08d.png",
        first_number=1,
        contiguous=True,
    )


# ---------------------------------------------------------------- fingerprint
def test_fingerprint_is_order_insensitive_and_parameter_sensitive(tmp_path):
    definition = make_definition()
    first = fingerprint(definition, {"quality": 10, "model": "auto"}, {}, tmp_path)
    second = fingerprint(definition, {"model": "auto", "quality": 10}, {}, tmp_path)
    assert first == second
    assert first != fingerprint(definition, {"quality": 11, "model": "auto"}, {}, tmp_path)
    assert first != fingerprint(
        definition, {"quality": 10, "model": "auto"}, {"in": "abc"}, tmp_path
    )


def test_input_file_changes_invalidate(tmp_path):
    definition = make_definition()
    source = tmp_path / "in.mp4"
    source.write_bytes(b"one")
    params = {"source": str(source), "quality": 10}
    before = fingerprint(definition, params, {}, tmp_path)
    source.write_bytes(b"a much longer file")
    assert fingerprint(definition, params, {}, tmp_path) != before


def test_output_destination_is_not_part_of_the_key(tmp_path):
    definition = make_definition()
    source = tmp_path / "in.mp4"
    source.write_bytes(b"one")
    output = tmp_path / "out.mp4"
    params = {"source": str(source), "output": str(output), "quality": 10}
    before = fingerprint(definition, params, {}, tmp_path)
    output.write_bytes(b"an encoded result")
    assert fingerprint(definition, params, {}, tmp_path) == before


def test_tool_binary_changes_invalidate(tmp_path, monkeypatch):
    binary = tmp_path / "tool"
    binary.write_bytes(b"v1")
    definition = make_definition(tools=("fake",))
    monkeypatch.setattr(cache_module.tools, "binary_path", lambda key: binary)
    before = fingerprint(definition, {"quality": 10}, {}, tmp_path)
    binary.write_bytes(b"version two")
    os.utime(binary, (1, 1))
    assert fingerprint(definition, {"quality": 10}, {}, tmp_path) != before


# ------------------------------------------------------------------- manifests
def test_manifest_round_trip_preserves_typed_outputs(tmp_path):
    cache = OutputCache(tmp_path)
    definition = make_definition()
    params = {"quality": 10}
    frames = make_frames(tmp_path / "frames")
    video_path = tmp_path / "out.mp4"
    video_path.write_bytes(b"video")
    audio_path = tmp_path / "audio.m4a"
    audio_path.write_bytes(b"audio")
    outputs = {
        "frames": frames,
        "video": VideoData(path=video_path, width=64, height=32, fps=12.0, frame_count=2),
        "audio": AudioData(path=audio_path, codec="aac", sample_rate=48000, channels=2),
        "none": None,
    }
    key = cache.fingerprint(definition, params, {})
    cache.store(key, definition, params, {}, outputs)

    manifest = json.loads((cache.root / key / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["format"] == "frame2x.cache"
    assert manifest["key"] == key

    loaded = cache.load(key)
    assert loaded is not None
    assert isinstance(loaded["frames"], FrameSequence)
    assert loaded["frames"].directory == frames.directory
    assert len(loaded["frames"].frame_paths()) == 2
    assert isinstance(loaded["video"], VideoData)
    assert loaded["video"].path == video_path
    assert isinstance(loaded["audio"], AudioData)
    assert loaded["audio"].codec == "aac"
    assert loaded["none"] is None


def test_missing_artefact_or_running_frames_is_a_miss(tmp_path):
    cache = OutputCache(tmp_path)
    definition = make_definition()
    params = {"quality": 10}
    frames = make_frames(tmp_path / "frames")
    video_path = tmp_path / "out.mp4"
    video_path.write_bytes(b"video")
    key = cache.fingerprint(definition, params, {})
    cache.store(key, definition, params, {}, {"frames": frames, "video": VideoData(path=video_path)})

    video_path.unlink()
    assert cache.load(key) is None

    video_path.write_bytes(b"video")
    for number in range(1, 3):
        (frames.directory / f"frame_{number:08d}.png").unlink()
    assert cache.load(key) is None


def test_overwritten_output_is_a_miss(tmp_path):
    cache = OutputCache(tmp_path)
    definition = make_definition()
    params = {"quality": 10}
    video_path = tmp_path / "out.mp4"
    video_path.write_bytes(b"first encode")
    key = cache.fingerprint(definition, params, {})
    cache.store(key, definition, params, {}, {"video": VideoData(path=video_path)})
    assert cache.load(key) is not None

    video_path.write_bytes(b"a later encode with other settings")
    assert cache.load(key) is None


def test_corrupt_or_foreign_manifest_is_a_miss(tmp_path):
    cache = OutputCache(tmp_path)
    definition = make_definition()
    params = {"quality": 10}
    key = cache.fingerprint(definition, params, {})
    cache.store(key, definition, params, {}, {"value": "ok"})
    assert cache.load(key) == {"value": "ok"}

    manifest = cache.root / key / "manifest.json"
    manifest.write_text("{", encoding="utf-8")
    assert cache.load(key) is None

    manifest.write_text(json.dumps({"format": "other", "key": key}), encoding="utf-8")
    assert cache.load(key) is None


def test_disabled_cache_never_reads_or_writes(tmp_path):
    cache = OutputCache(tmp_path, enabled=False)
    definition = make_definition()
    params = {"quality": 10}
    key = cache.fingerprint(definition, params, {})
    cache.store(key, definition, params, {}, {"value": "ok"})
    assert cache.load(key) is None
    assert not cache.root.exists()


# ------------------------------------------------------------------- scheduler
class FileExecutor(NodeExecutor):
    def __init__(self, calls):
        self.calls = calls

    def run(self, node, parameters, inputs, ctx: ExecutionContext) -> dict:
        target = ctx.work_dir / "out.bin"
        target.write_bytes(b"result")
        self.calls.append(node.id)
        return {"out": VideoData(path=target)}


def build_chain(calls) -> tuple[NodeRegistry, WorkflowGraph]:
    registry = NodeRegistry()

    class Exec(FileExecutor):
        def __init__(self):
            super().__init__(calls)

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
    graph = WorkflowGraph()
    for node_id in ("a", "b", "c"):
        graph.add_node("task", node_id=node_id)
    graph.connect("a", "out", "b", "in")
    graph.connect("b", "out", "c", "in")
    return registry, graph


def test_second_run_is_served_from_cache(tmp_path):
    calls: list[str] = []
    registry, graph = build_chain(calls)
    first = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert sorted(calls) == ["a", "b", "c"]
    assert first.state == "succeeded"

    calls.clear()
    second = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert calls == []
    assert second.state == "succeeded"
    assert all(record.state is NodeState.CACHED for record in second.records.values())
    assert "out" in second.outputs["c"]
    assert second.outputs["a"]["out"].path.exists()


def test_forced_rerun_failure_preserves_previous_cache_entry(tmp_path):
    attempts: list[int] = []

    class FlakyExecutor(NodeExecutor):
        def run(self, node, parameters, inputs, ctx):
            attempts.append(1)
            target = ctx.work_dir / "out.bin"
            if len(attempts) == 2:
                target.write_bytes(b"partial")
                raise ExecutionError("boom")
            target.write_bytes(b"stable")
            return {"out": VideoData(path=target)}

    registry = NodeRegistry()
    registry.register(
        NodeDefinition(
            type="flaky",
            label="Flaky",
            outputs=(PortDef("out", "Out", VIDEO),),
            executor=FlakyExecutor,
        )
    )
    graph = WorkflowGraph()
    graph.add_node("flaky", node_id="node")
    first = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    key = first.records["node"].cache_key
    previous = first.records["node"].outputs["out"]

    second = Scheduler(registry=registry, workspace=tmp_path).run(
        graph, force=["node"]
    )
    assert second.state == "failed"
    assert previous.path.read_bytes() == b"stable"
    cache = OutputCache(tmp_path)
    assert cache.failure(key) is not None
    cache.clear_failed(key)
    assert cache.load(key)["out"].path == previous.path


def test_cacheable_when_opts_out_for_some_parameters(tmp_path):
    calls: list[str] = []
    registry = NodeRegistry()

    class Exec(FileExecutor):
        def __init__(self):
            super().__init__(calls)

    registry.register(
        NodeDefinition(
            type="task",
            label="Task",
            outputs=(PortDef("out", "Out", VIDEO),),
            params=(
                ParamDef("quality", "Quality", "int", 10),
                ParamDef("fresh", "Fresh", "bool", False),
            ),
            executor=Exec,
            cacheable_when=lambda params: not params.get("fresh"),
        )
    )
    graph = WorkflowGraph()
    node = graph.add_node("task")
    Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert calls == [node.id]

    calls.clear()
    node.parameters = {"fresh": True}
    report = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert calls == [node.id]
    assert report.records[node.id].state is NodeState.SUCCEEDED


def test_products_live_inside_the_cache_entry(tmp_path):
    calls: list[str] = []
    registry, graph = build_chain(calls)
    report = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    output = report.outputs["a"]["out"].path
    assert (tmp_path / "cache") in output.parents
    assert "products" in {path.name for path in output.parents}
    assert not list((tmp_path / "runs").glob("*/*"))


def test_cache_survives_deleting_run_directories(tmp_path):
    calls: list[str] = []
    registry, graph = build_chain(calls)
    Scheduler(registry=registry, workspace=tmp_path).run(graph)
    calls.clear()

    shutil.rmtree(tmp_path / "runs")
    report = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert calls == []
    assert all(record.state is NodeState.CACHED for record in report.records.values())


def test_identical_nodes_share_one_execution(tmp_path):
    calls: list[str] = []
    registry, _ = build_chain(calls)
    graph = WorkflowGraph()
    graph.add_node("task", node_id="a")
    graph.add_node("task", node_id="b")
    report = Scheduler(registry=registry, workspace=tmp_path, max_workers=2).run(graph)
    assert len(calls) == 1
    assert report.records["a"].state is NodeState.SUCCEEDED
    # b may either hit the manifest before a finishes or reuse it inside the
    # cache lock; both are correct as long as only one execution happened.
    assert report.records["b"].state in {NodeState.SUCCEEDED, NodeState.CACHED}
    assert report.outputs["a"]["out"].path == report.outputs["b"]["out"].path


def test_changed_parameter_reruns_only_that_node_and_downstream(tmp_path):
    calls: list[str] = []
    registry, graph = build_chain(calls)
    Scheduler(registry=registry, workspace=tmp_path).run(graph)

    calls.clear()
    graph.nodes["b"].parameters = {"quality": 11}
    report = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert sorted(calls) == ["b", "c"]
    assert report.records["a"].state is NodeState.CACHED
    assert report.records["b"].state is NodeState.SUCCEEDED


def test_force_reruns_only_the_given_node(tmp_path):
    calls: list[str] = []
    registry, graph = build_chain(calls)
    Scheduler(registry=registry, workspace=tmp_path).run(graph)

    calls.clear()
    report = Scheduler(registry=registry, workspace=tmp_path).run(graph, force={"c"})
    assert calls == ["c"]
    assert report.records["a"].state is NodeState.CACHED
    assert report.records["b"].state is NodeState.CACHED
    assert report.records["c"].state is NodeState.SUCCEEDED

    calls.clear()
    report = Scheduler(registry=registry, workspace=tmp_path).run(graph)
    assert calls == []
    assert report.records["c"].state is NodeState.CACHED


def test_cache_evicts_least_recent_entries(tmp_path):
    cache = OutputCache(tmp_path)
    definition = make_definition()
    keys = []
    for quality in (1, 2):
        key = cache.fingerprint(definition, {"quality": quality}, {})
        cache.store(key, definition, {"quality": quality}, {}, {"value": quality})
        products = cache.root / key / "products"
        products.mkdir(exist_ok=True)
        (products / "payload.bin").write_bytes(b"x" * 4096)
        keys.append(key)

    manifest = cache.root / keys[0] / "manifest.json"
    os.utime(manifest, (1, 1))
    cache.limit_bytes = cache._directory_size(cache.root / keys[1]) + 16
    evicted = cache.enforce_limit()
    assert evicted == [keys[0]]
    assert not (cache.root / keys[0]).exists()
    assert (cache.root / keys[1]).exists()


def test_cache_keeps_current_run_entries(tmp_path):
    cache = OutputCache(tmp_path)
    definition = make_definition()
    keys = []
    for quality in (1, 2):
        key = cache.fingerprint(definition, {"quality": quality}, {})
        cache.store(key, definition, {"quality": quality}, {}, {"value": quality})
        products = cache.root / key / "products"
        products.mkdir(exist_ok=True)
        (products / "payload.bin").write_bytes(b"x" * 4096)
        keys.append(key)

    os.utime(cache.root / keys[0] / "manifest.json", (1, 1))
    cache.limit_bytes = 16
    evicted = cache.enforce_limit({keys[0]})
    assert keys[0] not in evicted
    assert keys[1] in evicted


def test_cache_hit_refreshes_manifest_time(tmp_path):
    cache = OutputCache(tmp_path)
    definition = make_definition()
    key = cache.fingerprint(definition, {"quality": 1}, {})
    cache.store(key, definition, {"quality": 1}, {}, {"value": "ok"})
    manifest = cache.root / key / "manifest.json"
    os.utime(manifest, (1, 1))
    assert cache.load(key) == {"value": "ok"}
    assert manifest.stat().st_mtime > 1


def test_cache_can_be_disabled_per_scheduler(tmp_path):
    calls: list[str] = []
    registry, graph = build_chain(calls)
    Scheduler(registry=registry, workspace=tmp_path).run(graph)
    calls.clear()
    Scheduler(registry=registry, workspace=tmp_path, use_cache=False).run(graph)
    assert sorted(calls) == ["a", "b", "c"]


def test_definition_version_and_variant_enter_fingerprint(tmp_path):
    definition = NodeDefinition(
        type="fingerprint-envelope",
        label="Envelope",
        outputs=(PortDef("out", "Out", VIDEO),),
        params=(ParamDef("quality", "Quality", "int", 1),),
    )
    params = {"quality": 1}

    base = fingerprint(definition, params, {}, tmp_path)
    assert fingerprint(definition, params, {}, tmp_path) == base
    assert fingerprint(
        definition, params, {}, tmp_path, definition_version=2
    ) != base
    assert fingerprint(definition, params, {}, tmp_path, variant="preview") != base


def test_manifest_round_trip_preserves_timeline_and_chunk_plan(tmp_path):
    cache = OutputCache(tmp_path)
    definition = make_definition()
    params = {"quality": 10}
    frames = make_frames(tmp_path / "chunked-frames", count=6)
    frames = FrameSequence(
        directory=frames.directory,
        fps=frames.fps,
        width=frames.width,
        height=frames.height,
        frame_count=frames.frame_count,
        pattern=frames.pattern,
        first_number=frames.first_number,
        contiguous=frames.contiguous,
        timeline=FrameTimeline(
            fps=12.0,
            frame_times=(0.0, 0.08, 0.17, 0.25, 0.33, 0.42),
            time_base=0.001,
            is_vfr=True,
        ),
        chunk_plan=ChunkPlan(
            total_frames=6,
            overlap=1,
            chunks=(
                ChunkRef(0, 0, 3, 1, tmp_path / "chunk-0"),
                ChunkRef(1, 2, 6, 1, tmp_path / "chunk-1"),
            ),
        ),
    )
    key = cache.fingerprint(definition, params, {})
    cache.store(key, definition, params, {}, {"frames": frames})

    loaded = cache.load(key)

    assert loaded is not None
    restored = loaded["frames"]
    assert restored.timeline == frames.timeline
    assert restored.timeline is not None and restored.timeline.is_vfr
    assert restored.chunk_plan == frames.chunk_plan
    assert restored.chunk_plan is not None and restored.chunk_plan.covers(6)
