"""Small message catalog for the Qt-free core and node packages.

Core and nodes cannot import Qt, but their status messages, logs and errors are
shown by the GUI. They build messages through tr(), and the GUI installs the
resolved language once at startup. The source strings stay in Chinese and the
English table lives in i18n_en.py.
"""

from __future__ import annotations

from ..i18n_pseudo import PSEUDO_LANGUAGE, pseudo_text
from .i18n_en import ENGLISH

_LANGUAGE = "zh_CN"


def set_language(code: str) -> None:
    """Select the message language; unknown or system values stay Chinese."""
    global _LANGUAGE
    lowered = code.lower()
    if lowered.startswith("en"):
        _LANGUAGE = "en"
    elif lowered.startswith(PSEUDO_LANGUAGE):
        _LANGUAGE = PSEUDO_LANGUAGE
    else:
        _LANGUAGE = "zh_CN"


def current_language() -> str:
    return _LANGUAGE


def tr(text: str, *args, **kwargs) -> str:
    """Translate a source string and apply positional or named formatting."""
    if _LANGUAGE == "en":
        template = ENGLISH.get(text, text)
    elif _LANGUAGE == PSEUDO_LANGUAGE:
        template = pseudo_text(text)
    else:
        template = text
    if args or kwargs:
        return template.format(*args, **kwargs)
    return template
