"""Settings dialog and MainWindow settings integration."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from frame2x import tools
from frame2x.core.settings import (
    DEFAULT_CACHE_LIMIT_BYTES,
    DEFAULT_CPU_WORKERS,
    DEFAULT_KEEP_RUNS,
    DEFAULT_MAX_RUNS,
    PerformanceSettings,
    Settings,
    SettingsStore,
    ToolSettings,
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
    dialog.history_spin.setValue(12)
    dialog.keep_spin.setValue(2)

    dialog._save()

    assert dialog.saved
    loaded = store.load()
    assert loaded.workspace == str(tmp_path / "workspace")
    assert loaded.tool_root == str(tmp_path / "tools")
    assert loaded.tools.ffmpeg == str(tmp_path / "ffmpeg")
    assert loaded.models.rife == str(tmp_path / "models")
    assert loaded.runtime.cpu_workers == 4
    assert loaded.runtime.cache_max_bytes == 512 * 1024**2
    assert loaded.runtime.history_max_runs == 12
    assert loaded.runtime.keep_runs == 2


def test_workspace_placeholder_shows_the_platform_default(app, tmp_path, monkeypatch):
    default = tmp_path / "default-workspace"
    monkeypatch.setenv("FRAME2X_WORKSPACE", str(default))
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), Settings(), tmp_path / "custom"
    )

    assert dialog.workspace_edit.placeholderText() == str(default.resolve())
    assert dialog.workspace_edit.placeholderText() != str(tmp_path / "custom")


def test_tools_page_uses_auto_search_placeholders(app, tmp_path):
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), Settings(), tmp_path
    )

    assert dialog.tool_root_edit.placeholderText() == "可选的额外搜索目录"
    for edit in (
        dialog.ffmpeg_edit,
        dialog.ffprobe_edit,
        dialog.rife_edit,
        dialog.realcugan_edit,
        dialog.rife_models_edit,
        dialog.realcugan_models_edit,
    ):
        assert edit.placeholderText() == "自动搜索"


def test_tool_status_only_reports_explicit_paths(app, tmp_path):
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), Settings(), tmp_path
    )
    assert dialog.status_label.isHidden()

    dialog.ffmpeg_edit.setText(str(tmp_path / "missing-ffmpeg"))
    assert not dialog.status_label.isHidden()
    assert "FFmpeg" in dialog.status_label.text()

    dialog.ffmpeg_edit.clear()
    assert dialog.status_label.isHidden()


def test_runtime_defaults_show_as_placeholders(app, tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    dialog = SettingsDialog(store, Settings(), tmp_path)

    assert dialog.cpu_spin.value() == DEFAULT_CPU_WORKERS
    assert dialog.cpu_spin.lineEdit().text() == ""
    assert dialog.cpu_spin.lineEdit().placeholderText() == "默认 3"
    assert dialog.cache_spin.value() == DEFAULT_CACHE_LIMIT_BYTES // (1024**2)
    assert dialog.cache_spin.lineEdit().text() == ""
    assert dialog.cache_spin.lineEdit().placeholderText() == "默认 8192（0 不淘汰）"
    assert dialog.history_spin.value() == DEFAULT_MAX_RUNS
    assert dialog.history_spin.lineEdit().text() == ""
    assert (
        dialog.history_spin.lineEdit().placeholderText()
        == "默认 100（0 保留全部）"
    )
    assert dialog.keep_spin.value() == DEFAULT_KEEP_RUNS
    assert dialog.keep_spin.lineEdit().text() == ""
    assert dialog.keep_spin.lineEdit().placeholderText() == "默认 1（0 不保留）"

    dialog.cpu_spin.setValue(8)
    assert dialog.cpu_spin.lineEdit().text() == "8"
    dialog.cpu_spin.lineEdit().clear()
    assert dialog.cpu_spin.value() == DEFAULT_CPU_WORKERS
    assert dialog.cpu_spin.lineEdit().text() == ""

    dialog._save()
    loaded = store.load()
    assert loaded.runtime.cpu_workers == DEFAULT_CPU_WORKERS
    assert loaded.runtime.cache_max_bytes == DEFAULT_CACHE_LIMIT_BYTES

    dialog.cache_spin.setValue(0)
    assert dialog.cache_spin.lineEdit().text() == "0"
    assert dialog.cache_spin.value() == 0

    dialog.history_spin.setValue(0)
    assert dialog.history_spin.lineEdit().text() == "0"
    assert dialog.history_spin.value() == 0

    dialog.keep_spin.setValue(0)
    assert dialog.keep_spin.lineEdit().text() == "0"
    assert dialog.keep_spin.value() == 0


def test_general_note_only_appears_after_a_change(app, tmp_path, monkeypatch):
    monkeypatch.setenv("FRAME2X_WORKSPACE", str(tmp_path / "default"))
    original = Settings(
        workspace=str(tmp_path / "workspace"), ui=UiSettings(language="en")
    )
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), original, tmp_path
    )

    assert dialog.workspace_note.isHidden()
    assert dialog.language_note.isHidden()

    dialog.workspace_edit.setText(str(tmp_path / "other"))
    assert not dialog.workspace_note.isHidden()
    assert dialog.language_note.isHidden()
    assert dialog.workspace_note.text()

    dialog.workspace_edit.setText(str(tmp_path / "workspace"))
    assert dialog.workspace_note.isHidden()

    dialog.language_combo.setCurrentIndex(dialog.language_combo.findData("system"))
    assert not dialog.language_note.isHidden()
    assert dialog.workspace_note.isHidden()
    assert dialog.language_note.text()

    dialog.workspace_edit.clear()
    assert not dialog.workspace_note.isHidden()
    assert not dialog.language_note.isHidden()


def test_dialog_buttons_are_ok_cancel_apply(app, tmp_path):
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), Settings(), tmp_path
    )

    assert dialog.ok_button.text() == "确定"
    assert dialog.cancel_button.text() == "取消"
    assert dialog.apply_button.text() == "应用"


def test_dialog_preserves_extra_ncnn_tool_paths(app, tmp_path):
    original = Settings(
        tools=ToolSettings(
            realesrgan="bin/realesrgan",
            ifrnet="bin/ifrnet",
        )
    )
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), original, tmp_path
    )

    collected = dialog.collect()

    assert collected.tools.realesrgan == "bin/realesrgan"
    assert collected.tools.ifrnet == "bin/ifrnet"


def test_apply_saves_without_closing_and_updates_the_baseline(app, tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    original = Settings(
        workspace=str(tmp_path / "old"), ui=UiSettings(language="en")
    )
    dialog = SettingsDialog(store, original, tmp_path)

    dialog.workspace_edit.setText(str(tmp_path / "new"))
    assert not dialog.workspace_note.isHidden()

    dialog.apply_button.click()

    assert dialog.saved
    assert store.load().workspace == str(tmp_path / "new")
    assert dialog.settings.workspace == str(tmp_path / "new")
    # The running app still uses the old workspace, so the restart note stays.
    assert not dialog.workspace_note.isHidden()

    dialog.reject()
    assert dialog.saved
    assert store.load().workspace == str(tmp_path / "new")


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
        ui=UiSettings(language="en", theme="light", snap_to_nodes=False),
        performance=PerformanceSettings(realcugan_tile=128),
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
