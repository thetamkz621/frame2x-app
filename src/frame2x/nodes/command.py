"""Experimental node that runs a user-authored command.

The command template is split with shell-like quoting and executed directly
(no shell); variables such as {video}, {frames}, {audio}, {output},
{workspace} and the tool paths {ffmpeg}/{ffprobe} are substituted first.
The node declares at most one typed output chosen by its parameters.
"""

from __future__ import annotations

import os
import shlex

from .. import tools
from ..core.data import AudioData, FrameSequence, VideoData, scan_frames
from ..core.executor import ExecutionContext, ExecutionError, NodeExecutor, run_process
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

_OUTPUT_PORTS = {
    "video": (VIDEO, "视频"),
    "frame_sequence": (FRAME_SEQUENCE, "帧序列"),
    "audio": (AUDIO, "音频"),
}

_INPUTS = (
    PortDef("video", "视频", VIDEO, optional=True),
    PortDef("frames", "帧序列", FRAME_SEQUENCE, optional=True),
    PortDef("audio", "音频", AUDIO, optional=True),
)


def command_ports(parameters: dict):
    output_type = str(parameters.get("output_type", "none"))
    ports = ()
    if output_type in _OUTPUT_PORTS:
        port_type, label = _OUTPUT_PORTS[output_type]
        ports = (PortDef("out", label, port_type),)
    return _INPUTS, ports


class CustomCommandExecutor(NodeExecutor):
    def run(self, node, parameters: dict, inputs: dict, ctx: ExecutionContext) -> dict:
        template = str(parameters.get("template", "")).strip()
        if not template:
            raise ExecutionError("请先在「自定义命令」节点中填写命令模板")
        output_type = str(parameters.get("output_type", "none"))
        output_value = str(parameters.get("output", "")).strip()
        output = ctx.resolve(output_value) if output_value else None
        if output_type != "none" and output is None:
            raise ExecutionError("输出类型不是「无输出」时必须填写输出路径")
        if output is not None:
            if output_type == "frame_sequence":
                output.mkdir(parents=True, exist_ok=True)
            else:
                output.parent.mkdir(parents=True, exist_ok=True)

        values: dict[str, str] = {
            "workspace": str(ctx.workspace),
            "node": str(ctx.work_dir),
            "output": str(output) if output is not None else "",
            "output_dir": str(output.parent) if output is not None else "",
        }
        for port_id, data in inputs.items():
            if data is None:
                continue
            if isinstance(data, (VideoData, AudioData)):
                path = data.path
            elif isinstance(data, FrameSequence):
                path = data.directory
            else:
                continue
            values[port_id] = str(path)
            values.setdefault("input", str(path))
        for key in ("ffmpeg", "ffprobe"):
            binary = tools.binary_path(key)
            if binary is not None:
                values[key] = str(binary)

        try:
            rendered = template.format_map(values)
        except KeyError as exc:
            raise ExecutionError(f"命令模板引用了未知变量: {{{exc.args[0]}}}") from exc
        except (ValueError, IndexError) as exc:
            raise ExecutionError(f"命令模板格式错误: {exc}") from exc

        command = shlex.split(rendered, posix=os.name != "nt")
        if not command:
            raise ExecutionError("命令模板为空")
        ctx.progress(None)
        result = run_process(command, ctx, cwd=ctx.workspace)
        if result.returncode != 0:
            raise ExecutionError(
                f"自定义命令失败（退出码 {result.returncode}）\n{result.tail}"
            )
        ctx.progress(1.0)
        if output_type == "none":
            return {}
        assert output is not None
        if not output.exists():
            raise ExecutionError(f"命令结束但没有生成输出: {output}")
        if output_type == "frame_sequence":
            source_frames = inputs.get("frames")
            fps = source_frames.fps if isinstance(source_frames, FrameSequence) else 24.0
            value = scan_frames(output, fps)
        elif output_type == "video":
            value = VideoData.from_path(output)
        else:
            value = AudioData.from_path(output)
        ctx.log(f"自定义命令输出: {value.summary()}")
        return {"out": value}


REGISTRY.register(
    NodeDefinition(
        type="custom_command",
        label="自定义命令",
        category="实验",
        description=(
            "执行用户填写的命令模板。变量：{video} {frames} {audio} {input} "
            "{output} {output_dir} {workspace} {node} {ffmpeg} {ffprobe}。"
            "不经过 shell，管道/重定向请自行调用 bash -lc。"
        ),
        inputs=_INPUTS,
        outputs=(),
        params=(
            ParamDef(
                id="template",
                label="命令模板",
                kind="text",
                default="",
                placeholder='例如：{ffmpeg} -y -i "{video}" -c:v libx264 "{output}"',
            ),
            ParamDef(
                id="output_type",
                label="输出类型",
                kind="choice",
                default="none",
                choices=choice_pairs(
                    [
                        ("无输出（仅副作用）", "none"),
                        ("视频文件", "video"),
                        ("帧序列目录", "frame_sequence"),
                        ("音频文件", "audio"),
                    ]
                ),
            ),
            ParamDef(
                id="output",
                label="输出路径",
                kind="text",
                default="",
                placeholder="相对于工作区，例如 outputs/result.mp4",
            ),
        ),
        executor=CustomCommandExecutor,
        lifetime="temporary",
        color="#7a6a4f",
        port_builder=command_ports,
    )
)
