"""Migrate the legacy workspace failure ledger into cache entries.

Failure markers used to live in <workspace>/state/failures.json.  They now
belong to the cache entry they protect (cache/<key>/failed.json), so their
lifetime follows the result cache: LRU eviction, manual cache cleanup and
directory removal all invalidate the marker automatically.

This module only keeps the one-time migration for users who still have the
old ledger.  New code must use OutputCache.failure()/mark_failed().
"""

from __future__ import annotations

import json
from pathlib import Path

FAILURE_FORMAT = "frame2x.failures"
FAILURE_VERSION = 1
FAILURE_DIRNAME = "state"
FAILURE_FILENAME = "failures.json"


def _text(item: dict, name: str) -> str:
    value = item.get(name, "")
    return "" if value is None else str(value)


def migrate_legacy_failures(workspace: str | Path) -> int:
    """Copy surviving legacy markers into their cache entries.

    A marker is only copied when the cache manifest still exists; there is no
    result to protect otherwise.  The legacy file is removed after a fully
    successful pass, and kept for a retry when a write fails.  Returns the
    number of newly written markers.
    """
    workspace = Path(workspace).expanduser().resolve()
    path = workspace / FAILURE_DIRNAME / FAILURE_FILENAME
    if not path.is_file():
        return 0
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if (
        not isinstance(payload, dict)
        or payload.get("format") != FAILURE_FORMAT
        or payload.get("version") != FAILURE_VERSION
    ):
        return 0
    entries = payload.get("entries")
    if not isinstance(entries, dict):
        return 0

    # Local import avoids a module cycle: cache never imports failures.
    from .cache import OutputCache

    cache = OutputCache(workspace)
    migrated = 0
    complete = True
    for raw_key, item in entries.items():
        if not isinstance(item, dict):
            continue
        key = str(raw_key)
        if not key or cache.failure(key) is not None:
            continue
        try:
            written = cache.mark_failed(
                key,
                node_id=_text(item, "node_id"),
                label=_text(item, "label"),
                reason=_text(item, "reason"),
                run_id=_text(item, "run_id"),
            )
        except OSError:
            complete = False
            continue
        if written:
            migrated += 1

    if complete:
        try:
            path.unlink()
        except OSError:
            pass
    return migrated
