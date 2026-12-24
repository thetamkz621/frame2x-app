"""Documented locales and shipped translation resources.

This package contains translation data only. Runtime translation code remains
in :mod:`frame2x.core.i18n` and :mod:`frame2x.gui.translations` so the core
message catalog can still be used without Qt.
"""

from __future__ import annotations

from pathlib import Path

from .en_US.core import MESSAGES as _EN_US_MESSAGES

SOURCE_LANGUAGE = "zh_CN"
TRANSLATED_LANGUAGES = ("en_US",)
SUPPORTED_LANGUAGES = (SOURCE_LANGUAGE, *TRANSLATED_LANGUAGES)
CORE_CATALOGS: dict[str, dict[str, str]] = {
    "en_US": _EN_US_MESSAGES,
}
LANGUAGE_LABELS = {
    SOURCE_LANGUAGE: "简体中文",
    "en_US": "English",
}

RESOURCE_DIR = Path(__file__).resolve().parent


def core_catalog(language: str) -> dict[str, str]:
    """Return the Qt-free message table for *language*, if it has one."""
    return CORE_CATALOGS.get(language, {})


def translation_source_path(language: str, root: Path = RESOURCE_DIR) -> Path:
    """Return the canonical Qt translation source for a translated locale."""
    return root / language / "gui.ts"


def translation_binary_path(language: str, root: Path = RESOURCE_DIR) -> Path:
    """Return the packaged compiled translation for a translated locale."""
    return root / language / "gui.qm"


def match_system_locale(locale_name: str) -> str:
    """Map a host locale to a supported locale, preferring an exact match."""
    normalized = locale_name.strip().replace("-", "_")
    if not normalized:
        return SOURCE_LANGUAGE
    exact = {code.casefold(): code for code in SUPPORTED_LANGUAGES}.get(
        normalized.casefold()
    )
    if exact is not None:
        return exact
    language = normalized.split("_", 1)[0].casefold()
    for code in SUPPORTED_LANGUAGES:
        if code.split("_", 1)[0].casefold() == language:
            return code
    return SOURCE_LANGUAGE


def resolve_locale(setting: str, system_locale: str) -> str:
    """Resolve a persisted setting using Qt-style ``ll_CC`` locale names."""
    if setting in SUPPORTED_LANGUAGES:
        return setting
    return match_system_locale(system_locale)


__all__ = [
    "CORE_CATALOGS",
    "LANGUAGE_LABELS",
    "RESOURCE_DIR",
    "SOURCE_LANGUAGE",
    "SUPPORTED_LANGUAGES",
    "TRANSLATED_LANGUAGES",
    "core_catalog",
    "match_system_locale",
    "resolve_locale",
    "translation_binary_path",
    "translation_source_path",
]
