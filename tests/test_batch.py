from __future__ import annotations

from pathlib import Path

import pytest

from frame2x.core.batch import BatchRunner, prepare_batch, validate_batch_sources
from frame2x.core.data import VideoData
from frame2x.core.executor import NodeCancelled, NodeExecutor
from frame2x.core.graph import WorkflowGraph
from frame2x.core.registry import (
    VIDEO,
    NodeDefinition,
    NodeInterface,
    NodeRegistry,
    ParamDef,
    PortDef,
)


class SourceExecutor(NodeExecutor):
    def run(self, node, parameters, inputs, ctx):
        path = Path(parameters["path"])
        return {"video": VideoData(path=path, width=640, height=360, fps=24)}


class WriterExecutor(NodeExecutor):
    def run(self, node, parameters, inputs, ctx):
        if ctx.cancelled:
            raise NodeCancelled()
        source = inputs["video"].path
        output = Path(parameters["output"])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        return {"video": VideoData(path=output)}


def registry(*, fail_on: str = "") -> NodeRegistry:
    result = NodeRegistry()
    result.register(
        NodeDefinition(
            type="queue_source",
            label="Queue source",
            outputs=(PortDef("video", "Video", VIDEO),),
            interfaces=(
                NodeInterface(
                    id="single",
                    label="Single",
                    outputs=(PortDef("video", "Video", VIDEO),),
                    params=(ParamDef("path", "Path", "path"),),
                ),
                NodeInterface(
                    id="queue",
                    label="Queue",
                    outputs=(PortDef("video", "Video", VIDEO),),
                    params=(ParamDef("paths", "Paths", "path_list"),),
                    batch_source_param="paths",
                ),
            ),
            default_interface="single",
            executor=SourceExecutor,
            cache_signature=lambda parameters, _workspace: parameters.get("path", ""),
        )
    )

    class Writer(WriterExecutor):
        def run(self, node, parameters, inputs, ctx):
            if (
                fail_on
                and inputs["video"].path.name == fail_on
                and ctx.workspace.joinpath("runs").exists()
            ):
                from frame2x.core.executor import ExecutionError

                raise ExecutionError("planned failure")
            return super().run(node, parameters, inputs, ctx)

    result.register(
        NodeDefinition(
            type="writer",
            label="Writer",
            inputs=(PortDef("video", "Video", VIDEO),),
            outputs=(PortDef("video", "Video", VIDEO),),
            params=(
                ParamDef(
                    "output",
                    "Output",
                    "path",
                    default="outputs/written.mp4",
                    batch_output="file",
                ),
            ),
            executor=Writer,
            lifetime="persistent",
            cacheable_when=lambda _parameters: False,
        )
    )
    return result


def make_batch_graph(tmp_path, names=("one.mp4", "two.mp4")):
    paths = []
    for index, name in enumerate(names, 1):
        path = tmp_path / name
        path.write_text(str(index), encoding="utf-8")
        paths.append(str(path))
    graph = WorkflowGraph()
    node = graph.add_node("queue_source", node_id="source")
    node.variant = "queue"
    node.parameters = {"paths": paths}
    writer = graph.add_node("writer", node_id="writer")
    writer.parameters = {"output": "outputs/written.mp4"}
    graph.connect("source", "video", "writer", "video")
    return graph, [Path(path) for path in paths]


def test_batch_runs_isolated_jobs_and_publishes_outputs(tmp_path):
    graph, _sources = make_batch_graph(tmp_path)
    plan = prepare_batch(
        graph,
        None,
        registry=registry(),
        workspace=tmp_path / "workspace",
        output_parent=tmp_path / "exports",
        batch_id="batch-1",
    )
    assert plan is not None
    assert len(plan.jobs) == 2

    report = BatchRunner(
        workspace=tmp_path / "workspace",
        registry=registry(),
        probe=lambda path: VideoData(path=path),
        record_history=False,
        max_workers=1,
    ).run(plan)

    assert report.state == "succeeded"
    assert [job.state for job in report.jobs] == ["succeeded", "succeeded"]
    final = [job.outputs[0] for job in report.jobs]
    assert [path.name for path in final] == ["written.mp4", "written.mp4"]
    assert [path.parent.name for path in final] == ["0001_one", "0002_two"]
    assert [path.read_text(encoding="utf-8") for path in final] == ["1", "2"]
    assert not plan.staging_root.exists()


def test_batch_failure_continues_and_does_not_publish_partial_output(tmp_path):
    graph, _sources = make_batch_graph(tmp_path, ("good.mp4", "bad.mp4", "also.mp4"))
    plan = prepare_batch(
        graph,
        None,
        registry=registry(fail_on="bad.mp4"),
        workspace=tmp_path / "workspace",
        output_parent=tmp_path / "exports",
        batch_id="batch-2",
    )
    assert plan is not None
    report = BatchRunner(
        workspace=tmp_path / "workspace",
        registry=registry(fail_on="bad.mp4"),
        probe=lambda path: VideoData(path=path),
        record_history=False,
        max_workers=1,
    ).run(plan)

    assert report.state == "failed"
    assert [job.state for job in report.jobs] == ["succeeded", "failed", "succeeded"]
    assert len(report.jobs[1].outputs) == 0
    assert (plan.output_root / "0002_bad" / "written.mp4").exists() is False
    assert (plan.output_root / "0001_good" / "written.mp4").read_text() == "1"
    assert (plan.output_root / "0003_also" / "written.mp4").read_text() == "3"


def test_validation_finishes_before_any_job_starts(tmp_path):
    graph, sources = make_batch_graph(tmp_path)
    plan = prepare_batch(
        graph,
        None,
        registry=registry(),
        workspace=tmp_path / "workspace",
        output_parent=tmp_path / "exports",
        batch_id="batch-3",
    )
    assert plan is not None
    sources[1].unlink()

    with pytest.raises(Exception, match="文件不存在"):
        validate_batch_sources(plan, probe=lambda path: VideoData(path=path))
    assert not plan.output_root.exists()


def test_duplicate_output_names_are_separated_by_node(tmp_path):
    graph, _sources = make_batch_graph(tmp_path, ("clip.mp4",))
    second = graph.add_node("writer", node_id="writer_two")
    second.parameters = {"output": "elsewhere/written.mp4"}
    graph.connect("source", "video", "writer_two", "video")
    plan = prepare_batch(
        graph,
        None,
        registry=registry(),
        workspace=tmp_path / "workspace",
        output_parent=tmp_path / "exports",
        batch_id="batch-4",
    )
    assert plan is not None
    report = BatchRunner(
        workspace=tmp_path / "workspace",
        registry=registry(),
        probe=lambda path: VideoData(path=path),
        record_history=False,
        max_workers=1,
    ).run(plan)
    assert report.state == "succeeded"
    assert {path.parent.name for path in report.jobs[0].outputs} == {"writer", "writer_two"}


def test_two_queue_sources_are_rejected(tmp_path):
    graph, _sources = make_batch_graph(tmp_path)
    other = graph.add_node("queue_source", node_id="other")
    other.variant = "queue"
    other.parameters = {"paths": str(tmp_path / "one.mp4")}
    with pytest.raises(Exception, match="只能包含一个"):
        prepare_batch(
            graph,
            None,
            registry=registry(),
            workspace=tmp_path / "workspace",
            output_parent=tmp_path / "exports",
        )


def test_batch_history_links_children_and_final_artifacts(tmp_path):
    from frame2x.core.batch_history import BatchHistoryStore
    from frame2x.core.history import HistoryStore

    graph, _sources = make_batch_graph(tmp_path)
    plan = prepare_batch(
        graph,
        None,
        registry=registry(),
        workspace=tmp_path / "workspace",
        output_parent=tmp_path / "exports",
        batch_id="batch-history",
    )
    BatchRunner(
        workspace=tmp_path / "workspace",
        registry=registry(),
        probe=lambda path: VideoData(path=path),
        max_workers=1,
    ).run(plan)

    parent = BatchHistoryStore(tmp_path / "workspace").load("batch-history")
    assert parent is not None
    assert [job.state for job in parent.jobs] == ["succeeded", "succeeded"]
    store = HistoryStore(tmp_path / "workspace")
    child = store.load(parent.jobs[0].run_id)
    assert child is not None
    assert child.batch_id == "batch-history"
    assert child.batch_index == 1
    artifact_paths = [artifact.path for record in child.records for artifact in record.artifacts]
    assert any(path == Path(parent.jobs[0].outputs[0]) for path in artifact_paths)
    assert all(plan.staging_root not in path.parents for path in artifact_paths)


def test_cancelled_before_start_leaves_all_jobs_cancelled(tmp_path):
    graph, _sources = make_batch_graph(tmp_path)
    plan = prepare_batch(
        graph,
        None,
        registry=registry(),
        workspace=tmp_path / "workspace",
        output_parent=tmp_path / "exports",
        batch_id="batch-cancel",
    )
    runner = BatchRunner(
        workspace=tmp_path / "workspace",
        registry=registry(),
        probe=lambda path: VideoData(path=path),
        record_history=False,
    )
    runner.cancel()
    report = runner.run(plan)
    assert report.state == "cancelled"
    assert [job.state for job in report.jobs] == ["cancelled", "cancelled"]
    assert not plan.output_root.exists()


def test_cancel_stops_current_job_and_marks_remaining_jobs(tmp_path, monkeypatch):
    import threading
    import time

    graph, _sources = make_batch_graph(tmp_path, ("one.mp4", "two.mp4"))
    plan = prepare_batch(
        graph,
        None,
        registry=registry(),
        workspace=tmp_path / "workspace",
        output_parent=tmp_path / "exports",
        batch_id="batch-cancel-current",
    )
    started = threading.Event()

    def slow_run(self, node, parameters, inputs, ctx):
        started.set()
        while not ctx.cancelled:
            time.sleep(0.01)
        raise NodeCancelled()

    monkeypatch.setattr(WriterExecutor, "run", slow_run)
    runner = BatchRunner(
        workspace=tmp_path / "workspace",
        registry=registry(),
        probe=lambda path: VideoData(path=path),
        record_history=False,
        max_workers=1,
    )
    result = []
    worker = threading.Thread(target=lambda: result.append(runner.run(plan)))
    worker.start()
    assert started.wait(2.0)
    runner.cancel()
    worker.join(5.0)
    assert not worker.is_alive()
    assert result[0].state == "cancelled"
    assert [job.state for job in result[0].jobs] == ["cancelled", "cancelled"]
    assert not plan.output_root.exists()


def test_cli_runs_a_video_queue_with_an_explicit_output_parent(
    tmp_path, monkeypatch, capsys
):
    from frame2x import cli, tools

    first = tmp_path / "one.mp4"
    second = tmp_path / "two.mp4"
    first.write_text("x", encoding="utf-8")
    second.write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        tools,
        "probe_video",
        lambda _path: {
            "width": 640,
            "height": 360,
            "fps": 24.0,
            "frame_count": 24,
            "duration": 1.0,
            "has_audio": False,
            "audio_codec": "",
            "codec": "h264",
            "nominal_fps": 24.0,
            "is_vfr": False,
        },
    )
    graph = WorkflowGraph()
    node = graph.add_node("video_source", node_id="source")
    node.variant = "queue"
    node.parameters = {"paths": (str(first), str(second))}
    workflow = tmp_path / "queue.json"
    graph.save(workflow)
    output_parent = tmp_path / "cli-output"

    assert cli.main(
        [
            str(workflow),
            "--workspace",
            str(tmp_path / "workspace"),
            "--batch-output",
            str(output_parent),
            "--no-cache",
        ]
    ) == 0
    output = capsys.readouterr().out
    assert "Batch run" in output or "批量运行" in output
    assert str(output_parent) in output


def test_batch_output_segments_are_safe_on_windows(tmp_path):
    graph, _sources = make_batch_graph(tmp_path, ("clip.mp4",))
    graph.nodes["writer"].parameters = {"output": "outputs/CON.mp4"}
    plan = prepare_batch(
        graph,
        None,
        registry=registry(),
        workspace=tmp_path / "workspace",
        output_parent=tmp_path / "exports",
        batch_id="batch-windows-safe",
    )
    assert plan is not None
    output = plan.jobs[0].outputs[0].final
    assert output.name == "_CON.mp4"
    assert ":" not in str(output.relative_to(plan.output_root))


def test_batch_preflight_marks_every_item_without_starting_a_job(tmp_path):
    graph, sources = make_batch_graph(tmp_path)
    plan = prepare_batch(
        graph,
        None,
        registry=registry(),
        workspace=tmp_path / "workspace",
        output_parent=tmp_path / "exports",
        batch_id="batch-preflight",
    )
    sources[1].unlink()
    report = BatchRunner(
        workspace=tmp_path / "workspace",
        registry=registry(),
        probe=lambda path: VideoData(path=path),
        record_history=False,
    ).run(plan)
    assert report.state == "failed"
    assert [job.state for job in report.jobs] == ["failed", "failed"]
    assert all(job.message == "预检未通过" for job in report.jobs)
    assert not plan.staging_root.exists()
