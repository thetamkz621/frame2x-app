"""Execution references and temporary-artefact retention.

Run directories are scratch space: a node's temporary output is only needed
while its consumers run. The scheduler registers outputs and acquires/releases
input references so a future in-run cleanup can never delete data that is
still being read. Retention itself is deliberately coarse: the newest runs
are kept for preview and debugging, older run directories are removed at the
next safe point (before a new run starts or from the cleanup command).
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .data_types import DATA_TYPES
from .settings import DEFAULT_KEEP_RUNS, load_quiet

if TYPE_CHECKING:
    from .history import HistoryStore


def keep_runs() -> int:
    """Number of newest run directories to keep; 0 removes all old runs."""
    raw = os.environ.get("FRAME2X_KEEP_RUNS")
    if raw is not None and raw.strip():
        try:
            return max(0, int(raw))
        except ValueError:
            return DEFAULT_KEEP_RUNS
    return max(0, load_quiet().runtime.keep_runs)


def data_path(value) -> Path | None:
    """Filesystem location of a typed node output, if it has one."""
    spec = DATA_TYPES.for_value(value)
    return spec.path_of(value) if spec is not None else None


@dataclass
class CleanupResult:
    removed: list[Path] = field(default_factory=list)
    skipped_pinned: list[Path] = field(default_factory=list)
    freed_bytes: int = 0
    failures: int = 0

    @property
    def empty(self) -> bool:
        return not self.removed


class ArtifactRegistry:
    """Per-run reference counts for artefacts produced or consumed."""

    def __init__(self) -> None:
        self._lifetime: dict[Path, str] = {}
        self._refs: dict[Path, int] = {}

    def register(self, path: str | Path, lifetime: str = "temporary") -> Path:
        resolved = Path(path).expanduser().resolve()
        self._lifetime.setdefault(resolved, lifetime)
        self._refs.setdefault(resolved, 0)
        return resolved

    def acquire(self, path: str | Path) -> Path:
        resolved = Path(path).expanduser().resolve()
        self._refs[resolved] = self._refs.get(resolved, 0) + 1
        return resolved

    def release(self, path: str | Path) -> None:
        resolved = Path(path).expanduser().resolve()
        count = self._refs.get(resolved, 0)
        if count <= 0:
            return
        self._refs[resolved] = count - 1

    def active(self) -> dict[Path, int]:
        return {path: count for path, count in self._refs.items() if count > 0}

    def temporary_unreferenced(self) -> list[Path]:
        return [
            path
            for path, lifetime in self._lifetime.items()
            if lifetime == "temporary" and self._refs.get(path, 0) == 0
        ]


def directory_size(directory: Path) -> int:
    total = 0
    try:
        for root, _dirs, files in os.walk(directory):
            for name in files:
                try:
                    total += (Path(root) / name).stat().st_size
                except OSError:
                    continue
    except OSError:
        return total
    return total


def run_cleanup_candidates(workspace: str | Path, keep: int | None = None) -> list[Path]:
    """Run directories that a cleanup would remove (newest *keep* stay)."""
    workspace = Path(workspace).expanduser().resolve()
    runs_dir = workspace / "runs"
    if not runs_dir.is_dir():
        return []
    keep = keep_runs() if keep is None else max(0, int(keep))
    directories = sorted(
        (path for path in runs_dir.iterdir() if path.is_dir()),
        key=lambda path: (path.stat().st_mtime_ns, path.name),
    )
    return directories[: max(0, len(directories) - keep)]


def cleanup_old_runs(
    workspace: str | Path,
    keep: int | None = None,
    history: HistoryStore | None = None,
    reason: str = "run-cleanup",
    protected_paths: list[str | Path] | None = None,
) -> CleanupResult:
    """Remove run directories older than the newest *keep* runs.

    Only called from safe points: before a run starts, or from the explicit
    cleanup action. Cache products and final outputs are never touched.
    """
    workspace = Path(workspace).expanduser().resolve()
    result = CleanupResult()
    protected = [
        Path(path).expanduser().resolve() for path in (protected_paths or [])
    ]
    for victim in run_cleanup_candidates(workspace, keep):
        resolved_victim = victim.expanduser().resolve()
        if any(
            path == resolved_victim or path.is_relative_to(resolved_victim)
            for path in protected
        ):
            result.skipped_pinned.append(victim)
            continue
        size = directory_size(victim)
        try:
            shutil.rmtree(victim)
        except OSError:
            result.failures += 1
            continue
        result.removed.append(victim)
        result.freed_bytes += size
    if history is not None and result.removed:
        try:
            history.release_under(result.removed, reason=reason)
        except (OSError, ValueError):
            pass
    return result
