"""Documented locales and shipped translation resources.

This package contains translation data only. Runtime translation code remains
in :mod:`frame2x.core.i18n` and :mod:`frame2x.gui.translations` so the core
message catalog can still be used without Qt.
"""

from __future__ import annotations

import locale
import os
import sys
from importlib import import_module
from pathlib import Path

from .locales import MANIFEST_NAME, LocaleManifest, load_manifest

RESOURCE_DIR = Path(__file__).resolve().parent
LOCALE_MANIFEST_PATH = RESOURCE_DIR / MANIFEST_NAME
LOCALE_MANIFEST: LocaleManifest = load_manifest(LOCALE_MANIFEST_PATH)

SOURCE_LANGUAGE = LOCALE_MANIFEST.source.code
TRANSLATED_LANGUAGES = LOCALE_MANIFEST.translated_codes
FALLBACK_LANGUAGE = LOCALE_MANIFEST.fallback
SUPPORTED_LANGUAGES = LOCALE_MANIFEST.supported_codes
LANGUAGE_LABELS = LOCALE_MANIFEST.labels
# Retained as a lazy cache for callers that inspect the populated mapping.
CORE_CATALOGS: dict[str, dict[str, str]] = {}


def core_catalog(language: str) -> dict[str, str]:
    """Return the Qt-free message table for a registered locale."""
    if language not in TRANSLATED_LANGUAGES:
        return {}
    cached = CORE_CATALOGS.get(language)
    if cached is not None:
        return cached
    module = import_module(f"{__name__}.{language}.core")
    messages = getattr(module, "MESSAGES", None)
    if not isinstance(messages, dict):
        raise TypeError(f"无效的核心消息表: {language}")
    CORE_CATALOGS[language] = messages
    return messages


def translation_source_path(language: str, root: Path = RESOURCE_DIR) -> Path:
    """Return the canonical Qt translation source for a translated locale."""
    return root / language / "gui.ts"


def translation_binary_path(language: str, root: Path = RESOURCE_DIR) -> Path:
    """Return the packaged compiled translation for a translated locale."""
    return root / language / "gui.qm"


def system_locale_name() -> str:
    """Return the host locale in Qt-style form when it can be determined."""
    if sys.platform == "win32":
        try:
            import ctypes

            buffer = ctypes.create_unicode_buffer(85)
            if ctypes.windll.kernel32.GetUserDefaultLocaleName(
                buffer, len(buffer)
            ):
                return buffer.value.replace("-", "_")
        except (AttributeError, OSError):
            pass

    try:
        name = locale.getlocale()[0] or ""
    except (ValueError, locale.Error):
        name = ""
    if name.upper() in {"C", "POSIX"}:
        name = ""
    if not name:
        for variable in ("LC_ALL", "LC_CTYPE", "LANG"):
            value = os.environ.get(variable, "").strip()
            if value and value.upper() not in {"C", "POSIX"}:
                name = value
                break
    return name.split(".", 1)[0].split("@", 1)[0].replace("-", "_")


def match_system_locale(locale_name: str) -> str:
    """Map a host locale to a supported locale, preferring an exact match."""
    normalized = locale_name.strip().replace("-", "_")
    if not normalized:
        return FALLBACK_LANGUAGE
    exact = {code.casefold(): code for code in SUPPORTED_LANGUAGES}.get(
        normalized.casefold()
    )
    if exact is not None:
        return exact
    language = normalized.split("_", 1)[0].casefold()
    for code in SUPPORTED_LANGUAGES:
        if code.split("_", 1)[0].casefold() == language:
            return code
    return FALLBACK_LANGUAGE


def resolve_locale(setting: str, system_locale: str) -> str:
    """Resolve a persisted setting using Qt-style locale names."""
    if setting in SUPPORTED_LANGUAGES:
        return setting
    if setting == "system":
        return match_system_locale(system_locale)
    return FALLBACK_LANGUAGE


__all__ = [
    "CORE_CATALOGS",
    "FALLBACK_LANGUAGE",
    "LANGUAGE_LABELS",
    "LOCALE_MANIFEST",
    "LOCALE_MANIFEST_PATH",
    "RESOURCE_DIR",
    "SOURCE_LANGUAGE",
    "SUPPORTED_LANGUAGES",
    "TRANSLATED_LANGUAGES",
    "core_catalog",
    "match_system_locale",
    "resolve_locale",
    "system_locale_name",
    "translation_binary_path",
    "translation_source_path",
]
