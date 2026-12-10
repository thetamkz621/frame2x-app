"""Content-addressed output cache for node results.

A fingerprint is derived from the node type, the effective parameters, the
fingerprints of the inputs, the application version and the resolved external
binaries. Results are stored as manifests under <workspace>/cache/<key>/
together with the typed output objects. A manifest only counts as a hit while
every recorded artefact still exists on disk.

The cache is deliberately conservative: any read or write problem, unknown
output type or malformed manifest is treated as a miss, never as a run failure.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import __version__ as APP_VERSION
from .. import tools
from .data_types import DATA_TYPES
from .i18n import tr
from .registry import NodeDefinition
from .settings import DEFAULT_CACHE_LIMIT_BYTES, load_quiet

CACHE_FORMAT = "frame2x.cache"
CACHE_VERSION = 3  # bumped for timeline/chunk metadata and registry-based payloads
MANIFEST_NAME = "manifest.json"
FAILED_NAME = "failed.json"
FAILED_FORMAT = "frame2x.cache-failure"
FAILED_VERSION = 1


def cache_limit_bytes() -> int:
    """Cache size budget; 0 or less disables automatic eviction."""
    raw = os.environ.get("FRAME2X_CACHE_MAX_BYTES")
    if raw is not None and raw.strip():
        try:
            return int(raw)
        except ValueError:
            return DEFAULT_CACHE_LIMIT_BYTES
    return max(0, load_quiet().runtime.cache_max_bytes)

class UncacheableError(Exception):
    """An output value cannot be represented in a manifest."""


@dataclasses.dataclass(frozen=True)
class CacheFailure:
    """Metadata for a cache entry whose last execution failed."""

    key: str
    node_id: str = ""
    label: str = ""
    reason: str = ""
    run_id: str = ""
    created_at: float = 0.0


# ------------------------------------------------------------------ signatures
def _resolve(value: str | Path, workspace: Path) -> Path:
    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        path = workspace / path
    return path.resolve()


def _stat_signature(path: Path) -> dict | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return {"path": str(path), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def parameter_signature(
    definition: NodeDefinition, parameters: dict, workspace: str | Path
) -> dict:
    """Fingerprint file-backed parameters.

    Only inputs are inspected: a save_file destination does not exist before the
    first run, so including it would make the first and second run produce
    different keys and the cache would never hit.
    """
    workspace = Path(workspace)
    signature: dict[str, Any] = {}
    for param in definition.params:
        if param.kind not in {"path", "path_list", "choice"}:
            continue
        if not param.affects_cache:
            continue
        if param.kind == "path" and param.path_mode == "save_file":
            continue
        value = parameters.get(param.id)
        if param.kind == "path_list":
            values = value if isinstance(value, (list, tuple)) else ()
            stats = [
                stat
                for item in values
                if str(item).strip()
                and (stat := _stat_signature(_resolve(item, workspace))) is not None
            ]
            if stats:
                signature[param.id] = stats
            continue
        if not isinstance(value, (str, os.PathLike)) or not str(value):
            continue
        stat = _stat_signature(_resolve(value, workspace))
        if stat is not None:
            signature[param.id] = stat
    return signature


def tool_signature(definition: NodeDefinition) -> dict[str, dict | str]:
    """Fingerprint the external binaries a node depends on."""
    signature: dict[str, dict | str] = {}
    for key in definition.tools:
        path = tools.binary_path(key)
        if path is None:
            signature[key] = ""
            continue
        stat = _stat_signature(Path(path))
        signature[key] = stat if stat is not None else {"path": str(path)}
    return signature


def _json_value(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


def fingerprint(
    definition: NodeDefinition,
    parameters: dict,
    input_keys: dict[str, str],
    workspace: str | Path,
    *,
    definition_version: int = 1,
    variant: str = "",
    interface_digest: str = "",
) -> str:
    """Stable key for one node result.

    input_keys maps input port ids to the keys of the upstream nodes, so a chain
    invalidates itself without hashing frame contents.
    """
    cached_parameters = {
        key: value
        for key, value in parameters.items()
        if key not in {param.id for param in definition.params if not param.affects_cache}
    }
    payload = {
        "format": CACHE_FORMAT,
        "version": CACHE_VERSION,
        "app": APP_VERSION,
        "type": definition.type,
        "parameters": _json_value(dict(sorted(cached_parameters.items()))),
        "input_files": parameter_signature(definition, parameters, workspace),
        "tools": tool_signature(definition),
        "inputs": {key: input_keys[key] for key in sorted(input_keys)},
    }
    # Keep existing cache keys stable for standard version-1/default-variant
    # nodes while making future definition versions and variants explicit.
    if int(definition_version) != 1:
        payload["definition_version"] = int(definition_version)
        if interface_digest:
            payload["interface_digest"] = interface_digest
    if variant:
        payload["variant"] = variant
    if definition.cache_signature is not None:
        payload["source_signature"] = _json_value(
            definition.cache_signature(parameters, Path(workspace))
        )
    encoded = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]


# -------------------------------------------------------------- serialisation
def serialize_data_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return {"$path": str(value)}
    if isinstance(value, (list, tuple)):
        return [serialize_data_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): serialize_data_value(item) for key, item in value.items()}
    spec = DATA_TYPES.for_value(value) if dataclasses.is_dataclass(value) else None
    if spec is not None:
        fields = {}
        for field in dataclasses.fields(value):
            if field.name.startswith("_"):
                continue  # FrameSequence._paths is a cache, rebuilt by rescanning
            fields[field.name] = serialize_data_value(getattr(value, field.name))
        return {"$type": spec.serialization_id, "fields": fields}
    raise UncacheableError(
            tr("无法缓存的输出类型: {}", type(value).__name__)
        )


def deserialize_data_value(payload: Any) -> Any:
    if isinstance(payload, list):
        return [deserialize_data_value(item) for item in payload]
    if not isinstance(payload, dict):
        return payload
    if "$path" in payload:
        return Path(payload["$path"])
    if "$type" in payload:
        name = payload["$type"]
        spec = DATA_TYPES.by_serialization_id(name)
        if spec is None:
            raise UncacheableError(tr("未知的数据类型: {}", name))
        fields = payload.get("fields", {})
        return spec.data_class(**{key: deserialize_data_value(value) for key, value in fields.items()})
    return {key: deserialize_data_value(item) for key, item in payload.items()}


def _artefact_snapshot(outputs: dict) -> dict[str, dict | list[dict]]:
    """Record the on-disk identity of every output artefact.

    The manifest is only a hit while those files are unchanged: a shared
    destination (for example the encode output path) can be overwritten by a
    later run with different parameters.
    """
    snapshot: dict[str, dict | list[dict]] = {}
    for name, value in outputs.items():
        spec = DATA_TYPES.for_value(value)
        if spec is None:
            continue
        paths = spec.all_paths(value)
        stats = [
            signature
            for path in paths
            if (signature := _stat_signature(Path(path))) is not None
        ]
        if len(stats) == 1:
            snapshot[name] = stats[0]
        elif stats:
            snapshot[name] = stats
    return snapshot


def artifacts_present(value: Any) -> bool:
    """Cheap check that a decoded output still points at real files."""
    spec = DATA_TYPES.for_value(value) if dataclasses.is_dataclass(value) else None
    return spec.is_present(value) if spec is not None else True


# ------------------------------------------------------------------- the store
class OutputCache:
    """Reads and writes manifests in <workspace>/cache."""

    def __init__(
        self,
        workspace: str | Path,
        enabled: bool = True,
        limit_bytes: int | None = None,
        on_release: Callable[[list[Path], str], None] | None = None,
    ) -> None:
        self.workspace = Path(workspace)
        self.root = self.workspace / "cache"
        self.enabled = enabled
        self.limit_bytes = cache_limit_bytes() if limit_bytes is None else int(limit_bytes)
        self.on_release = on_release
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def products_dir(self, key: str) -> Path:
        """Directory that owns the artefacts of one cached result."""
        return self.root / key / "products"

    def staging_dir(self, key: str) -> Path:
        """Private work directory for a result that is not committed yet."""
        return self.products_dir(key) / f".stage-{os.getpid()}-{uuid.uuid4().hex[:8]}"

    def cleanup_stages(self, key: str, keep: str | Path | None = None) -> int:
        """Remove uncommitted sibling staging directories after a commit."""
        products = self.products_dir(key)
        kept = Path(keep).resolve() if keep is not None else None
        removed = 0
        if not products.is_dir():
            return 0
        for candidate in products.glob(".stage-*"):
            if not candidate.is_dir():
                continue
            if kept is not None and candidate.resolve() == kept:
                continue
            try:
                shutil.rmtree(candidate)
                removed += 1
            except OSError:
                pass
        return removed

    def _failure_path(self, key: str) -> Path:
        return self.root / key / FAILED_NAME

    def manifest_uses(self, key: str, path: str | Path) -> bool:
        """Whether the current manifest references an artefact under *path*."""
        manifest = self.root / key / MANIFEST_NAME
        target = Path(path).expanduser().resolve()

        def matches(value) -> bool:
            if isinstance(value, dict):
                raw = value.get("$path")
                if raw:
                    candidate = Path(str(raw)).expanduser().resolve()
                    try:
                        if candidate == target or candidate.is_relative_to(target):
                            return True
                    except ValueError:
                        pass
                return any(matches(item) for item in value.values())
            if isinstance(value, (list, tuple)):
                return any(matches(item) for item in value)
            return False

        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            return matches(payload.get("outputs") or {})
        except (OSError, ValueError, TypeError):
            return False

    def failure(self, key: str) -> CacheFailure | None:
        """Read the failure marker stored with one cache entry."""
        if not key:
            return None
        path = self._failure_path(key)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if (
            not isinstance(data, dict)
            or data.get("format") != FAILED_FORMAT
            or data.get("version") != FAILED_VERSION
            or data.get("key") != key
        ):
            return None
        try:
            created_at = float(data.get("created_at", 0.0) or 0.0)
        except (TypeError, ValueError):
            created_at = 0.0
        return CacheFailure(
            key=key,
            node_id=str(data.get("node_id", "")),
            label=str(data.get("label", "")),
            reason=str(data.get("reason", "")),
            run_id=str(data.get("run_id", "")),
            created_at=created_at,
        )

    def mark_failed(
        self,
        key: str,
        node_id: str = "",
        label: str = "",
        reason: str = "",
        run_id: str = "",
    ) -> bool:
        """Record a failure next to an existing cached result.

        Without a manifest there is nothing to protect, so no marker is
        written.  The file is replaced atomically; a write failure leaves the
        previous marker (if any) intact.
        """
        if not key:
            return False
        directory = self.root / key
        if not (directory / MANIFEST_NAME).is_file():
            return False
        payload = {
            "format": FAILED_FORMAT,
            "version": FAILED_VERSION,
            "key": key,
            "node_id": node_id,
            "label": label,
            "reason": reason[:300],
            "run_id": run_id,
            "created_at": time.time(),
        }
        temporary = directory / f".{FAILED_NAME}.{os.getpid()}.tmp"
        try:
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(temporary, self._failure_path(key))
        finally:
            try:
                temporary.unlink()
            except OSError:
                pass
        return True

    def clear_failed(self, key: str) -> bool:
        """Remove one failure marker, leaving the cached result untouched."""
        if not key:
            return False
        try:
            self._failure_path(key).unlink()
        except FileNotFoundError:
            return False
        return True

    def clear_failed_keys(self, keys) -> int:
        cleared = 0
        for key in {key for key in keys if key}:
            try:
                if self.clear_failed(key):
                    cleared += 1
            except OSError:
                continue
        return cleared

    def failed_entries(self) -> dict[str, CacheFailure]:
        """All failure markers in this workspace, keyed by cache key."""
        if not self.root.is_dir():
            return {}
        failures: dict[str, CacheFailure] = {}
        for directory in self.root.iterdir():
            if not directory.is_dir():
                continue
            failure = self.failure(directory.name)
            if failure is not None:
                failures[failure.key] = failure
        return failures

    def failed_count(self) -> int:
        return len(self.failed_entries())

    def clear_all_failed(self) -> int:
        cleared = 0
        for failure in self.failed_entries().values():
            try:
                self._failure_path(failure.key).unlink()
                cleared += 1
            except OSError:
                continue
        return cleared

    def lock(self, key: str) -> threading.Lock:
        """Serialises execution of two nodes that produce the same key."""
        with self._locks_guard:
            return self._locks.setdefault(key, threading.Lock())

    def fingerprint(
        self,
        definition: NodeDefinition,
        parameters: dict,
        input_keys: dict[str, str],
        *,
        definition_version: int = 1,
        variant: str = "",
        interface_digest: str = "",
    ) -> str:
        return fingerprint(
            definition,
            parameters,
            input_keys,
            self.workspace,
            definition_version=definition_version,
            variant=variant,
            interface_digest=interface_digest,
        )

    def load(self, key: str) -> dict | None:
        if not self.enabled or not key:
            return None
        if self.failure(key) is not None:
            return None
        path = self.root / key / MANIFEST_NAME
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if (
            not isinstance(data, dict)
            or data.get("format") != CACHE_FORMAT
            or data.get("version") != CACHE_VERSION
            or data.get("key") != key
        ):
            return None
        raw_outputs = data.get("outputs")
        if not isinstance(raw_outputs, dict):
            return None
        try:
            outputs = {name: deserialize_data_value(item) for name, item in raw_outputs.items()}
        except (UncacheableError, TypeError, ValueError):
            return None
        if not all(artifacts_present(value) for value in outputs.values()):
            return None
        try:
            os.utime(path, None)  # LRU: a hit keeps this entry fresh
        except OSError:
            pass
        recorded = data.get("artefacts") or {}
        if not isinstance(recorded, dict):
            return None
        for recorded_value in recorded.values():
            values = (
                recorded_value
                if isinstance(recorded_value, list)
                else [recorded_value]
            )
            if any(
                not isinstance(stat, dict)
                or _stat_signature(Path(stat.get("path", ""))) != stat
                for stat in values
            ):
                return None
        return outputs

    def store(
        self,
        key: str,
        definition: NodeDefinition,
        parameters: dict,
        input_keys: dict[str, str],
        outputs: dict,
        *,
        definition_version: int = 1,
        variant: str = "",
        interface_digest: str = "",
    ) -> None:
        if not self.enabled or not key:
            return
        encoded = {name: serialize_data_value(value) for name, value in outputs.items()}
        manifest = {
            "format": CACHE_FORMAT,
            "version": CACHE_VERSION,
            "key": key,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "app_version": APP_VERSION,
            "node": {
                "type": definition.type,
                "label": definition.label,
                "definition_version": int(definition_version),
                "variant": variant,
                "interface_digest": interface_digest,
            },
            "parameters": _json_value(parameters),
            "inputs": dict(input_keys),
            "outputs": encoded,
            "artefacts": _artefact_snapshot(outputs),
        }
        directory = self.root / key
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / MANIFEST_NAME
        temporary = directory / f".{MANIFEST_NAME}.{os.getpid()}.tmp"
        temporary.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(temporary, target)
        # A durable new result supersedes the previous failure.  Keep the
        # marker if this unlink fails; the next run will simply re-execute.
        try:
            self.clear_failed(key)
        except OSError:
            pass

    # ------------------------------------------------------------- eviction
    @staticmethod
    def _directory_size(path: Path) -> int:
        total = 0
        try:
            for item in path.rglob("*"):
                if item.is_file():
                    try:
                        total += item.stat().st_size
                    except OSError:
                        continue
        except OSError:
            return total
        return total

    def enforce_limit(
        self,
        keep: set[str] | None = None,
        *,
        protected_keys: set[str] | None = None,
    ) -> list[str]:
        """Evict least-recently-used entries until the cache fits the budget.

        Entries used by the current run or pinned by Pseudo nodes are never
        evicted, even when they alone exceed the budget.
        """
        if not self.enabled or self.limit_bytes <= 0 or not self.root.is_dir():
            return []
        keep = (keep or set()) | (protected_keys or set())
        entries: list[tuple[float, str, int]] = []
        total = 0
        for directory in self.root.iterdir():
            manifest = directory / MANIFEST_NAME
            if not directory.is_dir() or not manifest.is_file():
                continue
            size = self._directory_size(directory)
            total += size
            try:
                stamp = manifest.stat().st_mtime
            except OSError:
                stamp = 0.0
            entries.append((stamp, directory.name, size))
        evicted: list[str] = []
        released_paths: list[Path] = []
        for _, key, size in sorted(entries):
            if total <= self.limit_bytes:
                break
            if key in keep:
                continue
            try:
                shutil.rmtree(self.root / key)
            except OSError:
                continue
            total -= size
            evicted.append(key)
            released_paths.append(self.root / key)
        if self.on_release is not None and released_paths:
            try:
                self.on_release(released_paths, "cache-evicted")
            except (OSError, ValueError):
                pass
        return evicted
