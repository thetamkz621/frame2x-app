"""Node definitions and the process-wide registry.

A definition describes what a node *is* (ports, parameters, presentation);
an executor referenced by the definition performs the actual work. Editing the
canvas never mutates definitions.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .data_types import DATA_TYPES
from .i18n import tr
from .media_formats import FormatRuleSource

# Port types. Only exact matches are connectable in the first version.
VIDEO = "video"
FRAME_SEQUENCE = "frame_sequence"
IMAGE_SET = "image_set"
AUDIO = "audio"
# Editor-only placeholder for a group endpoint whose type is not determined
# yet. Never appears outside a group definition.
ANY = "any"

# Presentation colors are deliberately category-based. Definitions may still
# provide an explicit valid #RRGGBB value when a visual distinction is useful.
CATEGORY_COLORS: dict[str, str] = {
    "输入 / 输出": "#4d6a8f",
    "帧序列": "#5b7f57",
    "插帧": "#8a5f3f",
    "超分": "#76548f",
    "节点组": "#6f5f8f",
    "历史产物": "#68528f",
    "缺失": "#a33f3f",
    "插件": "#5d6f8f",
    # Categories translated by the Qt-free i18n layer can reach NodeDefinition
    # before the GUI translates them for display.
    "Input / output": "#4d6a8f",
    "Frame sequence": "#5b7f57",
    "Interpolation": "#8a5f3f",
    "Upscaling": "#76548f",
    "Node group": "#6f5f8f",
    "History artifact": "#68528f",
    "Missing": "#a33f3f",
    "Plugin": "#5d6f8f",
}
DEFAULT_NODE_COLOR = "#3f6f8f"
_NODE_COLOR_PATTERN = re.compile(r"^#[0-9a-fA-F]{6}$")


def category_color(category: str) -> str:
    """Return the default node color for a category."""
    return CATEGORY_COLORS.get(category, DEFAULT_NODE_COLOR)


def resolve_node_color(category: str, color: object) -> str:
    """Return a valid explicit color or the category fallback."""
    if isinstance(color, str):
        candidate = color.strip()
        if _NODE_COLOR_PATTERN.fullmatch(candidate):
            return candidate
    return category_color(category)


@dataclass(frozen=True)
class PortDef:
    id: str
    label: str
    type: str
    optional: bool = False
    section: str = ""
    formats: FormatRuleSource = None

    def __post_init__(self) -> None:
        spec = DATA_TYPES.get(self.type)
        if self.type != ANY and (spec is None or not spec.port_type):
            raise ValueError(tr("未注册的数据类型: {}", self.type))


ChoicePairs = tuple[tuple[str, str], ...]
# Dynamic sources receive the node's current parameters so a choice can
# depend on another one, such as scale and denoise on the selected model.
ChoiceSource = ChoicePairs | Callable[[dict[str, Any] | None], ChoicePairs]
ParamValidator = Callable[[Any, dict[str, Any]], str | None]
ParamVisibility = Callable[[dict[str, Any]], bool]
ParamLabelSource = Callable[[dict[str, Any]], str]
ParamNumberSource = Callable[[dict[str, Any]], float]
ParamDefaultSource = Callable[[dict[str, Any]], Any]


@dataclass(frozen=True)
class ParamDef:
    id: str
    label: str
    # text | path | path_list | int | float | choice | multi_choice | bool
    kind: str = "text"
    default: Any = ""
    # A callable defers expensive probing (for example Vulkan device
    # enumeration) until a GUI actually builds the combo box.
    choices: ChoiceSource = ()
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    placeholder: str = ""
    path_mode: str = "open_file"  # open_file | save_file | directory
    file_filter: str = ""
    help: str = ""
    section: str = ""
    # Regex for a single-line text editor; keeps invalid tuning values out of
    # the field while still allowing an intentionally empty value.
    pattern: str = ""
    # Render text parameters with a multi-line editor (command templates).
    multiline: bool = False
    # Tuning-only parameters such as thread counts do not change the output,
    # so they stay out of the cache fingerprint.
    affects_cache: bool = True
    # Ids of parameters this choice depends on; the GUI refreshes the options
    # and drops values that the new dependency no longer allows.
    depends_on: tuple[str, ...] = ()
    # Values that exclude every other value in a multi_choice editor, such as
    # "auto" and "cpu" for the GPU selector.
    exclusive_values: tuple[str, ...] = ()
    # Id of a bool parameter that switches this editor between single
    # selection and the multi-select list (the GPU selector uses this).
    toggle_param: str = ""
    # A non-empty value is required before the node can run.
    required: bool = False
    # Optional node-specific check returning a translated error message.
    validator: ParamValidator | None = None
    # Dynamic presentation metadata. These callbacks affect only how the
    # parameter is edited; executors must still coerce persisted values.
    visible_when: ParamVisibility | None = None
    label_source: ParamLabelSource | None = None
    minimum_source: ParamNumberSource | None = None
    maximum_source: ParamNumberSource | None = None
    default_source: ParamDefaultSource | None = None
    # User-visible persistent output written by this parameter in a batch job.
    batch_output: str = ""  # "" | file | directory

    def is_visible(self, parameters: dict[str, Any] | None = None) -> bool:
        if self.visible_when is None:
            return True
        return bool(self.visible_when(parameters or {}))

    def resolved_label(self, parameters: dict[str, Any] | None = None) -> str:
        if self.label_source is None:
            return self.label
        return self.label_source(parameters or {})

    def resolved_minimum(self, parameters: dict[str, Any] | None = None) -> float | None:
        if self.minimum_source is None:
            return self.minimum
        return self.minimum_source(parameters or {})

    def resolved_maximum(self, parameters: dict[str, Any] | None = None) -> float | None:
        if self.maximum_source is None:
            return self.maximum
        return self.maximum_source(parameters or {})

    def resolved_default(self, parameters: dict[str, Any] | None = None) -> Any:
        if self.default_source is None:
            return self.default
        return self.default_source(parameters or {})

    def resolved_choices(
        self, parameters: dict[str, Any] | None = None
    ) -> ChoicePairs:
        if callable(self.choices):
            return self.choices(parameters)
        return self.choices

    def validation_errors(
        self, value: Any, parameters: dict[str, Any]
    ) -> list[str]:
        errors: list[str] = []
        text = "" if value is None else str(value)
        label = tr(self.label)
        if self.kind == "path_list":
            paths = value if isinstance(value, (list, tuple)) else ()
            if self.required and not paths:
                errors.append(tr("参数「{}」不能为空", label))
            if any(not str(path).strip() for path in paths):
                errors.append(tr("参数「{}」包含空路径", label))
            return errors
        if self.required and not text.strip():
            errors.append(tr("参数「{}」不能为空", label))
        if self.kind in {"int", "float"} and text.strip():
            try:
                number = int(text) if self.kind == "int" else float(text)
            except (TypeError, ValueError):
                errors.append(tr("参数「{}」不是有效数字: {}", label, text))
            else:
                if self.minimum is not None and number < self.minimum:
                    errors.append(
                        tr("参数「{}」不能小于 {}", label, self.minimum)
                    )
                if self.maximum is not None and number > self.maximum:
                    errors.append(
                        tr("参数「{}」不能大于 {}", label, self.maximum)
                    )
        if self.kind == "choice" and text and not callable(self.choices):
            allowed = [choice for _choice_label, choice in self.choices]
            if allowed and text not in allowed:
                errors.append(tr("参数「{}」的值无效: {}", label, text))
        if self.pattern and text:
            try:
                matches = re.fullmatch(self.pattern, text) is not None
            except re.error:
                matches = True
            if not matches:
                errors.append(tr("参数「{}」的格式无效: {}", label, text))
        if self.validator is not None:
            message = self.validator(value, parameters)
            if message:
                errors.append(str(message))
        return errors


@dataclass(frozen=True)
class ResourceSpec:
    """Scheduling requirements declared by a node definition."""

    cpu_slots: int = 1
    gpu_slots: int = 0
    io_weight: int = 1
    exclusive: bool = False
    supports_chunking: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "cpu_slots": self.cpu_slots,
            "gpu_slots": self.gpu_slots,
            "io_weight": self.io_weight,
            "exclusive": self.exclusive,
            "supports_chunking": self.supports_chunking,
        }


NodeValidator = Callable[[dict[str, Any], frozenset[str]], Iterable[str]]


@dataclass(frozen=True)
class InputConstraint:
    """Declarative relationship between a node's input ports."""

    ports: tuple[str, ...]
    mode: str = "at_least_one"  # at_least_one | exactly_one | all_or_none
    message: str = ""

    def __post_init__(self) -> None:
        if not self.ports:
            raise ValueError(tr("输入约束必须包含至少一个端口"))
        if self.mode not in {"at_least_one", "exactly_one", "all_or_none"}:
            raise ValueError(tr("未知的输入约束类型: {}", self.mode))

    def errors(self, connected_inputs: frozenset[str]) -> list[str]:
        present = [port for port in self.ports if port in connected_inputs]
        valid = {
            "at_least_one": bool(present),
            "exactly_one": len(present) == 1,
            "all_or_none": len(present) in {0, len(self.ports)},
        }[self.mode]
        if valid:
            return []
        if self.message:
            return [tr(self.message)]
        names = " / ".join(self.ports)
        if self.mode == "at_least_one":
            return [tr("至少需要连接一个输入: {}", names)]
        if self.mode == "exactly_one":
            return [tr("只能连接一个输入: {}", names)]
        return [tr("这些输入必须全部连接或全部留空: {}", names)]


@dataclass(frozen=True)
class NodeInterface:
    """One selectable port/parameter interface of a node definition."""

    id: str
    label: str
    inputs: tuple[PortDef, ...] = ()
    outputs: tuple[PortDef, ...] = ()
    params: tuple[ParamDef, ...] = ()
    sections: tuple[str, ...] = ()
    validator: NodeValidator | None = None
    input_constraints: tuple[InputConstraint, ...] = ()
    # A path-list parameter whose items become separate batch jobs.
    batch_source_param: str = ""


@dataclass(frozen=True)
class NodeDefinition:
    type: str
    label: str
    category: str = "通用"
    description: str = ""
    inputs: tuple[PortDef, ...] = ()
    outputs: tuple[PortDef, ...] = ()
    params: tuple[ParamDef, ...] = ()
    sections: tuple[str, ...] = ()
    executor: type | None = None
    lifetime: str = "temporary"  # temporary | persistent | manual
    color: str | None = None
    namespace: str = "core"
    version: int = 1
    resources: ResourceSpec = field(default_factory=ResourceSpec)
    validator: NodeValidator | None = None
    input_constraints: tuple[InputConstraint, ...] = ()
    interfaces: tuple[NodeInterface, ...] = ()
    default_interface: str = ""
    missing: bool = False
    # External binaries whose version affects the output; used by the cache
    # fingerprint so replacing a tool invalidates cached results.
    tools: tuple[str, ...] = ()
    # A node may opt out of the output cache for some parameter combinations
    # (for example hand-written command templates that call unknown tools).
    cacheable_when: Callable[[dict[str, Any]], bool] | None = None
    # Builds the starter command template when a node switches to template
    # mode. Receives the parameter values and the set of connected input ports.
    template_builder: Callable[[dict[str, Any], set[str]], str] | None = None
    # Parameter ids that stay editable while template mode is active.
    template_active_params: tuple[str, ...] = ()
    # Source nodes use this to include external file trees in their cache key.
    cache_signature: Callable[[dict[str, Any], Path], Any] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "color",
            resolve_node_color(self.category, self.color),
        )

    def interface(self, interface_id: str | None = None) -> NodeInterface:
        if not self.interfaces:
            return NodeInterface(
                id="",
                label=self.label,
                inputs=self.inputs,
                outputs=self.outputs,
                params=self.params,
                sections=self.sections,
                validator=self.validator,
                input_constraints=self.input_constraints,
            )
        by_id = {interface.id: interface for interface in self.interfaces}
        selected = interface_id or self.default_interface
        if selected in by_id:
            return by_id[selected]
        if self.default_interface in by_id:
            return by_id[self.default_interface]
        return self.interfaces[0]

    def params_for(self, interface_id: str | None = None) -> tuple[ParamDef, ...]:
        interface = self.interface(interface_id)
        if not self.interfaces or not interface.params:
            return self.params
        seen = {param.id for param in self.params}
        return tuple(self.params) + tuple(
            param for param in interface.params if param.id not in seen
        )

    def sections_for(self, interface_id: str | None = None) -> tuple[str, ...]:
        interface = self.interface(interface_id)
        return interface.sections or self.sections or ("main",)

    def input_port(
        self, port_id: str, interface_id: str | None = None
    ) -> PortDef | None:
        return next(
            (port for port in self.interface(interface_id).inputs if port.id == port_id),
            None,
        )

    def output_port(
        self, port_id: str, interface_id: str | None = None
    ) -> PortDef | None:
        return next(
            (port for port in self.interface(interface_id).outputs if port.id == port_id),
            None,
        )

    def param(
        self, param_id: str, interface_id: str | None = None
    ) -> ParamDef | None:
        return next(
            (param for param in self.params_for(interface_id) if param.id == param_id),
            None,
        )

    def parameter_errors(
        self, parameters: dict[str, Any], interface_id: str | None = None
    ) -> list[str]:
        errors: list[str] = []
        for param in self.params_for(interface_id):
            value = parameters.get(param.id, param.default)
            errors.extend(param.validation_errors(value, parameters))
        return errors

    def input_errors(
        self,
        connected_inputs: Iterable[str],
        interface_id: str | None = None,
    ) -> list[str]:
        interface = self.interface(interface_id)
        constraints = interface.input_constraints or self.input_constraints
        connected = frozenset(connected_inputs)
        errors: list[str] = []
        for constraint in constraints:
            errors.extend(constraint.errors(connected))
        return errors

    def validation_errors(
        self,
        parameters: dict[str, Any],
        connected_inputs: Iterable[str],
        interface_id: str | None = None,
    ) -> list[str]:
        connected = frozenset(connected_inputs)
        errors = self.parameter_errors(parameters, interface_id)
        errors.extend(self.input_errors(connected, interface_id))
        validator = self.interface(interface_id).validator or self.validator
        if validator is not None:
            errors.extend(str(message) for message in validator(parameters, connected))
        return errors

    def interface_digest(self) -> str:
        """Stable digest of the public interface and execution semantics."""
        payload = {
            "namespace": self.namespace,
            "type": self.type,
            "version": int(self.version),
            "inputs": [
                {
                    "id": port.id,
                    "type": port.type,
                    "optional": port.optional,
                    "section": port.section,
                }
                for port in self.inputs
            ],
            "outputs": [
                {
                    "id": port.id,
                    "type": port.type,
                    "section": port.section,
                }
                for port in self.outputs
            ],
            "params": [
                {
                    "id": param.id,
                    "kind": param.kind,
                    "default": param.default,
                    "affects_cache": param.affects_cache,
                    "depends_on": list(param.depends_on),
                    "required": param.required,
                    "minimum": param.minimum,
                    "maximum": param.maximum,
                    "pattern": param.pattern,
                    "batch_output": param.batch_output,
                }
                for param in self.params
            ],
            "sections": list(self.sections),
            "interfaces": [
                {
                    "id": interface.id,
                    "label": interface.label,
                    "inputs": [
                        {
                            "id": port.id,
                            "type": port.type,
                            "optional": port.optional,
                            "section": port.section,
                        }
                        for port in interface.inputs
                    ],
                    "outputs": [
                        {
                            "id": port.id,
                            "type": port.type,
                            "section": port.section,
                        }
                        for port in interface.outputs
                    ],
                    "params": [param.id for param in interface.params],
                    "sections": list(interface.sections),
                    "batch_source_param": interface.batch_source_param,
                    "input_constraints": [
                        {"ports": list(item.ports), "mode": item.mode}
                        for item in interface.input_constraints
                    ],
                }
                for interface in self.interfaces
            ],
            "default_interface": self.default_interface,
            "resources": self.resources.to_dict(),
            "input_constraints": [
                {"ports": list(item.ports), "mode": item.mode}
                for item in self.input_constraints
            ],
        }
        encoded = json.dumps(
            payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
        )
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]


def choice_pairs(items: Iterable[Any]) -> tuple[tuple[str, str], ...]:
    """Build (label, value) pairs from plain values or pairs."""
    pairs: list[tuple[str, str]] = []
    for item in items:
        if isinstance(item, (tuple, list)) and len(item) == 2:
            pairs.append((str(item[0]), str(item[1])))
        else:
            pairs.append((str(item), str(item)))
    return tuple(pairs)


class NodeRegistry:
    def __init__(self) -> None:
        self._definitions: dict[str, NodeDefinition] = {}
        self._versions: dict[tuple[str, int], NodeDefinition] = {}

    def register(self, definition: NodeDefinition) -> NodeDefinition:
        key = (definition.type, int(definition.version))
        if key in self._versions:
            raise ValueError(
                tr(
                    "节点类型重复注册: {} v{}",
                    definition.type,
                    definition.version,
                )
            )
        self._versions[key] = definition
        current = self._definitions.get(definition.type)
        if current is None or int(definition.version) >= int(current.version):
            self._definitions[definition.type] = definition
        return definition

    def get(
        self, node_type: str, definition_version: int | None = None
    ) -> NodeDefinition | None:
        if definition_version is None:
            return self._definitions.get(node_type)
        try:
            version = int(definition_version)
        except (TypeError, ValueError):
            return None
        return self._versions.get((node_type, version))

    def require(
        self, node_type: str, definition_version: int | None = None
    ) -> NodeDefinition:
        definition = self.get(node_type, definition_version)
        if definition is None:
            if definition_version is None:
                raise KeyError(tr("未知的节点类型: {}", node_type))
            raise KeyError(
                tr(
                    "未知的节点类型或版本: {} v{}",
                    node_type,
                    definition_version,
                )
            )
        return definition

    def missing_definition(
        self, node_type: str, definition_version: int | None = None
    ) -> NodeDefinition:
        return NodeDefinition(
            type=node_type,
            label=tr("缺失节点: {}", node_type),
            category=tr("缺失"),
            description=tr("节点类型或版本不可用: {} v{}", node_type, definition_version or 1),
            color=CATEGORY_COLORS["缺失"],
            version=max(1, int(definition_version or 1)),
            missing=True,
        )

    def versions(self, node_type: str) -> tuple[int, ...]:
        return tuple(
            sorted(
                version
                for (registered_type, version) in self._versions
                if registered_type == node_type
            )
        )

    def all(self) -> list[NodeDefinition]:
        return sorted(self._definitions.values(), key=lambda d: (d.category, d.label))

    def by_category(self) -> dict[str, list[NodeDefinition]]:
        grouped: dict[str, list[NodeDefinition]] = {}
        for definition in self.all():
            grouped.setdefault(definition.category, []).append(definition)
        return grouped

    @staticmethod
    def default_parameters(
        definition: NodeDefinition, interface_id: str | None = None
    ) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for param in definition.params_for(interface_id):
            value = param.default
            # Dynamic choice sources are resolved by the GUI; keep default
            # parameter creation free of expensive probes (CLI included).
            static_choices = () if callable(param.choices) else param.choices
            if param.kind == "choice" and static_choices:
                allowed = [v for _, v in static_choices]
                if value not in allowed:
                    value = allowed[0]
            elif param.kind == "path_list":
                value = (
                    tuple(str(item) for item in value)
                    if isinstance(value, (list, tuple))
                    else ()
                )
            values[param.id] = value
        return values

    @classmethod
    def effective_parameters(
        cls,
        definition: NodeDefinition,
        stored: dict[str, Any],
        interface_id: str | None = None,
    ) -> dict[str, Any]:
        values = cls.default_parameters(definition, interface_id)
        for param in definition.params_for(interface_id):
            if param.id in stored:
                values[param.id] = stored[param.id]
        return values

    @classmethod
    def current_parameters(cls, definition: NodeDefinition, node) -> dict[str, Any]:
        interface_id = definition.interface(node.variant).id
        stored = node.variant_parameters.get(interface_id, node.parameters)
        return cls.effective_parameters(definition, stored, node.variant)


REGISTRY = NodeRegistry()
