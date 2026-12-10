"""Structured, append-only logs attached to execution history runs."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RUN_LOG_FORMAT = "frame2x.run-log"
RUN_LOG_VERSION = 1


@dataclass(frozen=True)
class RunLogEntry:
    seq: int
    timestamp: float
    elapsed: float
    node_id: str
    label: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "timestamp": self.timestamp,
            "elapsed": self.elapsed,
            "node_id": self.node_id,
            "label": self.label,
            "message": self.message,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RunLogEntry:
        return cls(
            seq=max(0, int(payload.get("seq", 0) or 0)),
            timestamp=float(payload.get("timestamp", 0.0) or 0.0),
            elapsed=float(payload.get("elapsed", 0.0) or 0.0),
            node_id=str(payload.get("node_id", "")),
            label=str(payload.get("label", "")),
            message=str(payload.get("message", "")),
        )


class RunLogWriter:
    """Thread-safe JSONL writer for one run.

    Logging is best-effort: an I/O failure disables the writer and never
    propagates into the scheduler or a node executor.
    """

    def __init__(self, path: str | Path, run_id: str, started_at: float) -> None:
        self.path = Path(path)
        self.run_id = run_id
        self.started_at = float(started_at)
        self._started_monotonic = time.monotonic()
        self._lock = threading.Lock()
        self._handle = None
        self._seq = 0
        self._disabled = False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._handle = self.path.open("w", encoding="utf-8", buffering=1)
            self._handle.write(
                json.dumps(
                    {
                        "format": RUN_LOG_FORMAT,
                        "version": RUN_LOG_VERSION,
                        "run_id": self.run_id,
                        "started_at": self.started_at,
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                + "\n"
            )
        except OSError:
            self._disabled = True
            self._handle = None

    def write(self, node_id: str, label: str, message: str) -> None:
        if self._disabled:
            return
        with self._lock:
            if self._disabled or self._handle is None:
                return
            self._seq += 1
            entry = RunLogEntry(
                seq=self._seq,
                timestamp=time.time(),
                elapsed=max(0.0, time.monotonic() - self._started_monotonic),
                node_id=str(node_id),
                label=str(label),
                message=str(message),
            )
            try:
                self._handle.write(
                    json.dumps(
                        entry.to_dict(),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    + "\n"
                )
                self._handle.flush()
            except OSError:
                self._disabled = True
                self._close_unlocked()

    def finish(self, state: str, error: str = "") -> None:
        message = f"运行结束: {state}"
        if error:
            message += f" · {error}"
        self.write("", "运行", message)
        self.close()

    def close(self) -> None:
        with self._lock:
            self._close_unlocked()

    def _close_unlocked(self) -> None:
        if self._handle is None:
            return
        try:
            self._handle.close()
        except OSError:
            pass
        self._handle = None


def load_run_log(path: str | Path) -> list[RunLogEntry]:
    """Load valid entries from a run log, ignoring a damaged tail."""
    entries: list[RunLogEntry] = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return entries
    for index, line in enumerate(lines):
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue
        if index == 0:
            if (
                payload.get("format") != RUN_LOG_FORMAT
                or payload.get("version") != RUN_LOG_VERSION
            ):
                return []
            continue
        try:
            entries.append(RunLogEntry.from_dict(payload))
        except (TypeError, ValueError):
            continue
    return entries


def format_run_log(entries: list[RunLogEntry]) -> str:
    lines: list[str] = []
    for entry in entries:
        stamp = time.strftime("%H:%M:%S", time.localtime(entry.timestamp))
        prefix = f"[{stamp}]"
        if entry.label:
            prefix += f" [{entry.label}]"
        lines.append(f"{prefix} {entry.message}")
    return "\n".join(lines)
