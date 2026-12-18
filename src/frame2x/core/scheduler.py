"""DAG scheduler.

Every run builds an execution plan from the target nodes (terminal nodes by
default), executes independent nodes concurrently and reports state changes
through plain callbacks so the GUI stays decoupled from the engine.

Results are looked up in the output cache before a node is submitted: a valid
manifest turns the node into CACHED without starting any external process, and
successful nodes write their manifest for the next run. Artefacts of a cached
node are produced inside its cache entry, so clearing the run directories no
longer invalidates the cache.

Node parameters and upstream outputs are snapshotted on the scheduler thread
before a node is submitted, so editing the graph while a run is in progress can
never change the inputs of a running node.
"""

from __future__ import annotations

import os
import shutil
import threading
import time
import traceback
import uuid
from collections.abc import Callable, Collection
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from .artifacts import ArtifactRegistry, cleanup_old_runs, data_path
from .cache import OutputCache, UncacheableError, serialize_data_value
from .data_types import DATA_TYPES
from .execution_signature import execution_signatures
from .executor import (
    ExecutionContext,
    ExecutionError,
    NodeCancelled,
    PreviewStream,
    cancel_timeout_seconds,
)
from .failures import migrate_legacy_failures
from .graph import GraphError, WorkflowGraph
from .groups import expand_workflow
from .history import ExecutionRecord, HistoryStore, RunHistory, artifact_for_output
from .i18n import tr
from .pseudo import (
    PSEUDO_NODE_TYPE,
    PseudoError,
    PseudoPinStore,
    pseudo_pin_owners,
    pseudo_snapshot,
)
from .registry import REGISTRY, NodeRegistry
from .run_log import RunLogWriter

NodeStateCallback = Callable[[str, str, str], None]
NodeProgressCallback = Callable[[str, float | None], None]
NodeProgressTextCallback = Callable[[str, str], None]
NodePreviewCallback = Callable[[PreviewStream], None]
NodeOutputCallback = Callable[[str, dict], None]
LogCallback = Callable[[str, str, str], None]


class NodeState(str, Enum):
    IDLE = "idle"
    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"
    SKIPPED = "skipped"
    SUCCEEDED = "succeeded"
    CACHED = "cached"
    REPLAYED = "replayed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"


@dataclass
class NodeRecord:
    node_id: str
    label: str
    state: NodeState = NodeState.IDLE
    message: str = ""
    error: str = ""
    cache_key: str = ""
    parameters: dict = field(default_factory=dict)
    variant: str = ""
    execution_signature: str = ""
    outputs: dict = field(default_factory=dict)
    started_at: float | None = None
    ended_at: float | None = None

    @property
    def elapsed(self) -> float:
        if self.started_at is None:
            return 0.0
        end = self.ended_at if self.ended_at is not None else time.monotonic()
        return end - self.started_at


@dataclass
class RunReport:
    run_id: str
    state: str
    records: dict[str, NodeRecord]
    outputs: dict[str, dict]
    run_dir: Path
    error: str = ""
    started_at: float = 0.0
    ended_at: float = 0.0
    history_path: Path | None = None

    @property
    def elapsed(self) -> float:
        return max(0.0, self.ended_at - self.started_at)


@dataclass
class SchedulerHooks:
    node_state: NodeStateCallback | None = None
    node_progress: NodeProgressCallback | None = None
    node_progress_text: NodeProgressTextCallback | None = None
    preview: NodePreviewCallback | None = None
    output: NodeOutputCallback | None = None
    log: LogCallback | None = None

    def state(self, node_id: str, state: NodeState, message: str = "") -> None:
        if self.node_state:
            self.node_state(node_id, state.value, message)

    def progress(self, node_id: str, value: float | None) -> None:
        if self.node_progress:
            self.node_progress(node_id, value)

    def progress_text(self, node_id: str, text: str) -> None:
        if self.node_progress_text:
            self.node_progress_text(node_id, text)

    def preview_stream(self, stream: PreviewStream) -> None:
        if self.preview:
            self.preview(stream)

    def node_output(self, node_id: str, outputs: dict) -> None:
        if self.output:
            self.output(node_id, dict(outputs))

    def emit_log(self, node_id: str, label: str, message: str) -> None:
        if self.log:
            self.log(node_id, label, message)


def _register_outputs(registry: ArtifactRegistry, definition, outputs: dict) -> None:
    for value in outputs.values():
        path = data_path(value)
        if path is not None:
            registry.register(path, definition.lifetime)


def summarize_outputs(outputs: dict) -> str:
    parts: list[str] = []
    for value in outputs.values():
        spec = DATA_TYPES.for_value(value)
        summary = spec.summary_of(value) if spec is not None else ""
        if summary:
            parts.append(summary)
    return " · ".join(parts)


def _retain_partial_from_env() -> bool:
    raw = os.environ.get("FRAME2X_RETAIN_PARTIAL", "")
    return raw.strip().lower() in {"1", "true", "yes", "on"}


class Scheduler:
    """Executes a workflow graph. One Scheduler instance per run."""

    def __init__(
        self,
        registry: NodeRegistry = REGISTRY,
        workspace: str | Path | None = None,
        hooks: SchedulerHooks | None = None,
        max_workers: int = 3,
        gpu_slots: int = 1,
        use_cache: bool = True,
        cache_limit_bytes: int | None = None,
        record_history: bool = True,
        history_limit: int | None = None,
        keep_runs: int | None = None,
        cancel_timeout: float | None = None,
        retain_partial: bool | None = None,
        workflow_path: str | Path | None = None,
        session_id: str = "",
    ) -> None:
        self.registry = registry
        self.workspace = Path(workspace) if workspace else None
        self.hooks = hooks or SchedulerHooks()
        self.max_workers = max(1, int(max_workers))
        self.gpu_semaphore = threading.BoundedSemaphore(max(1, int(gpu_slots)))
        self._cancel = threading.Event()
        self._run_id = ""
        self.use_cache = use_cache
        self.cache_limit_bytes = cache_limit_bytes
        self.record_history = record_history
        self.history_limit = history_limit
        self.keep_runs = keep_runs
        self.workflow_path = (
            Path(workflow_path).expanduser().resolve()
            if workflow_path is not None
            else None
        )
        self.session_id = str(session_id)
        self.cancel_timeout = (
            cancel_timeout_seconds() if cancel_timeout is None else max(0.01, float(cancel_timeout))
        )
        self.retain_partial = (
            _retain_partial_from_env() if retain_partial is None else bool(retain_partial)
        )
        self._active = False
        self._run_log_writer: RunLogWriter | None = None

    # ------------------------------------------------------------------ control
    def cancel(self) -> None:
        if self._cancel.is_set():
            return
        self._cancel.set()
        self._emit_log("", tr("运行"), tr("已请求取消"))

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    # ------------------------------------------------------------------ main
    def run(
        self,
        graph: WorkflowGraph,
        targets: list[str] | None = None,
        force: Collection[str] = (),
        skip: Collection[str] = (),
    ) -> RunReport:
        """Execute the target subgraph once at a time.

        A scheduler is not re-entrant: the GUI and CLI build a new instance for
        every run, and a second concurrent call is rejected instead of letting
        two runs share output/cache state.
        """
        if self._active:
            raise GraphError(tr("调度器已在运行，不能同时启动第二次运行"))
        self._active = True
        try:
            return self._run(graph, targets, force, skip)
        except Exception as exc:
            if self._run_log_writer is not None:
                self._emit_log("", tr("运行"), tr("运行失败: {}", exc))
                self._run_log_writer.finish("failed", str(exc))
            raise
        finally:
            if self._run_log_writer is not None:
                self._run_log_writer.close()
                self._run_log_writer = None
            self._active = False

    def _run(
        self,
        graph: WorkflowGraph,
        targets: list[str] | None = None,
        force: Collection[str] = (),
        skip: Collection[str] = (),
    ) -> RunReport:
        """Execute the target subgraph.

        Nodes listed in *force* ignore their manifest but still refresh it, so
        "rerun this node" reuses cached upstream results.
        """
        from ..paths import default_workspace

        started = time.monotonic()
        started_wall = time.time()
        self._run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
        workflow_id = graph.workflow_id
        workflow_revision = graph.revision
        workflow_digest = graph.digest()
        workflow_snapshot = graph.to_dict()
        workspace = (self.workspace or default_workspace()).resolve()
        history_store = (
            HistoryStore(workspace, self.history_limit) if self.record_history else None
        )
        pin_store = PseudoPinStore(
            workspace,
            workflow_id=workflow_id,
            workflow_path=self.workflow_path,
            session_id=self.session_id,
            workflow_graph=graph,
        )
        try:
            pin_store.sync_workflow(
                workflow_id,
                pseudo_pin_owners(graph, workspace=workspace),
                workflow_path=self.workflow_path,
                session_id=self.session_id,
            )
        except (OSError, TypeError, ValueError) as exc:
            self.hooks.emit_log("", tr("历史"), tr("同步历史产物固定失败: {}", exc))
        self._run_log_writer = (
            RunLogWriter(
                history_store.log_path(self._run_id),
                self._run_id,
                started_wall,
            )
            if history_store is not None
            else None
        )
        self._emit_log(
            "",
            tr("运行"),
            tr("开始运行 {} 个工作流目标", len(targets or graph.terminal_nodes())),
        )
        try:
            migrate_legacy_failures(workspace)
        except OSError as exc:
            self._emit_log("", tr("缓存"), tr("迁移旧失败标记失败: {}", exc))
        targets = list(targets or graph.terminal_nodes())
        if not targets:
            raise GraphError(tr("工作流中没有可执行的节点"))
        for node_id in targets:
            if node_id not in graph.nodes:
                raise GraphError(tr("运行目标不存在: {}", node_id))
        for edge in graph.active_edges():
            if edge.source_node not in graph.nodes or edge.target_node not in graph.nodes:
                raise GraphError(tr("工作流包含指向不存在节点的连接"))

        skipped = set(skip)
        if graph.groups:
            expanded, target_map = expand_workflow(graph)
            mapped: list[str] = []
            for target in targets:
                mapped.extend(target_map.get(target, [target]))
            mapped_skip: set[str] = set()
            for node_id in skipped:
                mapped_skip.update(target_map.get(node_id, [node_id]))
            graph = expanded
            targets = sorted(set(mapped))
            skipped = mapped_skip

        selected = graph.ancestors(targets)
        forced = {node_id for node_id in force if node_id in selected}
        skipped &= selected
        subset = WorkflowGraph(
            nodes={node_id: graph.nodes[node_id] for node_id in selected},
            edges=[
                edge
                for edge in graph.active_edges()
                if edge.source_node in selected and edge.target_node in selected
            ],
        )
        subset.check(self.registry)
        order = subset.topological_order()
        execution_snapshot = subset.to_dict()

        protected_paths = pin_store.protected_paths()
        cleanup = cleanup_old_runs(
            workspace,
            self.keep_runs,
            history_store,
            protected_paths=protected_paths,
        )
        if cleanup.removed:
            self._emit_log(
                "",
                tr("工作区"),
                tr(
                    "已清理 {} 个旧运行目录（释放 {:.1f} MB）",
                    len(cleanup.removed),
                    cleanup.freed_bytes / (1024 * 1024),
                ),
            )
        if cleanup.failures:
            self._emit_log(
                "", tr("工作区"), tr("有 {} 个旧运行目录未能清理", cleanup.failures)
            )
        run_dir = workspace / "runs" / self._run_id
        run_dir.mkdir(parents=True, exist_ok=True)

        records: dict[str, NodeRecord] = {}
        contexts: dict[str, dict] = {}
        for node_id in order:
            node = graph.nodes[node_id]
            definition = graph.definition_for(
                node.type,
                self.registry,
                node.definition_version,
                node=node,
            )
            if definition is None:
                raise GraphError(tr("未知的节点类型: {}", node.type))
            records[node_id] = NodeRecord(node_id=node_id, label=tr(definition.label))
            contexts[node_id] = {
                "definition": definition,
                "parameters": self.registry.current_parameters(definition, node),
                "inputs": {},
                "definition_version": node.definition_version,
                "variant": node.variant,
                "requested_resources": definition.resources.to_dict(),
                "actual_resources": {
                    "cpu_slots": max(1, definition.resources.cpu_slots),
                    "gpu_slots": max(0, definition.resources.gpu_slots),
                    "gpu_device": "",
                },
                "chunk": None,
            }
            self.hooks.state(node_id, NodeState.QUEUED, tr("等待执行"))

        signatures = execution_signatures(subset, self.registry)
        for node_id in order:
            records[node_id].parameters = dict(contexts[node_id]["parameters"])
            records[node_id].variant = str(contexts[node_id]["variant"])
            records[node_id].execution_signature = signatures.get(node_id, "")

        history_error_reported = False

        def write_history_progress() -> None:
            nonlocal history_error_reported
            if history_store is None or history_error_reported:
                return
            try:
                history = self._build_history(
                    self._run_id,
                    "running",
                    "",
                    started_wall,
                    time.time(),
                    order,
                    records,
                    contexts,
                    subset,
                    workflow_id,
                    workflow_revision,
                    workflow_digest,
                    workflow_snapshot,
                    execution_snapshot,
                )
                history_store.save(history, final=False)
            except (OSError, TypeError, ValueError) as exc:
                history_error_reported = True
                self._emit_log("", tr("历史"), tr("写入运行中历史失败: {}", exc))

        write_history_progress()

        deps: dict[str, set[str]] = {node_id: set() for node_id in selected}
        dependents: dict[str, list[str]] = {node_id: [] for node_id in selected}
        for edge in subset.edges:
            deps[edge.target_node].add(edge.source_node)
            dependents[edge.source_node].append(edge.target_node)

        pending: set[str] = set(selected)
        running: dict[Future, str] = {}
        running_inputs: dict[Future, list[Path]] = {}
        running_work_dirs: dict[Future, Path] = {}
        running_had_manifest: dict[Future, bool] = {}
        artifacts = ArtifactRegistry()
        outputs: dict[str, dict] = {}
        failures: dict[str, str] = {}
        cancelled_nodes: set[str] = set()
        skipped_nodes: set[str] = set()
        cancelling_nodes: set[str] = set()

        def release_cache_paths(paths, reason: str) -> None:
            if history_store is not None:
                history_store.release_under(paths, reason=reason)

        def mark_failure(key: str, node_id: str, label: str, reason: str) -> None:
            if not key:
                return
            try:
                cache.mark_failed(
                    key, node_id, label, reason, run_id=self._run_id
                )
            except OSError as exc:
                self._emit_log("", tr("缓存"), tr("写入失败标记失败: {}", exc))

        cache = OutputCache(
            workspace,
            enabled=self.use_cache,
            limit_bytes=self.cache_limit_bytes,
            on_release=release_cache_paths,
        )
        node_keys: dict[str, str] = {}
        used_keys: set[str] = set()
        finished_states = {
            NodeState.SUCCEEDED,
            NodeState.CACHED,
            NodeState.REPLAYED,
        }

        def cleanup_partial(work_dir: Path, had_manifest: bool) -> None:
            if self.retain_partial or had_manifest:
                return
            try:
                if work_dir.is_relative_to(run_dir):
                    shutil.rmtree(work_dir, ignore_errors=True)
                elif work_dir.parent.name == "products" and work_dir.parent.parent == cache.root:
                    # Cacheable nodes execute in a private stage. Preserve a
                    # stage that the worker already committed to a manifest;
                    # otherwise removing it cannot damage an older result.
                    key = work_dir.parent.parent.name
                    if cache.manifest_uses(key, work_dir):
                        return
                    shutil.rmtree(work_dir, ignore_errors=True)
            except (OSError, ValueError):
                pass

        def mark_cancelled(node_id: str) -> None:
            record = records[node_id]
            record.state = NodeState.CANCELLED
            record.message = tr("已取消")
            record.ended_at = time.monotonic()
            cancelled_nodes.add(node_id)
            self.hooks.state(node_id, NodeState.CANCELLED, record.message)

        def mark_skipped(node_id: str) -> None:
            record = records[node_id]
            record.state = NodeState.SKIPPED
            record.message = tr("已跳过")
            skipped_nodes.add(node_id)
            self.hooks.state(node_id, NodeState.SKIPPED, record.message)

        def propagate_skipped(skipped_id: str) -> None:
            stack = [skipped_id]
            seen: set[str] = set()
            while stack:
                current = stack.pop()
                for child in dependents.get(current, []):
                    if child in seen or child not in pending:
                        continue
                    seen.add(child)
                    pending.discard(child)
                    record = records[child]
                    record.state = NodeState.BLOCKED
                    record.message = tr("上游节点已跳过")
                    self.hooks.state(child, NodeState.BLOCKED, record.message)
                    stack.append(child)

        def propagate_blocked(failed_id: str) -> None:
            stack = [failed_id]
            seen: set[str] = set()
            while stack:
                current = stack.pop()
                for child in dependents.get(current, []):
                    if child in seen or child not in pending:
                        continue
                    seen.add(child)
                    pending.discard(child)
                    record = records[child]
                    record.state = NodeState.BLOCKED
                    record.message = tr("上游失败，已阻断")
                    self.hooks.state(child, NodeState.BLOCKED, record.message)
                    stack.append(child)

        with ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="frame2x") as pool:
            while pending or running:
                if self._cancel.is_set() and pending:
                    for node_id in sorted(pending):
                        mark_cancelled(node_id)
                    pending.clear()
                elif skipped:
                    for node_id in order:
                        if node_id in pending and node_id in skipped:
                            pending.discard(node_id)
                            mark_skipped(node_id)
                            propagate_skipped(node_id)
                    skipped.clear()

                if self._cancel.is_set():
                    for future, node_id in running.items():
                        record = records[node_id]
                        if record.state == NodeState.RUNNING:
                            record.state = NodeState.CANCELLING
                            record.message = tr("正在取消…")
                            cancelling_nodes.add(node_id)
                            self.hooks.state(
                                node_id, NodeState.CANCELLING, record.message
                            )

                ready = [
                    node_id
                    for node_id in order
                    if node_id in pending
                    and all(records[dep].state in finished_states for dep in deps[node_id])
                ]
                progressed = False
                while ready and len(running) < self.max_workers and not self._cancel.is_set():
                    node_id = ready.pop(0)
                    if node_id not in pending:
                        continue
                    pending.discard(node_id)
                    record = records[node_id]
                    node = graph.nodes[node_id]
                    context = contexts[node_id]
                    definition = context["definition"]
                    parameters = context["parameters"]
                    inputs: dict = {}
                    input_keys: dict[str, str] = {}
                    snapshot_error = ""
                    for edge in subset.edges:
                        if edge.target_node != node_id:
                            continue
                        upstream = outputs.get(edge.source_node)
                        if upstream is None or edge.source_port not in upstream:
                            snapshot_error = tr(
                                "上游节点 {} 没有可用输出",
                                records[edge.source_node].label,
                            )
                            break
                        inputs[edge.target_port] = upstream[edge.source_port]
                        input_keys[edge.target_port] = node_keys.get(edge.source_node, "")
                    if snapshot_error:
                        record.state = NodeState.BLOCKED
                        record.message = snapshot_error
                        self.hooks.state(node_id, NodeState.BLOCKED, snapshot_error)
                        propagate_blocked(node_id)
                        continue
                    format_error = subset.input_format_error(
                        node_id, inputs, self.registry
                    )
                    if format_error:
                        record.state = NodeState.FAILED
                        record.error = format_error
                        record.message = format_error
                        failures[node_id] = format_error
                        self._emit_log(
                            node_id, record.label, tr("失败: {}", format_error)
                        )
                        self.hooks.state(node_id, NodeState.FAILED, format_error)
                        propagate_blocked(node_id)
                        continue
                    context["inputs"] = dict(inputs)
                    if node.type == PSEUDO_NODE_TYPE:
                        snapshot = pseudo_snapshot(node)
                        try:
                            if snapshot is None:
                                raise PseudoError(tr("历史节点描述无效"))
                            snapshot.validate_available(workspace=workspace)
                            replayed = snapshot.output_values()
                        except PseudoError as exc:
                            record.state = NodeState.FAILED
                            record.error = str(exc)
                            record.message = str(exc)
                            failures[node_id] = record.message
                            self._emit_log(node_id, record.label, tr("失败: {}", exc))
                            self.hooks.state(
                                node_id, NodeState.FAILED, record.message
                            )
                            propagate_blocked(node_id)
                            continue
                        record.outputs = replayed
                        outputs[node_id] = replayed
                        _register_outputs(artifacts, definition, replayed)
                        self.hooks.node_output(node_id, replayed)
                        record.state = NodeState.REPLAYED
                        record.message = (
                            summarize_outputs(replayed)
                            or tr("已加载历史产物")
                        )
                        self.hooks.progress(node_id, 1.0)
                        self.hooks.state(
                            node_id, NodeState.REPLAYED, record.message
                        )
                        self._emit_log(
                            node_id,
                            record.label,
                            tr("使用运行 {} 的历史产物", snapshot.source_run_id),
                        )
                        progressed = True
                        write_history_progress()
                        continue
                    cacheable = (
                        bool(definition.cacheable_when(dict(parameters)))
                        if definition.cacheable_when is not None
                        else True
                    )
                    key = (
                        cache.fingerprint(
                            definition,
                            parameters,
                            input_keys,
                            definition_version=max(
                                node.definition_version, definition.version
                            ),
                            variant=node.variant,
                            interface_digest=definition.interface_digest(),
                        )
                        if cacheable and all(input_keys.values())
                        else ""
                    )
                    record.cache_key = key
                    failure = cache.failure(key) if key else None
                    blocked_by_failure = failure is not None
                    if blocked_by_failure:
                        self._emit_log(
                            node_id,
                            record.label,
                            tr("上次执行失败，旧缓存被阻止；本次重新执行"),
                        )
                    cached = (
                        None
                        if node_id in forced or blocked_by_failure
                        else cache.load(key)
                    )
                    if cached is not None:
                        node_keys[node_id] = key
                        used_keys.add(key)
                        record.outputs = cached
                        _register_outputs(artifacts, definition, cached)
                        outputs[node_id] = cached
                        self.hooks.node_output(node_id, cached)
                        record.state = NodeState.CACHED
                        record.message = summarize_outputs(cached) or tr("缓存命中")
                        self.hooks.progress(node_id, 1.0)
                        self.hooks.state(node_id, NodeState.CACHED, record.message)
                        self._emit_log(
                            node_id,
                            record.label,
                            tr("命中输出缓存（{}），跳过执行", key[:12]),
                        )
                        progressed = True
                        write_history_progress()
                        continue
                    node_keys[node_id] = key
                    if key:
                        used_keys.add(key)
                    work_dir = (
                        cache.staging_dir(key)
                        if key and cache.enabled
                        else run_dir / node_id
                    )
                    cache_job = (
                        (
                            cache,
                            key,
                            input_keys,
                            node_id not in forced and not blocked_by_failure,
                        )
                        if key and cache.enabled
                        else None
                    )
                    input_paths = [
                        artifacts.acquire(path)
                        for value in inputs.values()
                        if (path := data_path(value)) is not None
                    ]
                    record.state = NodeState.RUNNING
                    record.started_at = time.monotonic()
                    record.message = tr("执行中")
                    self.hooks.state(node_id, NodeState.RUNNING, record.message)
                    self.hooks.progress(node_id, 0.0)
                    had_manifest = bool(
                        key and cache.enabled and (cache.root / key / "manifest.json").is_file()
                    )
                    future = pool.submit(
                        self._execute_node,
                        node,
                        definition,
                        parameters,
                        inputs,
                        work_dir,
                        workspace,
                        cache_job,
                    )
                    running[future] = node_id
                    running_inputs[future] = input_paths
                    running_work_dirs[future] = work_dir
                    running_had_manifest[future] = had_manifest

                if not running:
                    if pending and progressed:
                        # every ready node came from the cache: recompute the
                        # ready set with the newly available outputs
                        continue
                    if pending:
                        for node_id in sorted(pending):
                            record = records[node_id]
                            record.state = NodeState.BLOCKED
                            record.message = tr("依赖未满足")
                            self.hooks.state(node_id, NodeState.BLOCKED, record.message)
                        pending.clear()
                    break

                done, _ = wait(list(running.keys()), timeout=0.2, return_when=FIRST_COMPLETED)
                if self._cancel.is_set():
                    for future, node_id in running.items():
                        record = records[node_id]
                        if record.state == NodeState.RUNNING:
                            record.state = NodeState.CANCELLING
                            record.message = tr("正在取消…")
                            cancelling_nodes.add(node_id)
                            self.hooks.state(
                                node_id, NodeState.CANCELLING, record.message
                            )
                for future in done:
                    node_id = running.pop(future)
                    for path in running_inputs.pop(future, []):
                        artifacts.release(path)
                    work_dir = running_work_dirs.pop(future, run_dir / node_id)
                    had_manifest = running_had_manifest.pop(future, False)
                    record = records[node_id]
                    record.ended_at = time.monotonic()
                    try:
                        result = future.result()
                    except NodeCancelled:
                        cleanup_partial(work_dir, had_manifest)
                        mark_cancelled(node_id)
                    except ExecutionError as exc:
                        cleanup_partial(work_dir, had_manifest)
                        if self._cancel.is_set():
                            mark_cancelled(node_id)
                            continue
                        record.state = NodeState.FAILED
                        record.error = str(exc)
                        record.message = str(exc).splitlines()[0][:160]
                        failures[node_id] = record.message
                        mark_failure(
                            node_keys.get(node_id, ""),
                            node_id,
                            record.label,
                            record.error,
                        )
                        self._emit_log(
                            node_id, record.label, tr("失败: {}", exc)
                        )
                        self.hooks.state(node_id, NodeState.FAILED, record.message)
                        propagate_blocked(node_id)
                    except Exception as exc:  # noqa: BLE001 - unexpected executor bugs fail the node, not the run
                        cleanup_partial(work_dir, had_manifest)
                        if self._cancel.is_set():
                            mark_cancelled(node_id)
                            continue
                        record.state = NodeState.FAILED
                        record.error = traceback.format_exc()
                        record.message = tr("内部错误: {}", exc)
                        failures[node_id] = record.message
                        mark_failure(
                            node_keys.get(node_id, ""),
                            node_id,
                            record.label,
                            record.error,
                        )
                        self._emit_log(node_id, record.label, record.error)
                        self.hooks.state(node_id, NodeState.FAILED, record.message)
                        propagate_blocked(node_id)
                    else:
                        if self._cancel.is_set():
                            cleanup_partial(work_dir, had_manifest)
                            mark_cancelled(node_id)
                        else:
                            record.outputs = result or {}
                            if not cache.enabled:
                                try:
                                    cache.clear_failed(node_keys.get(node_id, ""))
                                except OSError:
                                    pass
                            _register_outputs(artifacts, definition, record.outputs)
                            outputs[node_id] = record.outputs
                            self.hooks.node_output(node_id, record.outputs)
                            record.state = NodeState.SUCCEEDED
                            record.message = summarize_outputs(record.outputs) or tr("完成")
                            self.hooks.progress(node_id, 1.0)
                            self.hooks.state(node_id, NodeState.SUCCEEDED, record.message)

                write_history_progress()

        active = artifacts.active()
        if active:
            self._emit_log(
                "", tr("运行"), tr("警告: 仍有 {} 个产物被引用", len(active))
            )
        evicted = cache.enforce_limit(
            used_keys, protected_keys=pin_store.protected_cache_keys()
        )
        if evicted:
            self._emit_log(
                "", tr("缓存"), tr("已淘汰 {} 个旧缓存条目", len(evicted))
            )
        ended = time.monotonic()
        ended_wall = time.time()
        if failures:
            state = "failed"
            error = "; ".join(f"{records[n].label}: {msg}" for n, msg in failures.items())
        elif self._cancel.is_set() or cancelled_nodes:
            state = "cancelled"
            error = tr("运行已取消")
        elif any(r.state == NodeState.BLOCKED for r in records.values()):
            state = "failed"
            error = tr("部分节点因依赖未满足而未能执行")
        else:
            state = "succeeded"
            error = ""
        history_path = None
        if history_store is not None:
            try:
                history = self._build_history(
                    self._run_id,
                    state,
                    error,
                    started_wall,
                    ended_wall,
                    order,
                    records,
                    contexts,
                    subset,
                    workflow_id,
                    workflow_revision,
                    workflow_digest,
                    workflow_snapshot,
                    execution_snapshot,
                )
                history_path = history_store.save(history)
            except (OSError, TypeError, ValueError) as exc:
                self._emit_log("", tr("历史"), tr("写入执行历史失败: {}", exc))
        if self._run_log_writer is not None:
            self._run_log_writer.finish(state, error)

        return RunReport(
            run_id=self._run_id,
            state=state,
            records=records,
            outputs=outputs,
            run_dir=run_dir,
            error=error,
            started_at=started,
            ended_at=ended,
            history_path=history_path,
        )

    def _build_history(
        self,
        run_id: str,
        state: str,
        error: str,
        started_wall: float,
        ended_wall: float,
        order: list[str],
        records: dict[str, NodeRecord],
        contexts: dict[str, dict],
        subset: WorkflowGraph,
        workflow_id: str,
        workflow_revision: int,
        graph_digest: str,
        workflow_snapshot: dict[str, Any] | None = None,
        execution_snapshot: dict[str, Any] | None = None,
    ) -> RunHistory:
        executions: list[ExecutionRecord] = []
        for node_id in order:
            record = records[node_id]
            context = contexts.get(node_id, {})
            definition = context.get("definition")
            parameters = dict(context.get("parameters") or {})
            artifacts = []
            if record.state in {
                NodeState.SUCCEEDED,
                NodeState.CACHED,
                NodeState.REPLAYED,
            }:
                for port, value in record.outputs.items():
                    artifact = artifact_for_output(
                        run_id, node_id, port, definition, value
                    )
                    if artifact is not None:
                        artifacts.append(artifact)
            output_details: dict[str, dict[str, Any]] = {}
            if definition is not None:
                artifact_by_port = {
                    artifact.port: artifact for artifact in artifacts
                }
                for port in definition.interface(context.get("variant", "")).outputs:
                    value = record.outputs.get(port.id)
                    encoded = None
                    if value is not None:
                        try:
                            encoded = serialize_data_value(value)
                        except (TypeError, ValueError, UncacheableError):
                            encoded = None
                    artifact = artifact_by_port.get(port.id)
                    output_details[port.id] = {
                        "label": port.label,
                        "type": port.type,
                        "optional": bool(port.optional),
                        "value": encoded,
                        "artifact_id": artifact.id if artifact is not None else "",
                    }
            inputs: dict[str, dict] = {}
            for edge in subset.edges:
                if edge.target_node != node_id:
                    continue
                upstream = contexts.get(edge.source_node, {}).get("definition")
                source_port = (
                    upstream.output_port(edge.source_port) if upstream is not None else None
                )
                inputs[edge.target_port] = {
                    "node_id": edge.source_node,
                    "label": (
                        records[edge.source_node].label
                        if edge.source_node in records
                        else ""
                    ),
                    "port": edge.source_port,
                    "artifact_id": f"{run_id}:{edge.source_node}:{edge.source_port}",
                    "type": source_port.type if source_port is not None else "",
                }
            executions.append(
                ExecutionRecord(
                    node_id=node_id,
                    node_type=definition.type if definition is not None else "",
                    label=record.label,
                    state=record.state.value,
                    message=record.message,
                    error=record.error,
                    duration=record.elapsed,
                    cached=record.state == NodeState.CACHED,
                    cache_key=record.cache_key,
                    definition_version=max(
                        1, int(context.get("definition_version", 1) or 1)
                    ),
                    variant=str(context.get("variant", "")),
                    execution_id=f"{run_id}:{node_id}",
                    requested_resources=dict(
                        context.get("requested_resources") or {}
                    ),
                    actual_resources=dict(context.get("actual_resources") or {}),
                    chunk=(
                        dict(context["chunk"])
                        if isinstance(context.get("chunk"), dict)
                        else None
                    ),
                    parameters=parameters,
                    inputs=inputs,
                    outputs=output_details,
                    artifacts=artifacts,
                )
            )
        return RunHistory(
            run_id=run_id,
            state=state,
            started_at=started_wall,
            ended_at=ended_wall,
            records=executions,
            error=error,
            workflow_id=workflow_id,
            workflow_revision=workflow_revision,
            graph_digest=graph_digest,
            workflow_snapshot=workflow_snapshot,
            execution_snapshot=execution_snapshot,
        )

    def _emit_log(self, node_id: str, label: str, message: str) -> None:
        if self._run_log_writer is not None:
            self._run_log_writer.write(node_id, label, message)
        self.hooks.emit_log(node_id, label, message)

    # ------------------------------------------------------------------ node
    def _execute_node(
        self, node, definition, parameters, inputs, work_dir, workspace, cache_job
    ) -> dict:
        if definition.executor is None:
            raise ExecutionError(tr("节点 {} 没有执行器", definition.label))
        ctx = ExecutionContext(
            node_id=node.id,
            label=tr(definition.label),
            work_dir=work_dir,
            workspace=workspace,
            cancel_event=self._cancel,
            log=lambda message: self._emit_log(node.id, tr(definition.label), message),
            progress=lambda value: self.hooks.progress(node.id, value),
            progress_detail=lambda text: self.hooks.progress_text(node.id, text),
            cancel_timeout=self.cancel_timeout,
            preview=lambda stream: self.hooks.preview_stream(stream),
        )

        def execute() -> dict:
            executor = definition.executor()
            if getattr(executor, "gpu", False):
                with self.gpu_semaphore:
                    return executor.run(node, parameters, inputs, ctx)
            return executor.run(node, parameters, inputs, ctx)

        if cache_job is None:
            return execute()
        cache, key, input_keys, allow_reuse = cache_job
        # Two identical nodes in one graph share a key and therefore a product
        # directory: let the first one run and reuse its manifest afterwards.
        # A forced rerun must ignore that manifest as well.
        with cache.lock(key):
            existing = cache.load(key) if allow_reuse else None
            if existing is not None:
                cache.cleanup_stages(key, work_dir)
                ctx.log(tr("命中输出缓存，复用已有产物"))
                return existing
            result = execute()
            try:
                cache.store(
                    key,
                    definition,
                    parameters,
                    input_keys,
                    result,
                    definition_version=max(
                        node.definition_version, definition.version
                    ),
                    variant=node.variant,
                    interface_digest=definition.interface_digest(),
                )
                cache.cleanup_stages(key, work_dir)
            except (OSError, UncacheableError) as exc:
                ctx.log(tr("缓存未写入: {}", exc))
            return result
