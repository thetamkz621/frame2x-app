"""Enumerate Vulkan physical devices for ncnn-vulkan node options.

ncnn selects a device by index through -g N, so the useful label for a
choice is the Vulkan physical-device name at that index.

The probe runs in a short-lived child process.  A broken Vulkan driver can
crash or hang while loading, and that cannot be caught in-process, so the
parent only parses a small JSON line and falls back to generic choices when
the child fails or exceeds its timeout.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import logging
import os
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .core.i18n import tr
from .core.settings import SettingsStore
from .paths import is_frozen

LOGGER = logging.getLogger("frame2x")

_VK_STRUCTURE_TYPE_APPLICATION_INFO = 0
_VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO = 1
_VK_SUCCESS = 0
_VK_INCOMPLETE = 5
_VK_API_VERSION_1_0 = 1 << 22
_VK_INSTANCE_CREATE_ENUMERATE_PORTABILITY_BIT_KHR = 0x00000001
_DEVICE_NAME_SIZE = 256
_MEMORY_TYPE_COUNT = 32
_MEMORY_HEAP_LIMIT = 16
_MEMORY_HEAP_COUNT_OFFSET = 4 + _MEMORY_TYPE_COUNT * 8
_MEMORY_HEAP_OFFSET = _MEMORY_HEAP_COUNT_OFFSET + 4
_MEMORY_HEAP_SIZE = 16
_MEMORY_PROPERTIES_BYTES = _MEMORY_HEAP_OFFSET + _MEMORY_HEAP_LIMIT * _MEMORY_HEAP_SIZE
_VK_MEMORY_HEAP_DEVICE_LOCAL = 0x1

_PORTABILITY_EXTENSION = b"VK_KHR_portability_enumeration"

_DUMP_PREFIX = "FRAME2X_VULKAN="
_DISABLE_ENV = "FRAME2X_NO_VULKAN_PROBE"
_TIMEOUT_ENV = "FRAME2X_VULKAN_TIMEOUT"
_DEFAULT_TIMEOUT = 2.0
PROBE_FLAG = "--internal-probe-vulkan"

_CAPABILITIES_CACHE_FILENAME = "vulkan-devices.json"
_CAPABILITIES_CACHE_FORMAT = "frame2x.vulkan-devices"
_CAPABILITIES_CACHE_VERSION = 1
_CAPABILITIES_PROBE_VERSION = 1

_PROBE_LOCK = threading.Lock()
_PROBE_RUNNING = False
_PROBE_DONE = threading.Event()
_PROBED = False
_SNAPSHOT: VulkanCapabilities | None = None

_DEVICE_KINDS = {
    0: "其他",
    1: "核显",
    2: "独显",
    3: "虚拟",
    4: "软件渲染",
}

_LIBRARY_CANDIDATES = (
    "libvulkan.so.1",
    "libvulkan.so",
    "vulkan-1.dll",
    "libvulkan.dylib",
    "libvulkan.1.dylib",
)


@dataclass(frozen=True)
class VulkanDevice:
    """One physical device exposed by the Vulkan loader."""

    index: int
    name: str
    kind: int
    vendor_id: int = 0
    device_id: int = 0
    memory_mb: int = 0

    def describe(self) -> str:
        return f"{self.index}: {self.name}"


@dataclass(frozen=True)
class VulkanCapabilities:
    """One cached or freshly produced Vulkan device enumeration."""

    devices: tuple[VulkanDevice, ...] = ()
    probed_at: float = 0.0
    from_cache: bool = False
    disabled: bool = False
    error: str = ""


class _VkApplicationInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_int32),
        ("pNext", ctypes.c_void_p),
        ("pApplicationName", ctypes.c_char_p),
        ("applicationVersion", ctypes.c_uint32),
        ("pEngineName", ctypes.c_char_p),
        ("engineVersion", ctypes.c_uint32),
        ("apiVersion", ctypes.c_uint32),
    ]


class _VkInstanceCreateInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_int32),
        ("pNext", ctypes.c_void_p),
        ("flags", ctypes.c_uint32),
        ("pApplicationInfo", ctypes.POINTER(_VkApplicationInfo)),
        ("enabledLayerCount", ctypes.c_uint32),
        ("ppEnabledLayerNames", ctypes.POINTER(ctypes.c_char_p)),
        ("enabledExtensionCount", ctypes.c_uint32),
        ("ppEnabledExtensionNames", ctypes.POINTER(ctypes.c_char_p)),
    ]


def _loader_class() -> type[ctypes.CDLL]:
    # Vulkan uses __stdcall entry points on 32-bit Windows; PySide6 itself is
    # 64-bit, but keep the guard so a 32-bit interpreter cannot corrupt the stack.
    if sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 4:
        return ctypes.WinDLL  # type: ignore[attr-defined,no-any-return]
    return ctypes.CDLL


def _library_names() -> list[str]:
    names: list[str] = []
    if sys.platform == "win32":
        root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
        if root:
            names.append(str(Path(root) / "System32" / "vulkan-1.dll"))
    found = ctypes.util.find_library("vulkan")
    if found:
        names.append(found)
    names.extend(_LIBRARY_CANDIDATES)
    return names


@lru_cache(maxsize=1)
def _load_loader() -> ctypes.CDLL | None:
    factory = _loader_class()
    seen: set[str] = set()
    for name in _library_names():
        if not name or name in seen:
            continue
        seen.add(name)
        try:
            library = factory(name)
        except OSError:
            continue
        try:
            library.vkCreateInstance.argtypes = [
                ctypes.POINTER(_VkInstanceCreateInfo),
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            ]
            library.vkCreateInstance.restype = ctypes.c_int
            library.vkDestroyInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            library.vkDestroyInstance.restype = None
            library.vkEnumeratePhysicalDevices.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_void_p),
            ]
            library.vkEnumeratePhysicalDevices.restype = ctypes.c_int
            library.vkGetPhysicalDeviceProperties.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            library.vkGetPhysicalDeviceProperties.restype = None
            library.vkGetPhysicalDeviceMemoryProperties.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            library.vkGetPhysicalDeviceMemoryProperties.restype = None
        except AttributeError:
            continue
        return library
    return None


def _create_instance(library: ctypes.CDLL) -> ctypes.c_void_p | None:
    application = _VkApplicationInfo(
        _VK_STRUCTURE_TYPE_APPLICATION_INFO,
        None,
        b"frame2x-app",
        1,
        b"frame2x-app",
        1,
        _VK_API_VERSION_1_0,
    )
    variants: list[tuple[int, int, object]] = [(0, 0, None)]
    if sys.platform == "darwin":
        # MoltenVK hides portable devices unless enumeration is opted in.
        extensions = (ctypes.c_char_p * 1)(_PORTABILITY_EXTENSION)
        names = ctypes.cast(extensions, ctypes.POINTER(ctypes.c_char_p))
        variants.insert(0, (_VK_INSTANCE_CREATE_ENUMERATE_PORTABILITY_BIT_KHR, 1, names))

    for flags, extension_count, extension_names in variants:
        create_info = _VkInstanceCreateInfo(
            _VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
            None,
            flags,
            ctypes.pointer(application),
            0,
            None,
            extension_count,
            extension_names,
        )
        instance = ctypes.c_void_p()
        result = library.vkCreateInstance(
            ctypes.byref(create_info), None, ctypes.byref(instance)
        )
        if result == _VK_SUCCESS and instance.value:
            return instance
    return None


def _memory_mb_from_raw(raw: bytes) -> int:
    """Sum the device-local heaps of VkPhysicalDeviceMemoryProperties."""
    heap_count = struct.unpack_from("=I", raw, _MEMORY_HEAP_COUNT_OFFSET)[0]
    total = 0
    for index in range(min(heap_count, _MEMORY_HEAP_LIMIT)):
        size, flags = struct.unpack_from(
            "=QQ", raw, _MEMORY_HEAP_OFFSET + index * _MEMORY_HEAP_SIZE
        )
        if flags & _VK_MEMORY_HEAP_DEVICE_LOCAL:
            total += size
    return total // (1024 * 1024)


def _read_memory_mb(library: ctypes.CDLL, handle: ctypes.c_void_p) -> int:
    words = (_MEMORY_PROPERTIES_BYTES + 7) // 8
    buffer = (ctypes.c_uint64 * words)()
    library.vkGetPhysicalDeviceMemoryProperties(handle, ctypes.byref(buffer))
    return _memory_mb_from_raw(bytes(buffer))


def _enumerate() -> tuple[VulkanDevice, ...]:
    library = _load_loader()
    if library is None:
        return ()
    instance = _create_instance(library)
    if instance is None:
        return ()
    try:
        handles: ctypes.Array[ctypes.c_void_p] | None = None
        for _attempt in range(3):
            count = ctypes.c_uint32(0)
            result = library.vkEnumeratePhysicalDevices(instance, ctypes.byref(count), None)
            if result != _VK_SUCCESS or count.value == 0:
                return ()
            handles = (ctypes.c_void_p * count.value)()
            result = library.vkEnumeratePhysicalDevices(
                instance, ctypes.byref(count), handles
            )
            if result == _VK_SUCCESS:
                break
            if result != _VK_INCOMPLETE:
                return ()
        if handles is None:
            return ()

        devices: list[VulkanDevice] = []
        for index, handle in enumerate(handles[: count.value]):
            # VkPhysicalDeviceProperties is larger than the fields we read;
            # a uint64 array is oversized and naturally 8-byte aligned.
            buffer = (ctypes.c_uint64 * 256)()
            library.vkGetPhysicalDeviceProperties(handle, ctypes.byref(buffer))
            raw = bytes(buffer)
            _api, _driver, vendor_id, device_id, kind = struct.unpack_from(
                "=IIIIi", raw, 0
            )
            raw_name = raw[20 : 20 + _DEVICE_NAME_SIZE]
            name = raw_name.split(b"\0", 1)[0].decode("utf-8", "replace").strip()
            if not name:
                name = tr("Vulkan 设备 {}", index)
            devices.append(
                VulkanDevice(
                    index=index,
                    name=name,
                    kind=kind,
                    vendor_id=vendor_id,
                    device_id=device_id,
                    memory_mb=_read_memory_mb(library, handle),
                )
            )
        return tuple(devices)
    finally:
        library.vkDestroyInstance(instance, None)


def _devices_to_payload(devices: tuple[VulkanDevice, ...]) -> str:
    rows = [
        [d.index, d.name, d.kind, d.vendor_id, d.device_id, d.memory_mb]
        for d in devices
    ]
    return _DUMP_PREFIX + json.dumps(rows, ensure_ascii=False)


def _payload_to_devices(payload: object) -> tuple[VulkanDevice, ...]:
    if not isinstance(payload, list):
        return ()
    devices: list[VulkanDevice] = []
    for item in payload:
        if not isinstance(item, list) or len(item) != 6:
            return ()
        index, name, kind, vendor_id, device_id, memory_mb = item
        if (
            not isinstance(index, int)
            or not isinstance(name, str)
            or not isinstance(kind, int)
            or not isinstance(vendor_id, int)
            or not isinstance(device_id, int)
            or not isinstance(memory_mb, int)
        ):
            return ()
        devices.append(
            VulkanDevice(
                index=index,
                name=name,
                kind=kind,
                vendor_id=int(vendor_id),
                device_id=int(device_id),
                memory_mb=int(memory_mb),
            )
        )
    return tuple(devices)


def _probe_disabled() -> bool:
    value = os.environ.get(_DISABLE_ENV, "")
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _probe_timeout() -> float:
    raw = os.environ.get(_TIMEOUT_ENV)
    if not raw:
        return _DEFAULT_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        return _DEFAULT_TIMEOUT
    return min(10.0, max(0.2, value))


def _probe_command() -> list[str]:
    """Command used to run the out-of-process Vulkan enumeration."""
    if is_frozen():
        return [sys.executable, PROBE_FLAG]
    return [sys.executable, "-m", "frame2x.vulkan"]


def _probe_environment() -> dict[str, str]:
    """Environment for the child, with the source tree importable.

    The module uses relative imports, so in source checkouts it runs as
    "-m frame2x.vulkan" and needs the package parent on PYTHONPATH. Frozen
    bundles already embed the package and invoke the executable directly.
    """
    env = dict(os.environ)
    if is_frozen():
        return env
    package_root = Path(__file__).resolve().parents[1]
    if (package_root / "frame2x" / "__init__.py").is_file():
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = (
            str(package_root) if not existing else f"{package_root}{os.pathsep}{existing}"
        )
    return env


def _probe_subprocess_result(
    timeout: float,
) -> tuple[tuple[VulkanDevice, ...], str]:
    if not sys.executable:
        message = tr("无法定位 Python 解释器，Vulkan 设备探测已跳过")
        LOGGER.warning("%s", message)
        return (), message
    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    )
    try:
        completed = subprocess.run(
            _probe_command(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env=_probe_environment(),
            creationflags=creationflags,
        )
    except subprocess.TimeoutExpired:
        message = tr(
            "Vulkan 设备探测超时（{} 秒），GPU 选项只提供“自动”和“CPU”",
            timeout,
        )
        LOGGER.warning("%s", message)
        return (), message
    except (OSError, subprocess.SubprocessError) as exc:
        message = tr("无法启动 Vulkan 探测进程: {}", exc)
        LOGGER.warning("%s", message)
        return (), message
    if completed.returncode != 0:
        message = tr(
            "Vulkan 探测进程退出码 {}，GPU 选项只提供“自动”和“CPU”",
            completed.returncode,
        )
        LOGGER.warning("%s", message)
        return (), message
    for line in reversed(completed.stdout.splitlines()):
        if not line.startswith(_DUMP_PREFIX):
            continue
        try:
            payload = json.loads(line[len(_DUMP_PREFIX) :])
        except json.JSONDecodeError:
            message = tr("Vulkan 探测结果无法解析")
            LOGGER.warning("%s", message)
            return (), message
        devices = _payload_to_devices(payload)
        if not devices and payload:
            message = tr("Vulkan 探测结果格式无效")
            LOGGER.warning("%s", message)
            return (), message
        return devices, ""
    message = tr(
        "Vulkan 探测进程没有返回结果，GPU 选项只提供“自动”和“CPU”"
    )
    LOGGER.warning("%s", message)
    return (), message


def _probe_subprocess(timeout: float) -> tuple[VulkanDevice, ...]:
    devices, _error = _probe_subprocess_result(timeout)
    return devices


def capabilities_cache_path() -> Path:
    """Return the persistent Vulkan device probe cache path."""
    return SettingsStore().path.with_name(_CAPABILITIES_CACHE_FILENAME)


def clear_probe_cache() -> None:
    """Reset only the in-process Vulkan capability snapshot."""
    global _PROBED, _PROBE_RUNNING, _SNAPSHOT
    with _PROBE_LOCK:
        _PROBED = False
        _PROBE_RUNNING = False
        _SNAPSHOT = None
        _PROBE_DONE.clear()


def clear_capabilities_cache() -> None:
    """Remove the persistent and in-process Vulkan probe results."""
    clear_probe_cache()
    try:
        capabilities_cache_path().unlink()
    except OSError:
        pass


def _read_capabilities_cache() -> VulkanCapabilities | None:
    try:
        payload = json.loads(capabilities_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(payload, dict)
        or payload.get("format") != _CAPABILITIES_CACHE_FORMAT
        or payload.get("version") != _CAPABILITIES_CACHE_VERSION
        or payload.get("probe_version") != _CAPABILITIES_PROBE_VERSION
        or not isinstance(payload.get("devices"), list)
    ):
        return None
    raw_devices = payload["devices"]
    devices = _payload_to_devices(raw_devices)
    if raw_devices and not devices:
        return None
    if [device.index for device in devices] != list(range(len(devices))):
        return None
    try:
        probed_at = float(payload.get("probed_at", 0.0))
    except (TypeError, ValueError):
        probed_at = 0.0
    return VulkanCapabilities(
        devices=devices,
        probed_at=probed_at,
        from_cache=True,
    )


def _write_capabilities_cache(capabilities: VulkanCapabilities) -> None:
    payload = {
        "format": _CAPABILITIES_CACHE_FORMAT,
        "version": _CAPABILITIES_CACHE_VERSION,
        "probe_version": _CAPABILITIES_PROBE_VERSION,
        "probed_at": capabilities.probed_at,
        "devices": [
            [
                device.index,
                device.name,
                device.kind,
                device.vendor_id,
                device.device_id,
                device.memory_mb,
            ]
            for device in capabilities.devices
        ],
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


def _disabled_snapshot(*, log: bool) -> VulkanCapabilities:
    if log:
        LOGGER.info(
            tr("Vulkan 探测已被禁用，GPU 选项只提供“自动”和“CPU”")
        )
    return VulkanCapabilities(disabled=True)


def capabilities() -> VulkanCapabilities | None:
    """Return the current snapshot without starting a probe."""
    global _PROBED, _SNAPSHOT
    if _probe_disabled():
        return _disabled_snapshot(log=False)
    with _PROBE_LOCK:
        if _PROBED:
            return _SNAPSHOT
        cached = _read_capabilities_cache()
        if cached is not None:
            _PROBED = True
            _SNAPSHOT = cached
        return cached


def _run_probe_capabilities() -> VulkanCapabilities:
    devices, error = _probe_subprocess_result(_probe_timeout())
    if error:
        return VulkanCapabilities(probed_at=time.time(), error=error)
    if not devices:
        LOGGER.warning(
            "%s",
            tr("未检测到 Vulkan 设备，GPU 选项只提供“自动”和“CPU”"),
        )
    return VulkanCapabilities(devices=devices, probed_at=time.time())


def probe_capabilities(*, force: bool = False) -> VulkanCapabilities:
    """Return cached devices or run one probe in a child process.

    A successful result, including an empty device list, is persisted. A
    failed forced probe is retained in memory for display but does not replace
    the last successful on-disk result.
    """
    global _PROBED, _PROBE_RUNNING, _SNAPSHOT
    if _probe_disabled():
        return _disabled_snapshot(log=True)

    with _PROBE_LOCK:
        if _PROBE_RUNNING:
            owner = False
        else:
            owner = True
            if force:
                _PROBED = False
                _SNAPSHOT = None
            elif _PROBED and _SNAPSHOT is not None:
                return _SNAPSHOT
            if not force:
                cached = _read_capabilities_cache()
                if cached is not None:
                    _PROBED = True
                    _SNAPSHOT = cached
                    return cached
            _PROBE_RUNNING = True
            _PROBE_DONE.clear()

    if not owner:
        _PROBE_DONE.wait(timeout=_probe_timeout() + 5.0)
        with _PROBE_LOCK:
            if _PROBED and _SNAPSHOT is not None:
                return _SNAPSHOT
        cached = _read_capabilities_cache()
        if cached is not None:
            return cached
        return VulkanCapabilities(
            probed_at=time.time(),
            error=tr("Vulkan 探测未完成"),
        )

    capabilities_value = VulkanCapabilities(
        probed_at=time.time(),
        error=tr("Vulkan 探测失败：{}", "unknown error"),
    )
    try:
        capabilities_value = _run_probe_capabilities()
        if not capabilities_value.error and not capabilities_value.disabled:
            _write_capabilities_cache(capabilities_value)
    except Exception as exc:  # noqa: BLE001 - keep node choices usable
        capabilities_value = VulkanCapabilities(
            probed_at=time.time(),
            error=tr("Vulkan 探测失败：{}", exc),
        )
    finally:
        with _PROBE_LOCK:
            _SNAPSHOT = capabilities_value
            _PROBED = True
            _PROBE_RUNNING = False
            _PROBE_DONE.set()
    return capabilities_value


def list_vulkan_devices() -> tuple[VulkanDevice, ...]:
    """Return physical devices in Vulkan enumeration order.

    The order matches ncnn's -g index. Probe failures degrade to an empty
    tuple so node registration and workflows remain usable.
    """
    return probe_capabilities().devices


def gpu_choices() -> tuple[tuple[str, str], ...]:
    """Build choice pairs for ncnn-vulkan device parameters."""

    pairs: list[tuple[str, str]] = [
        (tr("自动"), "auto"),
        ("CPU", "cpu"),
    ]
    devices = list_vulkan_devices()
    # Software renderers (llvmpipe) are useful for CPU fallback through ncnn's
    # -g -1, but they must never show up as a selectable GPU: putting one into
    # a multi-GPU list can slow the node down by an order of magnitude.
    pairs.extend(
        (device.describe(), str(device.index))
        for device in devices
        if device.kind != 4
    )
    return tuple(pairs)


def gpu_indices(value: str | None) -> list[int]:
    """Device indices selected by the gpu parameter.

    "auto"/empty selects the default device (index 0); "cpu" selects nothing;
    "0,1" keeps the explicit indices sorted and deduplicated.  Indices that
    are not in the current enumeration raise ValueError when the probe found
    devices; with a failed probe they are passed through to ncnn.
    """
    text = (value or "auto").strip().lower()
    if text in {"cpu", "-1"}:
        return []
    if text in {"", "auto"}:
        indices = [0]
    else:
        indices = []
        for part in text.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                index = int(part)
            except ValueError as exc:
                raise ValueError(part) from exc
            if index < 0:
                raise ValueError(part)
            if index not in indices:
                indices.append(index)
        if not indices:
            indices = [0]
    devices = list_vulkan_devices()
    available = {device.index for device in devices}
    if available:
        missing = [index for index in indices if index not in available]
        if missing:
            raise ValueError(",".join(str(index) for index in missing))
    return sorted(indices)


def gpu_memories(value: str | None) -> list[int | None]:
    """Device-local memory for every selected GPU, in MiB."""
    indices = gpu_indices(value)
    devices = {device.index: device for device in list_vulkan_devices()}
    return [
        (devices[index].memory_mb or None) if index in devices else None
        for index in indices
    ]


def gpu_memory_mb(choice: str | None) -> int | None:
    """Device-local memory of the first selected GPU in MiB."""
    memories = gpu_memories(choice)
    return memories[0] if memories else None


def _main() -> int:
    try:
        print(_devices_to_payload(_enumerate()))
    except Exception:  # noqa: BLE001 - the child must always exit cleanly
        print(_DUMP_PREFIX + "[]")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
