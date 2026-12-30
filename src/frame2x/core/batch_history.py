"""Persistent parent records for batch executions."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BATCH_FORMAT = "frame2x.batch"
BATCH_VERSION = 1


@dataclass
class BatchJobRecord:
    index: int
    source: str
    state: str = "pending"
    message: str = ""
    run_id: str = ""
    outputs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "source": self.source,
            "state": self.state,
            "message": self.message,
            "run_id": self.run_id,
            "outputs": list(self.outputs),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> BatchJobRecord:
        return cls(
            index=max(1, int(payload.get("index", 1))),
            source=str(payload.get("source", "")),
            state=str(payload.get("state", "pending")),
            message=str(payload.get("message", "")),
            run_id=str(payload.get("run_id", "")),
            outputs=[str(item) for item in payload.get("outputs") or []],
        )


@dataclass
class BatchRecord:
    batch_id: str
    state: str
    started_at: float
    ended_at: float
    output_root: str
    source_node_id: str = ""
    targets: list[str] = field(default_factory=list)
    jobs: list[BatchJobRecord] = field(default_factory=list)
    error: str = ""

    @property
    def elapsed(self) -> float:
        return max(0.0, self.ended_at - self.started_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": BATCH_FORMAT,
            "version": BATCH_VERSION,
            "batch_id": self.batch_id,
            "state": self.state,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "output_root": self.output_root,
            "source_node_id": self.source_node_id,
            "targets": list(self.targets),
            "jobs": [job.to_dict() for job in self.jobs],
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> BatchRecord | None:
        if payload.get("format") != BATCH_FORMAT:
            return None
        try:
            return cls(
                batch_id=str(payload["batch_id"]),
                state=str(payload.get("state", "")),
                started_at=float(payload.get("started_at", 0.0) or 0.0),
                ended_at=float(payload.get("ended_at", 0.0) or 0.0),
                output_root=str(payload.get("output_root", "")),
                source_node_id=str(payload.get("source_node_id", "")),
                targets=[str(item) for item in payload.get("targets") or []],
                jobs=[
                    BatchJobRecord.from_dict(item)
                    for item in payload.get("jobs") or []
                    if isinstance(item, dict)
                ],
                error=str(payload.get("error", "")),
            )
        except (TypeError, ValueError, KeyError):
            return None


class BatchHistoryStore:
    """Read and write batch parent records under a workspace."""

    def __init__(self, workspace: str | Path) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.root = self.workspace / "history" / "batches"

    def save(self, record: BatchRecord) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / f"{record.batch_id}.json"
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(
                json.dumps(record.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        return path

    def load(self, batch_id: str) -> BatchRecord | None:
        try:
            payload = json.loads(
                (self.root / f"{batch_id}.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return None
        return BatchRecord.from_dict(payload) if isinstance(payload, dict) else None

    def load_all(self) -> list[BatchRecord]:
        records = []
        if not self.root.is_dir():
            return records
        for path in self.root.glob("*.json"):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            record = BatchRecord.from_dict(payload) if isinstance(payload, dict) else None
            if record is not None:
                records.append(record)
        records.sort(key=lambda item: (item.started_at, item.batch_id), reverse=True)
        return records

    def delete(self, batch_id: str) -> bool:
        path = self.root / f"{batch_id}.json"
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False


def cleanup_staging(path: Path) -> None:
    try:
        shutil.rmtree(path)
    except OSError:
        pass


__all__ = [
    "BatchHistoryStore",
    "BatchJobRecord",
    "BatchRecord",
    "cleanup_staging",
]
