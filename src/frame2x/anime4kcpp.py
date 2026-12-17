"""Capability probing and CLI choices for Anime4KCPP (``ac_cli``).

Anime4KCPP bundles its models into the executable and compiles CPU, OpenCL
and CUDA backends independently.  The node therefore cannot infer available
backends or devices from files on disk: it has to ask the executable once and
cache the answer.

The cache mirrors the FFmpeg hardware-capability probe:

* the result is written atomically to ``anime4kcpp-capabilities.json`` beside
  the settings file and reused after a restart;
* the cache is bound to the executable path, size and modification time;
* the first probe can run in a background thread, while explicit re-probing
  is available from the tool settings page;
* in-memory state is reset by :func:`clear_probe_cache`, leaving the
  persistent result reusable, just like the FFmpeg hardware probe.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

from . import tools
from .core.executor import ExecutionError
from .core.i18n import tr
from .core.settings import Settings, SettingsStore

DEFAULT_MODEL = "acnet-f8b8-hdn"
DEFAULT_SCALE = 2.0
MIN_SCALE = 1.0
MAX_SCALE = 8.0
DEFAULT_THREADS = 1
MAX_THREADS = 64

_PROBE_TIMEOUT = 5.0
_PROBE_WAIT_TIMEOUT = 30.0
_SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_CAPABILITIES_CACHE_FILENAME = "anime4kcpp-capabilities.json"
_CAPABILITIES_CACHE_FORMAT = "frame2x.anime4kcpp-capabilities"
_CAPABILITIES_CACHE_VERSION = 1
_CAPABILITIES_PROBE_VERSION = 1

_DEVICE_LINE = re.compile(r"^\s{2}\[(\d+)\]\s*(.*?)\s*$")
_PROCESSOR_LINE = re.compile(r"^\s{2}([a-z0-9_-]+)\s{2,}")
_MODEL_LINE = re.compile(r"^\s{2}([A-Za-z0-9][A-Za-z0-9._-]*):\s*$")
_SECTION_HEADERS = {"Devices:", "Processors:", "Models:"}
_BACKEND_LABELS = {
    "auto": "自动",
    "cpu": "CPU",
    "opencl": "OpenCL",
    "cuda": "CUDA",
}

_PROBE_LOCK = threading.Lock()
_PROBE_DONE = threading.Event()
_PROBE_RUNNING = False
_PROBED = False
_PROBED_BINARY: Path | None = None
_SNAPSHOT: Anime4KCPPCapabilities | None = None


class Anime4KCPPProbeError(ExecutionError):
    """Raised when ``ac_cli`` cannot be probed or its output is unusable."""


@dataclass(frozen=True)
class Anime4KCPPDevice:
    """One GPU enumerated by a specific Anime4KCPP backend."""

    backend: str
    index: int
    description: str


@dataclass(frozen=True)
class Anime4KCPPCapabilities:
    """Backends, devices and built-in models reported by ``ac_cli``."""

    version: str
    video_module: str
    license: str
    processors: tuple[str, ...]
    devices: tuple[Anime4KCPPDevice, ...]
    models: tuple[str, ...]
    binary_path: Path | None = None
    probed_at: float = 0.0
    from_cache: bool = False

    def devices_for(self, backend: str) -> tuple[Anime4KCPPDevice, ...]:
        name = (backend or "").strip().lower()
        return tuple(device for device in self.devices if device.backend == name)

    def available_backends(self) -> tuple[str, ...]:
        backends = ["auto"]
        if "cpu" in self.processors:
            backends.append("cpu")
        for backend in ("opencl", "cuda"):
            if backend in self.processors and self.devices_for(backend):
                backends.append(backend)
        return tuple(backends)


def clear_probe_cache() -> None:
    """Reset in-memory probe state; the persistent cache remains reusable."""

    global _PROBE_RUNNING, _PROBED, _PROBED_BINARY, _SNAPSHOT
    with _PROBE_LOCK:
        _PROBED = False
        _PROBE_RUNNING = False
        _PROBED_BINARY = None
        _SNAPSHOT = None
        _PROBE_DONE.clear()


def capabilities_cache_path() -> Path:
    """Return the persistent Anime4KCPP capability cache path."""

    return SettingsStore().path.with_name(_CAPABILITIES_CACHE_FILENAME)


def clear_capabilities_cache() -> None:
    """Remove the persisted capability result, if it exists."""

    try:
        capabilities_cache_path().unlink()
    except OSError:
        pass


def _binary_identity(binary: Path | None) -> dict[str, object] | None:
    if binary is None:
        return None
    try:
        resolved = binary.expanduser().resolve()
        if not resolved.is_file():
            return None
        stat = resolved.stat()
    except OSError:
        return None
    return {
        "path": str(resolved),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }


def _read_capabilities_cache(binary: Path | None) -> Anime4KCPPCapabilities | None:
    identity = _binary_identity(binary)
    if identity is None:
        return None
    try:
        payload = json.loads(capabilities_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("format") != _CAPABILITIES_CACHE_FORMAT
        or payload.get("version") != _CAPABILITIES_CACHE_VERSION
        or payload.get("probe_version") != _CAPABILITIES_PROBE_VERSION
        or payload.get("binary") != identity
    ):
        return None

    processors = payload.get("processors")
    models = payload.get("models")
    raw_devices = payload.get("devices")
    if (
        not isinstance(processors, list)
        or not processors
        or not all(isinstance(item, str) and item for item in processors)
        or not isinstance(models, list)
        or not models
        or not all(isinstance(item, str) and item for item in models)
        or not isinstance(raw_devices, list)
    ):
        return None

    devices: list[Anime4KCPPDevice] = []
    for raw in raw_devices:
        if not isinstance(raw, dict):
            return None
        backend = raw.get("backend")
        index = raw.get("index")
        description = raw.get("description")
        if (
            backend not in {"opencl", "cuda"}
            or isinstance(index, bool)
            or not isinstance(index, int)
            or index < 0
            or not isinstance(description, str)
        ):
            return None
        devices.append(Anime4KCPPDevice(backend, index, description))

    version = payload.get("core_version", "")
    video_module = payload.get("video_module", "")
    license_name = payload.get("license", "")
    if not all(isinstance(value, str) for value in (version, video_module, license_name)):
        return None
    try:
        probed_at = float(payload.get("probed_at", 0.0))
    except (TypeError, ValueError):
        probed_at = 0.0

    return Anime4KCPPCapabilities(
        version=version,
        video_module=video_module,
        license=license_name,
        processors=tuple(processors),
        devices=tuple(devices),
        models=tuple(models),
        binary_path=Path(identity["path"]),
        probed_at=probed_at,
        from_cache=True,
    )


def _write_capabilities_cache(capabilities: Anime4KCPPCapabilities) -> None:
    identity = _binary_identity(capabilities.binary_path)
    if identity is None:
        return
    payload = {
        "format": _CAPABILITIES_CACHE_FORMAT,
        "version": _CAPABILITIES_CACHE_VERSION,
        "probe_version": _CAPABILITIES_PROBE_VERSION,
        "binary": identity,
        "probed_at": float(capabilities.probed_at or time.time()),
        "core_version": capabilities.version,
        "video_module": capabilities.video_module,
        "license": capabilities.license,
        "processors": list(capabilities.processors),
        "devices": [
            {
                "backend": device.backend,
                "index": device.index,
                "description": device.description,
            }
            for device in capabilities.devices
        ],
        "models": list(capabilities.models),
    }
    path = capabilities_cache_path()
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


def _store_snapshot(capabilities: Anime4KCPPCapabilities) -> None:
    """Store a capability snapshot in the process-wide cache."""

    global _PROBED, _PROBED_BINARY, _SNAPSHOT
    _SNAPSHOT = capabilities
    _PROBED_BINARY = (
        capabilities.binary_path.expanduser().resolve()
        if capabilities.binary_path is not None
        else None
    )
    _PROBED = True


def parse_probe_output(output: str) -> Anime4KCPPCapabilities:
    """Parse the combined ``--version --lm --lp --ld`` output.

    Both the v3.2.0 release and current development builds use this layout.
    Device headings are still emitted for compiled backends with no usable
    hardware, so a backend is considered available only when it has at least
    one enumerated device.
    """

    version = ""
    video_module = ""
    license_name = ""
    section = ""
    device_backend = ""
    processors: list[str] = []
    devices: list[Anime4KCPPDevice] = []
    models: list[str] = []
    cpu_section = False

    for raw in output.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not section:
            if stripped.startswith("core version:"):
                version = stripped.split(":", 1)[1].strip()
            elif stripped.startswith("video module:"):
                video_module = stripped.split(":", 1)[1].strip()
            elif stripped.startswith("license:"):
                license_name = stripped.split(":", 1)[1].strip()
        if stripped in _SECTION_HEADERS:
            section = stripped[:-1].lower()
            device_backend = ""
            continue
        if section == "devices":
            if stripped.endswith(":") and not stripped.startswith("["):
                backend = stripped[:-1].strip().lower()
                if backend in {"cpu", "opencl", "cuda"}:
                    device_backend = backend
                    if backend == "cpu":
                        cpu_section = True
                continue
            match = _DEVICE_LINE.match(line)
            if match and device_backend in {"opencl", "cuda"}:
                devices.append(
                    Anime4KCPPDevice(
                        backend=device_backend,
                        index=int(match.group(1)),
                        description=match.group(2).strip(),
                    )
                )
            continue
        if section == "processors":
            match = _PROCESSOR_LINE.match(line)
            if match:
                name = match.group(1).lower()
                if name not in processors:
                    processors.append(name)
            continue
        if section == "models":
            match = _MODEL_LINE.match(line)
            if match:
                name = match.group(1)
                if name not in models:
                    models.append(name)

    if cpu_section and "cpu" not in processors:
        processors.append("cpu")
    if not processors:
        raise Anime4KCPPProbeError(tr("无法解析 Anime4KCPP 后端列表"))
    if not models:
        raise Anime4KCPPProbeError(tr("无法解析 Anime4KCPP 模型列表"))
    return Anime4KCPPCapabilities(
        version=version,
        video_module=video_module,
        license=license_name,
        processors=tuple(processors),
        devices=tuple(devices),
        models=tuple(models),
    )


def _run_probe(binary: Path) -> Anime4KCPPCapabilities:
    path = binary.expanduser().resolve()
    command = [str(path), "--version", "--lm", "--lp", "--ld"]
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PROBE_TIMEOUT,
            creationflags=_SUBPROCESS_FLAGS,
        )
    except subprocess.TimeoutExpired:
        raise Anime4KCPPProbeError(
            tr("Anime4KCPP 探测超时（{} 秒）", _PROBE_TIMEOUT)
        ) from None
    except (OSError, subprocess.SubprocessError) as exc:
        raise Anime4KCPPProbeError(
            tr(
                "无法运行 Anime4KCPP: {}。Windows 请解压完整 CLI 发布包并保留其中的 FFmpeg DLL。",
                exc,
            )
        ) from exc
    output = result.stdout if isinstance(result.stdout, str) else ""
    if result.returncode != 0:
        detail = output.strip() or str(result.returncode)
        raise Anime4KCPPProbeError(
            tr(
                "Anime4KCPP 探测失败（退出码 {}）\n{}",
                result.returncode,
                detail,
            )
        )
    capabilities = parse_probe_output(output)
    return replace(
        capabilities,
        binary_path=path,
        probed_at=time.time(),
        from_cache=False,
    )


def _current_snapshot() -> Anime4KCPPCapabilities | None:
    return _SNAPSHOT if _PROBED else None


def probe_capabilities(
    binary: str | Path | None = None,
    *,
    force: bool = False,
) -> Anime4KCPPCapabilities:
    """Return cached or freshly probed capabilities for Anime4KCPP.

    A persistent result is reused unless ``force`` is true or the executable
    identity changed.  Concurrent callers wait for the in-flight probe, like
    the FFmpeg hardware probe.
    """

    global _PROBE_RUNNING, _PROBED, _PROBED_BINARY, _SNAPSHOT
    if binary is None:
        found = tools.binary_path("anime4kcpp")
        if found is None:
            raise Anime4KCPPProbeError(
                tr("未找到 Anime4KCPP，无法探测后端与设备")
            )
        path = found.expanduser().resolve()
    else:
        path = Path(binary).expanduser().resolve()
    if _binary_identity(path) is None:
        raise Anime4KCPPProbeError(tr("无法运行 Anime4KCPP: {}", path))

    with _PROBE_LOCK:
        if not _PROBE_RUNNING:
            if force:
                _PROBED = False
                _PROBE_DONE.clear()
                _SNAPSHOT = None
                _PROBED_BINARY = None
            elif _PROBED and _PROBED_BINARY == path:
                return _current_snapshot()  # type: ignore[return-value]
            elif _PROBED:
                _PROBED = False
                _SNAPSHOT = None
                _PROBED_BINARY = None
            if not force:
                cached = _read_capabilities_cache(path)
                if cached is not None:
                    _store_snapshot(cached)
                    _PROBE_DONE.set()
                    return cached
            _PROBE_RUNNING = True
            _PROBE_DONE.clear()
            owner = True
        else:
            owner = False

    if not owner:
        _PROBE_DONE.wait(timeout=_PROBE_WAIT_TIMEOUT)
        if force:
            return probe_capabilities(path, force=True)
        with _PROBE_LOCK:
            if _PROBED and _PROBED_BINARY == path:
                return _current_snapshot()  # type: ignore[return-value]
        cached = _read_capabilities_cache(path)
        if cached is not None:
            return cached
        raise Anime4KCPPProbeError(tr("Anime4KCPP 探测未完成"))

    capabilities: Anime4KCPPCapabilities | None = None
    try:
        capabilities = _run_probe(path)
        _write_capabilities_cache(capabilities)
        return capabilities
    finally:
        with _PROBE_LOCK:
            if capabilities is not None:
                _store_snapshot(capabilities)
            _PROBE_RUNNING = False
            _PROBE_DONE.set()


def load_capabilities_for(
    settings: Settings,
    base: Path,
) -> Anime4KCPPCapabilities | None:
    """Return a cached result for an unsaved settings snapshot."""

    binary = tools.inspect_tool("anime4kcpp", settings, base).path
    return _read_capabilities_cache(binary)


def probe_capabilities_for(
    settings: Settings,
    base: Path,
) -> Anime4KCPPCapabilities:
    """Probe Anime4KCPP selected by an unsaved settings snapshot."""

    binary = tools.inspect_tool("anime4kcpp", settings, base).path
    if binary is None:
        raise Anime4KCPPProbeError(
            tr("未找到 Anime4KCPP，无法探测后端与设备")
        )
    capabilities = _run_probe(binary)
    _write_capabilities_cache(capabilities)
    return capabilities


def capabilities() -> Anime4KCPPCapabilities | None:
    """Return the current capability snapshot without starting a probe."""

    with _PROBE_LOCK:
        return _current_snapshot()


def probe_complete() -> bool:
    """Whether a capability snapshot has been loaded or probed."""

    with _PROBE_LOCK:
        return _PROBED


def require_binary() -> tuple[Path, Anime4KCPPCapabilities]:
    """Resolve and probe Anime4KCPP, raising an execution error on failure."""

    binary = tools.require_binary("anime4kcpp", "Anime4KCPP")
    return binary, probe_capabilities(binary)


def current_capabilities() -> Anime4KCPPCapabilities | None:
    """Return an in-memory or on-disk snapshot without running a subprocess.

    Node option callbacks use this best-effort view.  The GUI starts the
    asynchronous probe after launch and refreshes node editors when it
    completes; headless execution probes synchronously through
    :func:`require_binary`.
    """

    binary = tools.binary_path("anime4kcpp")
    if binary is None:
        return None
    path = binary.expanduser().resolve()
    with _PROBE_LOCK:
        if _PROBED and _PROBED_BINARY == path:
            return _current_snapshot()
        if _PROBE_RUNNING:
            return None
    cached = _read_capabilities_cache(path)
    if cached is None:
        return None
    with _PROBE_LOCK:
        if _PROBE_RUNNING:
            if _PROBED and _PROBED_BINARY == path:
                return _current_snapshot()
            return None
        _store_snapshot(cached)
        return _current_snapshot()


def backend_choices() -> tuple[tuple[str, str], ...]:
    capabilities_value = current_capabilities()
    backends = (
        capabilities_value.available_backends()
        if capabilities_value is not None
        else ("auto", "cpu")
    )
    return tuple((_BACKEND_LABELS[backend], backend) for backend in backends)


def model_choices() -> tuple[tuple[str, str], ...]:
    capabilities_value = current_capabilities()
    if capabilities_value is None or not capabilities_value.models:
        # Returning no choices preserves a saved model name in the editor
        # while the tool is unavailable, instead of resetting it to the default.
        return ()
    return tuple((name, name) for name in capabilities_value.models)


def device_choices(processor: object = None) -> tuple[tuple[str, str], ...]:
    choices: list[tuple[str, str]] = [("自动（最快设备）", "-1")]
    backend = str(processor or "").strip().lower()
    if backend not in {"opencl", "cuda"}:
        return tuple(choices)
    capabilities_value = current_capabilities()
    if capabilities_value is None:
        return tuple(choices)
    for device in capabilities_value.devices_for(backend):
        description = device.description or f"GPU {device.index}"
        choices.append((f"{device.index}: {description}", str(device.index)))
    return tuple(choices)
