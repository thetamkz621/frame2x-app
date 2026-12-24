"""Small message catalog for the Qt-free core and node packages.

Core and nodes cannot import Qt, but their status messages, logs and errors are
shown by the GUI. They build messages through tr(), and the GUI installs the
resolved language once at startup. Source strings stay in Chinese; translation
data lives in the separate :mod:`frame2x.i18n` resource package.
"""

from __future__ import annotations

from threading import Lock

from ..i18n import (
    FALLBACK_LANGUAGE,
    SUPPORTED_LANGUAGES,
    core_catalog,
    resolve_locale,
    system_locale_name,
)
from ..i18n_pseudo import PSEUDO_LANGUAGE, pseudo_text

_LANGUAGE = FALLBACK_LANGUAGE
_LANGUAGE_LOCK = Lock()


def set_language(code: str) -> None:
    """Select a canonical message language; invalid values use the fallback."""
    global _LANGUAGE
    if code == "system":
        code = resolve_locale(code, system_locale_name())
    if code in SUPPORTED_LANGUAGES:
        selected = code
    elif code == PSEUDO_LANGUAGE:
        selected = PSEUDO_LANGUAGE
    else:
        selected = FALLBACK_LANGUAGE
    with _LANGUAGE_LOCK:
        _LANGUAGE = selected


def current_language() -> str:
    with _LANGUAGE_LOCK:
        return _LANGUAGE


def tr(text: str, *args, **kwargs) -> str:
    """Translate a source string and apply positional or named formatting."""
    # Snapshot once so one message cannot combine languages if another thread
    # switches while it is being looked up and formatted.
    with _LANGUAGE_LOCK:
        language = _LANGUAGE
    if language == PSEUDO_LANGUAGE:
        template = pseudo_text(text)
    else:
        template = core_catalog(language).get(text, text)
    if args or kwargs:
        return template.format(*args, **kwargs)
    return template
