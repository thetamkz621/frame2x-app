"""Language registry validation and the add-language workflow."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from frame2x.i18n.locales import (
    LocaleLabel,
    LocaleManifest,
    LocaleRegistryError,
    add_translation,
    load_draft_metadata,
    load_manifest,
    save_draft_metadata,
    save_manifest,
    validate_locale_code,
    validate_manifest,
)

ROOT = Path(__file__).resolve().parents[1]
SOURCE_LOCALES = ROOT / "src" / "frame2x" / "i18n"
sys.path.insert(0, str(ROOT / "scripts"))

import update_translations as tool


def _manifest() -> LocaleManifest:
    return LocaleManifest(
        source=LocaleLabel("zh_CN", "简体中文"),
        fallback="en_US",
        translations=(LocaleLabel("en_US", "English"),),
    )


def _write_manifest(root: Path, manifest: LocaleManifest | None = None) -> Path:
    target = root / "locales.json"
    save_manifest(target, manifest or _manifest())
    return target


def _complete_draft(root: Path, code: str = "fr_FR") -> Path:
    target = root / code
    shutil.copytree(SOURCE_LOCALES / "en_US", target)
    ts_path = target / "gui.ts"
    ts_path.write_text(
        ts_path.read_text(encoding="utf-8").replace(
            'language="en_US"', f'language="{code}"', 1
        ),
        encoding="utf-8",
    )
    save_draft_metadata(target, LocaleLabel(code, "Français"))
    return target


def test_locale_code_requires_canonical_qt_style():
    assert validate_locale_code("pt_BR") == "pt_BR"
    assert validate_locale_code("zh_Hant_TW") == "zh_Hant_TW"
    for invalid in ("fr-fr", "FR_fr", "system", "pseudo", "e"):
        with pytest.raises(LocaleRegistryError):
            validate_locale_code(invalid)


def test_manifest_rejects_duplicates_and_missing_fallback():
    manifest = _manifest()
    with pytest.raises(LocaleRegistryError):
        add_translation(manifest, LocaleLabel("en_US", "English again"))
    with pytest.raises(LocaleRegistryError):
        add_translation(manifest, LocaleLabel("zh_CN", "简体中文"))
    invalid = LocaleManifest(
        source=LocaleLabel("zh_CN", "简体中文"),
        fallback="fr_FR",
        translations=(LocaleLabel("en_US", "English"),),
    )
    with pytest.raises(LocaleRegistryError):
        validate_manifest(invalid)


def test_draft_is_not_registered_or_visible(tmp_path):
    _write_manifest(tmp_path)
    target = tmp_path / "fr_FR"
    target.mkdir()
    save_draft_metadata(target, LocaleLabel("fr_FR", "Français"))
    (target / "gui.ts").write_text("draft", encoding="utf-8")
    (target / "core.py").write_text("MESSAGES = {}\n", encoding="utf-8")

    assert tool.registered_languages(tmp_path) == ("en_US",)
    assert tool.draft_languages(tmp_path) == ("fr_FR",)
    assert tool.available_languages(tmp_path) == ("en_US", "fr_FR")


def test_initialize_language_creates_unregistered_scaffold(tmp_path, monkeypatch):
    manifest_path = _write_manifest(tmp_path)
    before = manifest_path.read_text(encoding="utf-8")
    calls: list[tuple[str, Path]] = []

    def fake_update(language: str, root: Path) -> bool:
        calls.append((language, root))
        return True

    monkeypatch.setattr(tool, "run_update", fake_update)

    ok, message = tool.initialize_language("fr_FR", "Français", tmp_path)

    assert ok, message
    assert calls == [("fr_FR", tmp_path)]
    locale_dir = tmp_path / "fr_FR"
    assert (locale_dir / "gui.ts").is_file()
    assert (locale_dir / "__init__.py").is_file()
    assert load_draft_metadata(locale_dir) == LocaleLabel("fr_FR", "Français")
    catalog = tool.read_core_catalog("fr_FR", tmp_path)
    assert catalog
    assert set(catalog.values()) == {""}
    assert manifest_path.read_text(encoding="utf-8") == before
    assert tool.registered_languages(tmp_path) == ("en_US",)
    assert tool.draft_languages(tmp_path) == ("fr_FR",)

    registered, message = tool.register_language("fr_FR", tmp_path)
    assert not registered
    assert "尚未通过校验" in message
    assert manifest_path.read_text(encoding="utf-8") == before
    assert load_draft_metadata(locale_dir).code == "fr_FR"


def test_register_language_requires_complete_matching_draft(tmp_path):
    manifest_path = _write_manifest(tmp_path)
    before = manifest_path.read_text(encoding="utf-8")
    target = _complete_draft(tmp_path)
    ts_path = target / "gui.ts"
    ts_path.write_text(
        ts_path.read_text(encoding="utf-8").replace(
            'language="fr_FR"', 'language="en_US"', 1
        ),
        encoding="utf-8",
    )

    ok, message = tool.register_language("fr_FR", tmp_path)

    assert not ok
    assert "翻译源语言不匹配" in message
    assert manifest_path.read_text(encoding="utf-8") == before
    assert load_draft_metadata(target).code == "fr_FR"


def test_register_language_appends_registered_locale(tmp_path):
    manifest_path = _write_manifest(tmp_path)
    target = _complete_draft(tmp_path)

    ok, message = tool.register_language("fr_FR", tmp_path)

    assert ok, message
    manifest = load_manifest(manifest_path)
    assert manifest.translated_codes == ("en_US", "fr_FR")
    assert manifest.labels["fr_FR"] == "Français"
    assert manifest.fallback == "en_US"
    assert not (target / "locale.json").exists()


def test_register_language_refuses_an_existing_registered_code(tmp_path):
    manifest_path = _write_manifest(tmp_path)
    before = manifest_path.read_text(encoding="utf-8")

    ok, message = tool.register_language("en_US", tmp_path)

    assert not ok
    assert "已注册" in message
    assert manifest_path.read_text(encoding="utf-8") == before


def test_check_accepts_complete_unregistered_draft_when_selected(
    tmp_path, capsys
):
    _write_manifest(tmp_path)
    _complete_draft(tmp_path)

    assert tool.main(["--check", "--language", "fr_FR"], root=tmp_path) == 0
    assert "翻译资源检查通过" in capsys.readouterr().out


def test_check_rejects_an_unregistered_draft_by_default(tmp_path, capsys):
    _write_manifest(tmp_path)
    shutil.copytree(SOURCE_LOCALES / "en_US", tmp_path / "en_US")
    target = tmp_path / "fr_FR"
    target.mkdir()
    save_draft_metadata(target, LocaleLabel("fr_FR", "Français"))

    assert tool.main(["--check"], root=tmp_path) == 1
    assert "语言草稿尚未注册" in capsys.readouterr().err
