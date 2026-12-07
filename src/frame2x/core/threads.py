"""Thread allocation for the ncnn Vulkan tools.

Both tools take a single -j argument in the form load:process:save.  With
several GPUs ncnn keeps load and save global and takes one process count per
device: 1:2,2:10.  Nodes keep the value as text so a user can pin it, while an
empty value asks this module to derive a split from the CPU count, the input
size and the memory of every selected GPU.

The two tools scale very differently (measured on a 16-thread Arc B580):

* RIFE is limited by the save stage (image encoding): process threads stop
  helping after two, while save threads keep scaling to about ten.
* Real-CUGAN is limited by the process stage: four process threads reach
  roughly 98% of eight, and extra save threads do nothing.

RIFE has no tile option, so its process count also has to fit the frame in
VRAM.  With roughly 190 bytes per pixel and 60 MB per in-flight frame, 8K
input needs about 6.5 GB per process thread.
"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Sequence

JOBS_PATTERN = re.compile(
    r"^[1-9]\d*:[1-9]\d*(,[1-9]\d*)*:[1-9]\d*$"
)
# Also accepts an empty string so a QLineEdit can be cleared while editing.
JOBS_INPUT_PATTERN = r"^([1-9]\d*:[1-9]\d*(,[1-9]\d*)*:[1-9]\d*)?$"

REALCUGAN_PROC_LIMIT = 4
REALCUGAN_TILE_STEPS = (400, 384, 320, 256, 192, 128, 96, 64)
# Peak VRAM per in-flight frame is about 6.3 kB per tile pixel, so
# tile * tile * process * 6.3 kB is a good upper bound for the tile buffers.
REALCUGAN_TILE_KB_PER_PIXEL = 6.3
REALCUGAN_VRAM_RATIO = 0.85
REALCUGAN_VRAM_RESERVE_MB = 512.0
RIFE_PROC_LIMIT = 2
RIFE_SAVE_LIMIT = 24
RIFE_LOAD_LIMIT = 4
RIFE_FRAME_OVERHEAD_MB = 60.0
RIFE_BYTES_PER_PIXEL = 190.0
VRAM_BUDGET_RATIO = 0.9
VRAM_RESERVE_MB = 1024.0


class JobCountError(ValueError):
    """The manual split does not have one process count per selected GPU."""

    def __init__(self, groups: int, gpus: int) -> None:
        super().__init__(f"{groups} process groups for {gpus} GPU(s)")
        self.groups = groups
        self.gpus = gpus


def parse_jobs(value: str | None) -> tuple[int, tuple[int, ...], int] | None:
    """Parse load:process...:save, or return None for an automatic value."""
    text = (value or "").strip()
    if not text or text.lower() == "auto":
        return None
    if JOBS_PATTERN.fullmatch(text) is None:
        raise ValueError(text)
    load, process, save = text.split(":")
    return int(load), tuple(int(part) for part in process.split(",")), int(save)


def _core_count(cores: int | None) -> int:
    return max(1, int(cores if cores is not None else (os.cpu_count() or 4)))


def _vram_list(vram_mb: float | Sequence[int] | None) -> list[int | None]:
    if vram_mb is None:
        return [None]
    if isinstance(vram_mb, (int, float)):
        return [int(vram_mb)]
    values = list(vram_mb)
    return values or [None]


def _format_jobs(process: Sequence[int], save: int, load: int = 1) -> str:
    return f"{load}:{','.join(str(value) for value in process)}:{save}"


def load_threads(cores: int | None = None) -> int:
    """Threads for decoding input images.

    One decoder thread is enough on a fast core (16-thread Ryzen), but the
    slower EPYC needs two at 16-32 threads and four at 64.  Two is therefore
    the safe floor whenever the machine has enough cores.
    """
    total = _core_count(cores)
    if total < 8:
        return 1
    return max(2, min(RIFE_LOAD_LIMIT, (total + 8) // 16))


def save_threads(cores: int | None = None) -> int:
    """Threads for encoding output images.

    The old ten-thread ceiling was measured on a 16-thread Ryzen; the 64-thread
    EPYC keeps improving up to 24.  Keep the 16-thread result at ten and scale
    by half the core count above that.  Below 16 cores the earlier 0.75 ratio
    (six on eight cores) still holds.
    """
    total = _core_count(cores)
    if total <= 2:
        return 1
    if total < 16:
        return min(10, max(2, round(total * 0.75)))
    return min(RIFE_SAVE_LIMIT, max(10, round(total * 0.5)))


def rife_frame_mb(pixels: int | None) -> float:
    """Peak VRAM for one in-flight RIFE frame, in MiB."""
    if not pixels:
        return 0.0
    return RIFE_FRAME_OVERHEAD_MB + RIFE_BYTES_PER_PIXEL * pixels / (1024 * 1024)


def rife_process_threads(
    pixels: int | None = None, vram_mb: int | None = None
) -> int:
    """How many frames RIFE can keep in flight without exhausting VRAM."""
    if not pixels or not vram_mb:
        return 1
    frame = rife_frame_mb(pixels)
    if frame <= 0:
        return 1
    budget = vram_mb * VRAM_BUDGET_RATIO - VRAM_RESERVE_MB
    return max(1, min(RIFE_PROC_LIMIT, math.floor(budget / frame)))


def realcugan_tile_mb(tile: int, process: int) -> float:
    """Peak VRAM of the tile buffers, in MiB."""
    return REALCUGAN_TILE_KB_PER_PIXEL * tile * tile * process / 1024


def _realcugan_tile(process: int, vram_mb: int | None) -> int:
    if not vram_mb:
        return 0
    budget = vram_mb * REALCUGAN_VRAM_RATIO - REALCUGAN_VRAM_RESERVE_MB - 60
    for tile in REALCUGAN_TILE_STEPS:
        if realcugan_tile_mb(tile, process) <= budget:
            return tile
    return REALCUGAN_TILE_STEPS[-1]


def realcugan_tile_sizes(jobs: str, vram_mb) -> list[int]:
    """One tile per selected GPU, fitting that GPU's VRAM and process count.

    Returns 0 for a GPU whose memory is unknown, which lets ncnn pick its own
    tile for that device.  Tiles larger than 400 px only cost memory without
    getting faster, so the ladder starts there and steps down instead of
    growing.
    """
    parsed = parse_jobs(jobs)
    if parsed is None:
        return []
    _load, process, _save = parsed
    vrams = _vram_list(vram_mb)
    if len(process) != len(vrams):
        raise JobCountError(len(process), len(vrams))
    return [
        _realcugan_tile(count, vram) for count, vram in zip(process, vrams)
    ]


def auto_jobs(
    cpu_mode: bool = False, cores: int | None = None, gpus: int = 1
) -> str:
    """Automatic split for Real-CUGAN.

    Four process threads saturate the network pipeline; more mostly multiply
    VRAM because every in-flight frame gets its own tile buffers.  The save
    stage never became the bottleneck in the single-GPU measurements, so it
    stays at two; load and save are global when several GPUs are selected.
    """
    total = _core_count(cores)
    process = min(REALCUGAN_PROC_LIMIT, max(1, total - 1))
    save = 2 if total >= 2 else 1
    return _format_jobs([process] * max(1, gpus), save)


def rife_auto_jobs(
    cpu_mode: bool = False,
    cores: int | None = None,
    *,
    pixels: int | None = None,
    vram_mb=None,
) -> str:
    """Automatic split for RIFE.

    pixels is the frame size and vram_mb the device-local memory of every
    selected GPU; pass a list for multi-GPU, a single value for one card, or
    None when it is unknown (one process thread per card, which is safe on
    small cards).
    """
    total = _core_count(cores)
    save = save_threads(total)
    if cpu_mode:
        process = [max(1, min(4, total // 2))]
        load = 1
    else:
        process = [
            rife_process_threads(pixels, vram) for vram in _vram_list(vram_mb)
        ]
        load = load_threads(total)
    return _format_jobs(process, save, load)


def resolve_jobs(
    value: str | None,
    cpu_mode: bool = False,
    *,
    tool: str = "realcugan",
    pixels: int | None = None,
    vram_mb=None,
) -> str:
    """Return the value to pass to -j, raising ValueError for bad input."""
    text = (value or "").strip()
    vrams = _vram_list(vram_mb)
    if not text or text.lower() == "auto":
        if tool == "rife":
            return rife_auto_jobs(cpu_mode, pixels=pixels, vram_mb=vrams)
        return auto_jobs(cpu_mode, gpus=len(vrams))
    parsed = parse_jobs(text)
    assert parsed is not None
    _load, process, _save = parsed
    if len(process) != len(vrams):
        raise JobCountError(len(process), len(vrams))
    return text
