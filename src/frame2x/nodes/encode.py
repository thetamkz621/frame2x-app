"""Encode node: turn a frame sequence or video into a video with FFmpeg."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path

from .. import tools
from ..core.data import AudioData, FrameSequence, VideoData
from ..core.executor import (
    ExecutionContext,
    ExecutionError,
    FFmpegProgress,
    NodeExecutor,
    run_process,
)
from ..core.i18n import tr
from ..core.registry import (
    AUDIO,
    CATEGORY_COLORS,
    FRAME_SEQUENCE,
    REGISTRY,
    VIDEO,
    NodeDefinition,
    NodeInterface,
    ParamDef,
    PortDef,
    choice_pairs,
)
from .common import as_float, as_str, ensure_parent, ffmpeg_common
from .template import TemplateError, render_commands

_TUNE_HELP = "按画面内容或用途调整编码，例如适配动画、保留胶片颗粒或降低延迟。"
_RATE_MODE_HELP = (
    "恒定质量以画质为目标，文件大小随画面变化。VBR 按平均码率控制体积，"
    "CBR 尽量保持固定码率。"
)
_QUALITY_VALUE_HELP = "数值越低，目标画质越高，文件通常越大。"
_BUFFER_HELP = "值越小，码率的短时波动越受限制；值越大，允许的波动越大。"
_EXTRA_ARGS_HELP = "追加到 FFmpeg 输出参数。不支持管道、重定向等 shell 语法。"


@dataclass(frozen=True)
class CodecSpec:
    name: str
    label: str
    codec: str
    vendor: str
    quality_name: str
    quality_min: int = 0
    quality_max: int = 51


_CODEC_SPECS: tuple[CodecSpec, ...] = (
    CodecSpec("libx264", "H.264 (libx264)", "h264", "software", "crf"),
    CodecSpec("libx265", "H.265 (libx265)", "hevc", "software", "crf"),
    CodecSpec("libsvtav1", "AV1 (libsvtav1)", "av1", "software", "crf", 0, 63),
    CodecSpec("h264_nvenc", "H.264 (NVIDIA NVENC)", "h264", "nvenc", "cq", 1, 51),
    CodecSpec("hevc_nvenc", "H.265 (NVIDIA NVENC)", "hevc", "nvenc", "cq", 1, 51),
    CodecSpec("av1_nvenc", "AV1 (NVIDIA NVENC)", "av1", "nvenc", "cq", 1, 51),
    CodecSpec("h264_qsv", "H.264 (Intel QSV)", "h264", "qsv", "icq", 1, 51),
    CodecSpec("hevc_qsv", "H.265 (Intel QSV)", "hevc", "qsv", "icq", 1, 51),
    CodecSpec("av1_qsv", "AV1 (Intel QSV)", "av1", "qsv", "icq", 1, 51),
    CodecSpec("h264_amf", "H.264 (AMD AMF)", "h264", "amf", "qvbr", 1, 51),
    CodecSpec("hevc_amf", "H.265 (AMD AMF)", "hevc", "amf", "qvbr", 1, 51),
    CodecSpec("av1_amf", "AV1 (AMD AMF)", "av1", "amf", "qvbr", 1, 51),
)
_CODECS_BY_NAME = {spec.name: spec for spec in _CODEC_SPECS}
_UNAVAILABLE_CODEC_LABELS = {
    "libx264": "H.264 (libx264)（当前不可用）",
    "libx265": "H.265 (libx265)（当前不可用）",
    "libsvtav1": "AV1 (libsvtav1)（当前不可用）",
    "h264_nvenc": "H.264 (NVIDIA NVENC)（当前不可用）",
    "hevc_nvenc": "H.265 (NVIDIA NVENC)（当前不可用）",
    "av1_nvenc": "AV1 (NVIDIA NVENC)（当前不可用）",
    "h264_qsv": "H.264 (Intel QSV)（当前不可用）",
    "hevc_qsv": "H.265 (Intel QSV)（当前不可用）",
    "av1_qsv": "AV1 (Intel QSV)（当前不可用）",
    "h264_amf": "H.264 (AMD AMF)（当前不可用）",
    "hevc_amf": "H.265 (AMD AMF)（当前不可用）",
    "av1_amf": "AV1 (AMD AMF)（当前不可用）",
}
_SOFTWARE_CODECS = tuple(spec for spec in _CODEC_SPECS if spec.vendor == "software")
_HARDWARE_CODECS = tuple(spec for spec in _CODEC_SPECS if spec.vendor != "software")
_X264_X265_PRESETS = (
    "ultrafast",
    "superfast",
    "veryfast",
    "faster",
    "fast",
    "medium",
    "slow",
    "slower",
    "veryslow",
)
_NVENC_PRESETS = tuple(f"p{index}" for index in range(1, 8))
_QSV_PRESETS = ("veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow")
_AMF_PRESETS = ("balanced", "speed", "quality", "high_quality")
_AV1_PRESETS = tuple(str(index) for index in range(14))
_X264_TUNES = (
    "film",
    "animation",
    "grain",
    "stillimage",
    "psnr",
    "ssim",
    "fastdecode",
    "zerolatency",
    "touhou",
)
_X265_TUNES = ("psnr", "ssim", "grain", "zerolatency", "fastdecode", "animation")
_NVENC_TUNES = ("hq", "ll", "ull", "lossless")
_NVENC_UHQ_TUNES = ("hq", "uhq", "ll", "ull", "lossless")
# AV1 NVENC exposes the tuning enum but currently rejects lossless during
# hardware initialization on tested devices; keep it out of the UI choices.
_NVENC_AV1_TUNES = ("hq", "uhq", "ll", "ull")
_PRESET_DEFAULTS = {
    "software": "medium",
    "nvenc": "p4",
    "qsv": "medium",
    "amf": "balanced",
}
_AV1_DEFAULT_PRESET = "8"
_AUDIO_MODES = {"none", "copy", "aac", "opus", "flac"}
_AUDIO_MODE_CHOICES = (
    ("copy", "复制音轨", "复制音轨（当前不可用）", None),
    ("aac", "AAC 重编码", "AAC 重编码（当前不可用）", "aac"),
    ("opus", "Opus 重编码", "Opus 重编码（当前不可用）", "libopus"),
    ("flac", "FLAC 无损", "FLAC 无损（当前不可用）", "flac"),
    ("none", "无音轨", "无音轨", None),
)
_RATE_MODES = {"quality", "bitrate", "cbr", "two_pass"}
_TWO_PASS_CODECS = {"libx264", "libx265", "libsvtav1"}
_PIXEL_FORMAT_LABELS = {
    "yuv420p": "8-bit 4:2:0",
    "yuv420p10le": "10-bit 4:2:0",
    "yuv422p": "8-bit 4:2:2",
    "yuv422p10le": "10-bit 4:2:2",
    "nv12": "8-bit 4:2:0",
    "p010le": "10-bit 4:2:0",
    "p210le": "10-bit 4:2:2",
    "yuyv422": "8-bit 4:2:2",
    "y210le": "10-bit 4:2:2",
}
_SOFTWARE_PIXEL_FORMATS = {
    "libx264": ("yuv420p", "yuv420p10le", "yuv422p", "yuv422p10le"),
    "libx265": ("yuv420p", "yuv420p10le", "yuv422p", "yuv422p10le"),
    "libsvtav1": ("yuv420p", "yuv420p10le"),
}
_HARDWARE_PIXEL_FORMATS = {
    "h264_nvenc": ("yuv420p", "p010le", "p210le"),
    "hevc_nvenc": ("yuv420p", "p010le", "p210le"),
    "av1_nvenc": ("yuv420p", "p010le"),
    "h264_qsv": ("nv12",),
    "hevc_qsv": ("nv12", "p010le", "yuyv422", "y210le"),
    "av1_qsv": ("nv12", "p010le"),
    "h264_amf": ("yuv420p",),
    "hevc_amf": ("yuv420p", "p010le"),
    "av1_amf": ("yuv420p", "p010le"),
}


@dataclass(frozen=True)
class ContainerSpec:
    name: str
    video_codecs: frozenset[str]
    audio_modes: frozenset[str]
    copy_audio_codecs: frozenset[str]


_CONTAINERS: dict[str, ContainerSpec] = {
    ".mp4": ContainerSpec(
        "mp4",
        frozenset(spec.name for spec in _CODEC_SPECS),
        frozenset({"none", "copy", "aac"}),
        frozenset({"aac", "mp3", "ac3", "eac3", "alac"}),
    ),
    ".m4v": ContainerSpec(
        "mp4",
        frozenset(spec.name for spec in _CODEC_SPECS),
        frozenset({"none", "copy", "aac"}),
        frozenset({"aac", "mp3", "ac3", "eac3", "alac"}),
    ),
    ".mkv": ContainerSpec(
        "matroska",
        frozenset(spec.name for spec in _CODEC_SPECS),
        frozenset(_AUDIO_MODES),
        frozenset(),
    ),
    ".mov": ContainerSpec(
        "mov",
        frozenset(
            spec.name
            for spec in _CODEC_SPECS
            if spec.codec in {"h264", "hevc"}
        ),
        frozenset({"none", "copy", "aac"}),
        frozenset(
            {
                "aac",
                "mp3",
                "ac3",
                "eac3",
                "alac",
                "pcm_s16le",
                "pcm_s24le",
                "pcm_s32le",
            }
        ),
    ),
    ".webm": ContainerSpec(
        "webm",
        frozenset(spec.name for spec in _CODEC_SPECS if spec.codec == "av1"),
        frozenset({"none", "copy", "opus"}),
        frozenset({"opus", "vorbis"}),
    ),
}


def _codec_spec(name: object) -> CodecSpec:
    return _CODECS_BY_NAME.get(str(name), _CODECS_BY_NAME["libx264"])


def _hardware_encoder_available(name: str) -> bool:
    return bool(tools.hardware_capabilities().encoders.get(name))


def _software_encoder_available(name: str) -> bool:
    detected = tools.hardware_capabilities().software_video_encoders
    return detected is None or name in detected


def _audio_encoder_available(name: str) -> bool:
    detected = tools.hardware_capabilities().audio_encoders
    return detected is None or name in detected


def codec_choices(parameters: dict | None = None) -> tuple[tuple[str, str], ...]:
    params = parameters or {}
    choices = [
        (spec.label, spec.name)
        for spec in _SOFTWARE_CODECS
        if _software_encoder_available(spec.name)
    ]
    for spec in _HARDWARE_CODECS:
        if _hardware_encoder_available(spec.name):
            choices.append((spec.label, spec.name))
    current = str(params.get("codec") or "")
    if current in _CODECS_BY_NAME and current not in {value for _label, value in choices}:
        choices.append((_UNAVAILABLE_CODEC_LABELS[current], current))
    return tuple(choices)


def audio_mode_choices(
    parameters: dict | None = None,
) -> tuple[tuple[str, str], ...]:
    params = parameters or {}
    choices = [
        (label, value)
        for value, label, _unavailable, encoder in _AUDIO_MODE_CHOICES
        if encoder is None or _audio_encoder_available(encoder)
    ]
    current = str(params.get("audio_mode") or "")
    if current in _AUDIO_MODES and current not in {
        value for _label, value in choices
    }:
        unavailable = next(
            label
            for value, _label, label, _encoder in _AUDIO_MODE_CHOICES
            if value == current
        )
        choices.append((unavailable, current))
    return tuple(choices)


def _preset_default(parameters: dict | None = None) -> str:
    spec = _codec_spec((parameters or {}).get("codec"))
    if spec.codec == "av1" and spec.vendor == "software":
        return _AV1_DEFAULT_PRESET
    return _PRESET_DEFAULTS.get(spec.vendor, "medium")


def preset_choices(parameters: dict | None = None) -> tuple[tuple[str, str], ...]:
    spec = _codec_spec((parameters or {}).get("codec"))
    if spec.vendor == "software":
        if spec.codec == "av1":
            return tuple((value, value) for value in _AV1_PRESETS)
        return choice_pairs(_X264_X265_PRESETS)
    if spec.vendor == "nvenc":
        return tuple((value, value) for value in _NVENC_PRESETS)
    if spec.vendor == "qsv":
        return choice_pairs(_QSV_PRESETS)
    return tuple((value.replace("_", " "), value) for value in _AMF_PRESETS)


def tune_choices(parameters: dict | None = None) -> tuple[tuple[str, str], ...]:
    spec = _codec_spec((parameters or {}).get("codec"))
    if spec.name == "libx264":
        return (("无", ""), *tuple((value, value) for value in _X264_TUNES))
    if spec.name == "libx265":
        return (("无", ""), *tuple((value, value) for value in _X265_TUNES))
    if spec.vendor == "nvenc":
        if spec.codec == "av1":
            values = _NVENC_AV1_TUNES
        elif spec.codec == "hevc":
            values = _NVENC_UHQ_TUNES
        else:
            values = _NVENC_TUNES
        return tuple((value, value) for value in values)
    return ()


def _tune_visible(parameters: dict) -> bool:
    return bool(tune_choices(parameters))


def _tune_value(parameters: dict) -> str:
    choices = tune_choices(parameters)
    allowed = {value for _label, value in choices}
    current = str(parameters.get("tune") or "")
    if not choices:
        return ""
    if current in allowed:
        return current
    if not current and _codec_spec(parameters.get("codec")).vendor == "nvenc":
        return "hq"
    return current


def _rate_mode(parameters: dict) -> str:
    mode = str(parameters.get("rate_mode") or "quality")
    return mode if mode in _RATE_MODES else "quality"


def rate_mode_choices(parameters: dict | None = None) -> tuple[tuple[str, str], ...]:
    spec = _codec_spec((parameters or {}).get("codec"))
    choices = [
        ("恒定质量", "quality"),
        ("VBR（单遍）", "bitrate"),
        ("CBR（恒定码率）", "cbr"),
    ]
    if spec.name in _TWO_PASS_CODECS:
        choices.append(("VBR（双遍）", "two_pass"))
    return tuple(choices)


def _interface_formats(spec: CodecSpec) -> tuple[tuple[str, str], ...]:
    candidates = (
        _SOFTWARE_PIXEL_FORMATS.get(spec.name, ())
        if spec.vendor == "software"
        else _HARDWARE_PIXEL_FORMATS.get(spec.name, ())
    )
    available = tools.hardware_capabilities().encoders.get(spec.name, frozenset())
    if spec.vendor != "software" and available:
        candidates = tuple(value for value in candidates if value in available)
    if not candidates:
        return ()
    return tuple((_PIXEL_FORMAT_LABELS[value], value) for value in candidates)


def pixel_format_choices(parameters: dict | None = None) -> tuple[tuple[str, str], ...]:
    return _interface_formats(_codec_spec((parameters or {}).get("codec")))


def _pixel_format_default(parameters: dict | None = None) -> str:
    return _interface_formats(_codec_spec((parameters or {}).get("codec")))[0][1]


def _software_quality_max(parameters: dict | None = None) -> float:
    spec = _codec_spec((parameters or {}).get("codec"))
    return float(spec.quality_max if spec.vendor == "software" else 51)


def _crf_label(parameters: dict | None = None) -> str:
    spec = _codec_spec((parameters or {}).get("codec"))
    if spec.quality_max == 63:
        return "CRF (0–63)"
    return "CRF (0–51)"


def _is_vendor(vendor: str):
    return lambda parameters: (
        _codec_spec(parameters.get("codec")).vendor == vendor
        and _is_quality_mode(parameters)
    )


def _is_quality_mode(parameters: dict) -> bool:
    return _rate_mode(parameters) == "quality"


def _quality_visible(vendor: str):
    return lambda parameters: (
        _codec_spec(parameters.get("codec")).vendor == vendor
        and _is_quality_mode(parameters)
    )


def _bitrate_visible(parameters: dict) -> bool:
    return _rate_mode(parameters) in {"bitrate", "cbr", "two_pass"}


def _max_bitrate_visible(parameters: dict) -> bool:
    return (
        _rate_mode(parameters) in {"bitrate", "two_pass"}
        and _codec_spec(parameters.get("codec")).name != "libsvtav1"
    )


def _buffer_visible(parameters: dict) -> bool:
    mode = _rate_mode(parameters)
    if mode not in {"bitrate", "cbr", "two_pass"}:
        return False
    # SVT-AV1 only applies its maximum buffer size in CBR mode.
    return not (
        _codec_spec(parameters.get("codec")).name == "libsvtav1"
        and mode != "cbr"
    )


def _bitrate_label(parameters: dict | None = None) -> str:
    return "目标码率 (kbps)" if _rate_mode(parameters or {}) == "cbr" else "平均码率 (kbps)"


def _max_bitrate_minimum(parameters: dict | None = None) -> float:
    params = parameters or {}
    maximum = _clamp_int(params.get("max_bitrate_kbps"), 0, 200_000, 0)
    return float(_bitrate_value(params)) if maximum > 0 else 0.0


def _audio_bitrate_visible(parameters: dict) -> bool:
    return str(parameters.get("audio_mode") or "copy") in {"aac", "opus"}


def _clamp_int(value: object, low: int, high: int, default: int) -> int:
    try:
        number = int(float(str(value)))
    except (TypeError, ValueError):
        number = default
    return max(low, min(high, number))


def _quality_value(parameters: dict, spec: CodecSpec) -> int:
    if spec.vendor == "software":
        return _clamp_int(
            parameters.get("crf"), spec.quality_min, spec.quality_max, 18
        )
    if spec.vendor == "nvenc":
        return _clamp_int(parameters.get("nvenc_cq"), 1, 51, 23)
    if spec.vendor == "qsv":
        return _clamp_int(parameters.get("qsv_icq"), 1, 51, 24)
    return _clamp_int(parameters.get("amf_qvbr"), 1, 51, 24)


def _bitrate_value(parameters: dict) -> int:
    return _clamp_int(parameters.get("bitrate_kbps"), 10, 200_000, 5000)


def _preset_value(parameters: dict, spec: CodecSpec) -> str:
    allowed = {value for _label, value in preset_choices(parameters)}
    value = str(parameters.get("preset") or "")
    return value if value in allowed else _preset_default(parameters)


def _pixel_format(parameters: dict, spec: CodecSpec) -> str:
    formats = _interface_formats(spec)
    allowed = {value for _label, value in formats}
    value = str(parameters.get("pixel_format") or "")
    return value if value in allowed else formats[0][1]


def _container_spec(output: Path) -> ContainerSpec:
    spec = _CONTAINERS.get(output.suffix.lower())
    if spec is None:
        supported = " / ".join(sorted(_CONTAINERS))
        raise ExecutionError(
            tr("不支持的视频封装扩展名 {}；可用：{}", output.suffix or "（无）", supported)
        )
    return spec


def _validate_audio_compatibility(
    container: ContainerSpec,
    audio_mode: str,
    audio_codec: str,
) -> None:
    if audio_mode == "none" or not audio_codec:
        return
    if audio_mode not in container.audio_modes:
        raise ExecutionError(
            tr(
                "{} 封装不支持音频模式 {}；请改用兼容的封装或音频编码",
                container.name.upper(),
                audio_mode,
            )
        )
    if (
        audio_mode == "copy"
        and container.copy_audio_codecs
        and audio_codec.lower() not in container.copy_audio_codecs
    ):
        raise ExecutionError(
            tr(
                "{} 音轨不能直接复制到 {}；请改为 AAC/Opus/FLAC 或输出 MKV",
                audio_codec,
                container.name.upper(),
            )
        )


def _require_audio_encoder(audio_mode: str) -> None:
    encoders = {"aac": "aac", "opus": "libopus", "flac": "flac"}
    encoder = encoders.get(audio_mode)
    if encoder is not None and not tools.software_encoder_available(encoder):
        raise ExecutionError(
            tr("当前 FFmpeg 不包含音频编码器 {}，无法使用该音频模式", encoder)
        )


def _audio_output_args(audio_mode: str, parameters: dict) -> list[str]:
    if audio_mode == "none":
        return ["-an"]
    if audio_mode == "copy":
        return ["-c:a", "copy"]
    bitrate = _clamp_int(parameters.get("audio_bitrate"), 32, 512, 192)
    if audio_mode == "aac":
        return ["-c:a", "aac", "-b:a", f"{bitrate}k"]
    if audio_mode == "opus":
        return ["-c:a", "libopus", "-b:a", f"{bitrate}k"]
    return ["-c:a", "flac"]


def _max_bitrate_value(parameters: dict, average: int) -> int:
    value = _clamp_int(parameters.get("max_bitrate_kbps"), 0, 200_000, 0)
    return max(average, value) if value > 0 else 0


def _buffer_value(parameters: dict) -> int:
    return _clamp_int(parameters.get("buffer_kbps"), 0, 500_000, 0)


def _video_rate_args(parameters: dict, spec: CodecSpec) -> list[str]:
    rate_mode = _rate_mode(parameters)
    if rate_mode == "quality":
        quality = _quality_value(parameters, spec)
        if spec.vendor == "software":
            args = ["-crf", str(quality)]
            if spec.name == "libsvtav1":
                args += ["-b:v", "0"]
            return args
        if spec.vendor == "nvenc":
            return ["-rc", "vbr", "-cq", str(quality), "-b:v", "0"]
        if spec.vendor == "qsv":
            return ["-global_quality", str(quality)]
        return ["-rc", "qvbr", "-qvbr_quality_level", str(quality)]

    if rate_mode == "two_pass" and spec.name not in _TWO_PASS_CODECS:
        raise ExecutionError(tr("双遍 VBR 仅支持 libx264、libx265 和 libsvtav1"))

    average = _bitrate_value(parameters)
    if rate_mode == "cbr":
        buffer_size = _buffer_value(parameters)
        if spec.vendor == "software":
            args = ["-b:v", f"{average}k"]
            if spec.name in {"libx264", "libx265"}:
                args += ["-minrate", f"{average}k"]
            args += ["-maxrate", f"{average}k"]
            if buffer_size > 0:
                args += ["-bufsize", f"{buffer_size}k"]
            if spec.name == "libx264":
                args += ["-x264-params", "nal-hrd=cbr:force-cfr=1"]
            elif spec.name == "libx265" and buffer_size > 0:
                args += ["-x265-params", "strict-cbr=1:hrd=1"]
            elif spec.name == "libsvtav1":
                args += ["-svtav1-params", "pred-struct=1"]
            return args
        if spec.vendor == "nvenc":
            args = ["-rc", "cbr", "-b:v", f"{average}k"]
            if buffer_size > 0:
                args += ["-bufsize", f"{buffer_size}k"]
            return args
        if spec.vendor == "qsv":
            args = ["-b:v", f"{average}k", "-maxrate", f"{average}k"]
            if buffer_size > 0:
                args += ["-bufsize", f"{buffer_size}k"]
            return args
        args = ["-rc", "cbr", "-b:v", f"{average}k", "-maxrate", f"{average}k"]
        if buffer_size > 0:
            args += ["-bufsize", f"{buffer_size}k"]
        return args

    maximum = (
        0
        if spec.name == "libsvtav1"
        else _max_bitrate_value(parameters, average)
    )
    buffer_size = _buffer_value(parameters)
    args = ["-b:v", f"{average}k"]
    if maximum:
        args += ["-maxrate", f"{maximum}k"]
    if buffer_size > 0 and spec.name != "libsvtav1":
        args += ["-bufsize", f"{buffer_size}k"]
    if spec.vendor == "nvenc":
        return ["-rc", "vbr", *args]
    if spec.vendor == "amf":
        return ["-rc", "vbr_peak", *args]
    return args


def _encoder_args(parameters: dict, spec: CodecSpec) -> list[str]:
    args = ["-c:v", spec.name]
    preset = _preset_value(parameters, spec)
    if spec.vendor == "amf":
        args += ["-quality", preset]
    else:
        args += ["-preset", preset]
    tune = _tune_value(parameters)
    if tune:
        args += ["-tune", tune]
    args += _video_rate_args(parameters, spec)
    pixel_format = _pixel_format(parameters, spec)
    args += ["-pix_fmt", pixel_format]
    return args


def _qsv_device_args(spec: CodecSpec) -> list[str]:
    if spec.vendor != "qsv":
        return []
    return ["-init_hw_device", "qsv=hw"]


def _pass_args(prefix: Path, number: int) -> list[str]:
    return ["-pass", str(number), "-passlogfile", str(prefix)]


def _clear_passlog(prefix: Path | None) -> None:
    if prefix is None:
        return
    for path in prefix.parent.glob(prefix.name + "*"):
        try:
            path.unlink()
        except OSError:
            pass


def _concat_escape(path: Path) -> str:
    # the concat demuxer treats backslashes as escapes; forward slashes work on
    # Windows too and keep the list readable
    return str(path).replace("\\", "/").replace("'", "'\\''")


def _write_concat_file(frames: FrameSequence, fps: float, path) -> None:
    lines = ["ffconcat version 1.0"]
    duration = 1.0 / fps if fps else 1.0 / 24.0
    frame_paths = frames.frame_paths()
    for frame in frame_paths:
        lines.append(f"file '{_concat_escape(frame)}'")
        lines.append(f"duration {duration:.8f}")
    # Do not repeat the last frame: the concat demuxer would emit one extra
    # frame even when the repeated entry has no duration.
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def default_template(parameters: dict, connected: set[str]) -> str:
    """Starter command for template mode; paths stay as placeholders."""
    spec = _codec_spec(parameters.get("codec"))
    audio_mode = as_str(parameters.get("audio_mode"), "copy").lower()
    if audio_mode not in _AUDIO_MODES:
        audio_mode = "copy"
    with_audio = "audio" in connected and audio_mode != "none"
    encode_args = _encoder_args(parameters, spec)
    extra = as_str(parameters.get("extra_args")).strip()
    if extra:
        try:
            encode_args += shlex.split(extra)
        except ValueError:
            encode_args += extra.split()

    if "video" in connected and "frames" not in connected:
        parts = ["{ffmpeg}", "-hide_banner", "-nostdin", "-loglevel", "error", "-nostats"]
        parts += ["-progress", "pipe:1", "-y"]
        parts += _qsv_device_args(spec)
        parts += ["-i", "{video}"]
        if with_audio:
            parts += ["-i", "{audio}", "-map", "0:v:0", "-map", "1:a:0"]
        else:
            parts += ["-map", "0:v:0"]
            if audio_mode != "none":
                parts += ["-map", "0:a:0?"]
        if audio_mode != "none":
            parts += _audio_output_args(audio_mode, parameters)
        if with_audio:
            parts += ["-t", "{video_duration}"]
        elif audio_mode == "none":
            parts += ["-an"]
        parts += encode_args
        if as_str(parameters.get("output")).lower().endswith((".mp4", ".m4v", ".mov")):
            parts += ["-movflags", "+faststart"]
        parts += ["{output}"]
        return " ".join(parts)

    parts = [
        "{ffmpeg}",
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-nostats",
        "-progress",
        "pipe:1",
        "-y",
    ]
    parts += _qsv_device_args(spec)
    parts += ["-f", "concat", "-safe", "0", "-i", "{frames}", "-r", "{fps}"]
    if with_audio:
        parts += ["-i", "{audio}", "-map", "0:v:0", "-map", "1:a:0"]
        parts += _audio_output_args(audio_mode, parameters)
        parts += ["-t", "{duration}"]
    else:
        parts += ["-map", "0:v:0"]
        if audio_mode == "none":
            parts += ["-an"]
    parts += encode_args
    output = as_str(parameters.get("output")).lower()
    if output.endswith((".mp4", ".m4v", ".mov")):
        parts += ["-movflags", "+faststart"]
    parts += ["{output}"]

    lines = [" ".join(parts)]
    if not with_audio and audio_mode != "none":
        audio_hint = ["-i", "{audio}", "-map", "1:a:0"]
        audio_hint += _audio_output_args(audio_mode, parameters)
        audio_hint += ["-t", "{duration}"]
        lines.append(tr("# 连接音频输入后，可加入：") + " ".join(audio_hint))
    return "\n".join(lines)


class EncodeExecutor(NodeExecutor):
    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        frames: FrameSequence | None = inputs.get("frames")
        video_input: VideoData | None = inputs.get("video")
        audio: AudioData | None = inputs.get("audio")
        audio_path = Path(audio.path) if audio is not None else None
        if audio_path is not None and not audio_path.is_file():
            raise ExecutionError(tr("音频文件不存在: {}", audio_path))
        if frames is None and video_input is None:
            raise ExecutionError(tr("视频编码缺少帧序列或视频输入"))
        ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
        output_value = as_str(parameters.get("output"))
        output = (
            ctx.resolve(output_value)
            if output_value
            else ctx.workspace / "outputs" / f"{node.id}.mp4"
        )
        ensure_parent(output)

        if parameters.get("template_mode"):
            if video_input is not None and frames is None:
                return self._run_video_template(
                    parameters, ctx, ffmpeg, video_input, audio_path, output
                )
            assert frames is not None
            fps = as_float(parameters.get("fps"), 0.0) or frames.fps or 24.0
            return self._run_frames_template(
                parameters, ctx, ffmpeg, frames, audio_path, output, fps
            )

        spec = _codec_spec(parameters.get("codec"))
        container = _container_spec(output)
        if spec.name not in container.video_codecs:
            raise ExecutionError(
                tr(
                    "编码器 {} 与 {} 封装不兼容；请更换编码器或输出扩展名",
                    spec.label,
                    container.name.upper(),
                )
            )
        tools.require_video_encoder(spec.name)
        audio_mode = as_str(parameters.get("audio_mode"), "copy").lower()
        if audio_mode not in _AUDIO_MODES:
            raise ExecutionError(tr("未知的音频模式: {}", audio_mode))
        audio_codec = (
            audio.codec
            if audio is not None
            else video_input.audio_codec
            if video_input is not None and video_input.has_audio and audio_path is None
            else ""
        )
        _validate_audio_compatibility(container, audio_mode, audio_codec)
        if audio_mode in {"aac", "opus", "flac"}:
            _require_audio_encoder(audio_mode)
        if _rate_mode(parameters) == "two_pass" and spec.name not in _TWO_PASS_CODECS:
            raise ExecutionError(tr("双遍 VBR 仅支持 libx264、libx265 和 libsvtav1"))

        if video_input is not None and frames is None:
            return self._run_video_input(
                parameters,
                ctx,
                ffmpeg,
                video_input,
                audio_path,
                output,
                spec,
            )
        assert frames is not None
        fps = as_float(parameters.get("fps"), 0.0) or frames.fps or 24.0
        return self._run_frames(
            parameters, ctx, ffmpeg, frames, audio_path, output, fps, spec
        )

    def _run_frames(
        self,
        parameters: dict,
        ctx: ExecutionContext,
        ffmpeg,
        frames: FrameSequence,
        audio_path: Path | None,
        output: Path,
        fps: float,
        spec: CodecSpec,
    ) -> dict:
        if frames.frame_count == 0:
            raise ExecutionError(tr("帧序列为空，无法编码"))
        audio_mode = as_str(parameters.get("audio_mode"), "copy").lower()
        cmd = [str(ffmpeg), *ffmpeg_common(ctx), "-y"]
        cmd += _qsv_device_args(spec)
        if frames.contiguous and frames.pattern:
            ctx.log(
                tr("按编号序列读取 {} 帧（{}）", frames.frame_count, frames.pattern)
            )
            cmd += [
                "-framerate",
                f"{fps:.8f}",
                "-start_number",
                str(frames.first_number),
                "-i",
                str(frames.directory / frames.pattern),
            ]
        else:
            ctx.log(
                tr("帧编号不连续，使用 concat 列表读取 {} 帧", frames.frame_count)
            )
            list_path = ctx.work_dir / "frames.ffconcat"
            _write_concat_file(frames, fps, list_path)
            cmd += ["-f", "concat", "-safe", "0", "-i", str(list_path), "-r", f"{fps:.8f}"]
        video_input_cmd = list(cmd)

        if audio_path is not None and audio_mode != "none":
            ctx.log(tr("音频输入: {}", audio_path))
            cmd += ["-i", str(audio_path)]
        elif audio_path is not None:
            ctx.log(tr("已连接音频输入，但音频模式设置为无音轨"))
        else:
            ctx.log(tr("未连接音频输入，输出无音轨"))
        cmd += ["-map", "0:v:0"]
        if audio_path is not None and audio_mode != "none":
            cmd += ["-map", "1:a:0"]
            cmd += _audio_output_args(audio_mode, parameters)
            # Do not use -shortest: an audio stream copied with an input -ss
            # offset can otherwise truncate the video to one frame.
            cmd += ["-t", f"{frames.frame_count / fps:.6f}"]
        elif audio_mode == "none":
            cmd += ["-an"]
        cmd += _encoder_args(parameters, spec)
        extra = as_str(parameters.get("extra_args"))
        extra_args = shlex.split(extra) if extra else []
        cmd += extra_args
        if output.suffix.lower() in {".mp4", ".mov", ".m4v"}:
            cmd += ["-movflags", "+faststart"]
        cmd += [str(output)]
        commands = [cmd]
        passlog = None
        if _rate_mode(parameters) == "two_pass":
            passlog = ctx.work_dir / "ffmpeg-pass"
            _clear_passlog(passlog)
            first = list(video_input_cmd)
            first += ["-map", "0:v:0", "-an"]
            first += _encoder_args(parameters, spec)
            first += extra_args
            first += _pass_args(passlog, 1)
            first += ["-f", "null", "-"]
            second = cmd[:-1] + _pass_args(passlog, 2) + [str(output)]
            commands = [first, second]
            ctx.log(tr("双遍 VBR：第 1 遍收集码率统计，第 2 遍写入最终文件"))
        audio_desc = (
            tr("无音频")
            if audio_path is None or audio_mode == "none"
            else tr("音频 {}", audio_mode)
        )
        ctx.log(
            tr(
                "编码: {} → {}（{}, {:.4g} fps, {}）",
                frames.summary(),
                output,
                spec.label,
                fps,
                audio_desc,
            )
        )
        return self._execute_encode(
            ctx, commands, output, frames.frame_count, passlog=passlog
        )

    def _run_video_input(
        self,
        parameters: dict,
        ctx: ExecutionContext,
        ffmpeg,
        video: VideoData,
        audio_path: Path | None,
        output: Path,
        spec: CodecSpec,
    ) -> dict:
        audio_mode = as_str(parameters.get("audio_mode"), "copy").lower()
        fps = max(0.0, as_float(parameters.get("fps"), 0.0))
        cmd = [str(ffmpeg), *ffmpeg_common(ctx), "-y"]
        cmd += _qsv_device_args(spec)
        cmd += ["-i", str(video.path)]
        video_input_cmd = list(cmd)
        if audio_path is not None and audio_mode != "none":
            cmd += ["-i", str(audio_path), "-map", "0:v:0", "-map", "1:a:0"]
        else:
            cmd += ["-map", "0:v:0"]
            if video.has_audio and audio_mode != "none":
                cmd += ["-map", "0:a:0?"]
        if fps > 0:
            cmd += ["-fps_mode", "cfr", "-r", f"{fps:.8f}"]
        if audio_path is not None and audio_mode != "none":
            cmd += _audio_output_args(audio_mode, parameters)
            if video.duration > 0:
                cmd += ["-t", f"{video.duration:.6f}"]
        elif video.has_audio and audio_mode != "none":
            cmd += _audio_output_args(audio_mode, parameters)
        else:
            cmd += ["-an"]
        cmd += _encoder_args(parameters, spec)
        extra = as_str(parameters.get("extra_args"))
        extra_args = shlex.split(extra) if extra else []
        cmd += extra_args
        if output.suffix.lower() in {".mp4", ".mov", ".m4v"}:
            cmd += ["-movflags", "+faststart"]
        cmd += [str(output)]
        commands = [cmd]
        passlog = None
        if _rate_mode(parameters) == "two_pass":
            passlog = ctx.work_dir / "ffmpeg-pass"
            _clear_passlog(passlog)
            first = list(video_input_cmd)
            first += ["-map", "0:v:0", "-an"]
            first += _encoder_args(parameters, spec)
            first += extra_args
            first += _pass_args(passlog, 1)
            first += ["-f", "null", "-"]
            second = cmd[:-1] + _pass_args(passlog, 2) + [str(output)]
            commands = [first, second]
            ctx.log(tr("双遍 VBR：第 1 遍收集码率统计，第 2 遍写入最终文件"))
        ctx.log(
            tr(
                "直接编码视频: {} → {}（{}, {}）",
                video.path.name,
                output,
                spec.label,
                tr("保留源帧率") if fps <= 0 else f"{fps:.4g} fps",
            )
        )
        return self._execute_encode(
            ctx, commands, output, video.frame_count, passlog=passlog
        )

    def _execute_encode(
        self,
        ctx: ExecutionContext,
        commands: list[list[str]],
        output: Path,
        frame_count: int,
        *,
        passlog: Path | None = None,
    ) -> dict:
        try:
            total = len(commands)
            for index, command in enumerate(commands):
                base = index / total
                span = 1.0 / total
                ctx.progress(base)
                result = run_process(
                    command,
                    ctx,
                    on_line=FFmpegProgress(
                        ctx, frame_count, base=base, span=span
                    ),
                    log_filter=FFmpegProgress.is_progress_line,
                )
                if result.returncode != 0:
                    if total > 1:
                        raise ExecutionError(
                            tr(
                                "FFmpeg 第 {}/{} 遍编码失败（退出码 {}）\n{}",
                                index + 1,
                                total,
                                result.returncode,
                                result.tail,
                            )
                        )
                    raise ExecutionError(
                        tr(
                            "FFmpeg 编码失败（退出码 {}）\n{}",
                            result.returncode,
                            result.tail,
                        )
                    )
            if not output.is_file() or output.stat().st_size == 0:
                raise ExecutionError(tr("编码结束但没有生成有效文件: {}", output))
            encoded = VideoData.from_path(output)
            ctx.progress(1.0)
            ctx.log(tr("编码完成: {}", encoded.summary()))
            return {"video": encoded}
        finally:
            _clear_passlog(passlog)

    def _template_values(
        self, parameters: dict, ctx: ExecutionContext, output: Path
    ) -> dict[str, str]:
        values = {
            "output": str(output),
            "output_dir": str(output.parent),
            "workspace": str(ctx.workspace),
            "node": str(ctx.work_dir),
            "ffmpeg": str(tools.require_binary("ffmpeg", "FFmpeg")),
        }
        ffprobe = tools.binary_path("ffprobe")
        if ffprobe is not None:
            values["ffprobe"] = str(ffprobe)
        return values

    def _run_template(
        self,
        parameters: dict,
        ctx: ExecutionContext,
        output: Path,
        values: dict[str, str],
        expected_frames: int,
        check_frames: bool = False,
    ) -> dict:
        template = as_str(parameters.get("template")).strip()
        if not template:
            raise ExecutionError(tr("已启用命令模板，但模板为空"))
        try:
            commands = render_commands(template, values)
        except TemplateError as exc:
            raise ExecutionError(str(exc)) from exc
        ctx.log(tr("模板模式：结构化编码参数不再生效，按模板执行"))
        ctx.progress(0.0)
        for command in commands:
            ctx.log(tr("执行: {}").format(" ".join(command)))
            result = run_process(
                command,
                ctx,
                on_line=FFmpegProgress(ctx, expected_frames),
                log_filter=FFmpegProgress.is_progress_line,
            )
            if result.returncode != 0:
                raise ExecutionError(
                    tr(
                        "命令模板执行失败（退出码 {}）\n{}",
                        result.returncode,
                        result.tail,
                    )
                )
        if not output.is_file() or output.stat().st_size == 0:
            raise ExecutionError(
                tr("命令模板执行完成，但没有生成有效文件: {}", output)
            )
        video = VideoData.from_path(output)
        ctx.progress(1.0)
        ctx.log(tr("编码完成: {}", video.summary()))
        return {"video": video}

    def _run_frames_template(
        self,
        parameters: dict,
        ctx: ExecutionContext,
        ffmpeg,
        frames: FrameSequence,
        audio_path: Path | None,
        output: Path,
        fps: float,
    ) -> dict:
        if frames.frame_count == 0:
            raise ExecutionError(tr("帧序列为空，无法编码"))
        list_path = ctx.work_dir / "frames.ffconcat"
        _write_concat_file(frames, fps, list_path)
        values = self._template_values(parameters, ctx, output)
        values.update(
            {
                "input": str(list_path),
                "frames": str(list_path),
                "frames_dir": str(frames.directory),
                "frames_start": str(frames.first_number),
                "frames_count": str(frames.frame_count),
                "fps": f"{fps:.6f}",
                "duration": f"{frames.frame_count / fps:.6f}",
            }
        )
        if frames.pattern:
            values["frames_pattern"] = str(frames.directory / frames.pattern)
        if audio_path is not None:
            values["audio"] = str(audio_path)
        template = as_str(parameters.get("template"))
        if audio_path is not None and "{audio}" not in template:
            ctx.log(tr("提示: 已连接音频输入，但命令模板没有引用 {audio}"))
        return self._run_template(
            parameters, ctx, output, values, frames.frame_count
        )

    def _run_video_template(
        self,
        parameters: dict,
        ctx: ExecutionContext,
        ffmpeg,
        video: VideoData,
        audio_path: Path | None,
        output: Path,
    ) -> dict:
        values = self._template_values(parameters, ctx, output)
        values.update(
            {
                "input": str(video.path),
                "video": str(video.path),
                "duration": f"{video.duration:.6f}",
                "video_duration": f"{video.duration:.6f}",
                "fps": f"{video.fps:.6f}",
            }
        )
        if audio_path is not None:
            values["audio"] = str(audio_path)
        template = as_str(parameters.get("template"))
        if audio_path is not None and "{audio}" not in template:
            ctx.log(tr("提示: 已连接音频输入，但命令模板没有引用 {audio}"))
        return self._run_template(
            parameters, ctx, output, values, video.frame_count
        )


REGISTRY.register(
    NodeDefinition(
        type="encode_video",
        label="视频编码",
        category="输入 / 输出",
        description="把输入编码为视频",
        inputs=(
            PortDef("frames", "帧序列", FRAME_SEQUENCE),
            PortDef("audio", "音频输入", AUDIO, optional=True, section="audio"),
        ),
        outputs=(PortDef("video", "视频", VIDEO),),
        sections=("video", "audio", "command"),
        interfaces=(
            NodeInterface(
                id="frames",
                label="帧序列",
                inputs=(
                    PortDef("frames", "帧序列", FRAME_SEQUENCE),
                    PortDef("audio", "音频输入", AUDIO, optional=True, section="audio"),
                ),
                outputs=(PortDef("video", "视频", VIDEO),),
                sections=("video", "audio", "command"),
            ),
            NodeInterface(
                id="video",
                label="视频",
                inputs=(
                    PortDef("video", "视频", VIDEO),
                    PortDef("audio", "音频输入", AUDIO, optional=True, section="audio"),
                ),
                outputs=(PortDef("video", "视频", VIDEO),),
                sections=("video", "audio", "command"),
            ),
        ),
        default_interface="frames",
        params=(
            ParamDef(
                id="output",
                label="输出文件",
                kind="path",
                default="outputs/encoded.mp4",
                path_mode="save_file",
                file_filter=(
                    "视频文件 (*.mp4 *.mkv *.mov *.m4v *.webm);;所有文件 (*)"
                ),
                required=True,
                batch_output="file",
            ),
            ParamDef(
                id="codec",
                label="编码器",
                kind="choice",
                default="libx264",
                choices=codec_choices,
            ),
            ParamDef(
                id="preset",
                label="预设",
                kind="choice",
                default="medium",
                choices=preset_choices,
                depends_on=("codec",),
                default_source=_preset_default,
            ),
            ParamDef(
                id="tune",
                label="调优",
                kind="choice",
                default="",
                choices=tune_choices,
                depends_on=("codec",),
                visible_when=_tune_visible,
                help=_TUNE_HELP,
            ),
            ParamDef(
                id="rate_mode",
                label="码率控制",
                kind="choice",
                default="quality",
                choices=rate_mode_choices,
                depends_on=("codec",),
                help=_RATE_MODE_HELP,
            ),
            ParamDef(
                id="crf",
                label="CRF (0–51)",
                kind="int",
                default=18,
                minimum=0,
                maximum=63,
                depends_on=("codec", "rate_mode"),
                visible_when=_is_vendor("software"),
                label_source=_crf_label,
                maximum_source=_software_quality_max,
                help=_QUALITY_VALUE_HELP,
            ),
            ParamDef(
                id="nvenc_cq",
                label="NVENC CQ (1–51)",
                kind="int",
                default=23,
                minimum=1,
                maximum=51,
                depends_on=("codec", "rate_mode"),
                visible_when=_quality_visible("nvenc"),
                help=_QUALITY_VALUE_HELP,
            ),
            ParamDef(
                id="qsv_icq",
                label="QSV ICQ (1–51)",
                kind="int",
                default=24,
                minimum=1,
                maximum=51,
                depends_on=("codec", "rate_mode"),
                visible_when=_quality_visible("qsv"),
                help=_QUALITY_VALUE_HELP,
            ),
            ParamDef(
                id="amf_qvbr",
                label="AMF QVBR (1–51)",
                kind="int",
                default=24,
                minimum=1,
                maximum=51,
                depends_on=("codec", "rate_mode"),
                visible_when=_quality_visible("amf"),
                help=_QUALITY_VALUE_HELP,
            ),
            ParamDef(
                id="bitrate_kbps",
                label="平均码率 (kbps)",
                kind="int",
                default=5000,
                minimum=10,
                maximum=200000,
                depends_on=("rate_mode",),
                visible_when=_bitrate_visible,
                label_source=_bitrate_label,
            ),
            ParamDef(
                id="max_bitrate_kbps",
                label="最大码率 (kbps，0=自动)",
                kind="int",
                default=0,
                minimum=0,
                maximum=200000,
                depends_on=("rate_mode", "bitrate_kbps"),
                visible_when=_max_bitrate_visible,
                minimum_source=_max_bitrate_minimum,
            ),
            ParamDef(
                id="buffer_kbps",
                label="码率控制缓冲区大小 (kbit，0=编码器默认)",
                kind="int",
                default=0,
                minimum=0,
                maximum=500000,
                depends_on=("rate_mode",),
                visible_when=_buffer_visible,
                help=_BUFFER_HELP,
            ),
            ParamDef(
                id="pixel_format",
                label="像素格式",
                kind="choice",
                default="yuv420p",
                choices=pixel_format_choices,
                depends_on=("codec",),
                default_source=_pixel_format_default,
            ),
            ParamDef(
                id="audio_mode",
                label="音频模式",
                kind="choice",
                default="copy",
                choices=audio_mode_choices,
                section="audio",
            ),
            ParamDef(
                id="audio_bitrate",
                label="音频码率 (kbps)",
                kind="int",
                default=192,
                minimum=32,
                maximum=512,
                section="audio",
                depends_on=("audio_mode",),
                visible_when=_audio_bitrate_visible,
            ),
            ParamDef(
                id="fps",
                label="帧率覆盖 (0=自动)",
                kind="float",
                default=0.0,
                minimum=0.0,
                step=0.001,
            ),
            ParamDef(
                id="extra_args",
                label="额外参数",
                kind="text",
                default="",
                placeholder="例如 -g 120",
                help=_EXTRA_ARGS_HELP,
            ),
            ParamDef(
                id="template_mode",
                label="使用命令模板",
                kind="bool",
                default=False,
                section="command",
                help="打开后除输出路径外，结构化参数不再生效，只按模板执行。",
            ),
            ParamDef(
                id="template",
                label="命令模板",
                kind="text",
                multiline=True,
                default="",
                section="command",
                placeholder="每行一条命令；变量：{frames} {audio} {output} {ffmpeg}",
                help=(
                    "每行一条命令；不经过 shell。\n"
                    "常用变量：{frames} {audio} {output} {ffmpeg}"
                ),
            ),
        ),
        executor=EncodeExecutor,
        lifetime="persistent",
        color=CATEGORY_COLORS["输入 / 输出"],
        tools=("ffmpeg", "ffprobe"),
        cacheable_when=lambda params: not params.get("template_mode"),
        template_builder=default_template,
        template_active_params=("output",),
    )
)
