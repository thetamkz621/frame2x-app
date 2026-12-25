"""Video split node: decode a video into frames and extract its audio stream."""

from __future__ import annotations

import math

from .. import tools
from ..core.data import AudioData, VideoData, scan_frames
from ..core.executor import (
    ExecutionContext,
    ExecutionError,
    FFmpegProgress,
    NodeExecutor,
    run_process,
)
from ..core.i18n import tr
from ..core.media_formats import (
    IMAGE_FORMAT_IDS,
    ImageFormatParameter,
    normalise_image_format,
)
from ..core.registry import (
    AUDIO,
    CATEGORY_COLORS,
    FRAME_SEQUENCE,
    REGISTRY,
    VIDEO,
    NodeDefinition,
    ParamDef,
    PortDef,
    choice_pairs,
)
from .common import as_float, as_str, ffmpeg_common
from .template import TemplateError, render_commands

# Containers that can hold the source audio codec without re-encoding and are
# also usable as an input for common output containers.
_MP4_AUDIO_CODECS = {"aac", "alac", "mp3"}
_VFR_POLICIES = {"cfr", "passthrough", "reject"}
_IMAGE_FORMATS = set(IMAGE_FORMAT_IDS)
_VFR_POLICY_HELP = (
    "转为 CFR 会增删帧以保持音画同步；保留平均帧率不增删帧，"
    "但可能导致音画不同步；拒绝则直接报错。"
)


def _frame_rate_policy(video: VideoData, policy: str) -> tuple[float, str]:
    """Return the extraction FPS and FFmpeg fps_mode for the VFR policy."""
    if policy not in _VFR_POLICIES:
        raise ExecutionError(tr("未知的 VFR 处理方式: {}", policy))
    average = video.fps or 24.0
    if not video.is_vfr:
        return average, "passthrough"
    if policy == "reject":
        raise ExecutionError(
            tr(
                "检测到 VFR 视频；当前「VFR 处理」设置为拒绝。"
                "请先转为 CFR，或选择“转为 CFR（标称帧率）”。"
            )
        )
    if policy == "passthrough":
        return average, "passthrough"
    nominal = video.nominal_fps
    reasonable = (
        0 < nominal <= 240 and nominal <= max(60.0, average * 4)
    )
    target = nominal if reasonable else float(math.ceil(average))
    return max(average, target), "cfr"


def _audio_extension(video: VideoData) -> str:
    codec = (video.audio_codec or "").lower()
    return ".m4a" if codec in _MP4_AUDIO_CODECS else ".mka"


def _expected_frames(video: VideoData, start: float, duration: float, fps: float) -> int:
    remaining = max(0.0, (video.duration - start) if video.duration else 0.0)
    span = min(duration, remaining) if duration > 0 else remaining
    return round(span * fps) if span else video.frame_count


def _normalise_format(value: object) -> str:
    image_format = normalise_image_format(value or "png")
    if image_format is None or image_format not in _IMAGE_FORMATS:
        raise ExecutionError(tr("未知的图像格式: {}", value or ""))
    return image_format


def _quality_visible(parameters: dict) -> bool:
    return str(parameters.get("format") or "png").lower() in {
        "jpg",
        "jpeg",
        "webp",
    }


def _image_quality(parameters: dict) -> int:
    try:
        quality = int(float(str(parameters.get("image_quality", 100))))
    except (TypeError, ValueError):
        quality = 100
    return max(1, min(100, quality))


def _image_codec_args(image_format: str, quality: int) -> list[str]:
    if image_format == "jpg":
        # FFmpeg's JPEG qscale is inverse: 2 is highest quality, 31 lowest.
        qscale = round(31 - 29 * (quality - 1) / 99)
        return ["-q:v", str(max(2, min(31, qscale)))]
    if image_format == "webp":
        # Without an explicit encoder, the WebP muxer selects libwebp_anim and
        # writes one animated file instead of the requested numbered sequence.
        return ["-c:v", "libwebp", "-quality", str(quality)]
    return []


def default_template(parameters: dict, _connected: set[str]) -> str:
    """Starter command for template mode; paths stay as placeholders."""
    image_format = _normalise_format(parameters.get("format"))
    quality = _image_quality(parameters)
    start = max(0.0, as_float(parameters.get("start"), 0.0))
    duration = max(0.0, as_float(parameters.get("duration"), 0.0))
    frames = [
        "{ffmpeg}",
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-nostats",
        "-progress",
        "pipe:1",
        "-y",
        "-ss",
        f"{start:.6f}",
        "-i",
        "{video}",
    ]
    if duration > 0:
        frames += ["-t", f"{duration:.6f}"]
    frames += ["-fps_mode", "passthrough", "-start_number", "1"]
    frames += _image_codec_args(image_format, quality)
    frames += ["{frames_pattern}"]

    audio = [
        "{ffmpeg}",
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-nostats",
        "-y",
        "-ss",
        f"{start:.6f}",
        "-i",
        "{video}",
    ]
    if duration > 0:
        audio += ["-t", f"{duration:.6f}"]
    audio += ["-vn", "-sn", "-dn", "-map", "0:a:0", "-c:a", "copy", "{audio}"]
    # One comment line only ('#' affects just that line); removing the leading
    # "# " turns this into a valid audio-extraction command.
    return "\n".join([" ".join(frames), "# " + " ".join(audio)])


class VideoSplitExecutor(NodeExecutor):
    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        video: VideoData = inputs["video"]
        ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
        image_format = _normalise_format(parameters.get("format"))
        quality = _image_quality(parameters)
        start = max(0.0, as_float(parameters.get("start"), 0.0))
        duration = max(0.0, as_float(parameters.get("duration"), 0.0))
        if parameters.get("template_mode"):
            fps = video.fps or 24.0
            return self._run_template(
                video,
                parameters,
                ctx,
                ffmpeg,
                image_format,
                quality,
                start,
                duration,
                fps,
            )

        requested_policy = as_str(parameters.get("vfr_policy"), "cfr").lower()
        fps, fps_mode = _frame_rate_policy(video, requested_policy)
        if video.is_vfr:
            if fps_mode == "cfr":
                ctx.log(
                    tr(
                        "检测到 VFR：平均 {:.3g} fps / 标称 {:.3g} fps；"
                        "按 {:.3g} fps 转为 CFR",
                        video.fps,
                        video.nominal_fps or video.fps,
                        fps,
                    )
                )
            else:
                ctx.log(
                    tr(
                        "警告: VFR 输入使用 passthrough 拆分；"
                        "逐帧时间戳和音画同步可能改变"
                    )
                )

        output_dir = ctx.fresh_dir("frames")
        pattern = f"frame_%08d.{image_format}"
        cmd = [str(ffmpeg), *ffmpeg_common(ctx), "-y"]
        cmd += ["-ss", f"{start:.6f}", "-i", str(video.path)]
        if duration > 0:
            cmd += ["-t", f"{duration:.6f}"]
        cmd += ["-fps_mode", fps_mode]
        if fps_mode == "cfr":
            cmd += ["-r", f"{fps:.8f}"]
        cmd += ["-start_number", "1"]
        cmd += _image_codec_args(image_format, quality)
        cmd += [str(output_dir / pattern)]

        expected = _expected_frames(video, start, duration, fps)
        ctx.preview_stream(
            "frames", output_dir, expected_count=expected, fps=fps
        )
        ctx.log(
            tr(
                "解码 {} → {} 序列（{:.3g} fps，约 {} 帧）",
                video.path.name,
                image_format.upper(),
                fps,
                expected,
            )
        )
        ctx.progress(0.0)
        result = run_process(
            cmd,
            ctx,
            on_line=FFmpegProgress(ctx, expected),
            log_filter=FFmpegProgress.is_progress_line,
        )
        if result.returncode != 0:
            raise ExecutionError(
                tr("FFmpeg 拆帧失败（退出码 {}）\n{}", result.returncode, result.tail)
            )

        frames = scan_frames(output_dir, fps)
        if frames.frame_count == 0:
            raise ExecutionError(tr("FFmpeg 拆帧完成，但没有生成帧序列: {}", output_dir))
        ctx.log(tr("拆帧完成: {} 帧 → {}", frames.frame_count, output_dir))
        ctx.progress(0.9)
        audio = self._extract_audio(video, start, duration, ffmpeg, ctx)
        ctx.progress(1.0)
        return {"frames": frames, "audio": audio}

    def _run_template(
        self,
        video: VideoData,
        parameters: dict,
        ctx: ExecutionContext,
        ffmpeg,
        image_format: str,
        quality: int,
        start: float,
        duration: float,
        fps: float,
    ) -> dict:
        template = as_str(parameters.get("template")).strip()
        if not template:
            raise ExecutionError(tr("已启用命令模板，但模板为空"))
        output_dir = ctx.fresh_dir("frames")
        pattern = f"frame_%08d.{image_format}"
        audio_path = ctx.work_dir / f"audio{_audio_extension(video)}"
        values = {
            "input": str(video.path),
            "video": str(video.path),
            "frames_dir": str(output_dir),
            "frames_pattern": str(output_dir / pattern),
            "frames_start": "1",
            "audio": str(audio_path),
            "output_dir": str(ctx.work_dir),
            "workspace": str(ctx.workspace),
            "node": str(ctx.work_dir),
            "ffmpeg": str(ffmpeg),
            "fps": f"{fps:.6f}",
            "start": f"{start:.6f}",
            "duration": f"{duration:.6f}",
            "image_quality": str(quality),
        }
        ffprobe = tools.binary_path("ffprobe")
        if ffprobe is not None:
            values["ffprobe"] = str(ffprobe)
        try:
            commands = render_commands(template, values)
        except TemplateError as exc:
            raise ExecutionError(str(exc)) from exc
        if video.has_audio and "{audio}" not in template:
            ctx.log(tr("提示: 命令模板没有引用 {audio}，本次音频输出为空"))

        expected = _expected_frames(video, start, duration, fps)
        ctx.preview_stream(
            "frames", output_dir, expected_count=expected, fps=fps
        )
        ctx.log(tr("模板模式：结构化参数不再生效，按模板执行"))
        ctx.progress(0.0)
        for command in commands:
            ctx.log(tr("执行: {}").format(" ".join(command)))
            result = run_process(
                command,
                ctx,
                on_line=FFmpegProgress(ctx, expected),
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

        frames = scan_frames(output_dir, fps)
        if frames.frame_count == 0:
            raise ExecutionError(
                tr("命令模板执行完成，但没有生成帧序列: {}", output_dir)
            )
        ctx.log(tr("拆帧完成: {} 帧 → {}", frames.frame_count, output_dir))
        audio = None
        if audio_path.is_file() and audio_path.stat().st_size > 0:
            audio = AudioData.from_path(audio_path)
            ctx.log(tr("音轨完成: {}", audio.summary()))
        ctx.progress(1.0)
        return {"frames": frames, "audio": audio}

    def _extract_audio(
        self,
        video: VideoData,
        start: float,
        duration: float,
        ffmpeg,
        ctx: ExecutionContext,
    ) -> AudioData | None:
        if not video.has_audio:
            ctx.log(tr("源视频没有音轨，音频输出为空"))
            return None

        codec = (video.audio_codec or "").lower()
        audio_path = ctx.work_dir / f"audio{_audio_extension(video)}"
        if audio_path.exists():
            audio_path.unlink()

        cmd = [str(ffmpeg), *ffmpeg_common(ctx), "-y"]
        cmd += ["-ss", f"{start:.6f}", "-i", str(video.path)]
        if duration > 0:
            cmd += ["-t", f"{duration:.6f}"]
        cmd += [
            "-vn",
            "-sn",
            "-dn",
            "-map",
            "0:a:0",
            "-c:a",
            "copy",
            str(audio_path),
        ]
        ctx.log(
            tr(
                "提取音轨（copy, {}）→ {}",
                codec or "unknown",
                audio_path.name,
            )
        )
        result = run_process(cmd, ctx, log_filter=FFmpegProgress.is_progress_line)
        if result.returncode != 0:
            raise ExecutionError(
                tr(
                    "FFmpeg 提取音轨失败（退出码 {}）\n{}",
                    result.returncode,
                    result.tail,
                )
            )
        audio = AudioData.from_path(audio_path)
        ctx.log(tr("音轨完成: {}", audio.summary()))
        return audio


REGISTRY.register(
    NodeDefinition(
        type="frame_extract",
        label="视频拆分",
        category="帧序列",
        description="将视频拆分为帧序列与独立音轨",
        inputs=(PortDef("video", "视频", VIDEO),),
        outputs=(
            PortDef(
                "frames",
                "帧序列",
                FRAME_SEQUENCE,
                formats=ImageFormatParameter("format"),
            ),
            PortDef("audio", "音频", AUDIO, optional=True),
        ),
        sections=("main", "command"),
        params=(
            ParamDef(
                id="format",
                label="图像格式",
                kind="choice",
                default="png",
                choices=choice_pairs(
                    [
                        ("PNG", "png"),
                        ("JPEG", "jpg"),
                        ("WebP", "webp"),
                    ]
                ),
            ),
            ParamDef(
                id="image_quality",
                label="图像质量 (1–100)",
                kind="int",
                default=100,
                minimum=1,
                maximum=100,
                depends_on=("format",),
                visible_when=_quality_visible,
            ),
            ParamDef(
                id="start",
                label="起始时间 (秒)",
                kind="float",
                default=0.0,
                minimum=0.0,
                step=0.1,
            ),
            ParamDef(
                id="duration",
                label="时长 (秒，0=全部)",
                kind="float",
                default=0.0,
                minimum=0.0,
                step=0.1,
            ),
            ParamDef(
                id="vfr_policy",
                label="VFR 处理",
                kind="choice",
                default="cfr",
                choices=choice_pairs(
                    [
                        ("转为 CFR（标称帧率）", "cfr"),
                        ("保留平均帧率", "passthrough"),
                        ("拒绝 VFR", "reject"),
                    ]
                ),
                help=_VFR_POLICY_HELP,
            ),
            ParamDef(
                id="template_mode",
                label="使用命令模板",
                kind="bool",
                default=False,
                section="command",
                help="打开后结构化参数（图像格式与质量除外）不再生效，只按模板执行。",
            ),
            ParamDef(
                id="template",
                label="命令模板",
                kind="text",
                multiline=True,
                default="",
                section="command",
                placeholder="每行一条命令；变量：{video} {frames_pattern} {audio} {ffmpeg}",
                help=(
                    "每行一条命令；不经过 shell。\n"
                    "常用变量：{video} {frames_pattern} {audio} {ffmpeg}"
                ),
            ),
        ),
        executor=VideoSplitExecutor,
        lifetime="temporary",
        color=CATEGORY_COLORS["帧序列"],
        tools=("ffmpeg", "ffprobe"),
        cacheable_when=lambda params: not params.get("template_mode"),
        template_builder=default_template,
        template_active_params=("format", "image_quality"),
    )
)
