"""Batch planning and execution for explicit video queues.

A batch job is a normal single-video run.  The batch layer clones the graph,
selects one queued source, redirects persistent outputs to a per-job staging
area, and publishes those outputs only after the job succeeds.
"""

from __future__ import annotations

import re
import shutil
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .batch_history import (
    BatchHistoryStore,
    BatchJobRecord,
    BatchRecord,
    cleanup_staging,
)
from .data import VideoData
from .graph import GraphError, WorkflowGraph
from .groups import expand_workflow
from .history import HistoryStore
from .i18n import tr
from .registry import REGISTRY, NodeDefinition, NodeRegistry
from .scheduler import RunReport, Scheduler, SchedulerHooks
from .source_inputs import video_source_paths
from .video_queue import inspect_video_queue, video_issue_label

JobStateCallback = Callable[[int, str, str], None]
BatchProgressCallback = Callable[[int, int, str], None]


class BatchError(GraphError):
    """A batch cannot be planned or validated."""


@dataclass
class BatchOutput:
    node_id: str
    parameter_id: str
    kind: str
    staging: Path
    final: Path


@dataclass
class BatchJob:
    index: int
    source: Path
    label: str
    staging_dir: Path
    final_dir: Path
    graph: WorkflowGraph
    outputs: tuple[BatchOutput, ...] = ()


@dataclass
class BatchPlan:
    batch_id: str
    output_parent: Path
    staging_root: Path
    output_root: Path
    source_node_id: str
    jobs: tuple[BatchJob, ...]
    targets: tuple[str, ...]
    force: frozenset[str]
    skip: frozenset[str]
    expanded_graph: WorkflowGraph

    @property
    def source_paths(self) -> tuple[Path, ...]:
        return tuple(job.source for job in self.jobs)


@dataclass
class BatchJobResult:
    job: BatchJob
    state: str
    message: str = ""
    report: RunReport | None = None
    outputs: tuple[Path, ...] = ()


@dataclass
class BatchReport:
    batch_id: str
    state: str
    jobs: list[BatchJobResult]
    output_root: Path
    started_at: float
    ended_at: float
    error: str = ""
    history_path: Path | None = None

    @property
    def elapsed(self) -> float:
        return max(0.0, self.ended_at - self.started_at)


@dataclass
class BatchHooks:
    node_state: Callable[[str, str, str], None] | None = None
    node_progress: Callable[[str, float | None], None] | None = None
    node_progress_text: Callable[[str, str], None] | None = None
    log: Callable[[str, str, str], None] | None = None
    job_state: JobStateCallback | None = None
    progress: BatchProgressCallback | None = None


def _safe_segment(value: str, fallback: str) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    if text.split(".", 1)[0].upper() in {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        text = f"_{text}"
    text = text[:64].rstrip(" .")
    return text or fallback


def _job_folder(index: int, path: Path) -> str:
    return f"{index:04d}_{_safe_segment(path.stem, 'video')}"


def _set_parameter(
    graph: WorkflowGraph,
    node_id: str,
    definition: NodeDefinition,
    parameter_id: str,
    value: Any,
) -> None:
    node = graph.nodes[node_id]
    node.parameters[parameter_id] = value
    interface_id = definition.interface(node.variant).id
    if interface_id:
        node.variant_parameters.setdefault(interface_id, {})[parameter_id] = value


def _output_spec(
    graph: WorkflowGraph,
    selected: set[str],
    registry: NodeRegistry,
) -> list[tuple[str, NodeDefinition, str, str, str]]:
    result: list[tuple[str, NodeDefinition, str, str, str]] = []
    for node_id in sorted(selected):
        node = graph.nodes[node_id]
        definition = graph.definition_for(node.type, registry, node.definition_version, node=node)
        if definition is None or definition.lifetime != "persistent":
            continue
        parameters = registry.current_parameters(definition, node)
        declared = []
        for parameter in definition.params_for(node.variant):
            if not parameter.batch_output:
                continue
            raw = str(parameters.get(parameter.id, parameter.default) or "").strip()
            name = Path(raw.replace("\\", "/")).name if raw else parameter.id
            declared.append(parameter)
            result.append((node_id, definition, parameter.id, parameter.batch_output, name))
        if definition.lifetime == "persistent" and not declared:
            raise BatchError(
                tr("节点「{}」尚未声明批量输出，不能用于批量运行", definition.label)
            )
    return result


def _output_name(
    node_id: str,
    name: str,
    kind: str,
    duplicate_nodes: set[str],
) -> str:
    if node_id in duplicate_nodes:
        return f"{_safe_segment(node_id, 'node')}/{name}"
    return name


def _build_job_graph(
    graph: WorkflowGraph,
    source_node_id: str,
    source_path: Path,
    selected: set[str],
    outputs: list[tuple[str, NodeDefinition, str, str, str]],
    staging_job_dir: Path,
    registry: NodeRegistry,
) -> tuple[WorkflowGraph, tuple[BatchOutput, ...]]:
    subset = WorkflowGraph(
        nodes={node_id: graph.nodes[node_id] for node_id in sorted(selected)},
        edges=[
            edge
            for edge in graph.active_edges()
            if edge.source_node in selected and edge.target_node in selected
        ],
        workflow_id=graph.workflow_id,
        revision=graph.revision,
        metadata=dict(graph.metadata),
        extensions=dict(graph.extensions),
    )
    job_graph = WorkflowGraph.from_dict(subset.to_dict())
    source = job_graph.nodes[source_node_id]
    source.variant = "single"
    source.parameters = {"path": str(source_path)}
    source.variant_parameters = {"single": {"path": str(source_path)}}

    duplicates = {
        node_id
        for node_id, count in Counter(node_id for node_id, *_ in outputs).items()
        if count > 1
    }
    name_counts = Counter((name.casefold(), kind) for _, _, _, kind, name in outputs)
    duplicate_names = {
        node_id
        for node_id, _, _, kind, name in outputs
        if name_counts[(name.casefold(), kind)] > 1
    }
    names_to_separate = duplicates | duplicate_names

    redirects: list[BatchOutput] = []
    for node_id, definition, parameter_id, kind, name in outputs:
        relative = _output_name(node_id, _safe_segment(name, parameter_id), kind, names_to_separate)
        target = staging_job_dir / Path(relative)
        _set_parameter(job_graph, node_id, definition, parameter_id, str(target))
        redirects.append(
            BatchOutput(
                node_id=node_id,
                parameter_id=parameter_id,
                kind=kind,
                staging=target,
                final=target,
            )
        )
    return job_graph, tuple(redirects)


def prepare_batch(
    graph: WorkflowGraph,
    targets: list[str] | None,
    *,
    registry: NodeRegistry,
    workspace: Path,
    output_parent: Path,
    force: Collection[str] = (),
    skip: Collection[str] = (),
    batch_id: str | None = None,
) -> BatchPlan | None:
    """Return an immutable batch plan when the selected targets use a queue."""
    expanded = WorkflowGraph.from_dict(graph.to_dict())
    target_map: dict[str, list[str]] = {}
    if expanded.groups:
        expanded, target_map = expand_workflow(expanded)
    mapped_targets = [
        node_id
        for target in (targets or expanded.terminal_nodes())
        for node_id in target_map.get(target, [target])
    ]
    selected = expanded.ancestors(mapped_targets)
    batch_sources: list[tuple[str, list[Path]]] = []
    for node_id in sorted(selected):
        node = expanded.nodes[node_id]
        definition = expanded.definition_for(node.type, registry, node.definition_version, node=node)
        if definition is None:
            continue
        marker = definition.interface(node.variant).batch_source_param
        if not marker:
            continue
        parameters = registry.current_parameters(definition, node)
        batch_sources.append((node_id, video_source_paths(parameters, workspace)))
    if not batch_sources:
        return None
    if len(batch_sources) > 1:
        raise BatchError(tr("一次批量运行只能包含一个视频队列输入"))
    source_node_id, paths = batch_sources[0]
    if not paths:
        raise BatchError(tr("视频队列为空，请先添加视频"))
    resolved_parent = Path(output_parent).expanduser().resolve()
    identifier = batch_id or (time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4])
    output_root = resolved_parent / identifier
    staging_root = resolved_parent / f".frame2x-{identifier}.staging"
    outputs = _output_spec(expanded, selected, registry)
    for node_id, definition, parameter_id, _kind, _name in outputs:
        node = expanded.nodes[node_id]
        parameters = registry.current_parameters(definition, node)
        if parameters.get("template_mode") and "template" in parameters:
            template = str(parameters.get("template") or "")
            if "{" + parameter_id + "}" not in template:
                raise BatchError(
                    tr("批量运行时命令模板必须使用 {{{}}} 指定输出", parameter_id)
                )
    jobs: list[BatchJob] = []
    for index, source in enumerate(paths, 1):
        folder = _job_folder(index, source)
        staging_job = staging_root / folder
        final_job = output_root / folder
        job_graph, redirects = _build_job_graph(
            expanded,
            source_node_id,
            source,
            selected,
            outputs,
            staging_job,
            registry,
        )
        final_redirects = tuple(
            replace(item, final=final_job / item.staging.relative_to(staging_job))
            for item in redirects
        )
        jobs.append(
            BatchJob(
                index=index,
                source=source,
                label=source.name,
                staging_dir=staging_job,
                final_dir=final_job,
                graph=job_graph,
                outputs=final_redirects,
            )
        )
    mapped_force = {
        expanded_id
        for node_id in force
        for expanded_id in target_map.get(node_id, [node_id])
        if expanded_id in selected
    }
    mapped_skip = {
        expanded_id
        for node_id in skip
        for expanded_id in target_map.get(node_id, [node_id])
        if expanded_id in selected
    }
    return BatchPlan(
        batch_id=identifier,
        output_parent=resolved_parent,
        staging_root=staging_root,
        output_root=output_root,
        source_node_id=source_node_id,
        jobs=tuple(jobs),
        targets=tuple(dict.fromkeys(mapped_targets)),
        force=frozenset(mapped_force),
        skip=frozenset(mapped_skip),
        expanded_graph=expanded,
    )


def validate_batch_sources(
    plan: BatchPlan,
    *,
    probe: Callable[[Path], Any] | None = None,
) -> None:
    """Validate every source before the first job is allowed to run."""
    probe = probe or VideoData.from_path
    entries = inspect_video_queue(plan.source_paths)
    problems = [
        f"{entry.path} — {video_issue_label(entry.issue)}"
        for entry in entries
        if entry.issue is not None
    ]
    for entry in entries:
        if entry.issue is not None:
            continue
        try:
            probe(entry.path)
        except Exception as exc:  # noqa: BLE001 - probe failures are user-facing
            detail = str(exc).strip().splitlines()
            problems.append(
                f"{entry.path} — {detail[0] if detail else tr('无法解析视频')}"
            )
    if problems:
        raise BatchError(
            tr("视频队列中有 {} 项不可用：\n{}", len(problems), "\n".join(problems))
        )


def _publish_outputs(outputs: tuple[BatchOutput, ...]) -> tuple[Path, ...]:
    moved: list[tuple[Path, Path]] = []
    try:
        for output in outputs:
            if not output.staging.exists():
                raise OSError(tr("预期输出不存在: {}", output.staging))
            output.final.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(output.staging), str(output.final))
            moved.append((output.staging, output.final))
    except OSError:
        for staging, final in reversed(moved):
            try:
                staging.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(final), str(staging))
            except OSError:
                pass
        raise
    return tuple(final for _staging, final in moved)


class BatchRunner:
    """Execute one prepared batch sequentially using normal scheduler jobs."""

    def __init__(
        self,
        *,
        workspace: Path,
        hooks: BatchHooks | None = None,
        max_workers: int = 3,
        use_cache: bool = True,
        record_history: bool = True,
        workflow_path: Path | None = None,
        session_id: str = "",
        probe: Callable[[Path], Any] | None = None,
        registry: NodeRegistry | None = None,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.hooks = hooks or BatchHooks()
        self.max_workers = max(1, int(max_workers))
        self.use_cache = use_cache
        self.record_history = record_history
        self.workflow_path = workflow_path
        self.session_id = session_id
        self.probe = probe
        self.registry = registry or REGISTRY
        self._cancel = threading.Event()
        self._current_scheduler: Scheduler | None = None
        self._active = False

    def cancel(self) -> None:
        self._cancel.set()
        scheduler = self._current_scheduler
        if scheduler is not None:
            scheduler.cancel()

    def run(self, plan: BatchPlan) -> BatchReport:
        if self._active:
            raise BatchError(tr("批量运行已在执行"))
        self._active = True
        try:
            return self._run(plan)
        finally:
            self._current_scheduler = None
            self._active = False

    def _run(self, plan: BatchPlan) -> BatchReport:
        started_mono = time.monotonic()
        started_wall = time.time()
        jobs = [BatchJobResult(job=job, state="pending") for job in plan.jobs]
        records = [
            BatchJobRecord(index=job.index, source=str(job.source))
            for job in plan.jobs
        ]
        parent = BatchRecord(
            batch_id=plan.batch_id,
            state="running",
            started_at=started_wall,
            ended_at=0.0,
            output_root=str(plan.output_root),
            source_node_id=plan.source_node_id,
            targets=list(plan.targets),
            jobs=records,
        )
        batch_store = BatchHistoryStore(self.workspace) if self.record_history else None
        history_store = HistoryStore(self.workspace) if self.record_history else None
        if batch_store is not None:
            batch_store.save(parent)
        for job in plan.jobs:
            self._job_state(job.index, "pending", tr("等待"))
        self._progress(0, len(plan.jobs), tr("检查视频"))
        try:
            validate_batch_sources(plan, probe=self.probe)
            plan.staging_root.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001 - report tool and validation failures
            parent.state = "failed"
            parent.error = str(exc)
            parent.ended_at = time.time()
            for job, result, record in zip(plan.jobs, jobs, records):
                result.state = "failed"
                result.message = tr("预检未通过")
                record.state = "failed"
                record.message = result.message
                self._job_state(job.index, "failed", result.message)
            if batch_store is not None:
                batch_store.save(parent)
            return BatchReport(
                batch_id=plan.batch_id,
                state="failed",
                jobs=jobs,
                output_root=plan.output_root,
                started_at=started_mono,
                ended_at=time.monotonic(),
                error=str(exc),
                history_path=batch_store.root / f"{plan.batch_id}.json" if batch_store else None,
            )

        total = len(plan.jobs)
        for position, (job, result, record) in enumerate(zip(plan.jobs, jobs, records), 1):
            if self._cancel.is_set():
                result.state = "cancelled"
                result.message = tr("跟随批次取消")
                record.state = "cancelled"
                record.message = result.message
                self._job_state(job.index, result.state, result.message)
                continue
            self._job_state(job.index, "running", tr("第 {} / {} 项").format(position, total))
            self._progress(position - 1, total, job.label)
            hooks = self._scheduler_hooks(position, total, job.label)
            scheduler = Scheduler(
                registry=self.registry,
                workspace=self.workspace,
                hooks=hooks,
                max_workers=self.max_workers,
                use_cache=self.use_cache,
                record_history=self.record_history,
                history_limit=0,
                workflow_path=self.workflow_path,
                session_id=self.session_id,
            )
            self._current_scheduler = scheduler
            report: RunReport | None = None
            message = ""
            try:
                report = scheduler.run(
                    job.graph,
                    targets=list(plan.targets),
                    force=plan.force,
                    skip=plan.skip,
                )
                if report.state == "succeeded":
                    try:
                        published = _publish_outputs(job.outputs)
                    except OSError as exc:
                        report.state = "failed"
                        report.error = tr("发布输出失败: {}", exc)
                        published = ()
                        message = report.error
                    else:
                        result.outputs = published
                        message = tr("已完成")
                elif report.state == "cancelled":
                    message = tr("已取消")
                else:
                    message = report.error
                result.report = report
                result.state = report.state
                result.message = message
            except Exception as exc:  # noqa: BLE001 - one job must not abort the batch
                result.state = "failed"
                result.message = str(exc)
            finally:
                self._current_scheduler = None
            if report is not None and report.history_path is not None and history_store is not None:
                history_store.attach_to_batch(report.run_id, plan.batch_id, job.index)
                if result.state == "failed" and report.error:
                    history_store.mark_failed(report.run_id, report.error)
                if result.outputs:
                    report_dir = plan.staging_root
                    history_store.relocate_paths([(report_dir, plan.output_root)])
            record.state = result.state
            record.message = result.message
            record.run_id = report.run_id if report is not None else ""
            record.outputs = [str(path) for path in result.outputs]
            self._job_state(job.index, result.state, result.message)
            self._progress(position, total, job.label)
            parent.jobs = records
            if batch_store is not None:
                batch_store.save(parent)

        final_states = {item.state for item in jobs}
        if "failed" in final_states:
            state = "failed"
        elif self._cancel.is_set() or final_states == {"cancelled"}:
            state = "cancelled"
        else:
            state = "succeeded"
        errors = [f"{item.job.label}: {item.message}" for item in jobs if item.state == "failed"]
        parent.state = state
        parent.error = "; ".join(errors)
        parent.ended_at = time.time()
        if batch_store is not None:
            batch_store.save(parent)
        cleanup_staging(plan.staging_root)
        if history_store is not None:
            history_store.prune(preserve_batches=(plan.batch_id,))
        self._emit_final_node_states(plan, jobs)
        return BatchReport(
            batch_id=plan.batch_id,
            state=state,
            jobs=jobs,
            output_root=plan.output_root,
            started_at=started_mono,
            ended_at=time.monotonic(),
            error=parent.error,
            history_path=batch_store.root / f"{plan.batch_id}.json" if batch_store else None,
        )

    def _scheduler_hooks(self, position: int, total: int, label: str) -> SchedulerHooks:
        prefix = tr("第 {}/{} 项 · {} · ", position, total, label)

        def state(node_id: str, value: str, message: str) -> None:
            text = f"{prefix}{message}" if message else prefix.rstrip("· ")
            if self.hooks.node_state:
                self.hooks.node_state(node_id, value, text)

        def progress(node_id: str, value: float | None) -> None:
            if self.hooks.node_progress:
                self.hooks.node_progress(node_id, value)

        def progress_text(node_id: str, text: str) -> None:
            if self.hooks.node_progress_text:
                self.hooks.node_progress_text(node_id, text)

        def log(node_id: str, kind: str, message: str) -> None:
            if self.hooks.log:
                self.hooks.log(node_id, kind, prefix + message)

        return SchedulerHooks(
            node_state=state,
            node_progress=progress,
            node_progress_text=progress_text,
            log=log,
        )

    def _emit_final_node_states(
        self, plan: BatchPlan, jobs: list[BatchJobResult]
    ) -> None:
        if self.hooks.node_state is None:
            return
        succeeded = sum(item.state in {"succeeded", "cached", "replayed"} for item in jobs)
        failed = sum(item.state == "failed" for item in jobs)
        cancelled = sum(item.state == "cancelled" for item in jobs)
        parts = [tr("成功 {}", succeeded)]
        if failed:
            parts.append(tr("失败 {}", failed))
        if cancelled:
            parts.append(tr("取消 {}", cancelled))
        message = " · ".join(parts)
        state = "failed" if failed else ("cancelled" if cancelled else "succeeded")
        for node_id in sorted(plan.expanded_graph.ancestors(list(plan.targets))):
            self.hooks.node_state(node_id, state, message)

    def _job_state(self, index: int, state: str, message: str) -> None:
        if self.hooks.job_state:
            self.hooks.job_state(index, state, message)

    def _progress(self, done: int, total: int, label: str) -> None:
        if self.hooks.progress:
            self.hooks.progress(done, total, label)
