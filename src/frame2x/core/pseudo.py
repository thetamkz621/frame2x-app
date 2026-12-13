"""History-backed source nodes and their artifact pin ledger."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .cache import UncacheableError, deserialize_data_value
from .data_types import DATA_TYPES
from .graph import GraphError, NodeInstance, WorkflowGraph
from .history import RunHistory
from .i18n import tr
from .registry import CATEGORY_COLORS, REGISTRY, NodeDefinition, NodeRegistry, PortDef

PSEUDO_NODE_TYPE = "frame2x.pseudo"
PSEUDO_EXTENSION_KEY = "frame2x.pseudo"
PSEUDO_FORMAT = "frame2x.pseudo"
PSEUDO_VERSION = 1
PSEUDO_PIN_FORMAT = "frame2x.pseudo-pins"
PSEUDO_PIN_VERSION = 2

PIN_ACTIVE = "active"
PIN_SESSION = "session"
PIN_MISSING_ARTIFACT = "missing_artifact"
PIN_UNVERIFIED = "unverified"
PIN_ORPHAN = "orphan"


class PseudoError(ValueError):
    """A history record cannot be represented by a Pseudo node."""


@dataclass(frozen=True)
class PseudoPinEntry:
    """One evaluated Pseudo pin owner."""

    key: str
    owner: dict[str, Any]
    status: str
    reason: str = ""
    available: bool = True
    size: int = 0

    @property
    def active(self) -> bool:
        return self.status in {
            PIN_ACTIVE,
            PIN_SESSION,
            PIN_MISSING_ARTIFACT,
            PIN_UNVERIFIED,
        }

    @property
    def orphan(self) -> bool:
        return self.status == PIN_ORPHAN


def pseudo_output_is_optional(
    record,
    port_id: str,
    detail: dict[str, Any],
    *,
    registry: NodeRegistry = REGISTRY,
) -> bool:
    """Honor current output optionality when older history mislabeled it."""
    if bool(detail.get("optional")):
        return True
    definition = registry.get(record.node_type, record.definition_version)
    if definition is None:
        return False
    port = definition.output_port(port_id, record.variant)
    return bool(port is not None and port.optional)


@dataclass(frozen=True)
class PseudoOutput:
    port: str
    label: str
    type: str
    artifact_id: str
    path: Path
    value_payload: Any

    def to_dict(self) -> dict[str, Any]:
        return {
            "port": self.port,
            "label": self.label,
            "type": self.type,
            "artifact_id": self.artifact_id,
            "path": str(self.path),
            "value": self.value_payload,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> PseudoOutput:
        return cls(
            port=str(payload["port"]),
            label=str(payload.get("label", payload["port"])),
            type=str(payload["type"]),
            artifact_id=str(payload.get("artifact_id", "")),
            path=Path(str(payload["path"])),
            value_payload=payload.get("value"),
        )


@dataclass(frozen=True)
class PseudoSnapshot:
    source_run_id: str
    source_workflow_id: str
    source_revision: int
    source_graph_digest: str
    source_node_id: str
    source_node_type: str
    source_label: str
    source_state: str
    source_workspace: str
    created_at: float
    pin_id: str
    cache_key: str
    outputs: tuple[PseudoOutput, ...]
    lineage_graph: dict[str, Any]
    lineage_records: tuple[dict[str, Any], ...] = ()

    @classmethod
    def from_run(
        cls,
        run: RunHistory,
        node_id: str,
        *,
        workspace: str | Path,
        registry: NodeRegistry = REGISTRY,
    ) -> PseudoSnapshot:
        if not isinstance(run.execution_snapshot, dict):
            raise PseudoError(tr("该历史记录没有可用的执行图快照"))
        record = next(
            (item for item in run.records if item.node_id == str(node_id)), None
        )
        if record is None:
            raise PseudoError(tr("执行历史中不存在节点: {}", node_id))
        if record.state not in {"succeeded", "cached"}:
            raise PseudoError(tr("只能从成功或缓存命中的节点创建历史节点"))
        if not record.outputs:
            raise PseudoError(tr("该历史记录没有类型化输出信息"))

        try:
            execution_graph = WorkflowGraph.from_dict(run.execution_snapshot)
        except (GraphError, TypeError, ValueError) as exc:
            raise PseudoError(tr("执行图快照无效: {}", exc)) from exc
        if node_id not in execution_graph.nodes:
            raise PseudoError(tr("执行图中不存在节点: {}", node_id))
        selected = execution_graph.ancestors([node_id])
        lineage = WorkflowGraph(
            nodes={key: execution_graph.nodes[key] for key in selected},
            edges=[
                edge
                for edge in execution_graph.active_edges()
                if edge.source_node in selected and edge.target_node in selected
            ],
            workflow_id=run.workflow_id,
            revision=run.workflow_revision,
        )

        outputs: list[PseudoOutput] = []
        for port, detail in record.outputs.items():
            if not isinstance(detail, dict):
                continue
            payload = detail.get("value")
            if payload is None:
                if pseudo_output_is_optional(
                    record,
                    str(port),
                    detail,
                    registry=registry,
                ):
                    continue
                raise PseudoError(tr("历史节点缺少必需输出: {}", port))
            try:
                value = deserialize_data_value(payload)
            except (UncacheableError, TypeError, ValueError) as exc:
                raise PseudoError(tr("历史输出无法解码: {}: {}", port, exc)) from exc
            spec = DATA_TYPES.for_value(value)
            if spec is None:
                raise PseudoError(tr("历史输出类型未注册: {}", port))
            path = spec.path_of(value)
            if path is None or not spec.is_present(value):
                raise PseudoError(tr("历史输出已不可用: {}", path or port))
            outputs.append(
                PseudoOutput(
                    port=str(port),
                    label=str(detail.get("label", port)),
                    type=str(detail.get("type", "")),
                    artifact_id=str(detail.get("artifact_id", "")),
                    path=Path(path).expanduser().resolve(),
                    value_payload=payload,
                )
            )
        if not outputs:
            raise PseudoError(tr("历史节点没有可用输出"))

        lineage_records = tuple(
            item.to_dict() for item in run.records if item.node_id in selected
        )
        return cls(
            source_run_id=run.run_id,
            source_workflow_id=run.workflow_id,
            source_revision=run.workflow_revision,
            source_graph_digest=run.graph_digest,
            source_node_id=record.node_id,
            source_node_type=record.node_type,
            source_label=record.label,
            source_state=record.state,
            source_workspace=str(Path(workspace).expanduser().resolve()),
            created_at=time.time(),
            pin_id=uuid.uuid4().hex,
            cache_key=record.cache_key,
            outputs=tuple(outputs),
            lineage_graph=lineage.to_dict(),
            lineage_records=lineage_records,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": PSEUDO_FORMAT,
            "version": PSEUDO_VERSION,
            "source_run_id": self.source_run_id,
            "source_workflow_id": self.source_workflow_id,
            "source_revision": self.source_revision,
            "source_graph_digest": self.source_graph_digest,
            "source_node_id": self.source_node_id,
            "source_node_type": self.source_node_type,
            "source_label": self.source_label,
            "source_state": self.source_state,
            "source_workspace": self.source_workspace,
            "created_at": self.created_at,
            "pin_id": self.pin_id,
            "cache_key": self.cache_key,
            "outputs": [output.to_dict() for output in self.outputs],
            "lineage_graph": self.lineage_graph,
            "lineage_records": list(self.lineage_records),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> PseudoSnapshot:
        if payload.get("format") != PSEUDO_FORMAT:
            raise PseudoError(tr("历史节点格式无效"))
        if int(payload.get("version", 0) or 0) != PSEUDO_VERSION:
            raise PseudoError(tr("不支持的历史节点版本"))
        try:
            outputs = tuple(
                PseudoOutput.from_dict(item) for item in payload.get("outputs") or []
            )
            lineage_graph = dict(payload["lineage_graph"])
        except (KeyError, TypeError, ValueError) as exc:
            raise PseudoError(tr("历史节点内容无效: {}", exc)) from exc
        return cls(
            source_run_id=str(payload["source_run_id"]),
            source_workflow_id=str(payload.get("source_workflow_id", "")),
            source_revision=max(0, int(payload.get("source_revision", 0) or 0)),
            source_graph_digest=str(payload.get("source_graph_digest", "")),
            source_node_id=str(payload["source_node_id"]),
            source_node_type=str(payload.get("source_node_type", "")),
            source_label=str(payload.get("source_label", payload["source_node_id"])),
            source_state=str(payload.get("source_state", "succeeded")),
            source_workspace=str(payload.get("source_workspace", "")),
            created_at=float(payload.get("created_at", 0.0) or 0.0),
            pin_id=str(payload.get("pin_id", "")),
            cache_key=str(payload.get("cache_key", "")),
            outputs=outputs,
            lineage_graph=lineage_graph,
            lineage_records=tuple(
                dict(item)
                for item in payload.get("lineage_records") or []
                if isinstance(item, dict)
            ),
        )

    def digest(self) -> str:
        encoded = json.dumps(
            self.to_dict(),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]

    def output_values(self) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for output in self.outputs:
            try:
                values[output.port] = deserialize_data_value(output.value_payload)
            except (UncacheableError, TypeError, ValueError) as exc:
                raise PseudoError(
                    tr("历史输出无法解码: {}: {}", output.port, exc)
                ) from exc
        return values

    def validate_available(self, workspace: str | Path | None = None) -> None:
        if workspace is not None:
            current = Path(workspace).expanduser().resolve()
            source = Path(self.source_workspace).expanduser().resolve()
            if source != current:
                raise PseudoError(tr("历史节点属于其他工作区: {}", source))
        for output in self.outputs:
            spec = DATA_TYPES.get(output.type)
            if spec is None:
                raise PseudoError(tr("历史输出类型未注册: {}", output.type))
            try:
                value = deserialize_data_value(output.value_payload)
            except (UncacheableError, TypeError, ValueError) as exc:
                raise PseudoError(
                    tr("历史输出无法解码: {}: {}", output.port, exc)
                ) from exc
            if not spec.is_present(value):
                raise PseudoError(tr("历史输出已不可用: {}", output.path))


def pseudo_snapshot(node: NodeInstance) -> PseudoSnapshot | None:
    payload = node.extensions.get(PSEUDO_EXTENSION_KEY)
    if not isinstance(payload, dict):
        return None
    try:
        return PseudoSnapshot.from_dict(payload)
    except (PseudoError, TypeError, ValueError):
        return None


def pseudo_definition(node: NodeInstance) -> NodeDefinition | None:
    snapshot = pseudo_snapshot(node)
    if snapshot is None:
        return None
    return NodeDefinition(
        type=PSEUDO_NODE_TYPE,
        label=tr("历史产物 · {}", snapshot.source_label),
        category=tr("历史产物"),
        description=tr(
            "来自运行 {} 的只读产物，不会重新执行记录的来源节点",
            snapshot.source_run_id,
        ),
        outputs=tuple(
            PortDef(output.port, output.label, output.type)
            for output in snapshot.outputs
        ),
        lifetime="manual",
        color=CATEGORY_COLORS["历史产物"],
        namespace="frame2x",
        version=PSEUDO_VERSION,
    )


def pseudo_definition_digest(node: NodeInstance) -> str:
    snapshot = pseudo_snapshot(node)
    return snapshot.digest() if snapshot is not None else ""


def pseudo_signature_payload(node: NodeInstance) -> dict[str, Any]:
    snapshot = pseudo_snapshot(node)
    if snapshot is None:
        return {"type": PSEUDO_NODE_TYPE, "invalid": True}
    return {
        "type": PSEUDO_NODE_TYPE,
        "descriptor": snapshot.digest(),
        "outputs": [output.port for output in snapshot.outputs],
    }


def _graph_nodes_with_scope(graph: WorkflowGraph):
    seen: set[tuple[str, str]] = set()
    for node in graph.nodes.values():
        key = ("root", node.id)
        if key not in seen:
            seen.add(key)
            yield "root", node
    for group in graph.groups.values():
        for node in group.nodes:
            key = (f"group:{group.id}", node.id)
            if key not in seen:
                seen.add(key)
                yield key[0], node


def pseudo_pin_owners(
    graph: WorkflowGraph, workspace: str | Path | None = None
) -> list[dict[str, Any]]:
    owners: list[dict[str, Any]] = []
    wanted = (
        Path(workspace).expanduser().resolve() if workspace is not None else None
    )
    for scope, node in _graph_nodes_with_scope(graph):
        if node.type != PSEUDO_NODE_TYPE:
            continue
        snapshot = pseudo_snapshot(node)
        if snapshot is None:
            continue
        if wanted is not None:
            try:
                source = Path(snapshot.source_workspace).expanduser().resolve()
            except (OSError, ValueError):
                continue
            if source != wanted:
                continue
        owners.append(
            {
                "scope": scope,
                "node_id": node.id,
                "node_label": snapshot.source_label,
                "pin_id": snapshot.pin_id,
                "workflow_id": graph.workflow_id,
                "source_run_id": snapshot.source_run_id,
                "source_execution_id": f"{snapshot.source_run_id}:{snapshot.source_node_id}",
                "source_node_id": snapshot.source_node_id,
                "source_node_type": snapshot.source_node_type,
                "cache_key": snapshot.cache_key,
                "paths": [str(output.path) for output in snapshot.outputs],
                "outputs": [
                    {
                        "port": output.port,
                        "label": output.label,
                        "type": output.type,
                        "path": str(output.path),
                    }
                    for output in snapshot.outputs
                ],
                "created_at": snapshot.created_at,
            }
        )
    return owners


@dataclass
class PseudoPinStore:
    """Workspace pin ledger for Pseudo-owned artifacts."""

    _lock = threading.Lock()

    def __init__(
        self,
        workspace: str | Path,
        *,
        workflow_id: str = "",
        workflow_path: str | Path | None = None,
        session_id: str = "",
        workflow_graph: WorkflowGraph | None = None,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.path = self.workspace / "pins.json"
        self.workflow_id = ""
        self.workflow_path: Path | None = None
        self.session_id = ""
        self.workflow_graph: WorkflowGraph | None = None
        self.set_context(
            workflow_id=workflow_id,
            workflow_path=workflow_path,
            session_id=session_id,
            workflow_graph=workflow_graph,
        )

    def set_context(
        self,
        *,
        workflow_id: str | None = None,
        workflow_path: str | Path | None = None,
        session_id: str | None = None,
        workflow_graph: WorkflowGraph | None = None,
    ) -> None:
        if workflow_id is not None:
            self.workflow_id = str(workflow_id)
        if workflow_path is not None:
            self.workflow_path = (
                Path(workflow_path).expanduser().resolve()
                if str(workflow_path).strip()
                else None
            )
        else:
            self.workflow_path = None
        if session_id is not None:
            self.session_id = str(session_id)
        if workflow_graph is not None:
            self.workflow_graph = workflow_graph

    def _owner_key(self, owner: dict[str, Any]) -> str:
        return ":".join(
            (
                str(owner.get("workflow_id", "")),
                str(owner.get("scope", "")),
                str(owner.get("node_id", "")),
                str(owner.get("pin_id", "")),
            )
        )

    @staticmethod
    def _text(value: Any, default: str = "") -> str:
        return value.strip() if isinstance(value, str) and value.strip() else default

    def _normalize_owner(
        self,
        payload: dict[str, Any],
        *,
        workflow_id: str = "",
        workflow_path: str | Path | None = None,
        workflow_title: str = "",
        owner_kind: str = "",
        session_id: str = "",
        last_seen_at: float | None = None,
    ) -> dict[str, Any]:
        raw_path = workflow_path
        if raw_path is None:
            raw_path = payload.get("workflow_path")
        path = None
        if raw_path is not None and str(raw_path).strip():
            try:
                path = Path(str(raw_path)).expanduser().resolve()
            except (OSError, ValueError):
                path = None
        title = workflow_title or self._text(payload.get("workflow_title"))
        if not title and path is not None:
            title = path.stem
        kind = owner_kind or self._text(payload.get("owner_kind"))
        if not kind:
            kind = "saved" if path is not None else "legacy"
        outputs = [
            dict(item)
            for item in payload.get("outputs") or []
            if isinstance(item, dict)
        ]
        paths: list[str] = []
        for raw in payload.get("paths") or []:
            try:
                value = str(Path(str(raw)).expanduser().resolve())
            except (OSError, ValueError):
                value = str(raw)
            if value and value not in paths:
                paths.append(value)
        for item in outputs:
            raw = item.get("path")
            if not raw:
                continue
            try:
                value = str(Path(str(raw)).expanduser().resolve())
            except (OSError, ValueError):
                value = str(raw)
            if value and value not in paths:
                paths.append(value)
        created_at = float(payload.get("created_at", 0.0) or 0.0)
        return {
            "workflow_id": str(workflow_id or payload.get("workflow_id", "")),
            "workflow_path": str(path) if path is not None else "",
            "workflow_title": title,
            "owner_kind": kind,
            "session_id": str(session_id or payload.get("session_id", "")),
            "scope": str(payload.get("scope", "root")),
            "node_id": str(payload.get("node_id", "")),
            "node_label": self._text(payload.get("node_label")),
            "pin_id": str(payload.get("pin_id", "")),
            "source_run_id": str(payload.get("source_run_id", "")),
            "source_execution_id": str(payload.get("source_execution_id", "")),
            "cache_key": str(payload.get("cache_key", "")),
            "paths": paths,
            "outputs": outputs,
            "created_at": created_at,
            "last_seen_at": float(
                last_seen_at
                if last_seen_at is not None
                else payload.get("last_seen_at", created_at) or created_at
            ),
        }

    def load(self) -> dict[str, dict[str, Any]]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(payload, dict) or payload.get("format") != PSEUDO_PIN_FORMAT:
            return {}
        try:
            version = int(payload.get("version", 1))
        except (TypeError, ValueError):
            return {}
        if version not in {1, PSEUDO_PIN_VERSION}:
            return {}
        owners = payload.get("owners")
        if not isinstance(owners, dict):
            return {}
        result: dict[str, dict[str, Any]] = {}
        for raw in owners.values():
            if not isinstance(raw, dict):
                continue
            normalized = self._normalize_owner(
                raw,
                owner_kind="legacy" if version == 1 else "",
            )
            result[self._owner_key(normalized)] = normalized
        return result

    def sync_workflow(
        self,
        workflow_id: str,
        owners: Iterable[dict[str, Any]],
        *,
        workflow_path: str | Path | None = None,
        workflow_title: str = "",
        session_id: str | None = None,
        workflow_graph: WorkflowGraph | None = None,
    ) -> None:
        workflow_id = str(workflow_id)
        path = self.workflow_path if workflow_path is None else workflow_path
        if path is not None and not str(path).strip():
            path = None
        active_session = self.session_id if session_id is None else str(session_id)
        kind = "saved" if path is not None else "session"
        now = time.time()
        with self._lock:
            current = self.load()
            current = {
                key: value
                for key, value in current.items()
                if str(value.get("workflow_id", "")) != workflow_id
            }
            for owner in owners:
                normalized = self._normalize_owner(
                    owner,
                    workflow_id=workflow_id,
                    workflow_path=path,
                    workflow_title=workflow_title,
                    owner_kind=kind,
                    session_id=active_session,
                    last_seen_at=now,
                )
                current[self._owner_key(normalized)] = normalized
            self._write(current)
        self.set_context(
            workflow_id=workflow_id,
            workflow_path=path,
            session_id=active_session,
            workflow_graph=workflow_graph,
        )

    @staticmethod
    def _path_size(paths: Iterable[str]) -> int:
        total = 0
        seen: set[Path] = set()
        for raw in paths:
            try:
                path = Path(str(raw)).expanduser().resolve()
            except (OSError, ValueError):
                continue
            if path in seen:
                continue
            seen.add(path)
            try:
                if path.is_dir():
                    total += sum(
                        item.stat().st_size for item in path.rglob("*") if item.is_file()
                    )
                elif path.is_file():
                    total += path.stat().st_size
            except OSError:
                continue
        return total

    @staticmethod
    def _workflow_contains_pin(
        graph: WorkflowGraph, owner: dict[str, Any]
    ) -> bool:
        scope = str(owner.get("scope", "root"))
        nodes: list[NodeInstance] = []
        if scope == "root":
            nodes = list(graph.nodes.values())
        elif scope.startswith("group:"):
            group = graph.groups.get(scope[6:])
            nodes = list(group.nodes) if group is not None else []
        else:
            nodes = list(graph.nodes.values())
            for group in graph.groups.values():
                nodes.extend(group.nodes)
        return any(
            (snapshot := pseudo_snapshot(node)) is not None
            and snapshot.pin_id == str(owner.get("pin_id", ""))
            for node in nodes
        )

    def entries(
        self,
        *,
        workflow_id: str | None = None,
        session_id: str | None = None,
    ) -> list[PseudoPinEntry]:
        current_workflow = self.workflow_id if workflow_id is None else str(workflow_id)
        current_session = self.session_id if session_id is None else str(session_id)
        graphs: dict[Path, WorkflowGraph | None] = {}
        entries: list[PseudoPinEntry] = []
        for key, owner in sorted(self.load().items()):
            kind = str(owner.get("owner_kind", "legacy"))
            status = PIN_ORPHAN
            reason = ""
            available = bool(owner.get("paths"))
            if kind == "session":
                if (
                    owner.get("workflow_id") == current_workflow
                    and owner.get("session_id") == current_session
                ):
                    available = all(
                        Path(path).exists() for path in owner.get("paths") or []
                    )
                    status = PIN_SESSION if available else PIN_MISSING_ARTIFACT
                    if not available:
                        reason = tr("部分固定产物已丢失")
                else:
                    reason = tr("所属会话已结束")
            elif kind == "saved":
                path_text = str(owner.get("workflow_path", ""))
                if not path_text:
                    status = PIN_UNVERIFIED
                    reason = tr("缺少工作流路径，暂时保留保护")
                else:
                    path = Path(path_text).expanduser()
                    if path not in graphs:
                        try:
                            graphs[path] = WorkflowGraph.load(path)
                        except (OSError, GraphError, ValueError):
                            graphs[path] = None
                    graph = None
                    if (
                        self.workflow_graph is not None
                        and owner.get("workflow_id") == current_workflow
                        and self.workflow_path is not None
                        and path.resolve() == self.workflow_path
                    ):
                        graph = self.workflow_graph
                    else:
                        graph = graphs[path]
                    if graph is None:
                        status = PIN_UNVERIFIED
                        reason = tr("工作流文件不存在或无法读取")
                    elif graph.workflow_id != str(owner.get("workflow_id", "")):
                        status = PIN_UNVERIFIED
                        reason = tr("工作流 ID 不匹配")
                    elif not self._workflow_contains_pin(graph, owner):
                        reason = tr("工作流中已不存在对应历史节点")
                    else:
                        available = all(
                            Path(item).exists() for item in owner.get("paths") or []
                        )
                        status = PIN_ACTIVE if available else PIN_MISSING_ARTIFACT
                        if not available:
                            reason = tr("部分固定产物已丢失")
            else:
                reason = tr("旧版固定记录缺少工作流归属")
            size = self._path_size(owner.get("paths") or []) if status != PIN_ORPHAN else 0
            entries.append(
                PseudoPinEntry(
                    key=key,
                    owner=owner,
                    status=status,
                    reason=reason,
                    available=available,
                    size=size,
                )
            )
        return entries

    def active_owners(self) -> list[dict[str, Any]]:
        return [entry.owner for entry in self.entries() if entry.active]

    def protected_cache_keys(self) -> set[str]:
        return {
            str(owner.get("cache_key", ""))
            for owner in self.active_owners()
            if owner.get("cache_key")
        }

    def protected_run_ids(self) -> set[str]:
        return {
            str(owner.get("source_run_id", ""))
            for owner in self.active_owners()
            if owner.get("source_run_id")
        }

    def protected_paths(self) -> list[Path]:
        paths: list[Path] = []
        for owner in self.active_owners():
            for raw in owner.get("paths") or []:
                try:
                    path = Path(str(raw)).expanduser().resolve()
                except (OSError, ValueError):
                    continue
                if path not in paths:
                    paths.append(path)
        return paths

    def pinned_size(self) -> int:
        return self._path_size(
            str(path) for path in self.protected_paths()
        )

    def remove_owners(self, keys: Iterable[str]) -> int:
        wanted = {str(key) for key in keys}
        if not wanted:
            return 0
        with self._lock:
            owners = self.load()
            removed = [key for key in wanted if key in owners]
            if not removed:
                return 0
            for key in removed:
                owners.pop(key, None)
            self._write(owners)
        return len(removed)

    def release_session(self, session_id: str) -> int:
        wanted = str(session_id)
        if not wanted:
            return 0
        with self._lock:
            owners = self.load()
            keys = [
                key
                for key, owner in owners.items()
                if owner.get("owner_kind") == "session"
                and str(owner.get("session_id", "")) == wanted
            ]
            if not keys:
                return 0
            for key in keys:
                owners.pop(key, None)
            self._write(owners)
        return len(keys)

    def _write(self, owners: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "format": PSEUDO_PIN_FORMAT,
            "version": PSEUDO_PIN_VERSION,
            "owners": owners,
        }
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
            os.replace(temporary, self.path)
        finally:
            try:
                temporary.unlink()
            except OSError:
                pass
