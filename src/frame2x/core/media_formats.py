"""Image format identifiers and declarative port compatibility rules.

The graph uses these small value objects to describe formats that a node can
produce and formats that an input can consume.  Rules are deliberately pure:
they depend only on a node's current parameters, never on the filesystem.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

IMAGE_FORMAT_IDS = ("png", "jpg", "webp")
IMAGE_FORMATS = frozenset(IMAGE_FORMAT_IDS)
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
_NORMALISED = {"jpeg": "jpg"}


def normalise_format(value: object) -> str:
    """Return a lowercase, dotless format id; ``jpeg`` aliases ``jpg``."""
    text = str(value or "").strip().lower()
    text = text.removeprefix(".")
    if not text:
        raise ValueError("empty format id")
    return _NORMALISED.get(text, text)


def normalise_image_format(value: object) -> str | None:
    """Best-effort image format normalisation for potentially unset values."""
    try:
        return normalise_format(value)
    except ValueError:
        return None


def format_from_path(path: str | Path) -> str | None:
    suffix = Path(path).suffix
    return normalise_image_format(suffix) if suffix else None


def formats_from_paths(paths: Iterable[str | Path]) -> frozenset[str] | None:
    """Collect concrete formats from existing outputs; None means unknown."""
    formats = {
        fmt
        for path in paths
        if (fmt := format_from_path(path)) is not None
    }
    return frozenset(formats) if formats else None


def format_display_name(format_id: str) -> str:
    lowered = format_id.lower()
    if lowered == "png":
        return "PNG"
    if lowered in {"jpg", "jpeg"}:
        return "JPEG"
    if lowered == "webp":
        return "WebP"
    return format_id.upper()


def format_sort_key(format_id: str) -> tuple[int, str]:
    try:
        return IMAGE_FORMAT_IDS.index(format_id.lower()), format_id.lower()
    except ValueError:
        return len(IMAGE_FORMAT_IDS), format_id.lower()


def format_list(formats: Iterable[str]) -> str:
    ordered = sorted(set(formats), key=format_sort_key)
    return " / ".join(format_display_name(item) for item in ordered) or "—"


@dataclass(frozen=True)
class FormatRule:
    """A known format set or a symbolic reference to another input port.

    On an input port ``formats`` lists accepted formats.  On an output port it
    lists possible produced formats.  ``follows`` is only meaningful on an
    output and means "these are the formats supplied to the named input".
    ``None`` means the direction has no usable static information.
    """

    formats: frozenset[str] | None = None
    follows: str = ""

    def __post_init__(self) -> None:
        if self.formats is not None:
            object.__setattr__(
                self,
                "formats",
                frozenset(normalise_format(item) for item in self.formats),
            )
        if self.formats is not None and self.follows:
            raise ValueError("a format rule cannot be both known and forwarded")

    @classmethod
    def known(cls, formats: Iterable[str]) -> FormatRule:
        return cls(formats=frozenset(format(item) for item in formats))

    @classmethod
    def follow(cls, input_port: str) -> FormatRule:
        return cls(follows=input_port)


FormatRuleSource = (
    FormatRule
    | Callable[[dict[str, Any]], FormatRule]
    | None
)


@dataclass(frozen=True)
class ImageFormatParameter:
    """Resolve a concrete image format from a choice parameter."""

    parameter_id: str
    default: str = "png"

    def __call__(self, parameters: dict[str, Any]) -> FormatRule:
        value = parameters.get(self.parameter_id, self.default)
        fmt = normalise_image_format(value)
        return FormatRule(follows="") if fmt is None else FormatRule.known((fmt,))


def resolve_format_rule(
    source: FormatRuleSource,
    parameters: dict[str, Any] | None = None,
) -> FormatRule:
    """Resolve a port declaration without leaking malformed callbacks."""
    if source is None:
        return FormatRule()
    if isinstance(source, FormatRule):
        return source
    if callable(source):
        result = source(dict(parameters or {}))
        return result if isinstance(result, FormatRule) else FormatRule()
    return FormatRule()

