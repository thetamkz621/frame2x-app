"""Thread allocation for the ncnn Vulkan tools.

Both tools take a single -j argument in the form load:process:save.  With
several GPUs ncnn keeps load and save global and takes one process count per
device: 1:2,2:10.  Nodes keep the value as text so a user can pin it, while an
empty value asks this module to derive a split from the CPU count, the input
size and the memory of every selected GPU.

The two tools scale very differently (measured on a 16-thread Arc B580 and
two RTX 5080s):

* RIFE is limited by the save stage (image encoding): process threads stop
  helping after two, while save threads keep scaling to about ten.
* Real-CUGAN is limited by both stages: eight process threads per GPU keep the
  cards busy, and the PNG encoder needs roughly a quarter of the logical cores
  to keep up.  The earlier four/four split came from 12-60 frame runs whose
  startup hid the encoder bottleneck.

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

REALCUGAN_PROC_LIMIT = 8
REALCUGAN_SAVE_LIMIT = 16
REALCUGAN_TILE_STEPS = (400, 384, 320, 256, 192, 128, 96, 64)
# Without exact seam correction the smaller tile is faster and uses much less
# memory; 320 and above were slower in the 5080 measurements.
REALCUGAN_FAST_TILE_STEPS = (256, 192, 128, 96, 64)
# Peak VRAM per in-flight frame is about 6.3 kB per tile pixel, so
# tile * tile * process * 6.3 kB is a good upper bound for the tile buffers.
REALCUGAN_TILE_KB_PER_PIXEL = 6.3
# Measured per-process overhead beyond the tile buffers: about 8 MB at 720p
# and 31 MB at 4K.  Keep a little headroom for the input/output frames.
REALCUGAN_PROC_OVERHEAD_MB = 32.0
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


def realcugan_process_threads(
    vram_mb: int | None,
    tile: int = 256,
    limit: int = REALCUGAN_PROC_LIMIT,
) -> int:
    """Frames each GPU can keep in flight without exhausting VRAM.

    The pipeline kept improving up to eight in-flight frames on the 5080s at
    720p, 1080p and 4K; ten and twelve were flat or noise, so eight is the
    ceiling.  Small cards lower it instead of shrinking the tile, which would
    make the GPU work on ever smaller pieces.  Unknown memory keeps the old
    four, because ncnn then picks a tile we cannot fit against.

    limit lets a CPU-bound machine stay at four: on sixteen threads save=4
    capped the pipeline at 11.5 fps and process 8 was no faster than four.
    """
    if not vram_mb:
        return 4
    budget = vram_mb * REALCUGAN_VRAM_RATIO - REALCUGAN_VRAM_RESERVE_MB - 60
    per_frame = realcugan_tile_mb(tile, 1) + REALCUGAN_PROC_OVERHEAD_MB
    return max(1, min(limit, int(budget // per_frame)))


def _realcugan_tile(process: int, vram_mb: int | None, syncgap: int) -> int:
    if not vram_mb:
        return 0
    budget = vram_mb * REALCUGAN_VRAM_RATIO - REALCUGAN_VRAM_RESERVE_MB - 60
    steps = REALCUGAN_TILE_STEPS if syncgap == 1 else REALCUGAN_FAST_TILE_STEPS
    for tile in steps:
        if realcugan_tile_mb(tile, process) <= budget:
            return tile
    return steps[-1]


def realcugan_tile_sizes(jobs: str, vram_mb, syncgap: int = 2) -> list[int]:
    """One tile per GPU, fitting the VRAM, process count and seam mode.

    The default rough correction is fastest with a 256 px tile; the exact mode
    prefers 400 px, which was the fastest setting there.  Returns 0 for a GPU
    whose memory is unknown, which lets ncnn pick its own tile.
    """
    parsed = parse_jobs(jobs)
    if parsed is None:
        return []
    _load, process, _save = parsed
    vrams = _vram_list(vram_mb)
    if len(process) != len(vrams):
        raise JobCountError(len(process), len(vrams))
    return [
        _realcugan_tile(count, vram, syncgap)
        for count, vram in zip(process, vrams)
    ]


def realcugan_load_threads(cores: int | None = None, gpus: int = 1) -> int:
    """Global decoder threads: one per two GPUs, at least one.

    Two cards were fine with one; three or four get two so the shared input
    queue has a second decoder.  Above six cards the CPUs usually become the
    limit before the decoder does.
    """
    return max(1, (max(1, gpus) + 1) // 2)


def realcugan_save_threads(cores: int | None = None, gpus: int = 1) -> int:
    """Threads for encoding Real-CUGAN output images.

    Encoding is per output frame, so the shared pool is the stage that limits
    a small CPU.  Four threads capped a 16-thread machine at 11.5 fps; eight
    reached 18.9 and sixteen 19.6, so use half the logical cores with a floor
    of four and a ceiling of sixteen.  Extra cards multiply the frame rate, so
    add eight threads per card above two, capped at half the cores and twice
    the single-machine limit.
    """
    total = _core_count(cores)
    if total <= 2:
        base = 1
    elif total < 8:
        base = 2
    else:
        base = min(REALCUGAN_SAVE_LIMIT, max(4, round(total * 0.5)))
    if gpus <= 2:
        return base
    target = max(base, 8 * gpus)
    return min(target, max(base, total // 2), 2 * REALCUGAN_SAVE_LIMIT)


def auto_jobs(
    cpu_mode: bool = False,
    cores: int | None = None,
    gpus: int = 1,
    vram_mb=None,
    tile: int = 256,
) -> str:
    """Automatic split for Real-CUGAN.

    Process threads are GPU workers, but there is no point having more slots
    than the encoder can drain: on a 16-thread machine save=4 capped the
    pipeline and process 8 was no faster than four.  Keep at most eight per
    card, at least four unless memory is smaller, and never more than the save
    pool.  Memory caps the count on small cards too.  load and save remain
    global pools, so they grow only slightly with the GPU count: one decoder
    per two cards and eight encoder threads per card above two.
    """
    total = _core_count(cores)
    vrams = _vram_list(vram_mb)
    if vram_mb is None:
        vrams = [None] * max(1, gpus)
    else:
        gpus = len(vrams)
    save = realcugan_save_threads(total, gpus)
    if cpu_mode:
        process = [max(1, min(4, total // 2))]
    else:
        limit = min(REALCUGAN_PROC_LIMIT, max(4, save))
        process = [
            realcugan_process_threads(vram, tile, limit) for vram in vrams
        ]
    load = realcugan_load_threads(total, gpus)
    return _format_jobs(process, save, load)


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
    tile: int = 256,
) -> str:
    """Return the value to pass to -j, raising ValueError for bad input."""
    text = (value or "").strip()
    vrams = _vram_list(vram_mb)
    if not text or text.lower() == "auto":
        if tool == "rife":
            return rife_auto_jobs(cpu_mode, pixels=pixels, vram_mb=vrams)
        return auto_jobs(cpu_mode, gpus=len(vrams), vram_mb=vrams, tile=tile)
    parsed = parse_jobs(text)
    assert parsed is not None
    _load, process, _save = parsed
    if len(process) != len(vrams):
        raise JobCountError(len(process), len(vrams))
    return text
