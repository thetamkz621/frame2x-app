"""Unified entry points for runtime capability probes."""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Literal, TypeAlias, overload

from . import anime4kcpp, tools, vulkan
from .core.settings import Settings

ProbeSnapshot: TypeAlias = (
    tools.HardwareCapabilities
    | anime4kcpp.Anime4KCPPCapabilities
    | vulkan.VulkanCapabilities
)


class ProbeKind(str, Enum):
    FFMPEG = "ffmpeg"
    ANIME4KCPP = "anime4kcpp"
    VULKAN = "vulkan"


PROBE_KINDS = tuple(ProbeKind)

_NODE_TYPES = {
    ProbeKind.FFMPEG: ("encode_video",),
    ProbeKind.ANIME4KCPP: ("anime4kcpp",),
    ProbeKind.VULKAN: (
        "rife",
        "realcugan",
        "realesrgan",
        "realsr",
        "srmd",
        "waifu2x",
        "cain",
        "dain",
        "ifrnet",
    ),
}


def _coerce(kind: ProbeKind | str) -> ProbeKind:
    return kind if isinstance(kind, ProbeKind) else ProbeKind(kind)


@overload
def snapshot(
    kind: Literal[ProbeKind.FFMPEG],
) -> tools.HardwareCapabilities | None: ...


@overload
def snapshot(
    kind: Literal[ProbeKind.ANIME4KCPP],
) -> anime4kcpp.Anime4KCPPCapabilities | None: ...


@overload
def snapshot(
    kind: Literal[ProbeKind.VULKAN],
) -> vulkan.VulkanCapabilities | None: ...


def snapshot(kind: ProbeKind | str) -> ProbeSnapshot | None:
    """Return the current snapshot without starting a probe."""
    probe = _coerce(kind)
    if probe is ProbeKind.FFMPEG:
        if not tools.hardware_probe_complete():
            return None
        return tools.hardware_capabilities()
    if probe is ProbeKind.ANIME4KCPP:
        return anime4kcpp.capabilities()
    return vulkan.capabilities()


@overload
def probe_current(
    kind: Literal[ProbeKind.FFMPEG], *, force: bool = False
) -> tools.HardwareCapabilities: ...


@overload
def probe_current(
    kind: Literal[ProbeKind.ANIME4KCPP], *, force: bool = False
) -> anime4kcpp.Anime4KCPPCapabilities: ...


@overload
def probe_current(
    kind: Literal[ProbeKind.VULKAN], *, force: bool = False
) -> vulkan.VulkanCapabilities: ...


def probe_current(
    kind: ProbeKind | str, *, force: bool = False
) -> ProbeSnapshot:
    """Probe using the current application settings."""
    probe = _coerce(kind)
    if probe is ProbeKind.FFMPEG:
        return tools.probe_hardware_capabilities(force=force)
    if probe is ProbeKind.ANIME4KCPP:
        return anime4kcpp.probe_capabilities(force=force)
    return vulkan.probe_capabilities(force=force)


@overload
def cached_candidate(
    kind: Literal[ProbeKind.FFMPEG], settings: Settings, base: Path
) -> tools.HardwareCapabilities | None: ...


@overload
def cached_candidate(
    kind: Literal[ProbeKind.ANIME4KCPP], settings: Settings, base: Path
) -> anime4kcpp.Anime4KCPPCapabilities | None: ...


@overload
def cached_candidate(
    kind: Literal[ProbeKind.VULKAN], settings: Settings, base: Path
) -> vulkan.VulkanCapabilities | None: ...


def cached_candidate(
    kind: ProbeKind | str, settings: Settings, base: Path
) -> ProbeSnapshot | None:
    """Read a candidate settings snapshot from cache without probing."""
    probe = _coerce(kind)
    if probe is ProbeKind.FFMPEG:
        return tools.load_hardware_capabilities_for(settings, base)
    if probe is ProbeKind.ANIME4KCPP:
        return anime4kcpp.load_capabilities_for(settings, base)
    return snapshot(ProbeKind.VULKAN)


@overload
def probe_candidate(
    kind: Literal[ProbeKind.FFMPEG], settings: Settings, base: Path
) -> tools.HardwareCapabilities: ...


@overload
def probe_candidate(
    kind: Literal[ProbeKind.ANIME4KCPP], settings: Settings, base: Path
) -> anime4kcpp.Anime4KCPPCapabilities: ...


@overload
def probe_candidate(
    kind: Literal[ProbeKind.VULKAN], settings: Settings, base: Path
) -> vulkan.VulkanCapabilities: ...


def probe_candidate(
    kind: ProbeKind | str, settings: Settings, base: Path
) -> ProbeSnapshot:
    """Probe a settings candidate without replacing FFmpeg or Anime snapshots."""
    probe = _coerce(kind)
    if probe is ProbeKind.FFMPEG:
        return tools.probe_hardware_capabilities_for(settings, base)
    if probe is ProbeKind.ANIME4KCPP:
        return anime4kcpp.probe_capabilities_for(settings, base)
    return vulkan.probe_capabilities(force=True)


def complete(kind: ProbeKind | str) -> bool:
    probe = _coerce(kind)
    if probe is ProbeKind.FFMPEG:
        return tools.hardware_probe_complete()
    if probe is ProbeKind.ANIME4KCPP:
        return anime4kcpp.probe_complete()
    return vulkan.probe_complete()


def clear_memory(kind: ProbeKind | str) -> None:
    """Clear only the selected probe's in-process snapshot."""
    probe = _coerce(kind)
    if probe is ProbeKind.FFMPEG:
        tools.clear_probe_cache()
    elif probe is ProbeKind.ANIME4KCPP:
        anime4kcpp.clear_probe_cache()
    else:
        vulkan.clear_probe_cache()


def clear_disk(kind: ProbeKind | str) -> None:
    """Remove the selected probe's persistent cache."""
    probe = _coerce(kind)
    if probe is ProbeKind.FFMPEG:
        tools.clear_hardware_probe_cache()
    elif probe is ProbeKind.ANIME4KCPP:
        anime4kcpp.clear_capabilities_cache()
    else:
        vulkan.clear_capabilities_cache()


def affected_node_types(kind: ProbeKind | str) -> tuple[str, ...]:
    """Node types whose dynamic controls depend on this probe."""
    return _NODE_TYPES[_coerce(kind)]
