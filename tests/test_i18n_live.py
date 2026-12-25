"""Live language switching for the GUI, settings, and running workflows."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QLineEdit

from frame2x import nodes  # noqa: F401  (registers built-in nodes)
from frame2x.core.settings import Settings, SettingsStore, UiSettings
from frame2x.gui import node_text
from frame2x.gui.main_window import MainWindow
from frame2x.gui.preview import PreviewPanel
from frame2x.gui.settings_dialog import SettingsDialog
from frame2x.gui.translations import (
    TranslationResourceError,
    install_translator,
    language_controller,
)


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance()
    return instance if instance is not None else QApplication([])


@pytest.fixture(autouse=True)
def reset_language(app):
    install_translator(app, "zh_CN")
    yield
    install_translator(app, "zh_CN")


def close_window(window: MainWindow) -> None:
    window._running = False
    window._dirty = False
    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
    QCoreApplication.processEvents()


def translated(context: str, source: str) -> str:
    return QCoreApplication.translate(context, source)


def test_main_window_switches_without_rebuilding_state(app):
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        item, param_id = next(
            (node, param_id)
            for node in window.canvas.node_items.values()
            for param_id in node._param_labels
            if isinstance(node._param_editors.get(param_id), QLineEdit)
        )
        param = next(param for param in item._params if param.id == param_id)
        label = item._param_labels[param_id]
        editor = item._param_editors[param_id]
        graph = window.canvas.graph
        values = {
            node.id: dict(node.parameters)
            for node in graph.nodes.values()
        }
        position = item.pos()
        item.setSelected(True)
        window._append_log("运行", "switch keeps old messages")
        old_log = window.log_view.toPlainText()
        editor.setFocus()
        app.processEvents()
        assert editor.hasFocus()
        rife = next(
            node
            for node in window.canvas.node_items.values()
            if node.node.type == "rife"
        )
        rife_help = rife.definition.param("tta", rife.node.variant).help
        rife_editor = rife.param_editor("tta")
        assert rife_editor.toolTip() == node_text.translate(rife_help)
        split = next(
            node
            for node in window.canvas.node_items.values()
            if node.node.type == "frame_extract"
        )
        vfr_help = split.definition.param("vfr_policy", split.node.variant).help
        vfr_editor = split.param_editor("vfr_policy")
        vfr_label = split._param_labels["vfr_policy"]
        assert vfr_editor.toolTip() == (
            f"{node_text.translate(vfr_help)}\n{vfr_editor.currentText()}"
        )
        assert vfr_label.toolTip() == node_text.translate(vfr_help)

        code = language_controller(app).apply("en_US")

        assert code == "en_US"
        assert window.canvas.graph is graph
        assert window.canvas.node_items[item.node.id] is item
        assert item.isSelected()
        assert item.pos() == position
        assert {
            node.id: dict(node.parameters)
            for node in graph.nodes.values()
        } == values
        assert label.text() == node_text.translate(
            param.resolved_label(item._param_values())
        )
        assert editor is item._param_editors[param_id]
        assert editor.hasFocus()
        assert rife.param_editor("tta") is rife_editor
        assert rife_editor.toolTip() == node_text.translate(rife_help)
        assert vfr_editor.toolTip() == (
            f"{node_text.translate(vfr_help)}\n{vfr_editor.currentText()}"
        )
        assert vfr_label.toolTip() == node_text.translate(vfr_help)
        assert window.action_settings.text() == translated(
            "MainWindow", "设置…"
        )
        assert window.menuBar().actions()[0].text() == translated(
            "MainWindow", "文件"
        )
        assert window.log_dock.windowTitle() == translated(
            "MainWindow", "运行日志"
        )
        assert window.preview_panel.title.text() == translated(
            "PreviewPanel", "预览"
        )
        assert window.status_label.text() == translated("MainWindow", "就绪")
        assert window.log_view.toPlainText() == old_log
    finally:
        close_window(window)


def test_settings_action_remains_available_during_run(app):
    window = MainWindow()
    try:
        window._running = True
        window._set_run_edit_lock(True)

        language_controller(app).apply("en_US")

        assert window.action_settings.isEnabled()
        assert window.action_settings.text() == translated(
            "MainWindow", "设置…"
        )
    finally:
        close_window(window)


def test_settings_apply_retranslates_parent_window(app, tmp_path):
    window = MainWindow()
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"),
        window.settings,
        window.workspace,
        window,
    )
    try:
        dialog.language_combo.setCurrentIndex(
            dialog.language_combo.findData("en_US")
        )
        dialog.apply_button.click()

        assert window.action_settings.text() == translated(
            "MainWindow", "设置…"
        )
        assert window.status_label.text() == translated("MainWindow", "就绪")
        assert dialog.windowTitle() == translated("SettingsDialog", "设置")
    finally:
        dialog.reject()
        close_window(window)


def test_preview_retranslation_preserves_media_state():
    panel = PreviewPanel()
    panel._kind = "video"
    panel._video_path = Path("/tmp/example.mp4")
    panel._video_position = 4321
    panel._video_playing = True
    panel.video_slider.setRange(0, 10000)
    panel.video_slider.setValue(4321)
    panel.volume_slider.setValue(65)

    panel.retranslate_ui()

    assert panel._kind == "video"
    assert panel._video_path == Path("/tmp/example.mp4")
    assert panel._video_position == 4321
    assert panel.video_slider.value() == 4321
    assert panel.volume_slider.value() == 65
    assert panel.video_play_button.property("playing") is True
    assert panel.video_play_button.toolTip() == translated(
        "PreviewPanel", "暂停"
    )


def test_settings_apply_switches_language_and_preserves_input(app, tmp_path):
    controller = language_controller(app)
    store = SettingsStore(tmp_path / "settings.json")
    original = Settings(
        workspace=str(tmp_path / "old"),
        ui=UiSettings(language="zh_CN"),
    )
    dialog = SettingsDialog(store, original, tmp_path)
    dialog.workspace_edit.setText(str(tmp_path / "new"))
    dialog.language_combo.setCurrentIndex(
        dialog.language_combo.findData("en_US")
    )

    dialog.apply_button.click()

    assert controller.current_locale == "en_US"
    assert store.load().ui.language == "en_US"
    assert store.load().workspace == str(tmp_path / "new")
    assert dialog.workspace_edit.text() == str(tmp_path / "new")
    assert dialog.windowTitle() == translated("SettingsDialog", "设置")
    assert dialog.tabs.tabText(0) == translated("SettingsDialog", "常规")
    assert dialog.ok_button.text() == translated("SettingsDialog", "确定")
    assert dialog.language_combo.currentData() == "en_US"
    assert dialog.language_combo.itemText(
        dialog.language_combo.findData("system")
    ) == translated("SettingsDialog", "跟随系统")
    assert dialog.tool_tree.headerItem().text(0) == translated(
        "SettingsDialog", "工具"
    )
    assert dialog.tool_root_edit.placeholderText() == translated(
        "SettingsDialog", "自动搜索 tools/"
    )

    dialog.reject()


def test_settings_cancel_does_not_switch_language(app, tmp_path):
    controller = language_controller(app)
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"),
        Settings(ui=UiSettings(language="zh_CN")),
        tmp_path,
    )
    dialog.language_combo.setCurrentIndex(
        dialog.language_combo.findData("en_US")
    )

    dialog.reject()

    assert controller.current_locale == "zh_CN"


def test_language_resource_failure_does_not_save_or_partially_switch(
    app, tmp_path, monkeypatch
):
    controller = language_controller(app)
    store_path = tmp_path / "settings.json"
    dialog = SettingsDialog(
        SettingsStore(store_path),
        Settings(ui=UiSettings(language="zh_CN")),
        tmp_path,
    )
    dialog.workspace_edit.setText(str(tmp_path / "new"))
    dialog.language_combo.setCurrentIndex(
        dialog.language_combo.findData("en_US")
    )
    messages: list[tuple[str, str]] = []

    def fail_prepare(_setting: str):
        raise TranslationResourceError("en_US")

    with monkeypatch.context() as patch:
        patch.setattr(controller, "prepare", fail_prepare)
        patch.setattr(
            "frame2x.gui.settings_dialog.QMessageBox.warning",
            lambda _parent, title, message: messages.append((title, message)),
        )
        assert dialog._store() is False
    assert controller.current_locale == "zh_CN"
    assert not store_path.exists()
    assert messages
    assert messages[0][0] == translated("SettingsDialog", "无法切换语言")


def test_settings_save_failure_discards_prepared_language(
    app, tmp_path, monkeypatch
):
    controller = language_controller(app)
    store = SettingsStore(tmp_path / "settings.json")
    dialog = SettingsDialog(
        store, Settings(ui=UiSettings(language="zh_CN")), tmp_path
    )
    dialog.language_combo.setCurrentIndex(
        dialog.language_combo.findData("en_US")
    )

    def fail_save(_settings) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(store, "save", fail_save)
        patch.setattr(
            "frame2x.gui.settings_dialog.QMessageBox.critical",
            lambda *_args: None,
        )
        assert dialog._store() is False

    assert controller.current_locale == "zh_CN"
