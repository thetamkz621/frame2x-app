"""Video split node: decode a video into frames and extract its audio stream."""

from __future__ import annotations

from .. import tools
from ..core.data import AudioData, VideoData, scan_frames
from ..core.executor import (
    ExecutionContext,
    ExecutionError,
    FFmpegProgress,
    NodeExecutor,
    run_process,
)
from ..core.registry import (
    AUDIO,
    FRAME_SEQUENCE,
    REGISTRY,
    VIDEO,
    NodeDefinition,
    ParamDef,
    PortDef,
    choice_pairs,
)
from .common import as_float, as_str, ffmpeg_common

# Containers that can hold the source audio codec without re-encoding and are
# also usable as an input for common output containers.
_MP4_AUDIO_CODECS = {"aac", "alac", "mp3"}


class VideoSplitExecutor(NodeExecutor):
    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        video: VideoData = inputs["video"]
        ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
        image_format = as_str(parameters.get("format"), "png").lower()
        start = max(0.0, as_float(parameters.get("start"), 0.0))
        duration = max(0.0, as_float(parameters.get("duration"), 0.0))
        fps = video.fps or 24.0

        output_dir = ctx.fresh_dir("frames")
        pattern = f"frame_%08d.{image_format}"
        cmd = [
            str(ffmpeg),
            *ffmpeg_common(ctx),
            "-y",
            "-ss",
            f"{start:.6f}",
            "-i",
            str(video.path),
        ]
        if duration > 0:
            cmd += ["-t", f"{duration:.6f}"]
        cmd += ["-fps_mode", "passthrough", "-start_number", "1"]
        if image_format in {"jpg", "jpeg"}:
            cmd += ["-q:v", "2"]
        cmd += [str(output_dir / pattern)]

        remaining = max(0.0, (video.duration - start) if video.duration else 0.0)
        span = min(duration, remaining) if duration > 0 else remaining
        expected = round(span * fps) if span else video.frame_count
        ctx.log(f"解码 {video.path.name} → {image_format.upper()} 序列（{fps:.3g} fps，约 {expected} 帧）")
        ctx.progress(0.0)
        result = run_process(
            cmd,
            ctx,
            on_line=FFmpegProgress(ctx, expected),
            log_filter=FFmpegProgress.is_progress_line,
        )
        if result.returncode != 0:
            raise ExecutionError(f"FFmpeg 拆帧失败（退出码 {result.returncode}）\n{result.tail}")

        frames = scan_frames(output_dir, fps)
        ctx.log(f"拆帧完成: {frames.frame_count} 帧 → {output_dir}")
        ctx.progress(0.9)
        audio = self._extract_audio(video, start, duration, ffmpeg, ctx)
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
            ctx.log("源视频没有音轨，音频输出为空")
            return None

        codec = (video.audio_codec or "").lower()
        extension = ".m4a" if codec in _MP4_AUDIO_CODECS else ".mka"
        audio_path = ctx.work_dir / f"audio{extension}"
        if audio_path.exists():
            audio_path.unlink()

        cmd = [
            str(ffmpeg),
            *ffmpeg_common(ctx),
            "-y",
            "-ss",
            f"{start:.6f}",
            "-i",
            str(video.path),
        ]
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
        ctx.log(f"提取音轨（copy, {codec or 'unknown'}）→ {audio_path.name}")
        result = run_process(cmd, ctx, log_filter=FFmpegProgress.is_progress_line)
        if result.returncode != 0:
            raise ExecutionError(
                f"FFmpeg 提取音轨失败（退出码 {result.returncode}）\n{result.tail}"
            )
        audio = AudioData.from_path(audio_path)
        ctx.log(f"音轨完成: {audio.summary()}")
        return audio


REGISTRY.register(
    NodeDefinition(
        type="frame_extract",
        label="视频拆分",
        category="帧序列",
        description="将视频拆分为帧序列与独立音轨；没有音轨时音频输出为空。",
        inputs=(PortDef("video", "视频", VIDEO),),
        outputs=(
            PortDef("frames", "帧序列", FRAME_SEQUENCE),
            PortDef("audio", "音频", AUDIO),
        ),
        params=(
            ParamDef(id="format", label="图像格式", kind="choice", default="png", choices=choice_pairs(["png", "jpg"])),
            ParamDef(id="start", label="起始时间 (秒)", kind="float", default=0.0, minimum=0.0, step=0.1),
            ParamDef(id="duration", label="时长 (秒，0=全部)", kind="float", default=0.0, minimum=0.0, step=0.1),
        ),
        executor=VideoSplitExecutor,
        lifetime="temporary",
        color="#5b7f57",
        tools=("ffmpeg", "ffprobe"),
    )
)
