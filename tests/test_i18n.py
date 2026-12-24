"""Translation loading and fallback behavior.

The assertions read the messages from the translation table instead of
hard-coding them, so rewording a string does not require editing this test.
"""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from frame2x.core import i18n as core_i18n
from frame2x.gui.translations import (
    install_translator,
    resolve_language,
    translation_path,
)
from frame2x.i18n import (
    FALLBACK_LANGUAGE,
    LANGUAGE_LABELS,
    LOCALE_MANIFEST,
    SOURCE_LANGUAGE,
    SUPPORTED_LANGUAGES,
    TRANSLATED_LANGUAGES,
    core_catalog,
    match_system_locale,
    resolve_locale,
)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import update_translations as tool

ENGLISH = core_catalog("en_US")


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance()
    if instance is None:
        instance = QApplication([])
    return instance


@pytest.fixture()
def cache(tmp_path, monkeypatch):
    """Compile into a throwaway directory so a stale cache cannot hide changes."""
    monkeypatch.setenv("FRAME2X_I18N_DIR", str(tmp_path))
    return tmp_path


def translated_samples() -> list[tuple[str, str, str]]:
    """One finished message per context, read from the .ts file itself.

    Parsing here keeps the raw translation text, including meaningful leading
    or trailing spaces, which the verification helper trims.
    """
    root = ET.parse(tool.TS_PATH).getroot()
    samples: dict[str, tuple[str, str]] = {}
    for context in root.findall("context"):
        name = (context.findtext("name") or "").strip()
        for message in context.findall("message"):
            translation = message.find("translation")
            if translation is None:
                continue
            if (translation.get("type") or "") in {"unfinished", "vanished"}:
                continue
            source = message.findtext("source") or ""
            text = translation.text or ""
            if not (name and source and text):
                continue
            if source != source.strip() or text != text.strip():
                continue
            if "\n" in source or "\n" in text or text == source:
                continue
            samples.setdefault(name, (source, text))
    return [
        (context, source, translation)
        for context, (source, translation) in samples.items()
    ]


def core_samples() -> list[tuple[str, str]]:
    return [
        (source, english)
        for source, english in ENGLISH.items()
        if source and english and english != source
    ]


def test_english_resources_translate_every_context(app, cache):
    assert translation_path("en_US") is not None
    assert install_translator(app, "en_US") == "en_US"

    samples = translated_samples()
    assert samples
    for context, source, translation in samples:
        assert QCoreApplication.translate(context, source) == translation

    assert core_i18n.current_language() == "en_US"
    for source, english in core_samples():
        assert core_i18n.tr(source) == english

    install_translator(app, "zh_CN")
    for context, source, _translation in samples:
        assert QCoreApplication.translate(context, source) == source
    for source, _english in core_samples():
        assert core_i18n.tr(source) == source
    assert core_i18n.current_language() == "zh_CN"


def test_runtime_locale_registry_matches_the_manifest():
    assert SOURCE_LANGUAGE == LOCALE_MANIFEST.source.code
    assert TRANSLATED_LANGUAGES == LOCALE_MANIFEST.translated_codes
    assert SUPPORTED_LANGUAGES == LOCALE_MANIFEST.supported_codes
    assert FALLBACK_LANGUAGE == LOCALE_MANIFEST.fallback
    assert LANGUAGE_LABELS == LOCALE_MANIFEST.labels
    assert set(LANGUAGE_LABELS) == set(SUPPORTED_LANGUAGES)
    assert FALLBACK_LANGUAGE in TRANSLATED_LANGUAGES


def test_explicit_language_resolution():
    assert resolve_language("en_US") == "en_US"
    assert resolve_language("zh_CN") == "zh_CN"
    assert resolve_language("pseudo") == "pseudo"
    assert resolve_locale("system", "en_GB") == "en_US"
    assert resolve_locale("system", "zh_CN") == "zh_CN"
    assert resolve_locale("system", "fr_FR") == "en_US"
    assert resolve_locale("xx", "zh_CN") == "en_US"
    assert match_system_locale("en_GB") == "en_US"
    assert match_system_locale("zh_TW") == "zh_CN"
    assert match_system_locale("fr_FR") == "en_US"
    assert match_system_locale("") == "en_US"


def test_unknown_language_has_no_resource(cache):
    assert translation_path("xx") is None
    assert translation_path("en") is None


def test_frozen_runtime_prefers_packaged_translation(tmp_path, monkeypatch):
    from frame2x.gui import translations

    packaged = tmp_path / "en_US" / "gui.qm"
    packaged.parent.mkdir()
    packaged.write_text("compiled", encoding="utf-8")
    monkeypatch.setattr(translations, "_I18N_DIR", tmp_path)
    monkeypatch.setattr(translations, "is_frozen", lambda: True)

    assert translation_path("en_US") == packaged


def test_lrelease_command_does_not_spawn_python_when_frozen(monkeypatch):
    from frame2x.gui import translations

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(translations.shutil, "which", lambda _name: None)
    monkeypatch.setattr(sys, "executable", "/nonexistent/frame2x-app")

    assert translations._lrelease_command() is None


def test_compile_translation_hides_windows_console(cache, monkeypatch):
    from types import SimpleNamespace

    from frame2x.gui import translations

    source = cache / "en_US" / "gui.ts"
    source.parent.mkdir()
    source.write_text("<TS/>", encoding="utf-8")
    target = cache / "en_US" / "gui.qm"
    captured: dict[str, object] = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        target.write_text("compiled", encoding="utf-8")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(translations, "source_path", lambda _code: source)
    monkeypatch.setattr(translations, "_lrelease_command", lambda: ["lrelease"])
    monkeypatch.setattr(translations, "_SUBPROCESS_FLAGS", 0x08000000)
    monkeypatch.setattr(translations.subprocess, "run", fake_run)

    assert translations.compile_translation("en_US") == target
    assert captured["command"][0] == "lrelease"
    assert captured["kwargs"]["creationflags"] == 0x08000000


def test_development_uses_fresh_cache_before_stale_packaged_qm(
    tmp_path, monkeypatch
):
    from frame2x.gui import translations

    i18n_dir = tmp_path / "i18n"
    locale_dir = i18n_dir / "en_US"
    locale_dir.mkdir(parents=True)
    source = locale_dir / "gui.ts"
    source.write_text("<TS/>", encoding="utf-8")
    packaged = locale_dir / "gui.qm"
    packaged.write_text("old", encoding="utf-8")
    cache = tmp_path / "cache"
    cached = cache / "en_US" / "gui.qm"
    cached.parent.mkdir(parents=True)
    cached.write_text("new", encoding="utf-8")
    source.touch()
    cached.touch()
    packaged.touch()
    # Force clear ordering even on filesystems with coarse timestamps.
    source_mtime = source.stat().st_mtime
    import os

    os.utime(cached, (source_mtime + 2, source_mtime + 2))
    os.utime(packaged, (source_mtime - 2, source_mtime - 2))
    monkeypatch.setattr(translations, "_I18N_DIR", i18n_dir)
    monkeypatch.setattr(translations, "is_frozen", lambda: False)
    monkeypatch.setenv("FRAME2X_I18N_DIR", str(cache))

    assert translation_path("en_US") == cached


def test_stale_cache_is_recompiled_before_packaged_fallback(tmp_path, monkeypatch):
    from frame2x.gui import translations

    i18n_dir = tmp_path / "i18n"
    locale_dir = i18n_dir / "en_US"
    locale_dir.mkdir(parents=True)
    source = locale_dir / "gui.ts"
    source.write_text("<TS/>", encoding="utf-8")
    packaged = locale_dir / "gui.qm"
    packaged.write_text("old", encoding="utf-8")
    cache = tmp_path / "cache"
    stale = cache / "en_US" / "gui.qm"
    stale.parent.mkdir(parents=True)
    stale.write_text("stale", encoding="utf-8")
    source.touch()
    stale.touch()
    import os

    source_mtime = source.stat().st_mtime
    os.utime(stale, (source_mtime - 2, source_mtime - 2))
    fresh = tmp_path / "fresh.qm"
    fresh.write_text("fresh", encoding="utf-8")
    monkeypatch.setattr(translations, "_I18N_DIR", i18n_dir)
    monkeypatch.setattr(translations, "is_frozen", lambda: False)
    monkeypatch.setenv("FRAME2X_I18N_DIR", str(cache))
    monkeypatch.setattr(translations, "compile_translation", lambda _code: fresh)

    assert translation_path("en_US") == fresh
