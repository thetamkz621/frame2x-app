"""Pure matching and ranking for the node search popup."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class NodeSearchEntry:
    """One addable node using text from the current interface language."""

    type_id: str
    name: str
    category: str
    description: str


def normalize_search_text(value: object) -> str:
    """Normalize width, case, and whitespace without locale dependencies."""
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return " ".join(text.split())


def _field_rank(query: str, tokens: tuple[str, ...], field: str) -> int | None:
    if not field:
        return None
    if field == query:
        return 0
    if field.startswith(query):
        return 1
    if query in field:
        return 2
    if all(token in field for token in tokens):
        return 2
    return None


def _entry_rank(
    entry: NodeSearchEntry,
    query: str,
    tokens: tuple[str, ...],
) -> int | None:
    name = normalize_search_text(entry.name)
    category = normalize_search_text(entry.category)
    description = normalize_search_text(entry.description)

    if name == query:
        return 0
    if name.startswith(query):
        return 1
    if query in name or (name and all(token in name for token in tokens)):
        return 2
    if (
        category == query
        or category.startswith(query)
        or query in category
        or (category and all(token in category for token in tokens))
    ):
        return 3
    if query in description or (
        description and all(token in description for token in tokens)
    ):
        return 4
    combined = f"{name} {category} {description}"
    if all(token in combined for token in tokens):
        return 5
    return None


def search_nodes(
    entries: Iterable[NodeSearchEntry],
    query: str,
) -> list[NodeSearchEntry]:
    """Return matching nodes ordered by relevance then original order."""
    ordered = list(entries)
    normalized = normalize_search_text(query)
    if not normalized:
        return ordered
    tokens = tuple(normalized.split())
    ranked: list[tuple[int, int, NodeSearchEntry]] = []
    for index, entry in enumerate(ordered):
        rank = _entry_rank(entry, normalized, tokens)
        if rank is not None:
            ranked.append((rank, index, entry))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [entry for _rank, _index, entry in ranked]
