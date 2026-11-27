"""Frame extraction node: decode a video into a numbered PNG/JPEG sequence."""

from __future__ import annotations

from .. import tools
from ..core.data import VideoData, scan_frames
from ..core.executor import (
    ExecutionContext,
    ExecutionError,
    FFmpegProgress,
    NodeExecutor,
    run_process,
)
from ..core.registry import (
    FRAME_SEQUENCE,
    REGISTRY,
    VIDEO,
    NodeDefinition,
    ParamDef,
    PortDef,
    choice_pairs,
)
from .common import as_float, as_str, ffmpeg_common


class FrameExtractExecutor(NodeExecutor):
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

        frames = scan_frames(
            output_dir, fps, audio_path=video.path if video.has_audio else None
        )
        ctx.progress(1.0)
        ctx.log(f"拆帧完成: {frames.frame_count} 帧 → {output_dir}")
        return {"frames": frames}


REGISTRY.register(
    NodeDefinition(
        type="frame_extract",
        label="视频拆帧",
        category="帧序列",
        description="使用 FFmpeg 将视频解码为编号图像序列。",
        inputs=(PortDef("video", "视频", VIDEO),),
        outputs=(PortDef("frames", "帧序列", FRAME_SEQUENCE),),
        params=(
            ParamDef(id="format", label="图像格式", kind="choice", default="png", choices=choice_pairs(["png", "jpg"])),
            ParamDef(id="start", label="起始时间 (秒)", kind="float", default=0.0, minimum=0.0, step=0.1),
            ParamDef(id="duration", label="时长 (秒，0=全部)", kind="float", default=0.0, minimum=0.0, step=0.1),
        ),
        executor=FrameExtractExecutor,
        lifetime="temporary",
        color="#5b7f57",
    )
)
