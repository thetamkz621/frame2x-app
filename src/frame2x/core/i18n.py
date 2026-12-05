"""Small message catalog for the Qt-free core and node packages.

Core and nodes cannot import Qt, but their status messages, logs and errors are
shown by the GUI. They build messages through tr(), and the GUI installs the
resolved language once at startup. The source strings stay in Chinese and the
English table lives in i18n_en.py.
"""

from __future__ import annotations

from .i18n_en import ENGLISH

_LANGUAGE = "zh_CN"


def set_language(code: str) -> None:
    """Select the message language; unknown or system values stay Chinese."""
    global _LANGUAGE
    _LANGUAGE = "en" if code.lower().startswith("en") else "zh_CN"


def current_language() -> str:
    return _LANGUAGE


def tr(text: str, *args, **kwargs) -> str:
    """Translate a source string and apply positional or named formatting."""
    template = ENGLISH.get(text, text) if _LANGUAGE == "en" else text
    if args or kwargs:
        return template.format(*args, **kwargs)
    return template
