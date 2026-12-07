"""Settings dialog and MainWindow settings integration."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from frame2x import tools
from frame2x.core.settings import (
    PerformanceSettings,
    Settings,
    SettingsStore,
    UiSettings,
)
from frame2x.gui.settings_dialog import SettingsDialog


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance()
    if instance is None:
        instance = QApplication([])
    return instance


def test_dialog_saves_all_runtime_fields(app, tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("FRAME2X_SETTINGS", str(settings_path))
    store = SettingsStore()
    dialog = SettingsDialog(store, Settings(), tmp_path / "current")

    dialog.workspace_edit.setText(str(tmp_path / "workspace"))
    dialog.tool_root_edit.setText(str(tmp_path / "tools"))
    dialog.ffmpeg_edit.setText(str(tmp_path / "ffmpeg"))
    dialog.rife_models_edit.setText(str(tmp_path / "models"))
    dialog.cpu_spin.setValue(4)
    dialog.cache_spin.setValue(512)
    dialog.gpu_edit.setText("0, 2, bad")
    dialog.history_spin.setValue(12)
    dialog.keep_spin.setValue(2)
    dialog.failure_spin.setValue(9)

    dialog._save()

    assert dialog.saved
    loaded = store.load()
    assert loaded.workspace == str(tmp_path / "workspace")
    assert loaded.tool_root == str(tmp_path / "tools")
    assert loaded.tools.ffmpeg == str(tmp_path / "ffmpeg")
    assert loaded.models.rife == str(tmp_path / "models")
    assert loaded.runtime.cpu_workers == 4
    assert loaded.runtime.gpu_devices == [0, 2]
    assert loaded.runtime.cache_max_bytes == 512 * 1024**2
    assert loaded.runtime.history_max_runs == 12
    assert loaded.runtime.keep_runs == 2
    assert loaded.runtime.failure_max_entries == 9


def test_dialog_saves_language(app, tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("FRAME2X_SETTINGS", str(settings_path))
    store = SettingsStore(settings_path)
    dialog = SettingsDialog(store, Settings(), tmp_path)

    index = dialog.language_combo.findData("en")
    assert index >= 0
    dialog.language_combo.setCurrentIndex(index)
    dialog._save()

    assert store.load().ui.language == "en"


def test_dialog_preserves_ui_and_performance(app, tmp_path):
    original = Settings(
        ui=UiSettings(language="en", theme="light"),
        performance=PerformanceSettings(
            rife_jobs="2:4:4", realcugan_jobs="1:2", realcugan_tile=128
        ),
    )
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), original, tmp_path
    )

    collected = dialog.collect()

    assert collected.ui == original.ui
    assert collected.performance == original.performance


def test_main_window_uses_settings_workspace(app, tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    workspace = tmp_path / "custom-workspace"
    monkeypatch.setenv("FRAME2X_SETTINGS", str(settings_path))
    SettingsStore(settings_path).save(Settings(workspace=str(workspace)))
    tools.clear_tool_cache()

    from frame2x.gui.main_window import MainWindow

    window = MainWindow()
    try:
        assert window.workspace == workspace.resolve()
        assert (workspace / "runs").is_dir()
        assert window.action_settings.text() == "设置…"
        assert window.action_settings.shortcut().toString().lower() == "ctrl+,"
    finally:
        window._dirty = False
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
        QCoreApplication.processEvents()
        tools.clear_tool_cache()
