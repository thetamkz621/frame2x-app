"""Theme persistence through the shared settings file."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication

from frame2x.core.settings import Settings, SettingsStore, UiSettings
from frame2x.gui import theme


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance()
    if instance is None:
        instance = QApplication([])
    return instance


def _isolate_qsettings(monkeypatch, name: str) -> None:
    monkeypatch.setattr(theme, "_SETTINGS_ORG", f"frame2x-test-{name}")
    monkeypatch.setattr(theme, "_SETTINGS_APP", "theme-test")


def test_save_mode_writes_settings(app, tmp_path, monkeypatch):
    monkeypatch.setenv("FRAME2X_SETTINGS", str(tmp_path / "settings.json"))
    _isolate_qsettings(monkeypatch, "save")

    theme.save_mode("light")

    assert SettingsStore().load().ui.theme == "light"
    assert theme.saved_mode() == "light"


def test_settings_theme_wins_over_legacy_qsettings(app, tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("FRAME2X_SETTINGS", str(settings_path))
    _isolate_qsettings(monkeypatch, "precedence")
    SettingsStore(settings_path).save(Settings(ui=UiSettings(theme="dark")))
    QSettings(theme._SETTINGS_ORG, theme._SETTINGS_APP).setValue(
        theme._SETTINGS_KEY, "light"
    )

    assert theme.saved_mode() == "dark"


def test_legacy_theme_migrates_to_settings(app, tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("FRAME2X_SETTINGS", str(settings_path))
    _isolate_qsettings(monkeypatch, "migrate")
    QSettings(theme._SETTINGS_ORG, theme._SETTINGS_APP).setValue(
        theme._SETTINGS_KEY, "light"
    )

    assert theme.saved_mode() == "light"
    assert SettingsStore(settings_path).load().ui.theme == "light"


def test_stylesheet_omits_font_family_rules(app):
    stylesheet = theme._stylesheet(theme._THEMES["dark"]["colors"])

    assert "font-family:" not in stylesheet
    assert "@mono_font" not in stylesheet


def test_editor_font_uses_locale_ui_font_on_windows(app, monkeypatch):
    monkeypatch.setattr(theme.sys, "platform", "win32")

    font = theme.editor_font()

    assert font.family() == QApplication.font().family()
    assert font.pixelSize() == 12
