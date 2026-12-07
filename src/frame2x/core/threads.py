"""Thread allocation for the ncnn Vulkan tools.

Both tools take a single -j argument in the form load:process:save. Nodes keep
the value as text so a user can pin it, while an empty value asks this module
to derive a split from the CPU count and the input size.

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

JOBS_PATTERN = re.compile(r"^[1-9]\d*:[1-9]\d*:[1-9]\d*$")
# Also accepts an empty string so a QLineEdit can be cleared while editing.
JOBS_INPUT_PATTERN = r"^([1-9]\d*:[1-9]\d*:[1-9]\d*)?$"

REALCUGAN_PROC_LIMIT = 4
REALCUGAN_TILE_STEPS = (400, 384, 320, 256, 192, 128, 96, 64)
# Peak VRAM per in-flight frame is about 6.3 kB per tile pixel, so
# tile * tile * process * 6.3 kB is a good upper bound for the tile buffers.
REALCUGAN_TILE_KB_PER_PIXEL = 6.3
REALCUGAN_VRAM_RATIO = 0.85
REALCUGAN_VRAM_RESERVE_MB = 512.0
RIFE_PROC_LIMIT = 2
RIFE_SAVE_LIMIT = 10
SAVE_CORE_RATIO = 0.7
RIFE_FRAME_OVERHEAD_MB = 60.0
RIFE_BYTES_PER_PIXEL = 190.0
VRAM_BUDGET_RATIO = 0.9
VRAM_RESERVE_MB = 1024.0


def parse_jobs(value: str | None) -> tuple[int, int, int] | None:
    """Parse load:process:save, or return None for an automatic value."""
    text = (value or "").strip()
    if not text or text.lower() == "auto":
        return None
    if JOBS_PATTERN.fullmatch(text) is None:
        raise ValueError(text)
    load, process, save = (int(part) for part in text.split(":"))
    return load, process, save


def _core_count(cores: int | None) -> int:
    return max(1, int(cores if cores is not None else (os.cpu_count() or 4)))


def save_threads(cores: int | None = None) -> int:
    """Threads for encoding output images.

    About 70% of the logical cores keeps one or two cores free for the GUI and
    FFmpeg without losing throughput: on four cores three save threads are 12%
    slower than four, while two are 63% slower.  Ten is the measured plateau.
    """
    total = _core_count(cores)
    if total < 4:
        return max(1, total - 1)
    return min(RIFE_SAVE_LIMIT, max(2, round(total * SAVE_CORE_RATIO)))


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


def realcugan_tile_size(jobs: str, vram_mb: int | None) -> int:
    """Largest tile that keeps every in-flight frame inside the VRAM budget.

    Returns 0 (let ncnn pick its own tile) when the memory size is unknown.
    Tiles larger than 400 px only cost memory without getting faster, so the
    ladder starts there and steps down instead of growing.
    """
    parsed = parse_jobs(jobs)
    if parsed is None or not vram_mb:
        return 0
    process = parsed[1]
    budget = vram_mb * REALCUGAN_VRAM_RATIO - REALCUGAN_VRAM_RESERVE_MB - 60
    for tile in REALCUGAN_TILE_STEPS:
        if realcugan_tile_mb(tile, process) <= budget:
            return tile
    return REALCUGAN_TILE_STEPS[-1]


def auto_jobs(cpu_mode: bool = False, cores: int | None = None) -> str:
    """Automatic split for Real-CUGAN.

    Four process threads saturate the network pipeline; more mostly multiply
    VRAM because every in-flight frame gets its own tile buffers.  The save
    stage never became the bottleneck in the measurements, so it stays at two.
    """
    total = _core_count(cores)
    process = min(REALCUGAN_PROC_LIMIT, max(1, total - 1))
    save = 2 if total >= 2 else 1
    return f"1:{process}:{save}"


def rife_auto_jobs(
    cpu_mode: bool = False,
    cores: int | None = None,
    *,
    pixels: int | None = None,
    vram_mb: int | None = None,
) -> str:
    """Automatic split for RIFE.

    pixels is the frame size and vram_mb the device-local memory of the
    selected GPU; pass None when either is unknown and the split stays at one
    process thread, which is safe on small cards.
    """
    total = _core_count(cores)
    save = save_threads(total)
    if cpu_mode:
        process = max(1, min(4, total // 2))
    else:
        process = rife_process_threads(pixels, vram_mb)
    return f"1:{process}:{save}"


def resolve_jobs(
    value: str | None,
    cpu_mode: bool = False,
    *,
    tool: str = "realcugan",
    pixels: int | None = None,
    vram_mb: int | None = None,
) -> str:
    """Return the value to pass to -j, raising ValueError for bad input."""
    text = (value or "").strip()
    if not text or text.lower() == "auto":
        if tool == "rife":
            return rife_auto_jobs(cpu_mode, pixels=pixels, vram_mb=vram_mb)
        return auto_jobs(cpu_mode)
    parse_jobs(text)
    return text
