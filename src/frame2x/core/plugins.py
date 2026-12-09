"""Declarative external node manifests.

Plugins are JSON data, not imported Python modules. A manifest declares ports,
parameters, command lines and output wrapping; the host supplies execution,
cache and UI integration. This is intentionally a small, explicit trust model.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import tools
from ..nodes.common import as_str
from ..nodes.template import TemplateError, render_commands
from .data import AudioData, VideoData, scan_frames
from .data_types import DATA_TYPES
from .executor import ExecutionError, NodeExecutor, run_process
from .i18n import tr
from .migrations import MigrationError, migrate, register_format
from .registry import (
    REGISTRY,
    NodeDefinition,
    NodeRegistry,
    ParamDef,
    PortDef,
    choice_pairs,
)

PLUGIN_FORMAT = "frame2x.plugin"
PLUGIN_VERSION = 1
_NODE_ID = re.compile(r"^[a-z][a-z0-9_-]*$")
_PARAM_KINDS = {"text", "path", "int", "float", "choice", "bool"}
register_format(PLUGIN_FORMAT, PLUGIN_VERSION, {}, "节点插件")


class PluginError(ValueError):
    """A plugin manifest is invalid."""


@dataclass(frozen=True)
class DeclarativeNodeConfig:
    plugin_id: str
    node_id: str
    command: str
    output_paths: dict[str, str]
    output_types: dict[str, str]
    tools: tuple[str, ...]
    cacheable: bool = False


class DeclarativeCommandExecutor(NodeExecutor):
    config: DeclarativeNodeConfig

    def run(self, node, parameters: dict, inputs: dict, ctx) -> dict:
        config = type(self).config
        values = {
            "python": sys.executable,
            "work_dir": str(ctx.work_dir),
            "workspace": str(ctx.workspace),
            "node": str(ctx.work_dir),
        }
        for key in config.tools:
            binary = tools.binary_path(key)
            if binary is None:
                raise ExecutionError(tr("插件依赖的外部工具不可用: {}", key))
            values[key] = str(binary)
        for key, value in parameters.items():
            values[key] = str(value)
        for port, value in inputs.items():
            spec = DATA_TYPES.for_value(value)
            path = spec.path_of(value) if spec is not None else None
            if path is not None:
                values[port] = str(path)

        outputs: dict[str, Path] = {}
        for index, (port, raw_path) in enumerate(config.output_paths.items()):
            target = ctx.resolve(raw_path)
            outputs[port] = target
            values[f"output_{port}"] = str(target)
            if index == 0:
                values["output"] = str(target)

        try:
            commands = render_commands(config.command, values)
        except TemplateError as exc:
            raise ExecutionError(str(exc)) from exc

        ctx.progress(0.0)
        for command in commands:
            ctx.log(tr("执行插件命令: {}").format(" ".join(command)))
            result = run_process(command, ctx)
            if result.returncode != 0:
                raise ExecutionError(
                    tr(
                        "插件命令失败（退出码 {}）\n{}",
                        result.returncode,
                        result.tail,
                    )
                )

        wrapped: dict[str, Any] = {}
        for port, target in outputs.items():
            output_type = config.output_types[port]
            if not target.exists():
                raise ExecutionError(tr("插件输出不存在: {}", target))
            if output_type == "video":
                wrapped[port] = VideoData.from_path(target)
            elif output_type == "audio":
                wrapped[port] = AudioData.from_path(target)
            elif output_type == "frame_sequence":
                fps = self._output_fps(parameters, inputs)
                wrapped[port] = scan_frames(target, fps)
            else:
                raise ExecutionError(tr("未知的插件输出类型: {}", output_type))
        ctx.progress(1.0)
        return wrapped

    @staticmethod
    def _output_fps(parameters: dict, inputs: dict) -> float:
        try:
            value = float(parameters.get("fps", 0.0) or 0.0)
        except (TypeError, ValueError):
            value = 0.0
        if value > 0:
            return value
        for item in inputs.values():
            fps = getattr(item, "fps", 0.0)
            if fps:
                return float(fps)
        return 24.0


@dataclass
class PluginLoadReport:
    loaded: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _port(raw: Any, *, optional: bool = False) -> PortDef:
    if not isinstance(raw, dict):
        raise PluginError(tr("插件端口必须是对象"))
    port_type = as_str(raw.get("type"))
    if DATA_TYPES.get(port_type) is None:
        raise PluginError(tr("未注册的数据类型: {}", port_type))
    return PortDef(
        id=as_str(raw.get("id")),
        label=as_str(raw.get("label") or raw.get("id")),
        type=port_type,
        optional=bool(raw.get("optional", optional)),
        section=as_str(raw.get("section")),
    )


def _param(raw: Any) -> ParamDef:
    if not isinstance(raw, dict):
        raise PluginError(tr("插件参数必须是对象"))
    kind = as_str(raw.get("kind"), "text")
    if kind not in _PARAM_KINDS:
        raise PluginError(tr("未知的插件参数类型: {}", kind))
    choices: tuple[tuple[str, str], ...] = ()
    if kind == "choice":
        choices = choice_pairs(raw.get("choices") or ())
    return ParamDef(
        id=as_str(raw.get("id")),
        label=as_str(raw.get("label") or raw.get("id")),
        kind=kind,
        default=raw.get("default", ""),
        choices=choices,
        minimum=raw.get("minimum"),
        maximum=raw.get("maximum"),
        step=raw.get("step"),
        placeholder=as_str(raw.get("placeholder")),
        path_mode=as_str(raw.get("path_mode"), "open_file"),
        file_filter=as_str(raw.get("file_filter")),
        help=as_str(raw.get("help")),
        section=as_str(raw.get("section")),
        multiline=bool(raw.get("multiline", False)),
        affects_cache=bool(raw.get("affects_cache", True)),
    )


def _definition(
    plugin_id: str, raw: Any, *, plugin_version: str = ""
) -> NodeDefinition:
    if not isinstance(raw, dict):
        raise PluginError(tr("插件节点必须是对象"))
    node_id = as_str(raw.get("id"))
    if not _NODE_ID.match(node_id):
        raise PluginError(tr("插件节点 ID 无效: {}", node_id))
    inputs = tuple(_port(item) for item in raw.get("inputs") or ())
    output_rows = tuple(raw.get("outputs") or ())
    outputs = tuple(_port(item) for item in output_rows)
    params = tuple(_param(item) for item in raw.get("parameters") or ())
    for collection, label in ((inputs, "输入"), (outputs, "输出"), (params, "参数")):
        ids = [item.id for item in collection]
        if any(not item for item in ids) or len(set(ids)) != len(ids):
            raise PluginError(tr("插件{} ID 为空或重复", label))
    output_paths: dict[str, str] = {}
    output_types: dict[str, str] = {}
    for row, port in zip(output_rows, outputs):
        raw_path = as_str((row or {}).get("path"))
        if not raw_path:
            raise PluginError(tr("插件输出 {} 缺少 path", port.id))
        output_paths[port.id] = raw_path
        output_types[port.id] = port.type
    command = as_str(raw.get("command")).strip()
    if not command:
        raise PluginError(tr("插件节点 {} 缺少 command", node_id))
    tools_value = tuple(as_str(item) for item in raw.get("tools") or () if as_str(item))
    config = DeclarativeNodeConfig(
        plugin_id=plugin_id,
        node_id=node_id,
        command=command,
        output_paths=output_paths,
        output_types=output_types,
        tools=tools_value,
        cacheable=bool(raw.get("cacheable", False)),
    )
    executor = type(
        f"PluginExecutor_{plugin_id}_{node_id}",
        (DeclarativeCommandExecutor,),
        {"config": config},
    )
    sections: list[str] = []
    for param in params:
        if param.section and param.section not in sections:
            sections.append(param.section)
    description = as_str(raw.get("description"))
    if plugin_version:
        description = f"{description} · plugin {plugin_version}".strip(" ·")
    return NodeDefinition(
        type=f"{plugin_id}.{node_id}",
        label=as_str(raw.get("label") or node_id),
        category=as_str(raw.get("category"), "插件"),
        description=description,
        inputs=inputs,
        outputs=outputs,
        params=params,
        sections=tuple(sections),
        executor=executor,
        lifetime=as_str(raw.get("lifetime"), "temporary"),
        color=as_str(raw.get("color"), "#5d6f8f"),
        namespace=plugin_id,
        version=max(1, int(raw.get("version", 1) or 1)),
        tools=tools_value,
        cacheable_when=lambda _params, enabled=config.cacheable: enabled,
    )


def load_plugin_file(
    path: str | Path,
    registry: NodeRegistry = REGISTRY,
    report: PluginLoadReport | None = None,
) -> PluginLoadReport:
    report = report or PluginLoadReport()
    source = Path(path).expanduser().resolve()
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
        payload = migrate(payload, PLUGIN_FORMAT)
    except (OSError, ValueError, MigrationError) as exc:
        report.errors.append(f"{source}: {exc}")
        return report
    plugin_id = as_str(payload.get("id"))
    if not _NODE_ID.match(plugin_id):
        report.errors.append(f"{source}: {tr('插件 ID 无效: {}', plugin_id)}")
        return report
    plugin_version = as_str(payload.get("plugin_version"))
    for raw in payload.get("nodes") or ():
        try:
            definition = _definition(plugin_id, raw, plugin_version=plugin_version)
        except (PluginError, TypeError, ValueError, KeyError) as exc:
            report.errors.append(f"{source}: {exc}")
            continue
        existing = registry.get(definition.type, definition.version)
        if existing is not None:
            report.skipped.append(f"{definition.type} v{definition.version}")
            continue
        registry.register(definition)
        report.loaded.append(f"{definition.type} v{definition.version}")
    return report


def load_plugin_directory(
    directory: str | Path,
    registry: NodeRegistry = REGISTRY,
    report: PluginLoadReport | None = None,
) -> PluginLoadReport:
    report = report or PluginLoadReport()
    root = Path(directory).expanduser().resolve()
    if not root.is_dir():
        report.errors.append(f"{root}: {tr('插件目录不存在')}")
        return report
    for path in sorted(root.glob("*.json")):
        load_plugin_file(path, registry, report)
    return report


def configured_plugin_paths() -> list[Path]:
    raw = os.environ.get("FRAME2X_NODE_PLUGINS", "")
    return [Path(item).expanduser() for item in raw.split(os.pathsep) if item.strip()]


def load_configured_plugins(
    registry: NodeRegistry = REGISTRY,
) -> PluginLoadReport:
    report = PluginLoadReport()
    for path in configured_plugin_paths():
        if path.is_dir():
            load_plugin_directory(path, registry, report)
        elif path.is_file():
            load_plugin_file(path, registry, report)
        else:
            report.errors.append(f"{path}: {tr('插件路径不存在')}")
    return report
