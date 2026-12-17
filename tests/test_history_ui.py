"""History dialog action layout and contextual-menu behavior."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QPushButton

from frame2x import nodes  # noqa: F401  (registers built-in nodes)
from frame2x.core.graph import WorkflowGraph
from frame2x.core.history import (
    MISSING,
    ArtifactRecord,
    ExecutionRecord,
    HistoryStore,
    RunHistory,
)
from frame2x.core.run_log import RunLogWriter
from frame2x.gui.history import HistoryDialog
from frame2x.gui.translations import install_translator


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance()
    return instance if instance is not None else QApplication([])


@pytest.fixture(autouse=True)
def chinese_language(app):
    install_translator(app, "zh_CN")
    yield
    install_translator(app, "zh_CN")


def menu_labels(menu) -> list[str]:
    assert menu is not None
    return [action.text() for action in menu.actions() if not action.isSeparator()]


def build_dialog(app, tmp_path) -> HistoryDialog:
    store = HistoryStore(tmp_path)
    graph = WorkflowGraph()
    graph.add_node("video_source", node_id="source")
    snapshot = graph.to_dict()

    available_path = tmp_path / "outputs" / "clip.mp4"
    available_path.parent.mkdir(parents=True)
    available_path.write_bytes(b"video")
    stat = available_path.stat()
    available = ArtifactRecord(
        id="r1:source:video",
        node_id="source",
        port="video",
        type="video",
        path=available_path,
        lifetime="persistent",
        size=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
    )
    missing = ArtifactRecord(
        id="r1:source:missing",
        node_id="source",
        port="missing",
        type="video",
        path=tmp_path / "outputs" / "missing.mp4",
        status=MISSING,
    )
    store.save(
        RunHistory(
            run_id="r1",
            state="succeeded",
            started_at=100.0,
            ended_at=101.0,
            workflow_id=graph.workflow_id,
            workflow_revision=1,
            graph_digest=graph.digest(),
            workflow_snapshot=snapshot,
            execution_snapshot=snapshot,
            records=[
                ExecutionRecord(
                    node_id="source",
                    node_type="video_source",
                    label="视频输入",
                    state="succeeded",
                    message="完成",
                    outputs={"video": {"label": "视频", "type": "video", "value": {"path": str(available_path)}}},
                    artifacts=[available, missing],
                )
            ],
        )
    )
    writer = RunLogWriter(store.log_path("r1"), "r1", 100.0)
    writer.write("source", "视频输入", "日志内容")
    writer.finish("succeeded")

    store.save(
        RunHistory(
            run_id="minimal",
            state="failed",
            started_at=60.0,
            ended_at=61.0,
            records=[
                ExecutionRecord(
                    node_id="source",
                    node_type="video_source",
                    label="视频输入",
                    state="failed",
                )
            ],
        )
    )
    store.save(
        RunHistory(
            run_id="pinned-run",
            state="failed",
            started_at=50.0,
            ended_at=51.0,
        )
    )

    dialog = HistoryDialog(tmp_path)
    dialog._pinned_run_ids = {"pinned-run"}
    dialog._sync_buttons()
    dialog.show()
    app.processEvents()
    return dialog


def run_index(dialog: HistoryDialog, run_id: str) -> int:
    for index in range(dialog.run_list.count()):
        if run_id in dialog.run_list.item(index).text():
            return index
    raise AssertionError(f"run not listed: {run_id}")


def test_history_dialog_common_buttons_and_footer(app, tmp_path):
    dialog = build_dialog(app, tmp_path)
    try:
        buttons = dialog.findChildren(QPushButton)
        assert {button.text() for button in buttons} == {
            "打开产物",
            "打开所在目录",
            "恢复到画布…",
            "查看日志…",
            "关闭",
        }
        common = (
            dialog.open_button,
            dialog.reveal_button,
            dialog.restore_button,
            dialog.log_button,
        )
        assert len({button.y() for button in common}) == 1
        assert dialog.close_button.y() > common[0].y()
        assert dialog.close_button.x() > dialog.width() / 2
        assert not dialog.refresh_button.icon().isNull()
        assert dialog.refresh_button.text() == ""
        assert dialog.refresh_button.toolTip() == "刷新"

        r1 = run_index(dialog, "r1")
        dialog.run_list.setCurrentRow(r1)
        app.processEvents()
        assert dialog.restore_button.isEnabled()
        assert dialog.log_button.isEnabled()
        assert not dialog.open_button.isEnabled()
        assert not dialog.reveal_button.isEnabled()

        node_item = dialog.tree.topLevelItem(0)
        dialog.tree.setCurrentItem(node_item.child(0))
        app.processEvents()
        assert dialog.open_button.isEnabled()
        assert dialog.reveal_button.isEnabled()
        assert dialog.restore_button.isEnabled()
        assert dialog.log_button.isEnabled()
    finally:
        dialog.close()


def test_history_artifact_context_menu_lists_only_available_actions(app, tmp_path):
    dialog = build_dialog(app, tmp_path)
    try:
        node_item = dialog.tree.topLevelItem(0)
        available_item = node_item.child(0)
        missing_item = node_item.child(1)

        menu = dialog._build_tree_context_menu(
            dialog.tree.visualItemRect(available_item).center()
        )
        assert dialog.tree.currentItem() is available_item
        assert menu_labels(menu) == [
            "打开产物",
            "打开所在目录",
            "导出产物…",
            "复制路径",
            "删除产物…",
        ]
        QApplication.clipboard().clear()
        copy_action = next(
            action for action in menu.actions() if action.text() == "复制路径"
        )
        copy_action.trigger()
        artifact = available_item.data(0, Qt.ItemDataRole.UserRole)
        assert isinstance(artifact, ArtifactRecord)
        assert QApplication.clipboard().text() == str(artifact.path)

        menu = dialog._build_tree_context_menu(
            dialog.tree.visualItemRect(missing_item).center()
        )
        assert dialog.tree.currentItem() is missing_item
        assert menu_labels(menu) == ["复制路径"]
    finally:
        dialog.close()


def test_history_record_context_menu_filters_pseudo_action(app, tmp_path):
    dialog = build_dialog(app, tmp_path)
    try:
        record_item = dialog.tree.topLevelItem(0)
        menu = dialog._build_tree_context_menu(
            dialog.tree.visualItemRect(record_item).center()
        )
        assert dialog.tree.currentItem() is record_item
        assert menu_labels(menu) == [
            "实例化为历史节点",
            "查看日志…",
            "恢复到画布…",
        ]

        minimal = run_index(dialog, "minimal")
        dialog.run_list.setCurrentRow(minimal)
        app.processEvents()
        minimal_record = dialog.tree.topLevelItem(0)
        assert (
            dialog._build_tree_context_menu(
                dialog.tree.visualItemRect(minimal_record).center()
            )
            is None
        )
    finally:
        dialog.close()


def test_history_run_context_menu_hides_unavailable_item_actions(app, tmp_path):
    dialog = build_dialog(app, tmp_path)
    try:
        r1 = run_index(dialog, "r1")
        dialog.run_list.setCurrentRow(r1)
        menu = dialog._build_run_context_menu(
            dialog.run_list.visualItemRect(dialog.run_list.item(r1)).center()
        )
        assert menu_labels(menu) == [
            "恢复到画布…",
            "查看日志…",
            "删除记录…",
            "清空历史…",
        ]

        pinned = run_index(dialog, "pinned-run")
        dialog.run_list.setCurrentRow(pinned)
        menu = dialog._build_run_context_menu(
            dialog.run_list.visualItemRect(dialog.run_list.item(pinned)).center()
        )
        assert menu_labels(menu) == ["清空历史…"]
    finally:
        dialog.close()


def test_history_blank_context_menu_keeps_selection(app, tmp_path):
    dialog = build_dialog(app, tmp_path)
    try:
        r1 = run_index(dialog, "r1")
        dialog.run_list.setCurrentRow(r1)
        record_item = dialog.tree.topLevelItem(0)
        dialog.tree.setCurrentItem(record_item)
        app.processEvents()

        blank_run_pos = QPoint(5, max(5, dialog.run_list.viewport().height() - 5))
        menu = dialog._build_run_context_menu(blank_run_pos)
        assert dialog.run_list.currentRow() == r1
        assert menu_labels(menu) == ["刷新", "清空历史…"]

        blank_tree_pos = QPoint(5, max(5, dialog.tree.viewport().height() - 5))
        menu = dialog._build_tree_context_menu(blank_tree_pos)
        assert dialog.tree.currentItem() is record_item
        assert menu_labels(menu) == ["刷新", "展开全部", "折叠全部"]
    finally:
        dialog.close()
