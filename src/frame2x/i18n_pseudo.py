"""Deterministic pseudo-localization helpers used by localization tests.

Pseudo text keeps format placeholders intact while stretching each non-empty
line by roughly 35 percent. GUI callers can provide a pixel-width measurement
so the result tracks the active font; Qt-free callers fall back to character
counts.
"""

from __future__ import annotations

import math
from collections.abc import Callable

PSEUDO_LANGUAGE = "pseudo"
PSEUDO_PREFIX = "‹"
PSEUDO_SUFFIX = "›"
PSEUDO_FILLER = "·"
DEFAULT_EXPANSION = 0.35

Measure = Callable[[str], int]


def _has_words(text: str) -> bool:
    return any(char.isalpha() or "\u4e00" <= char <= "\u9fff" for char in text)


def _pseudo_line(line: str, *, expansion: float, measure: Measure) -> str:
    stripped = line.strip()
    if not stripped or not _has_words(stripped):
        return line
    leading_length = len(line) - len(line.lstrip())
    trailing_length = len(line) - len(line.rstrip())
    leading = line[:leading_length]
    trailing = line[len(line) - trailing_length :] if trailing_length else ""
    core = stripped
    original_width = max(1, int(measure(core)))
    target_width = max(original_width + 1, math.ceil(original_width * (1 + expansion)))
    candidate = f"{PSEUDO_PREFIX}{core}{PSEUDO_SUFFIX}"
    filler_count = 0
    max_filler = max(8, len(core) * 3)
    while measure(candidate) < target_width and filler_count < max_filler:
        filler_count += 1
        candidate = f"{PSEUDO_PREFIX}{core}{PSEUDO_FILLER * filler_count}{PSEUDO_SUFFIX}"
    return f"{leading}{candidate}{trailing}"


def pseudo_text(
    text: str,
    *,
    expansion: float = DEFAULT_EXPANSION,
    measure: Measure | None = None,
) -> str:
    """Return a wider pseudo-localized version of *text*.

    Format placeholders are left untouched so the caller can still apply
    ``str.format`` after translation. Newlines and per-line indentation are
    preserved.
    """
    if not text:
        return text
    width = measure or (lambda value: len(value))
    return "\n".join(
        _pseudo_line(line, expansion=expansion, measure=width)
        for line in text.split("\n")
    )
