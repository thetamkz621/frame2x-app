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
from frame2x.core.i18n_en import ENGLISH
from frame2x.gui.translations import (
    install_translator,
    resolve_language,
    translation_path,
)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import update_translations as tool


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
    assert translation_path("en") is not None
    assert install_translator(app, "en") == "en"

    samples = translated_samples()
    assert samples
    for context, source, translation in samples:
        assert QCoreApplication.translate(context, source) == translation

    assert core_i18n.current_language() == "en"
    for source, english in core_samples():
        assert core_i18n.tr(source) == english

    install_translator(app, "zh_CN")
    for context, source, _translation in samples:
        assert QCoreApplication.translate(context, source) == source
    for source, _english in core_samples():
        assert core_i18n.tr(source) == source
    assert core_i18n.current_language() == "zh_CN"


def test_explicit_language_resolution():
    assert resolve_language("en") == "en"
    assert resolve_language("zh_CN") == "zh_CN"


def test_unknown_language_has_no_resource(cache):
    assert translation_path("xx") is None


def test_lrelease_command_does_not_spawn_python_when_frozen(monkeypatch):
    from frame2x.gui import translations

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(translations.shutil, "which", lambda _name: None)
    monkeypatch.setattr(sys, "executable", "/nonexistent/frame2x-app")

    assert translations._lrelease_command() is None
