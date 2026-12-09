"""Typed data objects passed between nodes.

Nodes never exchange bare path strings. Each edge carries one of these
immutable value objects, which describe both where the data lives and what it
means (size, frame rate, ...). The storage backend is deliberately simple in
the first version: plain files and directories.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .. import tools
from .executor import ExecutionError
from .i18n import tr

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
_NAME_RE = re.compile(r"^(?P<prefix>.*?)(?P<number>\d+)\.(?P<ext>png|jpe?g|webp)$", re.IGNORECASE)


class DataError(ExecutionError):
    """Raised when a data object is invalid or cannot be created."""


def resolve_path(value: str | Path, base: Path | None = None) -> Path:
    """Expand ~ and resolve relative paths against *base*."""
    path = Path(str(value)).expanduser()
    if not path.is_absolute() and base is not None:
        path = base / path
    return path.resolve()


def format_duration(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(int(minutes), 60)
    if hours:
        return f"{hours:d}:{minutes:02d}:{sec:04.1f}"
    return f"{minutes:02d}:{sec:04.1f}"


@dataclass(frozen=True)
class VideoData:
    """A video file plus the metadata needed by downstream nodes."""

    path: Path
    width: int = 0
    height: int = 0
    fps: float = 0.0
    frame_count: int = 0
    duration: float = 0.0
    has_audio: bool = False
    audio_codec: str = ""
    codec: str = ""
    nominal_fps: float = 0.0
    is_vfr: bool = False

    @classmethod
    def from_path(cls, path: str | Path) -> VideoData:
        resolved = Path(path).expanduser().resolve()
        if not resolved.is_file():
            raise DataError(tr("视频文件不存在: {}", resolved))
        info = tools.probe_video(resolved)
        return cls(
            path=resolved,
            width=info["width"],
            height=info["height"],
            fps=info["fps"],
            frame_count=info["frame_count"],
            duration=info["duration"],
            has_audio=info["has_audio"],
            audio_codec=info.get("audio_codec", ""),
            codec=info.get("codec", ""),
            nominal_fps=info.get("nominal_fps", 0.0),
            is_vfr=bool(info.get("is_vfr", False)),
        )

    def summary(self) -> str:
        parts = [self.path.name]
        if self.width and self.height:
            parts.append(f"{self.width}x{self.height}")
        if self.is_vfr:
            parts.append(
                tr(
                    "VFR · 平均 {:.3g} fps · 标称 {:.3g} fps",
                    self.fps,
                    self.nominal_fps or self.fps,
                )
            )
        elif self.fps:
            parts.append(f"{self.fps:.3g} fps")
        if self.duration:
            parts.append(format_duration(self.duration))
        return " · ".join(parts)


@dataclass(frozen=True)
class AudioData:
    """A standalone audio stream, usually extracted by the video split node."""

    path: Path
    duration: float = 0.0
    codec: str = ""
    sample_rate: int = 0
    channels: int = 0

    @classmethod
    def from_path(cls, path: str | Path) -> AudioData:
        resolved = Path(path).expanduser().resolve()
        if not resolved.is_file():
            raise DataError(tr("音频文件不存在: {}", resolved))
        info = tools.probe_audio(resolved)
        return cls(
            path=resolved,
            duration=info["duration"],
            codec=info["codec"],
            sample_rate=info["sample_rate"],
            channels=info["channels"],
        )

    def summary(self) -> str:
        parts: list[str] = []
        if self.codec:
            parts.append(self.codec.upper())
        if self.sample_rate:
            parts.append(f"{self.sample_rate / 1000:g} kHz")
        if self.channels:
            parts.append(f"{self.channels}ch")
        if self.duration:
            parts.append(format_duration(self.duration))
        return " · ".join(parts) or self.path.name


@dataclass(frozen=True)
class FrameTimeline:
    """Optional frame timing metadata for VFR or incrementally produced frames."""

    fps: float = 0.0
    frame_times: tuple[float, ...] = ()
    time_base: float = 0.0
    is_vfr: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "frame_times", tuple(self.frame_times))

    def duration(self) -> float:
        if len(self.frame_times) >= 2:
            return max(0.0, self.frame_times[-1] - self.frame_times[0])
        return 0.0


@dataclass(frozen=True)
class ChunkRef:
    """One frame range in a chunk plan; end_frame is exclusive."""

    index: int
    start_frame: int
    end_frame: int
    overlap: int = 0
    directory: Path | None = None

    @property
    def frame_count(self) -> int:
        return max(0, self.end_frame - self.start_frame)


@dataclass(frozen=True)
class ChunkPlan:
    """Typed chunk metadata attached to a frame sequence."""

    total_frames: int = 0
    overlap: int = 0
    chunks: tuple[ChunkRef, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "chunks", tuple(self.chunks))

    def covers(self, frame_count: int) -> bool:
        if self.total_frames != frame_count or not self.chunks:
            return False
        covered = 0
        for chunk in sorted(self.chunks, key=lambda item: item.start_frame):
            if chunk.start_frame > covered or chunk.end_frame <= covered:
                return False
            covered = max(covered, chunk.end_frame)
        return covered == frame_count


@dataclass(frozen=True)
class FrameSequence:
    """A numbered image sequence stored in a directory."""

    directory: Path
    fps: float
    width: int
    height: int
    frame_count: int
    pattern: str = ""
    first_number: int = 1
    contiguous: bool = True
    _paths: tuple[Path, ...] = field(default_factory=tuple, repr=False, compare=False)
    timeline: FrameTimeline | None = None
    chunk_plan: ChunkPlan | None = None

    def frame_paths(self) -> list[Path]:
        if self._paths:
            return list(self._paths)
        return sorted(scan_image_files(self.directory))

    def summary(self) -> str:
        return tr(
            "{} 帧 · {}x{} · {:g} fps",
            self.frame_count,
            self.width,
            self.height,
            self.fps,
        )

    def duration(self) -> float:
        return self.frame_count / self.fps if self.fps else 0.0

    def with_fps(self, fps: float) -> FrameSequence:
        return FrameSequence(
            directory=self.directory,
            fps=fps,
            width=self.width,
            height=self.height,
            frame_count=self.frame_count,
            pattern=self.pattern,
            first_number=self.first_number,
            contiguous=self.contiguous,
            _paths=self._paths,
            timeline=self.timeline,
            chunk_plan=self.chunk_plan,
        )


def scan_image_files(directory: str | Path) -> list[Path]:
    directory = Path(directory)
    if not directory.is_dir():
        return []
    files = [
        p
        for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
    ]
    files.sort(key=lambda p: _sort_key(p))
    return files


def _sort_key(path: Path):
    match = _NAME_RE.match(path.name)
    if match:
        return (match.group("prefix").lower(), int(match.group("number")), path.suffix.lower())
    return (path.name.lower(), -1, "")


def scan_frames(directory: str | Path, fps: float) -> FrameSequence:
    """Inspect a directory and build a FrameSequence.

    Arbitrary numbering produced by the ncnn tools is tolerated: when file
    numbers are not contiguous the sequence is marked non-contiguous and the
    encoder falls back to a concat list.
    """
    directory = Path(directory).resolve()
    files = scan_image_files(directory)
    if not files:
        raise DataError(tr("目录中没有图像帧: {}", directory))
    fps = float(fps) if fps and fps > 0 else 24.0

    first_match = _NAME_RE.match(files[0].name)
    contiguous = first_match is not None
    pattern = ""
    first_number = 1
    if first_match:
        prefix = first_match.group("prefix")
        width = len(first_match.group("number"))
        ext = "." + first_match.group("ext").lower()
        first_number = int(first_match.group("number"))
        pattern = f"{prefix}%0{width}d{ext}"
        expected = first_number
        for path in files:
            match = _NAME_RE.match(path.name)
            if (
                not match
                or match.group("prefix") != prefix
                or len(match.group("number")) != width
                or "." + match.group("ext").lower() != ext
                or int(match.group("number")) != expected
            ):
                contiguous = False
                break
            expected += 1
    if not contiguous:
        pattern = ""
        first_number = 1

    width_px, height_px = tools.probe_image_size(files[0])
    return FrameSequence(
        directory=directory,
        fps=fps,
        width=width_px,
        height=height_px,
        frame_count=len(files),
        pattern=pattern,
        first_number=first_number,
        contiguous=contiguous,
        _paths=tuple(files),
    )
