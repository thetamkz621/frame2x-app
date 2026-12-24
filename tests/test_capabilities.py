"""Unified capability entry point dispatch."""

from __future__ import annotations

from pathlib import Path

from frame2x import anime4kcpp, capabilities, tools, vulkan
from frame2x.capabilities import ProbeKind
from frame2x.core.settings import Settings


def test_snapshot_dispatch_and_string_coercion(monkeypatch):
    ffmpeg = tools.HardwareCapabilities(encoders={})
    anime = anime4kcpp.Anime4KCPPCapabilities(
        "v1", "", "", ("cpu",), (), ("model",)
    )
    gpu = vulkan.VulkanCapabilities(disabled=True)
    monkeypatch.setattr(tools, "hardware_probe_complete", lambda: True)
    monkeypatch.setattr(tools, "hardware_capabilities", lambda: ffmpeg)
    monkeypatch.setattr(anime4kcpp, "capabilities", lambda: anime)
    monkeypatch.setattr(vulkan, "capabilities", lambda: gpu)

    assert capabilities.snapshot(ProbeKind.FFMPEG) is ffmpeg
    assert capabilities.snapshot("anime4kcpp") is anime
    assert capabilities.snapshot(ProbeKind.VULKAN) is gpu


def test_probe_dispatch_uses_domain_operations(monkeypatch):
    ffmpeg = tools.HardwareCapabilities(encoders={})
    anime = anime4kcpp.Anime4KCPPCapabilities(
        "v1", "", "", ("cpu",), (), ("model",)
    )
    gpu = vulkan.VulkanCapabilities(disabled=True)
    calls: list[tuple] = []
    monkeypatch.setattr(
        tools,
        "probe_hardware_capabilities",
        lambda *, force=False: calls.append(("ffmpeg", force)) or ffmpeg,
    )
    monkeypatch.setattr(
        anime4kcpp,
        "probe_capabilities",
        lambda *, force=False: calls.append(("anime", force)) or anime,
    )
    monkeypatch.setattr(
        vulkan,
        "probe_capabilities",
        lambda *, force=False: calls.append(("vulkan", force)) or gpu,
    )

    assert capabilities.probe_current(ProbeKind.FFMPEG, force=True) is ffmpeg
    assert capabilities.probe_current(ProbeKind.ANIME4KCPP) is anime
    assert capabilities.probe_current(ProbeKind.VULKAN, force=True) is gpu
    assert calls == [
        ("ffmpeg", True),
        ("anime", False),
        ("vulkan", True),
    ]


def test_candidate_probe_does_not_route_vulkan_through_settings(monkeypatch):
    ffmpeg = tools.HardwareCapabilities(encoders={})
    anime = anime4kcpp.Anime4KCPPCapabilities(
        "v1", "", "", ("cpu",), (), ("model",)
    )
    gpu = vulkan.VulkanCapabilities(disabled=True)
    calls: list[tuple] = []
    settings = Settings()
    base = Path("/tmp/settings")

    monkeypatch.setattr(
        tools,
        "probe_hardware_capabilities_for",
        lambda selected, base: calls.append(("ffmpeg", selected, base)) or ffmpeg,
    )
    monkeypatch.setattr(
        anime4kcpp,
        "probe_capabilities_for",
        lambda selected, base: calls.append(("anime", selected, base)) or anime,
    )
    monkeypatch.setattr(
        vulkan,
        "probe_capabilities",
        lambda *, force=False: calls.append(("vulkan", force)) or gpu,
    )

    assert capabilities.probe_candidate(ProbeKind.FFMPEG, settings, base) is ffmpeg
    assert capabilities.probe_candidate(ProbeKind.ANIME4KCPP, settings, base) is anime
    assert capabilities.probe_candidate(ProbeKind.VULKAN, settings, base) is gpu
    assert calls == [
        ("ffmpeg", settings, base),
        ("anime", settings, base),
        ("vulkan", True),
    ]


def test_clear_and_node_type_dispatch(monkeypatch):
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        tools, "clear_probe_cache", lambda: calls.append(("memory", "ffmpeg"))
    )
    monkeypatch.setattr(
        anime4kcpp,
        "clear_probe_cache",
        lambda: calls.append(("memory", "anime4kcpp")),
    )
    monkeypatch.setattr(
        vulkan, "clear_probe_cache", lambda: calls.append(("memory", "vulkan"))
    )
    monkeypatch.setattr(
        tools,
        "clear_hardware_probe_cache",
        lambda: calls.append(("disk", "ffmpeg")),
    )
    monkeypatch.setattr(
        anime4kcpp,
        "clear_capabilities_cache",
        lambda: calls.append(("disk", "anime4kcpp")),
    )
    monkeypatch.setattr(
        vulkan,
        "clear_capabilities_cache",
        lambda: calls.append(("disk", "vulkan")),
    )

    for kind in capabilities.PROBE_KINDS:
        capabilities.clear_memory(kind)
        capabilities.clear_disk(kind)

    assert calls == [
        ("memory", "ffmpeg"),
        ("disk", "ffmpeg"),
        ("memory", "anime4kcpp"),
        ("disk", "anime4kcpp"),
        ("memory", "vulkan"),
        ("disk", "vulkan"),
    ]
    assert capabilities.affected_node_types(ProbeKind.FFMPEG) == ("encode_video",)
    assert capabilities.affected_node_types(ProbeKind.ANIME4KCPP) == (
        "anime4kcpp",
    )
    assert "rife" in capabilities.affected_node_types(ProbeKind.VULKAN)
