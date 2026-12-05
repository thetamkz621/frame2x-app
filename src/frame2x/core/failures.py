"""Persistent cache-key failures.

A node failure must not silently fall back to an older cached result.  The old
manifest is kept so the user can still recover it by explicitly clearing the
failure, but every run consults this ledger before loading the cache.  A
successful execution clears the marker automatically.

The ledger is intentionally coarser than full node state: it is keyed by the
cache fingerprint, so parameter changes naturally produce a different key and
are not blocked by an unrelated old failure.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .cache import MANIFEST_NAME
from .migrations import MigrationError, migrate, register_format
from .settings import DEFAULT_MAX_ENTRIES, load_quiet

FAILURE_FORMAT = "frame2x.failures"
FAILURE_VERSION = 1
FAILURE_DIRNAME = "state"
FAILURE_FILENAME = "failures.json"
register_format(FAILURE_FORMAT, FAILURE_VERSION, {}, "失败标记")


@dataclass(frozen=True)
class FailureEntry:
    key: str
    node_id: str
    label: str
    reason: str = ""
    created_at: float = 0.0


def failure_max_entries() -> int:
    """Failure-ledger capacity; env overrides settings."""
    raw = os.environ.get("FRAME2X_FAILURE_MAX_ENTRIES")
    if raw is not None and raw.strip():
        try:
            return max(1, int(raw))
        except ValueError:
            return DEFAULT_MAX_ENTRIES
    return max(1, load_quiet().runtime.failure_max_entries)


class FailureStore:
    """Workspace-level set of cache keys whose last execution failed."""

    _lock = threading.Lock()

    def __init__(self, workspace: str | Path, max_entries: int | None = None) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.path = self.workspace / FAILURE_DIRNAME / FAILURE_FILENAME
        self.max_entries = (
            failure_max_entries()
            if max_entries is None
            else max(1, int(max_entries))
        )

    def entries(self) -> dict[str, FailureEntry]:
        return self._load()

    def keys(self) -> set[str]:
        return set(self._load())

    def prune(self) -> int:
        """Drop markers whose cache entry no longer exists.

        A failed key only needs to block an existing old result. If the cache
        directory is gone (LRU/cleanup/manual removal), the marker is dead
        weight and would otherwise occupy the bounded ledger forever.
        """
        cache_root = self.workspace / "cache"
        with self._lock:
            entries = self._load()
            original = len(entries)
            if cache_root.is_dir():
                existing = {
                    path.name
                    for path in cache_root.iterdir()
                    if path.is_dir() and (path / MANIFEST_NAME).is_file()
                }
                entries = {
                    key: entry for key, entry in entries.items() if key in existing
                }
            if len(entries) > self.max_entries:
                ordered = sorted(entries.values(), key=lambda item: item.created_at)
                entries = {item.key: item for item in ordered[-self.max_entries :]}
            if len(entries) != original:
                if entries:
                    self._save(entries)
                else:
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                return original - len(entries)
            return 0

    def count(self) -> int:
        return len(self._load())

    def is_failed(self, key: str) -> bool:
        return bool(key) and key in self._load()

    def mark(self, key: str, node_id: str, label: str, reason: str = "") -> None:
        if not key:
            return
        with self._lock:
            entries = self._load()
            entries[key] = FailureEntry(
                key=key,
                node_id=node_id,
                label=label,
                reason=reason[:300],
                created_at=time.time(),
            )
            if len(entries) > self.max_entries:
                ordered = sorted(entries.values(), key=lambda item: item.created_at)
                entries = {item.key: item for item in ordered[-self.max_entries :]}
            self._save(entries)

    def clear_keys(self, keys: list[str] | set[str]) -> int:
        wanted = {key for key in keys if key}
        if not wanted:
            return 0
        with self._lock:
            entries = self._load()
            removed = [key for key in wanted if key in entries]
            if not removed:
                return 0
            for key in removed:
                entries.pop(key, None)
            self._save(entries)
            return len(removed)

    def clear_nodes(self, node_ids: list[str] | set[str]) -> int:
        wanted = {node_id for node_id in node_ids if node_id}
        if not wanted:
            return 0
        with self._lock:
            entries = self._load()
            removed = [
                key for key, entry in entries.items() if entry.node_id in wanted
            ]
            if not removed:
                return 0
            for key in removed:
                entries.pop(key, None)
            self._save(entries)
            return len(removed)

    def clear_all(self) -> int:
        with self._lock:
            count = len(self._load())
            try:
                self.path.unlink()
            except OSError:
                pass
            return count

    # ---------------------------------------------------------------- storage
    def _load(self) -> dict[str, FailureEntry]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(payload, dict):
            return {}
        try:
            payload = migrate(payload, FAILURE_FORMAT)
        except MigrationError:
            return {}
        entries = payload.get("entries")
        if not isinstance(entries, dict):
            return {}
        result: dict[str, FailureEntry] = {}
        for key, item in entries.items():
            if not isinstance(item, dict):
                continue
            result[str(key)] = FailureEntry(
                key=str(key),
                node_id=str(item.get("node_id", "")),
                label=str(item.get("label", "")),
                reason=str(item.get("reason", "")),
                created_at=float(item.get("created_at", 0.0) or 0.0),
            )
        return result

    def _save(self, entries: dict[str, FailureEntry]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "format": FAILURE_FORMAT,
            "version": FAILURE_VERSION,
            "entries": {
                key: {
                    "node_id": entry.node_id,
                    "label": entry.label,
                    "reason": entry.reason,
                    "created_at": entry.created_at,
                }
                for key, entry in entries.items()
            },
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
