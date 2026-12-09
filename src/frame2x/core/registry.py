"""Node definitions and the process-wide registry.

A definition describes what a node *is* (ports, parameters, presentation);
an executor referenced by the definition performs the actual work. Editing the
canvas never mutates definitions.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from .data_types import DATA_TYPES
from .i18n import tr

# Port types. Only exact matches are connectable in the first version.
VIDEO = "video"
FRAME_SEQUENCE = "frame_sequence"
AUDIO = "audio"
# Editor-only placeholder for a group endpoint whose type is not determined
# yet. Never appears outside a group definition.
ANY = "any"


@dataclass(frozen=True)
class PortDef:
    id: str
    label: str
    type: str
    optional: bool = False
    section: str = ""

    def __post_init__(self) -> None:
        spec = DATA_TYPES.get(self.type)
        if self.type != ANY and (spec is None or not spec.port_type):
            raise ValueError(tr("未注册的数据类型: {}", self.type))


ChoicePairs = tuple[tuple[str, str], ...]
# Dynamic sources receive the node's current parameters so a choice can
# depend on another one, such as scale and denoise on the selected model.
ChoiceSource = ChoicePairs | Callable[[dict[str, Any] | None], ChoicePairs]


@dataclass(frozen=True)
class ParamDef:
    id: str
    label: str
    kind: str = "text"  # text | path | int | float | choice | multi_choice | bool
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

    def resolved_choices(
        self, parameters: dict[str, Any] | None = None
    ) -> ChoicePairs:
        if callable(self.choices):
            return self.choices(parameters)
        return self.choices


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
    color: str = "#3f6f8f"
    namespace: str = "core"
    version: int = 1
    resources: ResourceSpec = field(default_factory=ResourceSpec)
    validator: NodeValidator | None = None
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

    def input_port(self, port_id: str) -> PortDef | None:
        return next((p for p in self.inputs if p.id == port_id), None)

    def output_port(self, port_id: str) -> PortDef | None:
        return next((p for p in self.outputs if p.id == port_id), None)

    def param(self, param_id: str) -> ParamDef | None:
        return next((p for p in self.params if p.id == param_id), None)

    def validation_errors(
        self, parameters: dict[str, Any], connected_inputs: Iterable[str]
    ) -> list[str]:
        if self.validator is None:
            return []
        return [str(message) for message in self.validator(parameters, frozenset(connected_inputs))]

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
                }
                for param in self.params
            ],
            "sections": list(self.sections),
            "resources": self.resources.to_dict(),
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
    def default_parameters(definition: NodeDefinition) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for param in definition.params:
            value = param.default
            # Dynamic choice sources are resolved by the GUI; keep default
            # parameter creation free of expensive probes (CLI included).
            static_choices = () if callable(param.choices) else param.choices
            if param.kind == "choice" and static_choices:
                allowed = [v for _, v in static_choices]
                if value not in allowed:
                    value = allowed[0]
            values[param.id] = value
        return values

    @classmethod
    def effective_parameters(cls, definition: NodeDefinition, stored: dict[str, Any]) -> dict[str, Any]:
        values = cls.default_parameters(definition)
        for param in definition.params:
            if param.id in stored:
                values[param.id] = stored[param.id]
        return values


REGISTRY = NodeRegistry()
