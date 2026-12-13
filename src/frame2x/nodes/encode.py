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
from .common import as_float, as_int, as_str, ensure_parent, ffmpeg_common
from .template import TemplateError, render_commands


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
    codec = as_str(parameters.get("codec"), "libx265")
    preset = as_str(parameters.get("preset"), "medium")
    crf = max(0, min(51, as_int(parameters.get("crf"), 18)))
    pix_fmt = as_str(parameters.get("pixel_format"), "yuv420p")
    audio_mode = as_str(parameters.get("audio_mode"), "copy").lower()
    output = as_str(parameters.get("output")).lower()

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
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        "{frames}",
        "-r",
        "{fps}",
    ]
    with_audio = "audio" in connected and audio_mode != "none"
    if with_audio:
        parts += ["-i", "{audio}", "-map", "0:v:0", "-map", "1:a:0"]
        if audio_mode == "aac":
            parts += ["-c:a", "aac", "-b:a", "192k"]
        else:
            parts += ["-c:a", "copy"]
        parts += ["-t", "{duration}"]
    else:
        parts += ["-map", "0:v:0"]
    parts += ["-c:v", codec]
    if codec in {"libx265", "libx264"}:
        parts += ["-preset", preset, "-crf", str(crf)]
    parts += ["-pix_fmt", pix_fmt]
    extra = as_str(parameters.get("extra_args")).strip()
    if extra:
        parts += extra.split()
    if output.endswith((".mp4", ".mov", ".m4v")):
        parts += ["-movflags", "+faststart"]
    parts += ["{output}"]

    lines = [" ".join(parts)]
    if not with_audio:
        audio_hint = ["-i", "{audio}", "-map", "1:a:0", "-c:a", "copy", "-t", "{duration}"]
        lines.append(tr("# 连接音频输入后，可加入：") + " ".join(audio_hint))
    return "\n".join(lines)


class EncodeExecutor(NodeExecutor):
    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        frames: FrameSequence | None = inputs.get("frames")
        video_input: VideoData | None = inputs.get("video")
        audio: AudioData | None = inputs.get("audio")
        audio_path = audio.path if audio is not None else None
        if audio_path is not None and not Path(audio_path).is_file():
            raise ExecutionError(tr("音频文件不存在: {}", audio_path))
        if frames is None and video_input is None:
            raise ExecutionError(tr("视频编码缺少帧序列或视频输入"))
        ffmpeg = tools.require_binary("ffmpeg", "FFmpeg")
        output_value = as_str(parameters.get("output"))
        output = ctx.resolve(output_value) if output_value else ctx.workspace / "outputs" / f"{node.id}.mp4"
        ensure_parent(output)
        if video_input is not None and frames is None:
            return self._run_video_input(
                parameters, ctx, ffmpeg, video_input, audio_path, output
            )
        assert frames is not None
        fps = as_float(parameters.get("fps"), 0.0) or frames.fps or 24.0

        if parameters.get("template_mode"):
            return self._run_template(
                parameters, ctx, ffmpeg, frames, audio_path, output, fps
            )

        codec = as_str(parameters.get("codec"), "libx265")
        preset = as_str(parameters.get("preset"), "medium")
        crf = max(0, min(51, as_int(parameters.get("crf"), 18)))
        pix_fmt = as_str(parameters.get("pixel_format"), "yuv420p")
        audio_mode = as_str(parameters.get("audio_mode"), "copy").lower()
        if audio_mode not in {"copy", "aac"}:
            raise ExecutionError(tr("未知的音频处理方式: {}", audio_mode))
        if (
            audio_mode == "copy"
            and audio is not None
            and audio.codec
            and output.suffix.lower() in {".mp4", ".m4v", ".mov"}
            and audio.codec.lower() not in {"aac", "mp3", "ac3", "eac3", "alac", "opus"}
        ):
            raise ExecutionError(
                tr(
                    "{} 音轨不能直接复制到 {}，请把“音频处理”改为 AAC 重编码，或输出 .mkv",
                    audio.codec,
                    output.suffix,
                )
            )

        cmd = [str(ffmpeg), *ffmpeg_common(ctx), "-y"]
        if frames.contiguous and frames.pattern:
            ctx.log(
                tr(
                    "按编号序列读取 {} 帧（{}）",
                    frames.frame_count,
                    frames.pattern,
                )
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

        if audio_path is not None:
            ctx.log(tr("音频输入: {}", audio_path))
            cmd += ["-i", str(audio_path)]
        else:
            ctx.log(tr("未连接音频输入，输出无音轨"))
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
            raise ExecutionError(
                tr("libx264 不支持 10-bit 像素格式，请改用 libx265 或 8-bit 输出")
            )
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

        audio_desc = (
            tr("无音频") if audio_path is None else tr("音频 {}", audio_mode)
        )
        ctx.log(
            tr(
                "编码: {} → {}（{}, CRF {}, {:.4g} fps, {}）",
                frames.summary(),
                output,
                codec,
                crf,
                fps,
                audio_desc,
            )
        )
        ctx.progress(0.0)
        result = run_process(
            cmd,
            ctx,
            on_line=FFmpegProgress(ctx, frames.frame_count),
            log_filter=FFmpegProgress.is_progress_line,
        )
        if result.returncode != 0:
            raise ExecutionError(
                tr("FFmpeg 编码失败（退出码 {}）\n{}", result.returncode, result.tail)
            )
        if not output.is_file() or output.stat().st_size == 0:
            raise ExecutionError(tr("编码结束但没有生成有效文件: {}", output))
        video = VideoData.from_path(output)
        ctx.progress(1.0)
        ctx.log(tr("编码完成: {}", video.summary()))
        return {"video": video}

    def _run_video_input(
        self,
        parameters: dict,
        ctx: ExecutionContext,
        ffmpeg,
        video: VideoData,
        audio_path,
        output: Path,
    ) -> dict:
        codec = as_str(parameters.get("codec"), "libx265")
        preset = as_str(parameters.get("preset"), "medium")
        crf = max(0, min(51, as_int(parameters.get("crf"), 18)))
        pix_fmt = as_str(parameters.get("pixel_format"), "yuv420p")
        audio_mode = as_str(parameters.get("audio_mode"), "copy").lower()
        if audio_mode not in {"copy", "aac"}:
            raise ExecutionError(tr("未知的音频处理方式: {}", audio_mode))
        fps = max(0.0, as_float(parameters.get("fps"), 0.0))

        cmd = [str(ffmpeg), *ffmpeg_common(ctx), "-y", "-i", str(video.path)]
        if audio_path is not None:
            cmd += ["-i", str(audio_path), "-map", "0:v:0", "-map", "1:a:0"]
        else:
            cmd += ["-map", "0:v:0"]
            if video.has_audio:
                cmd += ["-map", "0:a:0?"]
        if fps > 0:
            cmd += ["-fps_mode", "cfr", "-r", f"{fps:.8f}"]
        cmd += ["-c:v", codec]
        if codec in {"libx265", "libx264"}:
            cmd += ["-preset", preset, "-crf", str(crf)]
        cmd += ["-pix_fmt", pix_fmt]
        if audio_path is not None or video.has_audio:
            cmd += (
                ["-c:a", "aac", "-b:a", "192k"]
                if audio_mode == "aac"
                else ["-c:a", "copy"]
            )
        extra = as_str(parameters.get("extra_args"))
        if extra:
            cmd += shlex.split(extra)
        if output.suffix.lower() in {".mp4", ".mov", ".m4v"}:
            cmd += ["-movflags", "+faststart"]
        cmd += [str(output)]

        ctx.log(
            tr(
                "直接编码视频: {} → {}（{}, CRF {}, {}）",
                video.path.name,
                output,
                codec,
                crf,
                tr("保留源帧率") if fps <= 0 else f"{fps:.4g} fps",
            )
        )
        ctx.progress(0.0)
        result = run_process(
            cmd,
            ctx,
            on_line=FFmpegProgress(ctx, video.frame_count),
            log_filter=FFmpegProgress.is_progress_line,
        )
        if result.returncode != 0:
            raise ExecutionError(
                tr("FFmpeg 编码失败（退出码 {}）\n{}", result.returncode, result.tail)
            )
        if not output.is_file() or output.stat().st_size == 0:
            raise ExecutionError(tr("编码结束但没有生成有效文件: {}", output))
        encoded = VideoData.from_path(output)
        ctx.progress(1.0)
        ctx.log(tr("编码完成: {}", encoded.summary()))
        return {"video": encoded}

    def _run_template(
        self,
        parameters: dict,
        ctx: ExecutionContext,
        ffmpeg,
        frames: FrameSequence,
        audio_path,
        output: Path,
        fps: float,
    ) -> dict:
        template = as_str(parameters.get("template")).strip()
        if not template:
            raise ExecutionError(tr("已启用命令模板，但模板为空"))
        if frames.frame_count == 0:
            raise ExecutionError(tr("帧序列为空，无法编码"))
        list_path = ctx.work_dir / "frames.ffconcat"
        _write_concat_file(frames, fps, list_path)
        values = {
            "input": str(list_path),
            "frames": str(list_path),
            "frames_dir": str(frames.directory),
            "frames_start": str(frames.first_number),
            "frames_count": str(frames.frame_count),
            "fps": f"{fps:.6f}",
            "duration": f"{frames.frame_count / fps:.6f}",
            "output": str(output),
            "output_dir": str(output.parent),
            "workspace": str(ctx.workspace),
            "node": str(ctx.work_dir),
            "ffmpeg": str(ffmpeg),
        }
        if frames.pattern:
            values["frames_pattern"] = str(frames.directory / frames.pattern)
        if audio_path is not None:
            values["audio"] = str(audio_path)
        ffprobe = tools.binary_path("ffprobe")
        if ffprobe is not None:
            values["ffprobe"] = str(ffprobe)
        try:
            commands = render_commands(template, values)
        except TemplateError as exc:
            raise ExecutionError(str(exc)) from exc
        if audio_path is not None and "{audio}" not in template:
            ctx.log(tr("提示: 已连接音频输入，但命令模板没有引用 {audio}"))

        ctx.log(tr("模板模式：结构化编码参数不再生效，按模板执行"))
        ctx.progress(0.0)
        for command in commands:
            ctx.log(tr("执行: {}").format(" ".join(command)))
            result = run_process(
                command,
                ctx,
                on_line=FFmpegProgress(ctx, frames.frame_count),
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
                file_filter="视频文件 (*.mp4 *.mkv *.mov);;所有文件 (*)",
                required=True,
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
                    "每行一条命令\n"
                    "常用变量：{frames} {audio} {output} {ffmpeg}\n"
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
