"""Persistent execution history for finished runs.

History is intentionally separate from the run/cache directories: cleaning
intermediate files must not erase the record of what ran, and cache eviction
must only change an artefact's status. Each run writes one JSON file with the
parameter snapshot, provenance and output artefacts of every node.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import __version__ as APP_VERSION
from .batch_history import BatchHistoryStore
from .data_types import DATA_TYPES
from .i18n import tr
from .migrations import MigrationError, identity, migrate, register_format
from .registry import NodeDefinition
from .run_log import RunLogEntry, load_run_log
from .settings import DEFAULT_MAX_RUNS, load_quiet

HISTORY_FORMAT = "frame2x.history"
HISTORY_VERSION = 7
HISTORY_DIRNAME = "history"


def history_v6_to_v7(payload: dict[str, Any]) -> dict[str, Any]:
    """Attach normal runs to their parent batch when applicable."""
    result = dict(payload)
    result.setdefault("batch_id", "")
    result.setdefault("batch_index", 0)
    return result


def history_v5_to_v6(payload: dict[str, Any]) -> dict[str, Any]:
    """Add workflow snapshots and typed output provenance."""
    result = dict(payload)
    result.setdefault("workflow_snapshot", None)
    result.setdefault("execution_snapshot", None)
    records = []
    for raw in payload.get("records") or []:
        if not isinstance(raw, dict):
            records.append(raw)
            continue
        record = dict(raw)
        record.setdefault("outputs", {})
        records.append(record)
    result["records"] = records
    return result


def history_v4_to_v5(payload: dict[str, Any]) -> dict[str, Any]:
    """Add explicit execution IDs."""
    result = dict(payload)
    run_id = str(payload.get("run_id", ""))
    records = []
    for raw in payload.get("records") or []:
        if not isinstance(raw, dict):
            records.append(raw)
            continue
        record = dict(raw)
        node_id = str(record.get("node_id", ""))
        record.setdefault("execution_id", f"{run_id}:{node_id}")
        records.append(record)
    result["records"] = records
    return result


def history_v3_to_v4(payload: dict[str, Any]) -> dict[str, Any]:
    """Split the old generic resources field into requested/actual."""
    result = dict(payload)
    records = []
    for raw in payload.get("records") or []:
        if not isinstance(raw, dict):
            records.append(raw)
            continue
        record = dict(raw)
        resources = record.pop("resources", {})
        record.setdefault(
            "requested_resources", resources if isinstance(resources, dict) else {}
        )
        record.setdefault("actual_resources", {})
        records.append(record)
    result["records"] = records
    return result


register_format(
    HISTORY_FORMAT,
    HISTORY_VERSION,
    {
        1: identity,
        2: identity,
        3: history_v3_to_v4,
        4: history_v4_to_v5,
        5: history_v5_to_v6,
        6: history_v6_to_v7,
    },
    "执行历史",
)

AVAILABLE = "available"
RELEASED = "released"
DELETED = "deleted"
MISSING = "missing"
_EXPLICIT_STATUSES = {RELEASED, DELETED}


class ArtifactInUseError(RuntimeError):
    """A history artifact cannot be deleted because another record uses it."""


@dataclass(frozen=True)
class HistoryDeleteResult:
    """Outcome of deleting one or more execution history records."""

    deleted: int = 0
    kept: int = 0
    failed: int = 0


def _is_within(path: Path, base: Path) -> bool:
    try:
        return path == base or path.is_relative_to(base)
    except ValueError:
        return False


def history_max_runs() -> int:
    """How many run files to keep; 0 or less keeps all of them."""
    raw = os.environ.get("FRAME2X_HISTORY_MAX_RUNS")
    if raw is not None and raw.strip():
        try:
            return max(0, int(raw))
        except ValueError:
            return DEFAULT_MAX_RUNS
    return max(0, load_quiet().runtime.history_max_runs)


@dataclass
class ArtifactRecord:
    """One output committed by a node execution."""

    id: str
    node_id: str
    port: str
    type: str
    path: Path
    lifetime: str = "temporary"
    status: str = AVAILABLE
    reason: str = ""
    size: int = 0
    mtime_ns: int = 0
    is_dir: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "node_id": self.node_id,
            "port": self.port,
            "type": self.type,
            "path": str(self.path),
            "lifetime": self.lifetime,
            "status": self.status,
            "reason": self.reason,
            "size": self.size,
            "mtime_ns": self.mtime_ns,
            "is_dir": self.is_dir,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> ArtifactRecord:
        return cls(
            id=str(payload["id"]),
            node_id=str(payload["node_id"]),
            port=str(payload["port"]),
            type=str(payload.get("type", "")),
            path=Path(str(payload["path"])),
            lifetime=str(payload.get("lifetime", "temporary")),
            status=str(payload.get("status", AVAILABLE)),
            reason=str(payload.get("reason", "")),
            size=int(payload.get("size", 0) or 0),
            mtime_ns=int(payload.get("mtime_ns", 0) or 0),
            is_dir=bool(payload.get("is_dir", False)),
        )

    def current_status(self) -> str:
        """Stored release/delete wins; otherwise check the filesystem."""
        if self.status in _EXPLICIT_STATUSES:
            return self.status
        try:
            stat = self.path.stat()
        except OSError:
            return MISSING
        if self.is_dir:
            return AVAILABLE if self.path.is_dir() else MISSING
        if not self.path.is_file():
            return MISSING
        if self.size and stat.st_size != self.size:
            return MISSING
        if self.mtime_ns and stat.st_mtime_ns != self.mtime_ns:
            return MISSING
        return AVAILABLE


@dataclass
class ExecutionRecord:
    """One node execution inside a run."""

    node_id: str
    node_type: str
    label: str
    state: str
    message: str = ""
    error: str = ""
    duration: float = 0.0
    cached: bool = False
    cache_key: str = ""
    definition_version: int = 1
    variant: str = ""
    execution_id: str = ""
    requested_resources: dict[str, Any] = field(default_factory=dict)
    actual_resources: dict[str, Any] = field(default_factory=dict)
    chunk: dict[str, Any] | None = None
    parameters: dict[str, Any] = field(default_factory=dict)
    inputs: dict[str, Any] = field(default_factory=dict)
    outputs: dict[str, Any] = field(default_factory=dict)
    artifacts: list[ArtifactRecord] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "node_type": self.node_type,
            "label": self.label,
            "state": self.state,
            "message": self.message,
            "error": self.error,
            "duration": self.duration,
            "cached": self.cached,
            "cache_key": self.cache_key,
            "definition_version": self.definition_version,
            "variant": self.variant,
            "execution_id": self.execution_id,
            "requested_resources": self.requested_resources,
            "actual_resources": self.actual_resources,
            "chunk": self.chunk,
            "parameters": self.parameters,
            "inputs": self.inputs,
            "outputs": self.outputs,
            "artifacts": [artifact.to_dict() for artifact in self.artifacts],
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> ExecutionRecord:
        return cls(
            node_id=str(payload["node_id"]),
            node_type=str(payload.get("node_type", "")),
            label=str(payload.get("label", "")),
            state=str(payload.get("state", "")),
            message=str(payload.get("message", "")),
            error=str(payload.get("error", "")),
            duration=float(payload.get("duration", 0.0) or 0.0),
            cached=bool(payload.get("cached", False)),
            cache_key=str(payload.get("cache_key", "")),
            definition_version=max(1, int(payload.get("definition_version", 1) or 1)),
            variant=str(payload.get("variant", "")),
            execution_id=str(payload.get("execution_id", "")),
            requested_resources=dict(
                payload.get("requested_resources", payload.get("resources")) or {}
            ),
            actual_resources=dict(payload.get("actual_resources") or {}),
            chunk=(
                dict(payload["chunk"])
                if isinstance(payload.get("chunk"), dict)
                else None
            ),
            parameters=dict(payload.get("parameters") or {}),
            inputs=dict(payload.get("inputs") or {}),
            outputs=dict(payload.get("outputs") or {}),
            artifacts=[
                ArtifactRecord.from_dict(item)
                for item in payload.get("artifacts") or []
            ],
        )


@dataclass
class RunHistory:
    """One run, persisted as <workspace>/history/<run-id>.json."""

    run_id: str
    state: str
    started_at: float
    ended_at: float
    records: list[ExecutionRecord] = field(default_factory=list)
    error: str = ""
    app_version: str = APP_VERSION
    workflow_id: str = ""
    workflow_revision: int = 0
    graph_digest: str = ""
    workflow_snapshot: dict[str, Any] | None = None
    execution_snapshot: dict[str, Any] | None = None
    batch_id: str = ""
    batch_index: int = 0

    @property
    def duration(self) -> float:
        return max(0.0, self.ended_at - self.started_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": HISTORY_FORMAT,
            "version": HISTORY_VERSION,
            "run_id": self.run_id,
            "state": self.state,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "error": self.error,
            "app_version": self.app_version,
            "workflow_id": self.workflow_id,
            "workflow_revision": self.workflow_revision,
            "graph_digest": self.graph_digest,
            "workflow_snapshot": self.workflow_snapshot,
            "execution_snapshot": self.execution_snapshot,
            "batch_id": self.batch_id,
            "batch_index": self.batch_index,
            "records": [record.to_dict() for record in self.records],
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RunHistory | None:
        if not isinstance(payload, dict):
            return None
        try:
            payload = migrate(payload, HISTORY_FORMAT)
        except MigrationError:
            return None
        try:
            return cls(
                run_id=str(payload["run_id"]),
                state=str(payload.get("state", "")),
                started_at=float(payload.get("started_at", 0.0) or 0.0),
                ended_at=float(payload.get("ended_at", 0.0) or 0.0),
                error=str(payload.get("error", "")),
                app_version=str(payload.get("app_version", "")),
                workflow_id=str(payload.get("workflow_id", "")),
                workflow_revision=max(
                    0, int(payload.get("workflow_revision", 0) or 0)
                ),
                graph_digest=str(payload.get("graph_digest", "")),
                workflow_snapshot=(
                    dict(payload["workflow_snapshot"])
                    if isinstance(payload.get("workflow_snapshot"), dict)
                    else None
                ),
                execution_snapshot=(
                    dict(payload["execution_snapshot"])
                    if isinstance(payload.get("execution_snapshot"), dict)
                    else None
                ),
                batch_id=str(payload.get("batch_id", "")),
                batch_index=max(0, int(payload.get("batch_index", 0) or 0)),
                records=[
                    ExecutionRecord.from_dict(item)
                    for item in payload.get("records") or []
                ],
            )
        except (KeyError, TypeError, ValueError):
            return None


def artifact_for_output(
    run_id: str,
    node_id: str,
    port: str,
    definition: NodeDefinition | None,
    value: Any,
) -> ArtifactRecord | None:
    """Describe a typed node output, if it has a filesystem location."""
    spec = DATA_TYPES.for_value(value)
    if spec is None:
        return None
    raw_path = spec.path_of(value)
    if raw_path is None:
        return None
    path = raw_path.expanduser().resolve()
    kind = spec.artifact_kind
    is_dir = spec.is_directory
    size = 0
    mtime_ns = 0
    try:
        stat = path.stat()
    except OSError:
        pass
    else:
        mtime_ns = stat.st_mtime_ns
        if is_dir:
            try:
                size = sum(
                    item.stat().st_size
                    for item in path.rglob("*")
                    if item.is_file()
                )
            except OSError:
                size = 0
        else:
            size = stat.st_size
    return ArtifactRecord(
        id=f"{run_id}:{node_id}:{port}",
        node_id=node_id,
        port=port,
        type=kind,
        path=path,
        lifetime=definition.lifetime if definition is not None else "temporary",
        size=size,
        mtime_ns=mtime_ns,
        is_dir=is_dir,
    )


class HistoryStore:
    """Reads and writes run history for one workspace."""

    _lock = threading.Lock()

    def __init__(self, workspace: str | Path, max_runs: int | None = None) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.root = self.workspace / HISTORY_DIRNAME
        self.max_runs = history_max_runs() if max_runs is None else max(0, int(max_runs))

    # ------------------------------------------------------------------ write
    def log_path(self, run_id: str) -> Path:
        return self.root / f"{run_id}.log.jsonl"

    def load_log(self, run_id: str) -> list[RunLogEntry]:
        return load_run_log(self.log_path(run_id))

    def delete_runs(
        self,
        run_ids: Iterable[str],
        *,
        keep_run_ids: Collection[str] = (),
    ) -> HistoryDeleteResult:
        """Delete run JSON and log files while preserving requested IDs."""
        keep = {str(run_id) for run_id in keep_run_ids}
        unique_ids = list(dict.fromkeys(str(run_id) for run_id in run_ids))
        deleted = 0
        kept = 0
        failed = 0
        with self._lock:
            for run_id in unique_ids:
                if not run_id or "/" in run_id or "\\" in run_id:
                    failed += 1
                    continue
                json_path = self.root / f"{run_id}.json"
                log_path = self.log_path(run_id)
                if not json_path.is_file() and not log_path.is_file():
                    continue
                if run_id in keep:
                    kept += 1
                    continue
                errors = False
                for path in (log_path, json_path):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        errors = True
                if errors:
                    failed += 1
                else:
                    deleted += 1
        self._drop_orphan_batches()
        return HistoryDeleteResult(deleted=deleted, kept=kept, failed=failed)

    def clear(self, *, keep_run_ids: Collection[str] = ()) -> HistoryDeleteResult:
        """Clear retained runs, logs, and batch parents."""
        if not self.root.is_dir():
            return HistoryDeleteResult()
        run_ids = {path.stem for path in self.root.glob("*.json")}
        run_ids.update(
            path.name.removesuffix(".log.jsonl")
            for path in self.root.glob("*.log.jsonl")
        )
        result = self.delete_runs(run_ids, keep_run_ids=keep_run_ids)
        if not keep_run_ids:
            batches = BatchHistoryStore(self.workspace)
            if batches.root.is_dir():
                for path in batches.root.glob("*.json"):
                    path.unlink(missing_ok=True)
        return result

    def save(self, history: RunHistory, *, final: bool = True) -> Path:
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            path = self.root / f"{history.run_id}.json"
            self._write(path, history.to_dict())
            if final:
                self._mark_overwritten(history)
                self._prune()
            return path

    def mark_stale_running(self) -> int:
        """Mark records left in the running state by a previous process."""
        changed = 0
        with self._lock:
            if not self.root.is_dir():
                return 0
            for path in self.root.glob("*.json"):
                payload = self._read(path)
                if payload is None or payload.get("state") != "running":
                    continue
                payload["state"] = "interrupted"
                payload["ended_at"] = time.time()
                payload["error"] = payload.get("error") or tr("上次运行未正常结束")
                self._write(path, payload)
                changed += 1
        return changed

    def _mark_overwritten(self, history: RunHistory) -> None:
        """Flag older artefacts whose path the new run has replaced."""
        new_paths = {
            str(artifact.path)
            for artifact in self._artifacts(history)
            if artifact.status == AVAILABLE and not self._is_cache_path(artifact.path)
        }
        if not new_paths:
            return
        for path in self.root.glob("*.json"):
            if path.stem == history.run_id:
                continue
            payload = self._read(path)
            if payload is None:
                continue
            changed = False
            for record in payload.get("records") or []:
                for artifact in record.get("artifacts") or []:
                    if artifact.get("status") != AVAILABLE:
                        continue
                    artifact_path = Path(str(artifact.get("path", "")))
                    if str(artifact_path) not in new_paths:
                        continue
                    artifact["status"] = RELEASED
                    artifact["reason"] = "overwritten"
                    changed = True
            if changed:
                self._write(path, payload)

    def release_under(
        self,
        paths: list[str | Path],
        *,
        status: str = RELEASED,
        reason: str = "",
    ) -> int:
        """Mark artefacts under the given paths as released or deleted."""
        if status not in _EXPLICIT_STATUSES:
            raise ValueError(tr("不支持的产物状态: {}", status))
        bases = [Path(path).expanduser().resolve() for path in paths]
        if not bases:
            return 0
        changed = 0
        with self._lock:
            for path in self.root.glob("*.json"):
                payload = self._read(path)
                if payload is None:
                    continue
                file_changed = False
                for record in payload.get("records") or []:
                    for artifact in record.get("artifacts") or []:
                        if artifact.get("status") in _EXPLICIT_STATUSES:
                            continue
                        artifact_path = Path(str(artifact.get("path", ""))).resolve()
                        if not any(_is_within(artifact_path, base) for base in bases):
                            continue
                        artifact["status"] = status
                        artifact["reason"] = reason
                        changed += 1
                        file_changed = True
                if file_changed:
                    self._write(path, payload)
        return changed

    def artifact_path(self, run_id: str, artifact_id: str) -> Path | None:
        payload = self._read(self.root / f"{run_id}.json")
        if payload is None:
            return None
        for record in payload.get("records") or []:
            for artifact in record.get("artifacts") or []:
                if str(artifact.get("id", "")) == artifact_id:
                    return Path(str(artifact.get("path", ""))).expanduser().resolve()
        return None

    def delete_artifact(
        self, run_id: str, artifact_id: str, *, remove_file: bool = True
    ) -> bool:
        """Mark one artifact deleted, after checking for shared references."""
        with self._lock:
            path_file = self.root / f"{run_id}.json"
            payload = self._read(path_file)
            if payload is None:
                return False
            target = None
            for record in payload.get("records") or []:
                for artifact in record.get("artifacts") or []:
                    if str(artifact.get("id", "")) == artifact_id:
                        target = artifact
                        break
                if target is not None:
                    break
            if target is None:
                return False
            target_path = Path(str(target.get("path", ""))).expanduser().resolve()
            if target.get("status") in _EXPLICIT_STATUSES:
                return False
            for candidate_path in self.root.glob("*.json"):
                candidate = self._read(candidate_path)
                if candidate is None:
                    continue
                for record in candidate.get("records") or []:
                    for artifact in record.get("artifacts") or []:
                        if (
                            candidate_path == path_file
                            and str(artifact.get("id", "")) == artifact_id
                        ):
                            continue
                        if artifact.get("status") in _EXPLICIT_STATUSES:
                            continue
                        other_path = Path(
                            str(artifact.get("path", ""))
                        ).expanduser().resolve()
                        overlaps = other_path == target_path
                        if target_path.is_dir():
                            try:
                                overlaps = overlaps or other_path.is_relative_to(
                                    target_path
                                )
                            except ValueError:
                                pass
                        if other_path.is_dir():
                            try:
                                overlaps = overlaps or target_path.is_relative_to(
                                    other_path
                                )
                            except ValueError:
                                pass
                        if overlaps:
                            raise ArtifactInUseError(
                                tr("该产物仍被其他执行记录引用，不能单独删除")
                            )
            if remove_file:
                try:
                    if target_path.is_dir():
                        shutil.rmtree(target_path)
                    elif target_path.exists():
                        target_path.unlink()
                except OSError as exc:
                    raise OSError(tr("删除产物失败: {}", exc)) from exc
            target["status"] = DELETED
            target["reason"] = "user-delete"
            self._write(path_file, payload)
            return True

    def attach_to_batch(
        self, run_id: str, batch_id: str, batch_index: int
    ) -> bool:
        """Associate a completed child run with its batch parent."""
        with self._lock:
            path = self.root / f"{run_id}.json"
            payload = self._read(path)
            if payload is None:
                return False
            payload["batch_id"] = batch_id
            payload["batch_index"] = max(0, int(batch_index))
            self._write(path, payload)
            return True

    def mark_failed(self, run_id: str, error: str) -> bool:
        """Correct a completed record when final output publication fails."""
        with self._lock:
            path = self.root / f"{run_id}.json"
            payload = self._read(path)
            if payload is None:
                return False
            payload["state"] = "failed"
            payload["error"] = str(error)
            self._write(path, payload)
            return True

    def relocate_paths(self, replacements: list[tuple[Path, Path]]) -> int:
        """Rewrite artifact and serialized output paths after publishing."""
        if not replacements:
            return 0
        pairs = [
            (Path(old).expanduser().resolve(), Path(new).expanduser().resolve())
            for old, new in replacements
        ]

        def rewrite(value):
            if isinstance(value, str):
                for old, new in pairs:
                    try:
                        candidate = Path(value).expanduser().resolve()
                    except (OSError, RuntimeError, ValueError):
                        continue
                    try:
                        relative = candidate.relative_to(old)
                    except ValueError:
                        continue
                    return str(new / relative)
                return value
            if isinstance(value, list):
                return [rewrite(item) for item in value]
            if isinstance(value, dict):
                return {key: rewrite(item) for key, item in value.items()}
            return value

        changed = 0
        with self._lock:
            for path in self.root.glob("*.json"):
                payload = self._read(path)
                if payload is None:
                    continue
                rewritten = rewrite(payload)
                if rewritten != payload:
                    self._write(path, rewritten)
                    changed += 1
        return changed

    def batch_run_ids(self, batch_id: str) -> set[str]:
        return {
            path.stem
            for path in self.root.glob("*.json")
            if (payload := self._read(path)) is not None
            and str(payload.get("batch_id", "")) == batch_id
        }

    def prune(self, *, preserve_batches: Collection[str] = ()) -> None:
        with self._lock:
            self._prune(preserve_batches=preserve_batches)

    def _prune(self, *, preserve_batches: Collection[str] = ()) -> None:
        if self.max_runs <= 0:
            return
        files = list(self.root.glob("*.json"))
        if len(files) <= self.max_runs:
            return
        preserve = set(preserve_batches)
        units: dict[str, list[Path]] = {}
        for path in files:
            payload = self._read(path)
            batch_id = str((payload or {}).get("batch_id", ""))
            key = f"batch:{batch_id}" if batch_id else f"run:{path.stem}"
            units.setdefault(key, []).append(path)
        ordered = sorted(
            units.items(),
            key=lambda item: min(
                (path.stat().st_mtime_ns, path.name) for path in item[1]
            ),
        )
        remaining = len(files)
        for key, group in ordered:
            if remaining <= self.max_runs:
                break
            if key.removeprefix("batch:") in preserve:
                continue
            for path in group:
                try:
                    path.unlink()
                    self.log_path(path.stem).unlink(missing_ok=True)
                    remaining -= 1
                except OSError:
                    pass
        self._drop_orphan_batches()

    def _drop_orphan_batches(self) -> None:
        batches = BatchHistoryStore(self.workspace)
        if not batches.root.is_dir():
            return
        for path in batches.root.glob("*.json"):
            record = batches.load(path.stem)
            if record is None:
                continue
            referenced = {job.run_id for job in record.jobs if job.run_id}
            # A failed preflight has no child runs but is still a valid record.
            if referenced and not (referenced & self.batch_run_ids(path.stem)):
                path.unlink(missing_ok=True)

    # ------------------------------------------------------------------- read
    def load(self, run_id: str) -> RunHistory | None:
        payload = self._read(self.root / f"{run_id}.json")
        history = RunHistory.from_dict(payload) if payload is not None else None
        if history is None:
            return None
        self._resolve_statuses(history)
        return history

    def load_all(self) -> list[RunHistory]:
        runs: list[RunHistory] = []
        for path in self.root.glob("*.json"):
            payload = self._read(path)
            history = RunHistory.from_dict(payload) if payload is not None else None
            if history is not None:
                runs.append(history)
        runs.sort(key=lambda item: (item.started_at, item.run_id))
        seen: dict[str, list[ArtifactRecord]] = {}
        for history in runs:
            for artifact in self._artifacts(history):
                key = str(artifact.path)
                if not self._is_cache_path(artifact.path):
                    for previous in seen.get(key, []):
                        if previous.status == AVAILABLE:
                            previous.status = RELEASED
                            previous.reason = "overwritten"
                seen.setdefault(key, []).append(artifact)
        for history in runs:
            self._resolve_statuses(history)
        runs.sort(key=lambda item: (item.started_at, item.run_id), reverse=True)
        return runs

    def latest(self) -> RunHistory | None:
        runs = self.load_all()
        return runs[0] if runs else None

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _artifacts(history: RunHistory):
        for record in history.records:
            yield from record.artifacts

    @staticmethod
    def _resolve_statuses(history: RunHistory) -> None:
        for artifact in HistoryStore._artifacts(history):
            artifact.status = artifact.current_status()

    def _is_cache_path(self, path: Path) -> bool:
        try:
            return Path(path).resolve().is_relative_to(self.workspace / "cache")
        except (OSError, ValueError):
            return False

    @staticmethod
    def _read(path: Path) -> dict[str, Any] | None:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    @staticmethod
    def _write(path: Path, payload: dict[str, Any]) -> None:
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
            os.replace(temporary, path)
        finally:
            try:
                temporary.unlink()
            except OSError:
                pass
