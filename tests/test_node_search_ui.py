from __future__ import annotations

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QInputMethodEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from frame2x import nodes as _nodes  # noqa: F401
from frame2x import tools
from frame2x.gui import theme
from frame2x.gui.main_window import MainWindow
from frame2x.gui.node_item import NodeItem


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


def close_window(window):
    window._dirty = False
    window.close()


def test_search_lists_addable_nodes_and_empty_state(app):
    window = MainWindow()
    window.show()
    app.processEvents()
    try:
        window.show_node_search()
        app.processEvents()
        popup = window._node_search_popup
        assert popup is not None and popup.isVisible()
        assert popup.isWindow()
        assert popup.parentWidget() is window
        assert popup.tree.topLevelItemCount() == 16
        names = [
            popup.tree.topLevelItem(index).text(0)
            for index in range(popup.tree.topLevelItemCount())
        ]
        assert "视频输入" in names
        assert "节点组" not in names

        popup.search.setText("不存在的节点")
        app.processEvents()
        assert popup.tree.isHidden()
        assert not popup.empty_label.isHidden()
        before = len(window.canvas.graph.nodes)
        QTest.keyClick(popup.search, Qt.Key.Key_Return)
        app.processEvents()
        assert len(window.canvas.graph.nodes) == before
        assert window._node_search_popup is popup
    finally:
        close_window(window)


def test_search_keyboard_selection_and_escape(app):
    window = MainWindow()
    window.show()
    app.processEvents()
    try:
        window.show_node_search()
        app.processEvents()
        popup = window._node_search_popup
        popup.search.setText("视频")
        app.processEvents()
        assert popup.tree.topLevelItemCount() >= 2
        first = popup.tree.currentItem()
        QTest.keyClick(popup.search, Qt.Key.Key_Down)
        assert popup.tree.currentItem() is not first
        QTest.keyClick(popup.search, Qt.Key.Key_Escape)
        app.processEvents()
        assert window._node_search_popup is None
    finally:
        close_window(window)


def test_enter_adds_at_scene_position_and_is_one_undo_step(app):
    window = MainWindow()
    window.show()
    app.processEvents()
    try:
        canvas = window.canvas
        before_ids = set(canvas.graph.nodes)
        before_count = len(canvas.graph.nodes)
        before_undo = canvas.undo_stack.count()
        anchor = QPointF(240.0, 170.0)
        window.show_node_search(anchor)
        app.processEvents()
        popup = window._node_search_popup
        popup.search.setText("Real-CUGAN")
        app.processEvents()
        QTest.keyClick(popup.search, Qt.Key.Key_Return)
        app.processEvents()
        app.processEvents()

        assert len(canvas.graph.nodes) == before_count + 1
        added_id = next(iter(set(canvas.graph.nodes) - before_ids))
        node = canvas.graph.nodes[added_id]
        offset = (before_count % 6) * 24.0
        assert node.position == pytest.approx(
            (
                anchor.x() - NodeItem.WIDTH / 2 + offset,
                anchor.y() - 80.0 + offset,
            )
        )
        assert canvas.selected_node_ids() == [added_id]
        assert canvas.undo_stack.count() == before_undo + 1
        canvas.undo_stack.undo()
        assert added_id not in canvas.graph.nodes
    finally:
        close_window(window)


def test_input_method_composition_does_not_submit(app):
    window = MainWindow()
    window.show()
    app.processEvents()
    try:
        window.show_node_search()
        app.processEvents()
        popup = window._node_search_popup
        before = len(window.canvas.graph.nodes)
        QApplication.sendEvent(popup.search, QInputMethodEvent("视频", []))
        QTest.keyClick(popup.search, Qt.Key.Key_Return)
        app.processEvents()
        assert len(window.canvas.graph.nodes) == before
        assert window._node_search_popup is popup
    finally:
        close_window(window)


def test_toolbar_and_canvas_shortcut_open_search_without_stealing_editors(app):
    window = MainWindow()
    window.show()
    app.processEvents()
    try:
        assert window.action_search_nodes.shortcut().toString() == "Ctrl+K"
        assert (
            window.action_search_nodes.shortcutContext()
            == Qt.ShortcutContext.WidgetShortcut
        )
        assert window.add_button.menu() is window.add_menu
        assert (
            window.add_button.popupMode()
            == window.add_button.ToolButtonPopupMode.InstantPopup
        )
        window._populate_add_menu()
        assert window.add_menu.actions()[0].text() == "搜索节点…"
        window.add_menu.actions()[0].trigger()
        app.processEvents()
        popup = window._node_search_popup
        assert popup is not None and popup.isVisible()
        button_top = window.add_button.mapToGlobal(window.add_button.rect().topLeft())
        button_bottom = window.add_button.mapToGlobal(window.add_button.rect().bottomLeft())
        assert popup.y() >= button_bottom.y() or popup.geometry().bottom() <= button_top.y()
        popup.close()
        app.processEvents()

        canvas = window.canvas
        canvas.setFocus()
        app.processEvents()
        QTest.keyClick(canvas, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert window._node_search_popup is not None
        window._node_search_popup.close()
        app.processEvents()

        source_item = next(
            item for item in canvas.node_items.values() if item.node.type == "video_source"
        )
        line_edit = source_item._param_widget.findChild(QLineEdit)
        assert line_edit is not None
        line_edit.setFocus()
        app.processEvents()
        QTest.keyClick(line_edit, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        assert window._node_search_popup is None
    finally:
        close_window(window)


def test_blank_canvas_menu_opens_search_and_run_lock_closes_it(app):
    window = MainWindow()
    window.show()
    app.processEvents()
    try:
        canvas = window.canvas
        menu = canvas._build_blank_menu(QPointF(80.0, 90.0))
        assert menu.actions()[0].text() == "搜索节点…"
        menu.actions()[0].trigger()
        menu.close()
        app.processEvents()
        assert window._node_search_popup is not None

        window._set_run_edit_lock(True)
        app.processEvents()
        assert window._node_search_popup is None
        assert not window.add_button.isEnabled()
        assert not window.action_search_nodes.isEnabled()
        window.show_node_search()
        assert window._node_search_popup is None
        window._set_run_edit_lock(False)
        assert window.add_button.isEnabled()
        assert window.action_search_nodes.isEnabled()
    finally:
        close_window(window)


def test_double_click_adds_node(app):
    window = MainWindow()
    window.show()
    app.processEvents()
    try:
        before = set(window.canvas.graph.nodes)
        window.show_node_search()
        app.processEvents()
        popup = window._node_search_popup
        popup.search.setText("CAIN")
        app.processEvents()
        item = popup.tree.topLevelItem(0)
        rect = popup.tree.visualItemRect(item)
        QTest.mouseClick(
            popup.tree.viewport(),
            Qt.MouseButton.LeftButton,
            pos=rect.center(),
        )
        QTest.mouseDClick(
            popup.tree.viewport(),
            Qt.MouseButton.LeftButton,
            pos=rect.center(),
        )
        app.processEvents()
        app.processEvents()
        added = set(window.canvas.graph.nodes) - before
        assert len(added) == 1
        assert window.canvas.graph.nodes[next(iter(added))].type == "cain"
    finally:
        close_window(window)


def test_search_entries_follow_interface_language(app):
    from frame2x.gui.translations import language_controller

    window = MainWindow()
    window.show()
    app.processEvents()
    try:
        language_controller(app).apply("en_US")
        window.show_node_search()
        app.processEvents()
        popup = window._node_search_popup
        assert any(
            popup.tree.topLevelItem(index).text(0) == "Video input"
            for index in range(popup.tree.topLevelItemCount())
        )
        popup.search.setText("video input")
        app.processEvents()
        assert popup._results[0].type_id == "video_source"
        popup.close()
        app.processEvents()

        language_controller(app).apply("zh_CN")
        window.show_node_search()
        app.processEvents()
        assert any(
            entry.name == "视频输入"
            for entry in window._node_search_popup._entries
        )
    finally:
        language_controller(app).apply("zh_CN")
        close_window(window)
