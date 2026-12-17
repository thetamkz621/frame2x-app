"""Read-only viewer for the persisted execution history."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from PySide6.QtCore import QCoreApplication, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from ..core.history import (
    AVAILABLE,
    DELETED,
    MISSING,
    RELEASED,
    ArtifactInUseError,
    ArtifactRecord,
    ExecutionRecord,
    HistoryStore,
    RunHistory,
)
from ..core.pseudo import (
    PseudoError,
    PseudoPinStore,
    PseudoSnapshot,
    pseudo_output_is_optional,
)
from ..core.registry import REGISTRY
from ..core.run_log import format_run_log
from . import node_text
from .formatting import format_bytes, format_timestamp
from .layout import fit_dialog_to_screen


def state_label(state: str) -> str:
    return {
        "idle": QCoreApplication.translate("HistoryDialog", "空闲"),
        "queued": QCoreApplication.translate("HistoryDialog", "排队"),
        "running": QCoreApplication.translate("HistoryDialog", "运行中"),
        "cancelling": QCoreApplication.translate("HistoryDialog", "正在取消"),
        "skipped": QCoreApplication.translate("HistoryDialog", "已跳过"),
        "succeeded": QCoreApplication.translate("HistoryDialog", "成功"),
        "cached": QCoreApplication.translate("HistoryDialog", "缓存命中"),
        "replayed": QCoreApplication.translate("HistoryDialog", "历史产物"),
        "failed": QCoreApplication.translate("HistoryDialog", "失败"),
        "blocked": QCoreApplication.translate("HistoryDialog", "已阻断"),
        "cancelled": QCoreApplication.translate("HistoryDialog", "已取消"),
        "interrupted": QCoreApplication.translate("HistoryDialog", "已中断"),
    }.get(state, state)


def status_label(status: str) -> str:
    return {
        AVAILABLE: QCoreApplication.translate("HistoryDialog", "可用"),
        RELEASED: QCoreApplication.translate("HistoryDialog", "已释放"),
        DELETED: QCoreApplication.translate("HistoryDialog", "已删除"),
        MISSING: QCoreApplication.translate("HistoryDialog", "丢失"),
    }.get(status, status)




class MultiSelectFilterButton(QToolButton):
    """Compact tool button with a checkable filter menu."""

    changed = Signal()

    def __init__(self, title: str, parent=None) -> None:
        super().__init__(parent)
        self._title = title
        self._options: list[tuple[str, str]] = []
        self._selected: set[str] = set()
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self._full_text = title
        self.setMinimumWidth(
            min(220, max(96, self.fontMetrics().horizontalAdvance(title) + 40))
        )

        self._menu = QMenu(self)
        self._scroll = QScrollArea(self._menu)
        self._scroll.setWidgetResizable(True)
        self._scroll.setMinimumWidth(180)
        self._scroll.setMaximumHeight(360)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._content = QWidget()
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(8, 6, 8, 6)
        self._content_layout.setSpacing(4)
        self._scroll.setWidget(self._content)
        action = QWidgetAction(self._menu)
        action.setDefaultWidget(self._scroll)
        self._menu.addAction(action)
        self.setMenu(self._menu)
        self._update_text()

    def set_options(
        self,
        options: list[tuple[str, str]] | tuple[tuple[str, str], ...],
        *,
        selected: set[str] | None = None,
    ) -> None:
        previous = set(self._selected) if selected is None else set(selected)
        self._options = [(str(value), str(label)) for value, label in options]
        valid = {value for value, _label in self._options}
        self._selected = previous & valid
        while self._content_layout.count():
            item = self._content_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for value, label in self._options:
            checkbox = QCheckBox(label)
            checkbox.setToolTip(label)
            checkbox.setChecked(value in self._selected)
            checkbox.toggled.connect(
                lambda checked, option=value: self._set_option(option, checked)
            )
            self._content_layout.addWidget(checkbox)
        self._content_layout.addStretch(1)
        height = min(360, max(44, 32 * len(self._options) + 16))
        self._scroll.setFixedHeight(height)
        option_width = max(
            (
                self.fontMetrics().horizontalAdvance(label) + 40
                for _value, label in self._options
            ),
            default=0,
        )
        self._scroll.setMinimumWidth(min(360, max(180, option_width)))
        self.setMinimumWidth(
            min(260, max(self.minimumWidth(), option_width + 18))
        )
        self._update_text()

    def selected_values(self) -> tuple[str, ...]:
        return tuple(value for value, _label in self._options if value in self._selected)

    def set_checked_values(self, values: set[str] | tuple[str, ...]) -> None:
        valid = {value for value, _label in self._options}
        self._selected = set(values) & valid
        for index in range(self._content_layout.count()):
            widget = self._content_layout.itemAt(index).widget()
            if not isinstance(widget, QCheckBox):
                continue
            value = self._options[index][0]
            widget.blockSignals(True)
            widget.setChecked(value in self._selected)
            widget.blockSignals(False)
        self._update_text()
        self.changed.emit()

    def _set_option(self, value: str, checked: bool) -> None:
        if checked:
            self._selected.add(value)
        else:
            self._selected.discard(value)
        self._update_text()
        self.changed.emit()

    def _update_text(self) -> None:
        labels = [
            label for value, label in self._options if value in self._selected
        ]
        if not labels:
            text = QCoreApplication.translate("HistoryDialog", "{}：全部").format(
                self._title
            )
        elif len(labels) <= 2:
            text = QCoreApplication.translate("HistoryDialog", "{}：{}").format(
                self._title, ", ".join(labels)
            )
        else:
            text = QCoreApplication.translate("HistoryDialog", "{}：{} +{}").format(
                self._title,
                ", ".join(labels[:2]),
                len(labels) - 2,
            )
        self._full_text = text
        self._refresh_text()

    def _refresh_text(self) -> None:
        width = max(40, self.width() - 26) if self.width() > 0 else 1000
        self.setText(
            self.fontMetrics().elidedText(
                self._full_text, Qt.TextElideMode.ElideRight, width
            )
        )
        self.setToolTip(self._full_text)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh_text()


class RunLogDialog(QDialog):
    """Read-only viewer for one structured run log."""

    def __init__(self, store: HistoryStore, run_id: str, parent=None) -> None:
        super().__init__(parent)
        self.store = store
        self.run_id = run_id
        self.entries = store.load_log(run_id)
        self.setWindowTitle(self.tr("运行日志 · {}").format(run_id))
        layout = QVBoxLayout(self)
        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(self.tr("搜索日志…"))
        self.search.textChanged.connect(self._render)
        filters.addWidget(self.search, 1)
        export = QPushButton(self.tr("导出日志…"))
        export.clicked.connect(self._export)
        filters.addWidget(export)
        layout.addLayout(filters)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        layout.addWidget(self.text, 1)
        close = QPushButton(self.tr("关闭"))
        close.clicked.connect(self.accept)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        fit_dialog_to_screen(self, (760, 520), minimum=(480, 320))
        self._render()

    def _render(self) -> None:
        needle = self.search.text().strip().lower()
        entries = [
            entry
            for entry in self.entries
            if not needle
            or needle
            in f"{entry.node_id} {entry.label} {entry.message}".lower()
        ]
        self.text.setPlainText(format_run_log(entries))

    def _export(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(
            self,
            self.tr("导出运行日志"),
            str(Path.home() / f"{self.run_id}.log.txt"),
            self.tr("日志文件 (*.txt);;所有文件 (*)"),
        )
        if not filename:
            return
        try:
            Path(filename).write_text(
                format_run_log(self.entries), encoding="utf-8"
            )
        except OSError as exc:
            QMessageBox.critical(self, self.tr("导出失败"), str(exc))


class HistoryDialog(QDialog):
    """Lists execution records and the state of their artifacts."""

    def __init__(
        self,
        workspace: str | Path,
        parent=None,
        *,
        workflow_id: str = "",
        session_id: str = "",
        workflow_graph=None,
        initial_run_id: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("执行历史"))
        self.store = HistoryStore(workspace)
        self.pin_store = PseudoPinStore(
            workspace,
            workflow_id=workflow_id,
            session_id=session_id,
            workflow_graph=workflow_graph,
        )
        self.workflow_id = str(workflow_id)
        self.initial_run_id = initial_run_id
        self._runs: list[RunHistory] = []
        self._filtered_runs: list[RunHistory] = []
        self._pinned_run_ids: set[str] = set()
        self.restored_run: RunHistory | None = None
        self.pseudo_snapshot: PseudoSnapshot | None = None

        layout = QVBoxLayout(self)
        self.summary = QLabel("")
        self.summary.setObjectName("hintLabel")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        filters = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(self.tr("搜索节点、运行或产物…"))
        self.search_edit.textChanged.connect(self._apply_filter)
        filters.addWidget(self.search_edit, 2)

        self.status_filter = MultiSelectFilterButton(self.tr("状态"))
        self.status_filter.setToolTip(self.tr("选择一种或多种运行状态"))
        self.status_filter.set_options(
            [
                (state, state_label(state))
                for state in ("succeeded", "failed", "cancelled", "interrupted")
            ]
        )
        self.status_filter.changed.connect(self._apply_filter)
        filters.addWidget(self.status_filter, 1)

        self.workflow_filter = QComboBox()
        if self.workflow_id:
            self.workflow_filter.addItem(self.tr("当前工作流"), "current")
            self.workflow_filter.addItem(self.tr("全部工作流"), "all")
        else:
            self.workflow_filter.addItem(self.tr("全部工作流"), "all")
        self.workflow_filter.currentIndexChanged.connect(self._apply_filter)
        filters.addWidget(self.workflow_filter, 1)

        self.node_filter = MultiSelectFilterButton(self.tr("节点"))
        self.node_filter.setToolTip(self.tr("按节点定义类型选择一种或多种节点"))
        self.node_filter.changed.connect(self._apply_filter)
        filters.addWidget(self.node_filter, 1)
        layout.addLayout(filters)

        content = QHBoxLayout()
        self.run_list = QListWidget()
        run_sample = (
            f"2026-12-17 21:00:00 · {state_label('succeeded')} · run-00000000"
        )
        self.run_list.setMinimumWidth(
            min(340, max(220, self.run_list.fontMetrics().horizontalAdvance(run_sample) + 28))
        )
        self.run_list.currentRowChanged.connect(self._show_run_row)
        content.addWidget(self.run_list, 1)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(
            [self.tr("节点 / 产物"), self.tr("状态"), self.tr("路径")]
        )
        self.tree.setRootIsDecorated(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.currentItemChanged.connect(self._sync_buttons)
        content.addWidget(self.tree, 3)
        layout.addLayout(content, 1)

        artifact_actions = QHBoxLayout()
        self.open_button = QPushButton(self.tr("打开产物"))
        self.open_button.clicked.connect(self._open_artifact)
        self.reveal_button = QPushButton(self.tr("打开所在目录"))
        self.reveal_button.clicked.connect(self._reveal_artifact)
        self.export_button = QPushButton(self.tr("导出产物…"))
        self.export_button.clicked.connect(self._export_artifact)
        self.delete_button = QPushButton(self.tr("删除产物"))
        self.delete_button.clicked.connect(self._delete_artifact)
        artifact_actions.addWidget(self.open_button)
        artifact_actions.addWidget(self.reveal_button)
        artifact_actions.addWidget(self.export_button)
        artifact_actions.addWidget(self.delete_button)
        artifact_actions.addStretch(1)
        layout.addLayout(artifact_actions)

        run_actions = QHBoxLayout()
        self.restore_button = QPushButton(self.tr("恢复到画布…"))
        self.restore_button.clicked.connect(self._restore_run)
        self.log_button = QPushButton(self.tr("查看日志…"))
        self.log_button.clicked.connect(self._view_log)
        self.pseudo_button = QPushButton(self.tr("实例化为历史节点"))
        self.pseudo_button.clicked.connect(self._instantiate_pseudo)
        run_actions.addWidget(self.restore_button)
        run_actions.addWidget(self.log_button)
        run_actions.addWidget(self.pseudo_button)
        run_actions.addStretch(1)
        layout.addLayout(run_actions)

        management_actions = QHBoxLayout()
        refresh = QPushButton(self.tr("刷新"))
        refresh.clicked.connect(self.reload)
        self.delete_history_button = QPushButton(self.tr("删除记录"))
        self.delete_history_button.clicked.connect(self._delete_selected_history)
        self.clear_history_button = QPushButton(self.tr("清空历史…"))
        self.clear_history_button.clicked.connect(self._clear_history)
        close = QPushButton(self.tr("关闭"))
        close.clicked.connect(self.accept)
        management_actions.addWidget(refresh)
        management_actions.addWidget(self.delete_history_button)
        management_actions.addWidget(self.clear_history_button)
        management_actions.addStretch(1)
        management_actions.addWidget(close)
        layout.addLayout(management_actions)

        self.reload()
        fit_dialog_to_screen(self, (1040, 620), minimum=(760, 460))

    # ------------------------------------------------------------------ data
    def reload(self) -> None:
        selected = self.selected_run()
        selected_run_id = selected.run_id if selected is not None else None
        self._runs = self.store.load_all()
        self._pinned_run_ids = self.pin_store.protected_run_ids()
        self._refresh_node_filter()
        self._apply_filter(selected_run_id=selected_run_id)

    def _refresh_node_filter(self) -> None:
        selected = set(self.node_filter.selected_values())
        nodes: dict[str, str] = {}
        for run in self._runs:
            for record in run.records:
                node_type = str(record.node_type or "")
                if node_type and node_type not in nodes:
                    nodes[node_type] = self._node_type_label(record)
        label_counts: dict[str, int] = {}
        for label in nodes.values():
            label_counts[label] = label_counts.get(label, 0) + 1
        options = []
        for node_type, label in sorted(
            nodes.items(), key=lambda item: (item[1].lower(), item[0])
        ):
            display = (
                f"{label} ({node_type})"
                if label_counts.get(label, 0) > 1
                else label
            )
            options.append((node_type, display))
        self.node_filter.set_options(options, selected=selected)
        self.node_filter.setEnabled(bool(options))

    @staticmethod
    def _node_type_label(record: ExecutionRecord) -> str:
        definition = REGISTRY.get(record.node_type, record.definition_version)
        if definition is not None:
            return node_text.translate(definition.label)
        return record.label or record.node_type or "?"

    def _workflow_selected(self, item_workflow_id: str) -> bool:
        mode = str(self.workflow_filter.currentData() or "all")
        return mode == "all" or not self.workflow_id or item_workflow_id == self.workflow_id

    def _run_matches(
        self,
        run: RunHistory,
        *,
        statuses: set[str],
        node_types: set[str],
        needle: str,
    ) -> bool:
        if statuses and run.state not in statuses:
            return False
        if node_types and not any(
            record.node_type in node_types for record in run.records
        ):
            return False
        if not needle:
            return True
        values: list[object] = [
            run.run_id,
            run.state,
            run.error,
            run.workflow_id,
            run.graph_digest,
        ]
        for record in run.records:
            values.extend(
                (
                    record.node_id,
                    record.node_type,
                    self._node_type_label(record),
                    record.label,
                    record.message,
                    record.error,
                    record.variant,
                    record.execution_id,
                    json.dumps(
                        record.parameters,
                        ensure_ascii=False,
                        sort_keys=True,
                        default=str,
                    ),
                    json.dumps(
                        record.inputs,
                        ensure_ascii=False,
                        sort_keys=True,
                        default=str,
                    ),
                )
            )
            for artifact in record.artifacts:
                values.extend((artifact.id, artifact.path.name, str(artifact.path)))
        haystack = "\n".join(str(value) for value in values if value).lower()
        return needle in haystack

    def _apply_filter(self, *_args, selected_run_id: str | None = None) -> None:
        if selected_run_id is None:
            selected = self.selected_run()
            if selected is not None:
                selected_run_id = selected.run_id
        statuses = set(self.status_filter.selected_values())
        node_types = set(self.node_filter.selected_values())
        needle = self.search_edit.text().strip().lower()
        self._filtered_runs = [
            run
            for run in self._runs
            if self._workflow_selected(run.workflow_id)
            and self._run_matches(
                run,
                statuses=statuses,
                node_types=node_types,
                needle=needle,
            )
        ]
        self._filtered_runs.sort(
            key=lambda run: (run.started_at, run.run_id), reverse=True
        )

        self.run_list.blockSignals(True)
        self.run_list.clear()
        for run in self._filtered_runs:
            stamp = format_timestamp(run.started_at)
            item = QListWidgetItem(
                f"{stamp} · {state_label(run.state)} · {run.run_id}"
            )
            item.setData(Qt.ItemDataRole.UserRole, run.run_id)
            lines = [
                self.tr("工作流: {}").format(run.workflow_id or "-"),
                self.tr("节点记录: {}").format(len(run.records)),
                self.tr("用时: {:.1f}s").format(run.duration),
            ]
            if run.error:
                lines.append(run.error)
            item.setToolTip("\n".join(lines))
            self.run_list.addItem(item)
        self.run_list.blockSignals(False)

        if not self._runs:
            self.summary.setText(self.tr("暂无执行历史"))
            self.tree.clear()
            self._sync_buttons()
            return
        if not self._filtered_runs:
            self.summary.setText(
                self.tr("没有匹配的执行记录 · 共 {} 条").format(len(self._runs))
            )
            self.tree.clear()
            self._sync_buttons()
            return
        available_bytes = sum(
            artifact.size
            for run in self._filtered_runs
            for record in run.records
            for artifact in record.artifacts
            if artifact.status == AVAILABLE
        )
        self.summary.setText(
            self.tr("显示 {} / {} 条执行记录 · 可用产物 {} · {}").format(
                len(self._filtered_runs),
                len(self._runs),
                format_bytes(available_bytes),
                self.store.root,
            )
        )

        row = 0
        if self.initial_run_id:
            row = next(
                (
                    index
                    for index, run in enumerate(self._filtered_runs)
                    if run.run_id == self.initial_run_id
                ),
                0,
            )
            self.initial_run_id = None
        elif selected_run_id is not None:
            row = next(
                (
                    index
                    for index, run in enumerate(self._filtered_runs)
                    if run.run_id == selected_run_id
                ),
                0,
            )
        self.run_list.setCurrentRow(row)
        self._show_run_row(row)

    def selected_run(self) -> RunHistory | None:
        row = self.run_list.currentRow()
        if row < 0 or row >= len(self._filtered_runs):
            return None
        return self._filtered_runs[row]

    def current_run_id(self) -> str | None:
        run = self.selected_run()
        return run.run_id if run is not None else None

    def _show_run_row(self, row: int) -> None:
        self.tree.clear()
        if row < 0 or row >= len(self._filtered_runs):
            self._sync_buttons()
            return
        self._show_run(self._filtered_runs[row])

    def _show_run(self, run: RunHistory) -> None:
        matching_types = set(self.node_filter.selected_values())
        matching_item: QTreeWidgetItem | None = None
        for record in run.records:
            node_item = QTreeWidgetItem(
                [
                    f"{record.label} ({record.node_type})",
                    state_label(record.state),
                    record.message,
                ]
            )
            node_item.setData(0, Qt.ItemDataRole.UserRole, record)
            node_item.setToolTip(0, self._record_tooltip(record))
            node_item.setToolTip(2, record.error or record.message)
            self.tree.addTopLevelItem(node_item)
            if (
                matching_item is None
                and matching_types
                and record.node_type in matching_types
            ):
                matching_item = node_item
            for artifact in record.artifacts:
                child = QTreeWidgetItem(
                    [
                        f"{artifact.port} · {artifact.type}",
                        status_label(artifact.status),
                        str(artifact.path),
                    ]
                )
                child.setData(0, Qt.ItemDataRole.UserRole, artifact)
                child.setToolTip(0, self._artifact_tooltip(artifact))
                child.setToolTip(2, str(artifact.path))
                node_item.addChild(child)
            node_item.setExpanded(True)
        if run.error:
            error_item = QTreeWidgetItem([self.tr("运行错误"), "", run.error])
            self.tree.addTopLevelItem(error_item)
        if matching_item is not None:
            self.tree.setCurrentItem(matching_item)
        self.tree.resizeColumnToContents(0)
        self._sync_buttons()

    def _record_tooltip(self, record: ExecutionRecord) -> str:
        lines = [
            self.tr("节点: {}").format(record.node_id),
            self.tr("执行 ID: {}").format(record.execution_id or "-"),
            self.tr("定义版本: {}").format(record.definition_version),
            self.tr("输入模式: {}").format(record.variant or self.tr("默认")),
            self.tr("耗时: {:.2f}s").format(record.duration),
        ]
        if record.parameters:
            lines.append(self.tr("参数:"))
            lines.append(
                json.dumps(
                    record.parameters,
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                )
            )
        if record.inputs:
            lines.append(self.tr("输入来源:"))
            for port, source in record.inputs.items():
                lines.append(
                    f"  {port} ← {source.get('label', '')} ({source.get('node_id', '')}))"
                )
        return "\n".join(lines)

    def _artifact_tooltip(self, artifact: ArtifactRecord) -> str:
        detail = [
            f"ID: {artifact.id}",
            self.tr("生命周期: {}").format(artifact.lifetime),
        ]
        if artifact.reason:
            detail.append(self.tr("原因: {}").format(artifact.reason))
        if artifact.size:
            detail.append(self.tr("大小: {} 字节").format(artifact.size))
        return "\n".join(detail)


    # --------------------------------------------------------------- actions
    def _selected_record(self) -> ExecutionRecord | None:
        item = self.tree.currentItem()
        if item is None:
            return None
        value = item.data(0, Qt.ItemDataRole.UserRole)
        return value if isinstance(value, ExecutionRecord) else None

    def _selected_artifact(self) -> ArtifactRecord | None:
        item = self.tree.currentItem()
        if item is None:
            return None
        value = item.data(0, Qt.ItemDataRole.UserRole)
        return value if isinstance(value, ArtifactRecord) else None

    def _sync_buttons(self, *_args) -> None:
        artifact = self._selected_artifact()
        available = artifact is not None and artifact.status == AVAILABLE
        self.open_button.setEnabled(available and not artifact.is_dir)
        self.reveal_button.setEnabled(available)
        self.export_button.setEnabled(available)
        self.delete_button.setEnabled(available)
        run = self.selected_run()
        self.restore_button.setEnabled(
            run is not None and isinstance(run.workflow_snapshot, dict)
        )
        self.log_button.setEnabled(
            run is not None and self.store.log_path(run.run_id).is_file()
        )
        pinned = run is not None and run.run_id in self._pinned_run_ids
        self.delete_history_button.setEnabled(run is not None and not pinned)
        self.delete_history_button.setToolTip(
            self.tr("该记录被历史节点引用，已自动保留")
            if pinned
            else self.tr("删除当前执行记录和日志，不删除产物")
        )
        self.clear_history_button.setEnabled(
            any(run.run_id not in self._pinned_run_ids for run in self._runs)
        )
        record = self._selected_record()
        self.pseudo_button.setEnabled(
            run is not None
            and record is not None
            and record.state in {"succeeded", "cached"}
            and bool(record.outputs)
            and isinstance(run.execution_snapshot, dict)
            and all(
                detail.get("value") is not None
                or pseudo_output_is_optional(
                    record,
                    str(port),
                    detail,
                )
                for port, detail in record.outputs.items()
                if isinstance(detail, dict)
            )
        )

    def _delete_selected_history(self) -> None:
        run = self.selected_run()
        if run is None:
            return
        if run.run_id in self._pinned_run_ids:
            QMessageBox.information(
                self,
                self.tr("记录已保留"),
                self.tr("该记录被历史节点引用，已自动保留。"),
            )
            return
        answer = QMessageBox.warning(
            self,
            self.tr("删除执行记录"),
            self.tr(
                "将删除运行 {} 的执行记录和日志。\n\n"
                "产物、缓存和运行目录不会被删除。此操作无法撤销。"
            ).format(run.run_id),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        result = self.store.delete_runs(
            [run.run_id], keep_run_ids=self._pinned_run_ids
        )
        self.reload()
        if result.failed:
            QMessageBox.critical(
                self,
                self.tr("删除记录失败"),
                self.tr("部分记录文件无法删除，请检查文件权限。"),
            )
            return
        if result.deleted:
            QMessageBox.information(
                self,
                self.tr("记录已删除"),
                self.tr("已删除运行 {} 的执行记录和日志。").format(run.run_id),
            )

    def _clear_history(self) -> None:
        run_ids = {run.run_id for run in self._runs}
        kept = len(run_ids & self._pinned_run_ids)
        deletable = len(run_ids) - kept
        if not deletable:
            QMessageBox.information(
                self,
                self.tr("没有可清除的记录"),
                self.tr("当前执行历史均被历史节点引用，已自动保留。"),
            )
            return
        answer = QMessageBox.warning(
            self,
            self.tr("清空执行历史"),
            self.tr(
                "将清除当前工作区的 {} 条执行记录和日志。\n"
                "其中 {} 条因被历史节点引用而保留。\n\n"
                "产物、缓存、运行目录和固定记录不会被删除。此操作无法撤销。"
            ).format(deletable, kept),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        result = self.store.clear(keep_run_ids=self._pinned_run_ids)
        self.reload()
        if result.failed:
            QMessageBox.warning(
                self,
                self.tr("清空历史未完全成功"),
                self.tr(
                    "已删除 {} 条记录，保留 {} 条固定记录；"
                    "另有 {} 项因文件权限或其他错误未能删除。"
                ).format(result.deleted, result.kept, result.failed),
            )
            return
        QMessageBox.information(
            self,
            self.tr("执行历史已清空"),
            self.tr("已删除 {} 条记录，保留 {} 条固定记录。").format(
                result.deleted, result.kept
            ),
        )

    def _instantiate_pseudo(self) -> None:
        run = self.selected_run()
        record = self._selected_record()
        if run is None or record is None:
            return
        try:
            snapshot = PseudoSnapshot.from_run(
                run,
                record.node_id,
                workspace=self.store.workspace,
            )
        except PseudoError as exc:
            QMessageBox.warning(self, self.tr("无法实例化历史节点"), str(exc))
            return
        self.pseudo_snapshot = snapshot
        self.accept()

    def _view_log(self) -> None:
        run = self.selected_run()
        if run is None:
            return
        RunLogDialog(self.store, run.run_id, self).exec()

    def _restore_run(self) -> None:
        run = self.selected_run()
        if run is None or not isinstance(run.workflow_snapshot, dict):
            return
        self.restored_run = run
        self.accept()

    def _open_artifact(self) -> None:
        artifact = self._selected_artifact()
        if artifact is None or artifact.status != AVAILABLE:
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(artifact.path)))

    def _reveal_artifact(self) -> None:
        artifact = self._selected_artifact()
        if artifact is None or artifact.status != AVAILABLE:
            return
        target = artifact.path if artifact.is_dir else artifact.path.parent
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _export_artifact(self) -> None:
        artifact = self._selected_artifact()
        if artifact is None or artifact.status != AVAILABLE:
            return
        if artifact.is_dir:
            destination = QFileDialog.getExistingDirectory(
                self,
                self.tr("导出帧序列目录"),
                str(Path.home()),
            )
            if not destination:
                return
            target = Path(destination) / artifact.path.name
            try:
                if target.exists():
                    raise OSError(self.tr("目标已存在: {}", target))
                shutil.copytree(artifact.path, target)
            except OSError as exc:
                QMessageBox.critical(self, self.tr("导出失败"), str(exc))
            return
        filename, _ = QFileDialog.getSaveFileName(
            self,
            self.tr("导出产物"),
            str(Path.home() / artifact.path.name),
            self.tr("所有文件 (*)"),
        )
        if not filename:
            return
        try:
            shutil.copy2(artifact.path, filename)
        except OSError as exc:
            QMessageBox.critical(self, self.tr("导出失败"), str(exc))

    def _delete_artifact(self) -> None:
        artifact = self._selected_artifact()
        if artifact is None or artifact.status != AVAILABLE:
            return
        run_id = self.current_run_id()
        if run_id is None:
            return
        warning = self.tr(
            "将删除产物：\n{}\n\n生命周期: {}\n此操作会同时删除文件或目录，且无法撤销。"
        ).format(artifact.path, artifact.lifetime)
        if artifact.lifetime == "manual":
            warning += "\n\n" + self.tr("Manual 产物可能包含用户输入数据，请确认路径。")
        answer = QMessageBox.warning(
            self,
            self.tr("删除产物"),
            warning,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            deleted = self.store.delete_artifact(run_id, artifact.id)
        except ArtifactInUseError as exc:
            QMessageBox.warning(self, self.tr("无法删除产物"), str(exc))
            return
        except OSError as exc:
            QMessageBox.critical(self, self.tr("删除失败"), str(exc))
            return
        if not deleted:
            QMessageBox.warning(
                self, self.tr("无法删除产物"), self.tr("产物记录已不可用。")
            )
            return
        self.reload()
