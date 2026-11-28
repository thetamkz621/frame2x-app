"""Encode node: turn a frame sequence into a video with FFmpeg."""

from __future__ import annotations

import shlex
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
from .common import as_float, as_int, as_str, ensure_parent, ffmpeg_common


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
    # the concat demuxer wants the last frame to be present twice
    if frame_paths:
        lines.append(f"file '{_concat_escape(frame_paths[-1])}'")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class EncodeExecutor(NodeExecutor):
    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        frames: FrameSequence = inputs["frames"]
        audio: AudioData | None = inputs.get("audio")
        audio_path = audio.path if audio is not None else None
        if audio_path is not None and not Path(audio_path).is_file():
            raise ExecutionError(f"音频文件不存在: {audio_path}")
        ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
        output_value = as_str(parameters.get("output"))
        output = ctx.resolve(output_value) if output_value else ctx.workspace / "outputs" / f"{node.id}.mp4"
        ensure_parent(output)
        codec = as_str(parameters.get("codec"), "libx265")
        preset = as_str(parameters.get("preset"), "medium")
        crf = max(0, min(51, as_int(parameters.get("crf"), 18)))
        pix_fmt = as_str(parameters.get("pixel_format"), "yuv420p")
        audio_mode = as_str(parameters.get("audio_mode"), "copy").lower()
        if audio_mode not in {"copy", "aac"}:
            raise ExecutionError(f"未知的音频处理方式: {audio_mode}")
        fps = as_float(parameters.get("fps"), 0.0) or frames.fps or 24.0
        if (
            audio_mode == "copy"
            and audio is not None
            and audio.codec
            and output.suffix.lower() in {".mp4", ".m4v", ".mov"}
            and audio.codec.lower() not in {"aac", "mp3", "ac3", "eac3", "alac", "opus"}
        ):
            raise ExecutionError(
                f"{audio.codec} 音轨不能直接复制到 {output.suffix}，"
                "请把“音频处理”改为 AAC 重编码，或输出 .mkv"
            )

        cmd = [str(ffmpeg), *ffmpeg_common(ctx), "-y"]
        if frames.contiguous and frames.pattern:
            ctx.log(f"按编号序列读取 {frames.frame_count} 帧（{frames.pattern}）")
            cmd += [
                "-framerate",
                f"{fps:.8f}",
                "-start_number",
                str(frames.first_number),
                "-i",
                str(frames.directory / frames.pattern),
            ]
        else:
            ctx.log(f"帧编号不连续，使用 concat 列表读取 {frames.frame_count} 帧")
            list_path = ctx.work_dir / "frames.ffconcat"
            _write_concat_file(frames, fps, list_path)
            cmd += ["-f", "concat", "-safe", "0", "-i", str(list_path), "-r", f"{fps:.8f}"]

        if audio_path is not None:
            ctx.log(f"音频输入: {audio_path}")
            cmd += ["-i", str(audio_path)]
        else:
            ctx.log("未连接音频输入，输出无音轨")
        cmd += ["-map", "0:v:0"]
        if audio_path is not None:
            cmd += ["-map", "1:a:0"]
            if audio_mode == "aac":
                cmd += ["-c:a", "aac", "-b:a", "192k"]
            else:
                cmd += ["-c:a", "copy"]
            # Do not use -shortest: an audio stream copied with an input -ss
            # offset can otherwise truncate the video to one frame.
            cmd += ["-t", f"{frames.frame_count / fps:.6f}"]

        if codec == "libx264" and pix_fmt not in {"yuv420p", "yuvj420p"}:
            raise ExecutionError("libx264 不支持 10-bit 像素格式，请改用 libx265 或 8-bit 输出")
        cmd += ["-c:v", codec]
        if codec in {"libx265", "libx264"}:
            cmd += ["-preset", preset, "-crf", str(crf)]
        cmd += ["-pix_fmt", pix_fmt]

        extra = as_str(parameters.get("extra_args"))
        if extra:
            cmd += shlex.split(extra)
        if output.suffix.lower() in {".mp4", ".mov", ".m4v"}:
            cmd += ["-movflags", "+faststart"]
        cmd += [str(output)]

        audio_desc = "无音频" if audio_path is None else f"音频 {audio_mode}"
        ctx.log(
            f"编码: {frames.summary()} → {output}（{codec}, CRF {crf}, "
            f"{fps:.4g} fps, {audio_desc}）"
        )
        ctx.progress(0.0)
        result = run_process(
            cmd,
            ctx,
            on_line=FFmpegProgress(ctx, frames.frame_count),
            log_filter=FFmpegProgress.is_progress_line,
        )
        if result.returncode != 0:
            raise ExecutionError(f"FFmpeg 编码失败（退出码 {result.returncode}）\n{result.tail}")
        if not output.is_file() or output.stat().st_size == 0:
            raise ExecutionError(f"编码结束但没有生成有效文件: {output}")
        video = VideoData.from_path(output)
        ctx.progress(1.0)
        ctx.log(f"编码完成: {video.summary()}")
        return {"video": video}


REGISTRY.register(
    NodeDefinition(
        type="encode_video",
        label="视频编码",
        category="输入 / 输出",
        description="把帧序列编码为视频；可选音频输入默认直接复制音轨（copy）。",
        inputs=(
            PortDef("frames", "帧序列", FRAME_SEQUENCE),
            PortDef("audio", "音频输入", AUDIO, optional=True, section="audio"),
        ),
        outputs=(PortDef("video", "视频", VIDEO),),
        sections=("video", "audio"),
        params=(
            ParamDef(
                id="output",
                label="输出文件",
                kind="path",
                default="outputs/encoded.mp4",
                path_mode="save_file",
                file_filter="视频文件 (*.mp4 *.mkv *.mov);;所有文件 (*)",
            ),
            ParamDef(
                id="codec",
                label="编码器",
                kind="choice",
                default="libx265",
                choices=choice_pairs([("H.265 (libx265)", "libx265"), ("H.264 (libx264)", "libx264")]),
            ),
            ParamDef(
                id="preset",
                label="编码预设",
                kind="choice",
                default="medium",
                choices=choice_pairs(["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"]),
            ),
            ParamDef(id="crf", label="CRF 质量", kind="int", default=18, minimum=0, maximum=51),
            ParamDef(
                id="pixel_format",
                label="像素格式",
                kind="choice",
                default="yuv420p",
                choices=choice_pairs(
                    [("8-bit 4:2:0", "yuv420p"), ("10-bit 4:2:0", "yuv420p10le")]
                ),
            ),
            ParamDef(
                id="audio_mode",
                label="音频处理",
                kind="choice",
                default="copy",
                choices=choice_pairs([("复制音轨 (copy)", "copy"), ("AAC 重编码", "aac")]),
                section="audio",
            ),
            ParamDef(id="fps", label="帧率覆盖 (0=自动)", kind="float", default=0.0, minimum=0.0, step=0.001),
            ParamDef(id="extra_args", label="额外参数", kind="text", default="", placeholder="例如 -tune animation"),
        ),
        executor=EncodeExecutor,
        lifetime="persistent",
        color="#4f7a80",
        tools=("ffmpeg", "ffprobe"),
    )
)
