from __future__ import annotations

import json
import struct
import subprocess
from pathlib import Path

import pytest

from frame2x import (
    nodes,  # noqa: F401 - import registers built-in nodes
    vulkan,
)
from frame2x.core.registry import (
    REGISTRY,
    NodeDefinition,
    NodeRegistry,
    ParamDef,
)
from frame2x.vulkan import gpu_choices, list_vulkan_devices


@pytest.fixture(autouse=True)
def reset_vulkan_probe():
    vulkan.clear_probe_cache()
    yield
    vulkan.clear_probe_cache()


def test_gpu_choices_are_unique_and_match_devices():
    choices = gpu_choices()
    labels = [label for label, _value in choices]
    values = [value for _label, value in choices]

    assert values[:2] == ["auto", "cpu"]
    assert len(labels) == len(set(labels))
    assert len(values) == len(set(values))

    devices = list_vulkan_devices()
    for index, device in enumerate(devices):
        assert device.index == index
        assert device.name
        assert device.kind in {0, 1, 2, 3, 4}
        assert device.memory_mb >= 0
        if device.kind == 4:
            # Software renderers stay out of the GPU picker.
            assert str(device.index) not in values
            continue
        assert str(device.index) in values
        assert device.describe() in labels


def test_dynamic_choices_resolve_only_on_demand():
    calls: list[bool] = []

    def choices(_parameters=None):
        calls.append(True)
        return (("A", "a"),)

    definition = NodeDefinition(
        type="lazy",
        label="Lazy",
        params=(ParamDef(id="p", label="P", kind="choice", default="a", choices=choices),),
    )
    assert NodeRegistry.default_parameters(definition) == {"p": "a"}
    assert calls == []

    param = definition.param("p")
    assert param is not None
    assert param.resolved_choices() == (("A", "a"),)
    assert calls == [True]


def test_probe_runs_the_package_as_a_module(monkeypatch):
    captured: list[tuple[list[str], dict[str, str]]] = []

    class Completed:
        returncode = 0
        stdout = "FRAME2X_VULKAN=[]"

    def run(command, **kwargs):
        captured.append((command, kwargs))
        return Completed()

    monkeypatch.setattr(vulkan.subprocess, "run", run)

    assert vulkan._probe_subprocess(1.0) == ()
    command, kwargs = captured[0]
    assert command[1:3] == ["-m", "frame2x.vulkan"]
    package_root = str(Path(vulkan.__file__).resolve().parents[1])
    assert package_root in kwargs["env"]["PYTHONPATH"]


def test_probe_returns_devices_when_available():
    vulkan.clear_probe_cache()
    try:
        devices = list_vulkan_devices()
    finally:
        vulkan.clear_probe_cache()

    if not devices:
        pytest.skip("no Vulkan loader or physical device available")
    for index, device in enumerate(devices):
        assert device.index == index
        assert device.name.strip()


def test_probe_can_be_disabled(monkeypatch):
    monkeypatch.setenv("FRAME2X_NO_VULKAN_PROBE", "1")
    vulkan.clear_probe_cache()
    try:
        assert list_vulkan_devices() == ()
        assert [value for _label, value in gpu_choices()] == ["auto", "cpu"]
    finally:
        vulkan.clear_probe_cache()


def test_probe_timeout_falls_back(monkeypatch):
    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd="vulkan-probe", timeout=1)

    monkeypatch.delenv("FRAME2X_NO_VULKAN_PROBE", raising=False)
    monkeypatch.setattr(vulkan.subprocess, "run", timeout)
    vulkan.clear_probe_cache()
    try:
        assert list_vulkan_devices() == ()
        assert [value for _label, value in gpu_choices()] == ["auto", "cpu"]
    finally:
        vulkan.clear_probe_cache()


def test_probe_failure_is_logged(monkeypatch, caplog):
    def fail(*_args, **_kwargs):
        raise OSError("missing Vulkan loader")

    monkeypatch.setattr(vulkan.subprocess, "run", fail)
    monkeypatch.setattr(vulkan.LOGGER, "propagate", True)
    try:
        with caplog.at_level("WARNING", logger="frame2x"):
            assert list_vulkan_devices() == ()
    finally:
        vulkan.clear_probe_cache()

    assert any("Vulkan" in record.getMessage() for record in caplog.records)


def test_ncnn_nodes_use_detected_devices():
    expected = list(gpu_choices())
    for node_type in ("rife", "realcugan"):
        param = REGISTRY.require(node_type).param("gpu")
        assert param is not None
        assert param.label == "运行设备"
        assert callable(param.choices)
        assert list(param.resolved_choices()) == expected

def test_memory_properties_sum_device_local_heaps():
    raw = bytearray(vulkan._MEMORY_PROPERTIES_BYTES)
    struct.pack_into("=I", raw, vulkan._MEMORY_HEAP_COUNT_OFFSET, 2)
    struct.pack_into("=QQ", raw, vulkan._MEMORY_HEAP_OFFSET, 8 * 1024**3, 1)
    struct.pack_into(
        "=QQ",
        raw,
        vulkan._MEMORY_HEAP_OFFSET + vulkan._MEMORY_HEAP_SIZE,
        2 * 1024**3,
        0,
    )

    assert vulkan._memory_mb_from_raw(bytes(raw)) == 8192


def test_device_payload_carries_memory_size():
    devices = (vulkan.VulkanDevice(index=0, name="GPU", kind=2, memory_mb=12288),)
    payload = json.loads(vulkan._devices_to_payload(devices)[len(vulkan._DUMP_PREFIX) :])

    assert vulkan._payload_to_devices(payload) == devices


def test_gpu_selection_parses_single_and_multiple_devices(monkeypatch):
    devices = (
        vulkan.VulkanDevice(index=0, name="A", kind=2, memory_mb=8192),
        vulkan.VulkanDevice(index=1, name="B", kind=2, memory_mb=12288),
    )
    monkeypatch.setattr(vulkan, "list_vulkan_devices", lambda: devices)

    assert vulkan.gpu_indices("auto") == [0]
    assert vulkan.gpu_indices("1,0,1") == [0, 1]
    assert vulkan.gpu_indices("cpu") == []
    assert vulkan.gpu_memories("0,1") == [8192, 12288]
    assert vulkan.gpu_memories("cpu") == []
    assert vulkan.gpu_memory_mb("auto") == 8192
    assert vulkan.gpu_memory_mb("1") == 12288
    assert vulkan.gpu_memory_mb("cpu") is None

    with pytest.raises(ValueError):
        vulkan.gpu_indices("7")

def test_gpu_choices_hide_software_devices(monkeypatch):
    devices = (
        vulkan.VulkanDevice(index=0, name="GPU A", kind=2, memory_mb=8192),
        vulkan.VulkanDevice(index=1, name="llvmpipe", kind=4),
    )
    monkeypatch.setattr(vulkan, "list_vulkan_devices", lambda: devices)

    assert [value for _label, value in gpu_choices()] == ["auto", "cpu", "0"]


def test_probe_cache_persists_and_marks_cached_result(monkeypatch):
    devices = (
        vulkan.VulkanDevice(0, "GPU A", 2, 0x10DE, 1, 8192),
        vulkan.VulkanDevice(1, "llvmpipe", 4, 0, 2, 0),
    )
    calls: list[float] = []

    def probe(timeout):
        calls.append(timeout)
        return devices, ""

    monkeypatch.setattr(vulkan, "_probe_subprocess_result", probe)
    first = vulkan.probe_capabilities()
    assert first.devices == devices
    assert first.probed_at > 0
    assert not first.from_cache
    assert vulkan.capabilities_cache_path().is_file()

    vulkan.clear_probe_cache()
    cached = vulkan.capabilities()
    assert cached is not None
    assert cached.devices == devices
    assert cached.from_cache
    assert cached.probed_at == first.probed_at
    assert len(calls) == 1

    again = vulkan.probe_capabilities()
    assert again == cached
    assert len(calls) == 1


def test_invalid_cache_version_is_ignored():
    path = vulkan.capabilities_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "format": vulkan._CAPABILITIES_CACHE_FORMAT,
                "version": 999,
                "probe_version": vulkan._CAPABILITIES_PROBE_VERSION,
                "devices": [],
            }
        ),
        encoding="utf-8",
    )

    assert vulkan.capabilities() is None


def test_force_probe_replaces_cache_and_failure_keeps_last_success(monkeypatch):
    first = (vulkan.VulkanDevice(0, "GPU A", 2, 0x10DE, 1, 8192),)
    second = (vulkan.VulkanDevice(0, "GPU B", 2, 0x1002, 2, 16384),)
    outcomes = [(first, ""), (second, ""), ((), "probe timed out")]

    def probe(_timeout):
        return outcomes.pop(0)

    monkeypatch.setattr(vulkan, "_probe_subprocess_result", probe)
    vulkan.probe_capabilities()
    refreshed = vulkan.probe_capabilities(force=True)
    assert refreshed.devices == second

    failed = vulkan.probe_capabilities(force=True)
    assert failed.devices == ()
    assert failed.error == "probe timed out"

    vulkan.clear_probe_cache()
    cached = vulkan.capabilities()
    assert cached is not None
    assert cached.devices == second


def test_cached_empty_result_is_success(monkeypatch):
    monkeypatch.setattr(vulkan, "_probe_subprocess_result", lambda _timeout: ((), ""))
    result = vulkan.probe_capabilities()
    assert result.devices == ()
    assert result.error == ""
    assert vulkan.capabilities_cache_path().is_file()

    vulkan.clear_probe_cache()
    cached = vulkan.capabilities()
    assert cached is not None
    assert cached.devices == ()
    assert cached.error == ""


def test_disabled_probe_ignores_cached_devices(monkeypatch):
    monkeypatch.setattr(
        vulkan,
        "_probe_subprocess_result",
        lambda _timeout: ((vulkan.VulkanDevice(0, "GPU A", 2),), ""),
    )
    vulkan.probe_capabilities()
    vulkan.clear_probe_cache()
    monkeypatch.setenv("FRAME2X_NO_VULKAN_PROBE", "1")

    snapshot = vulkan.capabilities()
    assert snapshot is not None
    assert snapshot.disabled
    assert snapshot.devices == ()
    assert vulkan.probe_capabilities().disabled


def test_probe_uses_internal_flag_when_frozen(tmp_path, monkeypatch):
    import sys

    captured: list[tuple[list[str], dict[str, str]]] = []
    fake_exe = tmp_path / "frame2x-app"
    fake_exe.write_text("", encoding="utf-8")

    class Completed:
        returncode = 0
        stdout = "FRAME2X_VULKAN=[]"

    def run(command, **kwargs):
        captured.append((command, kwargs))
        return Completed()

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.setattr(vulkan.subprocess, "run", run)

    assert vulkan._probe_subprocess(1.0) == ()
    command, kwargs = captured[0]
    assert command == [str(fake_exe), vulkan.PROBE_FLAG]
    assert "PYTHONPATH" not in kwargs["env"]


def test_entrypoints_dispatch_internal_vulkan_probe(monkeypatch):
    from frame2x import app, cli

    calls: list[str] = []

    def fake_probe_main() -> int:
        calls.append("probed")
        return 0

    monkeypatch.setattr(vulkan, "_main", fake_probe_main)

    assert app.main([vulkan.PROBE_FLAG]) == 0
    assert cli.main([vulkan.PROBE_FLAG]) == 0
    assert calls == ["probed", "probed"]
