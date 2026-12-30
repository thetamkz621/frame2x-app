"""Pseudo-localization and layout regression coverage."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QLabel,
    QPushButton,
    QToolBar,
    QToolButton,
)

from frame2x import nodes  # noqa: F401  (registers built-in nodes)
from frame2x.core import i18n as core_i18n
from frame2x.core.data import VideoData
from frame2x.core.demo import demo_graph
from frame2x.core.graph import WorkflowGraph
from frame2x.core.history import ExecutionRecord
from frame2x.core.pseudo import PseudoPinStore
from frame2x.core.registry import REGISTRY
from frame2x.core.settings import Settings, SettingsStore
from frame2x.gui import node_item as node_item_module
from frame2x.gui import node_text
from frame2x.gui import path_list_editor as path_list_editor_module
from frame2x.gui.canvas import NodeCanvas
from frame2x.gui.history import HistoryDialog
from frame2x.gui.layout import available_screen_size
from frame2x.gui.main_window import MIN_WINDOW_SIZE, MainWindow
from frame2x.gui.node_item import NodeItem
from frame2x.gui.notices import MIN_CARD_WIDTH
from frame2x.gui.preview import PreviewPanel
from frame2x.gui.preview_controller import PreviewController
from frame2x.gui.pseudo import PseudoPinManagerDialog
from frame2x.gui.settings_dialog import SettingsDialog
from frame2x.gui.translations import (
    install_translator,
    resolve_language,
    translation_path,
)


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance()
    return instance if instance is not None else QApplication([])


@pytest.fixture()
def pseudo(app):
    assert install_translator(app, "pseudo") == "pseudo"
    yield
    install_translator(app, "zh_CN")
    core_i18n.set_language("zh_CN")


def close_window(app, window: MainWindow) -> None:
    window._dirty = False
    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
    app.processEvents()


def test_pseudo_translator_covers_gui_nodes_and_core(app, pseudo):
    assert resolve_language("pseudo") == "pseudo"
    assert translation_path("pseudo") is None

    source = "运行全部"
    translated = QCoreApplication.translate("MainWindow", source)
    source_width = QFontMetrics(app.font()).horizontalAdvance(source)
    translated_width = QFontMetrics(app.font()).horizontalAdvance(translated)
    assert translated.startswith("‹") and translated.endswith("›")
    assert translated_width > source_width

    node_source = "视频输入"
    node_translated = QCoreApplication.translate("NodeText", node_source)
    assert node_translated != node_source
    assert node_translated.startswith("‹")

    formatted = QCoreApplication.translate("MainWindow", "运行中 {}/{}").format(3, 9)
    assert "3/9" in formatted
    assert formatted != "运行中 3/9"

    assert core_i18n.current_language() == "pseudo"
    assert core_i18n.tr("等待执行") != "等待执行"
    assert "组" in core_i18n.tr("节点组「{}」", "组")


def test_translated_node_labels_and_preview_defaults(app, pseudo, tmp_path):
    record = ExecutionRecord(
        node_id="source",
        node_type="video_source",
        label="视频输入",
        state="succeeded",
    )
    assert HistoryDialog._node_type_label(record) == node_text.translate("视频输入")

    graph = WorkflowGraph()
    node = graph.add_node("video_source", node_id="source")
    canvas = NodeCanvas(graph, REGISTRY, workspace=tmp_path)
    canvas.rebuild()
    panel = PreviewPanel()
    controller = PreviewController(canvas, panel)
    try:
        assert controller._node_label(node) == node_text.translate("视频输入")
        video = tmp_path / "clip.mp4"
        video.write_bytes(b"video")
        panel.show_video_path("视频输入", video, video.name)
        assert panel.status.text().startswith("‹")
        assert panel.status.text() != "当前结果"
        panel.show_image_paths("图片输入", [], "empty")
        assert panel.status.text().startswith("‹")
        assert panel.status.text() != "即时预览"
    finally:
        controller.shutdown()
        panel.close()


def test_node_items_expand_for_pseudo_text_without_clipping(app, pseudo, tmp_path):
    graph = WorkflowGraph()
    canvas = NodeCanvas(graph, REGISTRY, workspace=tmp_path)
    widened: list[str] = []

    title_font = QFont()
    title_font.setPointSizeF(10.0)
    title_font.setBold(True)
    title_metrics = QFontMetrics(title_font)
    port_font = QFont()
    port_font.setPointSizeF(8.5)
    port_metrics = QFontMetrics(port_font)

    for definition in REGISTRY.all():
        node = graph.add_node(definition.type, node_id=f"n_{definition.type}")
        canvas._activate_node_variant_parameters(node, definition)
        item = NodeItem(node, definition, canvas)
        canvas._scene.addItem(item)
        try:
            assert NodeItem.MIN_WIDTH <= item.WIDTH <= NodeItem.MAX_WIDTH
            if item.WIDTH > NodeItem.MIN_WIDTH:
                widened.append(definition.type)

            reserve = 68.0 if item._pseudo else 42.0
            title_width = title_metrics.horizontalAdvance(
                node_text.translate(definition.label)
            )
            assert title_width + reserve + 12.0 <= item.WIDTH + 1.0
            assert node_text.translate(definition.label) in item.toolTip()

            for section in item._sections:
                layout = item._section_layout[section]
                for row in range(layout["rows"]):
                    left = (
                        port_metrics.horizontalAdvance(
                            node_text.translate(layout["inputs"][row].label)
                        )
                        if row < len(layout["inputs"])
                        else 0
                    )
                    right = (
                        port_metrics.horizontalAdvance(
                            node_text.translate(layout["outputs"][row].label)
                        )
                        if row < len(layout["outputs"])
                        else 0
                    )
                    required = 24.0 + left + right + (12.0 if left and right else 0)
                    assert required <= item.WIDTH + 1.0

            container = item._param_widget
            if container is not None:
                container.layout().activate()
                container.adjustSize()
                app.processEvents()
                for label in container.findChildren(QLabel):
                    if label.isHidden():
                        continue
                    assert label.wordWrap() or label.toolTip() == label.text()
                    if label.wordWrap():
                        required = label.heightForWidth(label.width())
                        assert label.height() + 1 >= required
                    else:
                        assert label.width() + 1 >= label.sizeHint().width()
                for checkbox in container.findChildren(QCheckBox):
                    if checkbox.isHidden():
                        continue
                    assert checkbox.toolTip()
                    assert checkbox.width() + 1 >= checkbox.sizeHint().width()
                for combo in container.findChildren(QComboBox):
                    if combo.isHidden() or not combo.currentText():
                        continue
                    assert combo.currentText() in combo.toolTip()

            if definition.type == "video_source":
                panel = item._info_panel
                assert panel is not None
                panel._show_video(
                    VideoData(
                        Path("clip.mp4"),
                        1920,
                        1080,
                        30.0,
                        2400,
                        80.0,
                        True,
                        "aac",
                        "h264",
                    ),
                    Path("clip.mp4"),
                )
                panel.layout().activate()
                panel.adjustSize()
                app.processEvents()
                for label in panel.grid_widget.findChildren(QLabel):
                    assert label.width() + 1 >= label.sizeHint().width()
        finally:
            canvas._scene.removeItem(item)
            graph.remove_node(node.id)

    assert widened, "pseudo-localization should widen at least one node"


def test_node_file_dialogs_use_translated_titles_and_filters(
    app, pseudo, tmp_path, monkeypatch
):
    open_file_calls: list[tuple] = []
    open_files_calls: list[tuple] = []
    folder_calls: list[tuple] = []

    def fake_open_file(*args, **kwargs):
        open_file_calls.append(args)
        return "", ""

    def fake_open_files(*args, **kwargs):
        open_files_calls.append(args)
        return [], ""

    monkeypatch.setattr(
        node_item_module.QFileDialog, "getOpenFileName", fake_open_file
    )
    monkeypatch.setattr(
        path_list_editor_module.QFileDialog, "getOpenFileNames", fake_open_files
    )

    def fake_directory(*args, **kwargs):
        folder_calls.append(args)
        return ""

    monkeypatch.setattr(
        path_list_editor_module.QFileDialog,
        "getExistingDirectory",
        fake_directory,
    )
    graph = WorkflowGraph()
    canvas = NodeCanvas(graph, REGISTRY, workspace=tmp_path)

    source_node = graph.add_node("video_source", node_id="source")
    source_def = REGISTRY.get("video_source")
    canvas._activate_node_variant_parameters(source_node, source_def)
    source_item = NodeItem(source_node, source_def, canvas)
    canvas._scene.addItem(source_item)
    browse = source_item._param_widget.findChild(QPushButton)
    assert browse is not None
    browse.click()
    app.processEvents()

    queue_node = graph.add_node("image_input", node_id="queue")
    queue_node.variant = "queue"
    queue_def = REGISTRY.get("image_input")
    canvas._activate_node_variant_parameters(queue_node, queue_def)
    queue_item = NodeItem(queue_node, queue_def, canvas)
    canvas._scene.addItem(queue_item)
    editor = queue_item._param_widget.findChild(path_list_editor_module.PathListEditor)
    assert editor is not None
    editor._add_file_action.trigger()
    assert not open_files_calls
    app.processEvents()

    editor._add_recursive_action.trigger()
    assert not folder_calls
    app.processEvents()

    assert open_file_calls[-1][1] == node_text.translate("视频文件")
    assert open_file_calls[-1][3] == node_text.translate(
        "视频文件 (*.mp4 *.mkv *.mov *.webm *.avi *.m4v *.flv *.ts *.mts *.m2ts);;所有文件 (*)"
    )
    assert open_files_calls[-1][1] == node_text.translate("图片队列")
    assert open_files_calls[-1][3] == node_text.translate(
        "图片文件 (*.png *.jpg *.jpeg *.webp);;所有文件 (*)"
    )
    assert open_files_calls[-1][0] is canvas
    assert folder_calls[-1][0] is canvas
    assert folder_calls[-1][1] == node_text.translate("选择图片文件夹")


def test_main_window_layout_fits_pseudo_text_at_minimum_size(app, pseudo):
    window = MainWindow()
    try:
        window.resize(*MIN_WINDOW_SIZE)
        window.show()
        app.processEvents()
        window.canvas.set_graph(demo_graph())
        app.processEvents()

        status_widgets = (
            window.hint_label,
            window.status_label,
            window.progress_bar,
            window.workspace_label,
        )
        for widget in status_widgets:
            if widget.isVisible():
                assert widget.geometry().right() < window.width()
        assert window.status_label.maximumWidth() <= 320
        assert window.workspace_label.toolTip() == str(window.workspace)
        if window.hint_label.text() != window.hint_label.fullText():
            assert window.hint_label.toolTip() == window.hint_label.fullText()

        toolbar = window.findChild(QToolBar, "main_toolbar")
        assert toolbar is not None
        assert toolbar.width() <= window.width()
        for button in toolbar.findChildren(QToolButton):
            if button.isVisible() and button.width() > 0:
                assert (
                    button.menu() is not None
                    or button.width() + 1 >= button.sizeHint().width()
                )

        for item in window.canvas.node_items.values():
            assert NodeItem.MIN_WIDTH <= item.WIDTH <= NodeItem.MAX_WIDTH

        toast = window._show_hint(
            "这是一个很长的伪本地化提示，用来检查提示卡片宽度以及操作按钮是否挤压正文。",
            "error",
            show_log_directory=True,
            timeout=0,
        )
        app.processEvents()
        app.processEvents()
        assert MIN_CARD_WIDTH <= toast.width() <= window.canvas.width() - 24
        assert toast.label.width() >= 120
        for button in (
            toast.log_button,
            toast.log_directory_button,
            toast.close_button,
        ):
            assert button is not None
            assert button.width() + 1 >= button.sizeHint().width()
        assert toast.label.geometry().right() < toast.log_button.geometry().left()
    finally:
        close_window(app, window)


def test_dialogs_and_preview_fit_pseudo_text(app, pseudo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    available = available_screen_size()
    assert available is not None

    settings_dialog = SettingsDialog(SettingsStore(), Settings(), workspace)
    assert settings_dialog.tool_tree.topLevelItem(0).text(0).startswith("‹")
    dialogs = [
        settings_dialog,
        HistoryDialog(workspace),
        PseudoPinManagerDialog(PseudoPinStore(workspace)),
    ]
    for dialog in dialogs:
        try:
            dialog.show()
            app.processEvents()
            assert dialog.width() <= available[0]
            assert dialog.height() <= available[1]
            assert dialog.minimumSizeHint().width() <= dialog.width() + 1
            for button in dialog.findChildren(QPushButton):
                if button.isVisible() and button.text():
                    assert button.width() + 1 >= button.sizeHint().width()
        finally:
            dialog.close()

    panel = PreviewPanel()
    try:
        panel.resize(250, 400)
        panel.show()
        app.processEvents()
        panel.show_message("这是一条较长的预览提示消息，用于验证窄面板下的布局。")
        app.processEvents()
        assert panel.minimumSizeHint().width() <= panel.width() + 1
    finally:
        panel.close()
