from __future__ import annotations

import subprocess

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
        assert str(device.index) in values
        assert device.describe() in labels


def test_dynamic_choices_resolve_only_on_demand():
    calls: list[bool] = []

    def choices():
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


def test_probe_can_be_disabled(monkeypatch):
    monkeypatch.setenv("FRAME2X_NO_VULKAN_PROBE", "1")
    list_vulkan_devices.cache_clear()
    try:
        assert list_vulkan_devices() == ()
        assert [value for _label, value in gpu_choices()] == ["auto", "cpu", "0", "1"]
    finally:
        list_vulkan_devices.cache_clear()


def test_probe_timeout_falls_back(monkeypatch):
    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd="vulkan-probe", timeout=1)

    monkeypatch.delenv("FRAME2X_NO_VULKAN_PROBE", raising=False)
    monkeypatch.setattr(vulkan.subprocess, "run", timeout)
    list_vulkan_devices.cache_clear()
    try:
        assert list_vulkan_devices() == ()
        assert [value for _label, value in gpu_choices()] == ["auto", "cpu", "0", "1"]
    finally:
        list_vulkan_devices.cache_clear()


def test_ncnn_nodes_use_detected_devices():
    expected = list(gpu_choices())
    for node_type in ("rife", "realcugan"):
        param = REGISTRY.require(node_type).param("gpu")
        assert param is not None
        assert param.label == "运行设备"
        assert callable(param.choices)
        assert list(param.resolved_choices()) == expected
