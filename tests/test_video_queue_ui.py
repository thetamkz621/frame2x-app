from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from frame2x import nodes as _nodes  # noqa: F401
from frame2x import tools
from frame2x.core.data import VideoData
from frame2x.gui import theme
from frame2x.gui.main_window import MainWindow
from frame2x.gui.node_info import VideoQueueInfoPanel
from frame2x.gui.path_list_editor import PathListEditor


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance()
    return instance or QApplication([])


@pytest.fixture(autouse=True)
def reset_theme(app):
    theme.apply(app, "dark")
    yield
    theme.apply(app, "dark")


@pytest.fixture(autouse=True)
def ready_environment(monkeypatch, tmp_path):
    report = tools.EnvironmentReport(
        settings_path=tmp_path / "settings.json", settings_error="", tools=()
    )
    monkeypatch.setattr(tools, "check_environment", lambda refresh=False: report)


def test_video_source_queue_mode_has_compact_info_and_preview_selection(app, tmp_path, monkeypatch):
    first = tmp_path / "one.mp4"
    second = tmp_path / "two.mp4"
    first.write_text("x", encoding="utf-8")
    second.write_text("x", encoding="utf-8")

    def fake_from_path(cls, path):
        return VideoData(
            path=Path(path),
            width=1920,
            height=1080,
            fps=24.0,
            duration=12.5,
            codec="h264",
            has_audio=True,
            audio_codec="aac",
        )

    window = MainWindow()
    window.show()
    app.processEvents()
    monkeypatch.setattr(VideoData, "from_path", classmethod(fake_from_path))
    try:
        node_id = next(
            node.id
            for node in window.canvas.graph.nodes.values()
            if node.type == "video_source"
        )
        window.canvas.set_node_variant(node_id, "queue")
        item = window.canvas.node_items[node_id]
        editor = item.param_editor("paths")
        panel = item._info_panel
        assert isinstance(editor, PathListEditor)
        assert isinstance(panel, VideoQueueInfoPanel)
        assert panel.height() == 44
        assert editor.add_menu.parentWidget() is window.canvas
        assert editor.sort_menu.parentWidget() is window.canvas
        editor.set_paths((str(first), str(second)))
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        for button, menu in (
            (editor.add_button, editor.add_menu),
            (editor.sort_button, editor.sort_menu),
        ):
            assert button.menu() is menu
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            app.processEvents()
            desired = editor._menu_position(
                editor._widget_global_rect(button), menu
            )
            assert menu.isVisible()
            assert abs(menu.x() - desired.x()) <= 2
            assert abs(menu.y() - desired.y()) <= 2
            menu.close()
            app.processEvents()
        editor.list_widget.item(1).setSelected(True)
        panel.refresh()
        assert "1920×1080" in panel.label.text()
        assert "H264" in panel.label.text()
        assert editor.list_widget.item(1).text().splitlines()[0].endswith("two.mp4")

        editor.set_item_state(0, "running", "processing")
        assert editor.list_widget.item(0).text().splitlines()[1] == "处理中"
        editor.set_item_state(0, "succeeded")
        assert editor.list_widget.item(0).text().splitlines()[1] == "成功"
        assert panel.height() == 44

        window._set_run_edit_lock(True)
        assert not editor.add_button.isEnabled()
        assert editor.list_widget.isEnabled()
        editor.list_widget.item(0).setSelected(True)
        assert editor.current_path() == first.resolve()
        window._set_run_edit_lock(False)
        assert editor.add_button.isEnabled()
    finally:
        window._dirty = False
        window.close()


def test_image_queue_menus_open_at_the_scaled_button_position(app, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    first = tmp_path / "one.png"
    second = tmp_path / "two.png"
    first.write_bytes(b"x")
    second.write_bytes(b"x")
    window = MainWindow()
    window.show()
    app.processEvents()
    try:
        node_id = window.canvas.add_node("image_input")
        assert node_id is not None
        window.canvas.set_node_variant(node_id, "queue")
        item = window.canvas.node_items[node_id]
        editor = item.param_editor("paths")
        assert isinstance(editor, PathListEditor)
        editor.set_paths((str(first), str(second)))

        for button, menu in (
            (editor.add_button, editor.add_menu),
            (editor.sort_button, editor.sort_menu),
        ):
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            app.processEvents()
            desired = editor._menu_position(
                editor._widget_global_rect(button), menu
            )
            assert abs(menu.x() - desired.x()) <= 2
            assert abs(menu.y() - desired.y()) <= 2
            menu.close()
            app.processEvents()
    finally:
        window._dirty = False
        window.close()


def test_queue_preview_uses_current_selection(app, tmp_path):
    first = tmp_path / "one.mp4"
    second = tmp_path / "two.mp4"
    first.write_text("x", encoding="utf-8")
    second.write_text("x", encoding="utf-8")
    window = MainWindow()
    try:
        controller = window.preview_controller
        resolved = controller._resolve_source(
            "video_source",
            {"paths": (str(first), str(second))},
            "queue",
            tmp_path,
            selected_video=second,
        )
        assert resolved.kind == "video"
        assert resolved.paths == (second,)
        empty = controller._resolve_source(
            "video_source",
            {"paths": (str(first), str(second))},
            "queue",
            tmp_path,
        )
        assert empty.message == "选择队列项以预览视频"
    finally:
        window._dirty = False
        window.close()


def test_main_window_runs_all_queue_items_from_one_source(app, tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QFileDialog

    from frame2x.core.graph import WorkflowGraph

    first = tmp_path / "one.mp4"
    second = tmp_path / "two.mp4"
    first.write_text("x", encoding="utf-8")
    second.write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        tools,
        "probe_video",
        lambda _path: {
            "width": 640,
            "height": 360,
            "fps": 24.0,
            "frame_count": 24,
            "duration": 1.0,
            "has_audio": False,
            "audio_codec": "",
            "codec": "h264",
            "nominal_fps": 24.0,
            "is_vfr": False,
        },
    )
    output_parent = tmp_path / "exports"
    output_parent.mkdir()
    monkeypatch.setattr(
        QFileDialog,
        "getExistingDirectory",
        lambda *_args, **_kwargs: str(output_parent),
    )
    graph = WorkflowGraph()
    node = graph.add_node(
        "video_source",
        node_id="source",
        parameters={"paths": (str(first), str(second))},
    )
    node.variant = "queue"
    window = MainWindow()
    window.show()
    app.processEvents()
    try:
        window.canvas.set_graph(graph)
        window._start_run(None)
        for _ in range(200):
            app.processEvents()
            if not window._running:
                break
            QTest.qWait(10)
        assert not window._running
        editor = window.canvas.node_items["source"].param_editor("paths")
        texts = [
            editor.list_widget.item(index).text().splitlines()[1]
            for index in range(editor.list_widget.count())
        ]
        assert texts == ["成功", "成功"]
        assert window._batch_plan is not None
        assert window._batch_plan.output_root.parent == output_parent.resolve()
    finally:
        window._dirty = False
        window.close()
