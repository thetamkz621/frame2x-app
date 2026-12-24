"""Shared lifecycle and cache helpers for tool capability probes."""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Generic, TypeVar

T = TypeVar("T")
_UNSET = object()


class ProbeIncompleteError(RuntimeError):
    """Raised when a concurrent probe does not finish before the wait limit."""


class ProbeState(Generic[T]):
    """Keep one process-wide probe snapshot with single-flight execution."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._running = False
        self._probed = False
        self._identity: object = None
        self._snapshot: T | None = None

    def snapshot(self, *, identity: object = _UNSET) -> T | None:
        with self._lock:
            if not self._probed or self._snapshot is None:
                return None
            if identity is not _UNSET and self._identity != identity:
                return None
            return self._snapshot

    def complete(self, *, identity: object = _UNSET) -> bool:
        with self._lock:
            if not self._probed:
                return False
            return identity is _UNSET or self._identity == identity

    def running(self) -> bool:
        with self._lock:
            return self._running

    def restore(self, value: T, *, identity: object = None) -> None:
        with self._lock:
            self._snapshot = value
            self._identity = identity
            self._probed = True

    def clear(self) -> None:
        with self._lock:
            self._snapshot = None
            self._identity = None
            self._probed = False

    def run(
        self,
        operation: Callable[[], T],
        *,
        identity: object = None,
        force: bool = False,
        cached: Callable[[], T | None] | None = None,
        wait_timeout: float = 90.0,
    ) -> T:
        """Run or reuse one probe, coalescing concurrent callers."""
        deadline = time.monotonic() + max(0.0, wait_timeout)
        waited = False
        while True:
            with self._lock:
                if not self._running:
                    if force and not waited:
                        self._snapshot = None
                        self._probed = False
                        self._identity = None
                    elif (
                        self._probed
                        and self._snapshot is not None
                        and self._identity == identity
                    ):
                        return self._snapshot
                    if not force and cached is not None:
                        cached_value = cached()
                        if cached_value is not None:
                            self._snapshot = cached_value
                            self._identity = identity
                            self._probed = True
                            return cached_value
                    if self._probed and self._identity != identity:
                        self._snapshot = None
                        self._probed = False
                    self._running = True
                    self._done.clear()
                    break
            remaining = deadline - time.monotonic()
            if remaining <= 0.0 or not self._done.wait(remaining):
                raise ProbeIncompleteError("probe did not finish")
            waited = True
            with self._lock:
                if (
                    self._probed
                    and self._snapshot is not None
                    and self._identity == identity
                ):
                    return self._snapshot

        value: T | None = None
        try:
            value = operation()
            return value
        finally:
            with self._lock:
                if value is not None:
                    self._snapshot = value
                    self._identity = identity
                    self._probed = True
                self._running = False
                self._done.set()


def read_probe_cache(
    path: Path,
    *,
    format_name: str,
    cache_version: int,
    probe_version: int,
) -> dict[str, object] | None:
    """Read a versioned JSON probe cache, returning None when unusable."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("format") != format_name
        or payload.get("version") != cache_version
        or payload.get("probe_version") != probe_version
    ):
        return None
    return payload


def write_probe_cache(
    path: Path,
    *,
    format_name: str,
    cache_version: int,
    probe_version: int,
    fields: dict[str, object],
) -> None:
    """Atomically write a versioned JSON probe cache."""
    payload = {
        **fields,
        "format": format_name,
        "version": cache_version,
        "probe_version": probe_version,
    }
    temporary = path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    except OSError:
        pass
    finally:
        try:
            temporary.unlink()
        except OSError:
            pass
