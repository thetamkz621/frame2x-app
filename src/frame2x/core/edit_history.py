"""Persistent metadata timeline for workflow graph edits.

The edit journal intentionally stores graph summaries and changed identities,
not full graph snapshots. Historical execution snapshots are owned by run
history; edit history only answers when and why the graph changed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .graph import GraphError, WorkflowGraph

EDIT_HISTORY_FORMAT = "frame2x.edit-history"
EDIT_HISTORY_VERSION = 1
EDIT_HISTORY_DIRNAME = "edits"
MAX_EVENTS_PER_WORKFLOW = 5000
MERGE_WINDOW_SECONDS = 2.0

_SAFE_ID = re.compile(r"[^A-Za-z0-9_.-]+")


def _graph_payload(snapshot: dict[str, Any]) -> dict[str, Any]:
    graph = snapshot.get("graph") if isinstance(snapshot, dict) else None
    return graph if isinstance(graph, dict) else snapshot


def summarize_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    payload = _graph_payload(snapshot)
    nodes = {
        str(item.get("id", "")): item
        for item in payload.get("nodes") or []
        if isinstance(item, dict) and item.get("id")
    }
    edges = {
        str(item.get("id", "")): item
        for item in payload.get("edges") or []
        if isinstance(item, dict) and item.get("id")
    }
    groups = {
        str(item.get("id", "")): item
        for item in payload.get("groups") or []
        if isinstance(item, dict) and item.get("id")
    }
    encoded = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    )
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]
    try:
        digest = WorkflowGraph.from_dict(payload).digest()
    except (GraphError, TypeError, ValueError, KeyError):
        pass
    return {
        "revision": max(0, int(payload.get("revision", 0) or 0)),
        "digest": digest,
        "nodes": len(nodes),
        "edges": len(edges),
        "groups": len(groups),
        "_nodes": nodes,
        "_edges": edges,
        "_groups": groups,
    }


def _public_summary(summary: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in summary.items() if not key.startswith("_")}


def _changed(before: dict[str, Any], after: dict[str, Any], key: str) -> list[str]:
    old = before.get(key) or {}
    new = after.get(key) or {}
    return sorted(
        identifier
        for identifier in set(old) | set(new)
        if old.get(identifier) != new.get(identifier)
    )


@dataclass
class EditEvent:
    event_id: str
    timestamp: float
    workflow_id: str
    kind: str
    action: str
    before: dict[str, Any]
    after: dict[str, Any]
    changed_nodes: list[str] = field(default_factory=list)
    changed_edges: list[str] = field(default_factory=list)
    changed_groups: list[str] = field(default_factory=list)
    merge_key: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "timestamp": self.timestamp,
            "workflow_id": self.workflow_id,
            "kind": self.kind,
            "action": self.action,
            "merge_key": self.merge_key,
            "before": self.before,
            "after": self.after,
            "changed_nodes": self.changed_nodes,
            "changed_edges": self.changed_edges,
            "changed_groups": self.changed_groups,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> EditEvent:
        return cls(
            event_id=str(payload.get("event_id", "")),
            timestamp=float(payload.get("timestamp", 0.0) or 0.0),
            workflow_id=str(payload.get("workflow_id", "")),
            kind=str(payload.get("kind", "edit")),
            action=str(payload.get("action", "")),
            before=dict(payload.get("before") or {}),
            after=dict(payload.get("after") or {}),
            changed_nodes=[str(item) for item in payload.get("changed_nodes") or []],
            changed_edges=[str(item) for item in payload.get("changed_edges") or []],
            changed_groups=[str(item) for item in payload.get("changed_groups") or []],
            merge_key=str(payload.get("merge_key", "")),
        )


class EditHistoryStore:
    """Reads and writes one metadata journal per workflow."""

    _lock = threading.Lock()

    def __init__(self, workspace: str | Path) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.root = self.workspace / "history" / EDIT_HISTORY_DIRNAME

    def path(self, workflow_id: str) -> Path:
        safe = _SAFE_ID.sub("_", str(workflow_id)) or "workflow"
        return self.root / f"{safe}.json"

    def record(
        self,
        *,
        workflow_id: str,
        kind: str,
        action: str,
        before: dict[str, Any],
        after: dict[str, Any],
        merge_key: str = "",
        timestamp: float | None = None,
    ) -> EditEvent:
        before_summary = summarize_snapshot(before)
        after_summary = summarize_snapshot(after)
        now = time.time() if timestamp is None else float(timestamp)
        event = EditEvent(
            event_id=uuid.uuid4().hex,
            timestamp=now,
            workflow_id=str(workflow_id),
            kind=str(kind),
            action=str(action),
            before=_public_summary(before_summary),
            after=_public_summary(after_summary),
            changed_nodes=_changed(before_summary, after_summary, "_nodes"),
            changed_edges=_changed(before_summary, after_summary, "_edges"),
            changed_groups=_changed(before_summary, after_summary, "_groups"),
            merge_key=str(merge_key),
        )
        with self._lock:
            events = self.load(workflow_id)
            if (
                merge_key
                and kind == "edit"
                and events
                and events[-1].merge_key == merge_key
                and events[-1].kind == "edit"
                and events[-1].action == action
                and now - events[-1].timestamp <= MERGE_WINDOW_SECONDS
            ):
                previous = events[-1]
                previous.timestamp = now
                previous.after = event.after
                previous.changed_nodes = event.changed_nodes
                previous.changed_edges = event.changed_edges
                previous.changed_groups = event.changed_groups
                event = previous
            else:
                events.append(event)
            events = events[-MAX_EVENTS_PER_WORKFLOW:]
            self._write(workflow_id, events)
        return event

    def load(self, workflow_id: str) -> list[EditEvent]:
        try:
            payload = json.loads(self.path(workflow_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if (
            not isinstance(payload, dict)
            or payload.get("format") != EDIT_HISTORY_FORMAT
            or payload.get("version") != EDIT_HISTORY_VERSION
        ):
            return []
        events: list[EditEvent] = []
        for raw in payload.get("events") or []:
            if not isinstance(raw, dict):
                continue
            try:
                events.append(EditEvent.from_dict(raw))
            except (TypeError, ValueError):
                continue
        return events

    def load_all(self) -> list[EditEvent]:
        if not self.root.is_dir():
            return []
        events: list[EditEvent] = []
        for path in sorted(self.root.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for raw in payload.get("events") or []:
                if not isinstance(raw, dict):
                    continue
                try:
                    events.append(EditEvent.from_dict(raw))
                except (TypeError, ValueError):
                    continue
        events.sort(key=lambda item: (item.timestamp, item.event_id))
        return events

    def _write(self, workflow_id: str, events: list[EditEvent]) -> None:
        path = self.path(workflow_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "format": EDIT_HISTORY_FORMAT,
            "version": EDIT_HISTORY_VERSION,
            "workflow_id": str(workflow_id),
            "events": [event.to_dict() for event in events],
        }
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
