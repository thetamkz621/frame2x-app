"""Read-only viewer for the persisted execution history."""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QCoreApplication, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from ..core.edit_history import EditEvent, EditHistoryStore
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
    PseudoSnapshot,
    pseudo_output_is_optional,
)
from ..core.run_log import format_run_log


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


def _format_bytes(size: int) -> str:
    value = float(max(0, size))
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{int(size)} B"


class RunLogDialog(QDialog):
    """Read-only viewer for one structured run log."""

    def __init__(self, store: HistoryStore, run_id: str, parent=None) -> None:
        super().__init__(parent)
        self.store = store
        self.run_id = run_id
        self.entries = store.load_log(run_id)
        self.setWindowTitle(self.tr("运行日志 · {}").format(run_id))
        self.resize(760, 520)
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
    """Lists runs, node results and the state of their artefacts."""

    def __init__(
        self,
        workspace: str | Path,
        parent=None,
        *,
        workflow_id: str = "",
        initial_run_id: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("执行历史"))
        self.resize(980, 600)
        self.store = HistoryStore(workspace)
        self.edit_store = EditHistoryStore(workspace)
        self.workflow_id = str(workflow_id)
        self.initial_run_id = initial_run_id
        self._runs: list[RunHistory] = []
        self._edits: list[EditEvent] = []
        self._timeline: list[tuple[str, RunHistory | EditEvent]] = []
        self.restored_run: RunHistory | None = None
        self.pseudo_snapshot: PseudoSnapshot | None = None

        layout = QVBoxLayout(self)
        self.summary = QLabel("")
        self.summary.setObjectName("hintLabel")
        layout.addWidget(self.summary)

        filters = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(self.tr("搜索节点、运行或产物…"))
        self.search_edit.textChanged.connect(self._apply_filter)
        filters.addWidget(self.search_edit, 2)
        self.state_filter = QComboBox()
        self.state_filter.addItem(self.tr("全部记录"), "")
        self.state_filter.addItem(self.tr("编辑事件"), "edit")
        for state in ("succeeded", "failed", "cancelled", "interrupted"):
            self.state_filter.addItem(state_label(state), state)
        self.state_filter.currentIndexChanged.connect(self._apply_filter)
        filters.addWidget(self.state_filter, 1)
        self.workflow_filter = QComboBox()
        if self.workflow_id:
            self.workflow_filter.addItem(self.tr("当前工作流"), "current")
            self.workflow_filter.addItem(self.tr("全部工作流"), "all")
        else:
            self.workflow_filter.addItem(self.tr("全部工作流"), "all")
        self.workflow_filter.currentIndexChanged.connect(self._apply_filter)
        filters.addWidget(self.workflow_filter, 1)
        self.node_filter = QComboBox()
        self.node_filter.addItem(self.tr("全部节点"), "")
        self.node_filter.currentIndexChanged.connect(self._apply_filter)
        filters.addWidget(self.node_filter, 1)
        layout.addLayout(filters)

        content = QHBoxLayout()
        self.run_list = QListWidget()
        self.run_list.setMinimumWidth(260)
        self.run_list.currentRowChanged.connect(self._show_timeline_item)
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

        buttons = QHBoxLayout()
        self.open_button = QPushButton(self.tr("打开产物"))
        self.open_button.clicked.connect(self._open_artifact)
        self.reveal_button = QPushButton(self.tr("打开所在目录"))
        self.reveal_button.clicked.connect(self._reveal_artifact)
        self.export_button = QPushButton(self.tr("导出产物…"))
        self.export_button.clicked.connect(self._export_artifact)
        self.delete_button = QPushButton(self.tr("删除产物"))
        self.delete_button.clicked.connect(self._delete_artifact)
        self.restore_button = QPushButton(self.tr("恢复到画布…"))
        self.restore_button.clicked.connect(self._restore_run)
        self.log_button = QPushButton(self.tr("查看日志…"))
        self.log_button.clicked.connect(self._view_log)
        self.pseudo_button = QPushButton(self.tr("实例化为历史节点"))
        self.pseudo_button.clicked.connect(self._instantiate_pseudo)
        refresh = QPushButton(self.tr("刷新"))
        refresh.clicked.connect(self.reload)
        close = QPushButton(self.tr("关闭"))
        close.clicked.connect(self.accept)
        buttons.addWidget(self.open_button)
        buttons.addWidget(self.reveal_button)
        buttons.addWidget(self.export_button)
        buttons.addWidget(self.delete_button)
        buttons.addWidget(self.restore_button)
        buttons.addWidget(self.log_button)
        buttons.addWidget(self.pseudo_button)
        buttons.addStretch(1)
        buttons.addWidget(refresh)
        buttons.addWidget(close)
        layout.addLayout(buttons)

        self.reload()

    # ------------------------------------------------------------------ data
    def reload(self) -> None:
        current_run = self.current_run_id()
        current_item = self.run_list.currentItem()
        current_key = current_item.data(Qt.ItemDataRole.UserRole) if current_item else None
        self._runs = self.store.load_all()
        self._edits = self.edit_store.load_all()
        self._refresh_node_filter()
        self._apply_filter(
            current_run=current_run, current_key=current_key
        )

    def _refresh_node_filter(self) -> None:
        selected = self.node_filter.currentData() or ""
        nodes: dict[str, str] = {}
        for run in self._runs:
            for record in run.records:
                nodes.setdefault(
                    record.node_id,
                    f"{record.label} ({record.node_type})",
                )
        for event in self._edits:
            for node_id in event.changed_nodes:
                nodes.setdefault(node_id, node_id)
        self.node_filter.blockSignals(True)
        self.node_filter.clear()
        self.node_filter.addItem(self.tr("全部节点"), "")
        for node_id, label in sorted(nodes.items(), key=lambda item: item[1].lower()):
            self.node_filter.addItem(label, node_id)
        index = self.node_filter.findData(selected)
        self.node_filter.setCurrentIndex(max(0, index))
        self.node_filter.blockSignals(False)

    def _workflow_selected(self, item_workflow_id: str) -> bool:
        mode = str(self.workflow_filter.currentData() or "all")
        return mode == "all" or not self.workflow_id or item_workflow_id == self.workflow_id

    @staticmethod
    def _edit_matches(
        event: EditEvent, *, node_id: str, needle: str
    ) -> bool:
        if node_id and node_id not in event.changed_nodes:
            return False
        if not needle:
            return True
        values = [
            event.action,
            event.kind,
            event.workflow_id,
            event.before.get("digest", ""),
            event.after.get("digest", ""),
            *event.changed_nodes,
            *event.changed_edges,
            *event.changed_groups,
        ]
        return needle in "\n".join(str(value) for value in values if value).lower()

    def _apply_filter(
        self,
        *_args,
        current_run: str | None = None,
        current_key=None,
    ) -> None:
        if current_run is None:
            current_run = self.current_run_id()
        selected_key = current_key
        if selected_key is None:
            item = self.run_list.currentItem()
            selected_key = item.data(Qt.ItemDataRole.UserRole) if item else None
        if isinstance(selected_key, list) and len(selected_key) == 2:
            selected_key = tuple(str(item) for item in selected_key)
        state = str(self.state_filter.currentData() or "")
        node_id = str(self.node_filter.currentData() or "")
        needle = self.search_edit.text().strip().lower()
        entries: list[tuple[float, str, RunHistory | EditEvent]] = []
        if state != "edit":
            for run in self._runs:
                if not self._workflow_selected(run.workflow_id):
                    continue
                if self._run_matches(run, state=state, node_id=node_id, needle=needle):
                    entries.append((run.started_at, "run", run))
        if not state or state == "edit":
            for event in self._edits:
                if not self._workflow_selected(event.workflow_id):
                    continue
                if self._edit_matches(event, node_id=node_id, needle=needle):
                    entries.append((event.timestamp, "edit", event))
        entries.sort(key=lambda item: (item[0], getattr(item[2], "run_id", "")), reverse=True)
        self._timeline = [(kind, value) for _stamp, kind, value in entries]
        self.run_list.blockSignals(True)
        self.run_list.clear()
        for kind, value in self._timeline:
            if kind == "run":
                run = value
                item = QListWidgetItem(
                    f"{self._run_title(run)} · {run.workflow_id or '-'}"
                )
                item.setData(
                    Qt.ItemDataRole.UserRole,
                    ("run", run.run_id),
                )
                item.setToolTip(
                    self.tr("{}\n用时 {:.1f}s").format(run.run_id, run.duration)
                    + (f"\n{run.error}" if run.error else "")
                )
            else:
                event = value
                stamp = datetime.fromtimestamp(event.timestamp).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
                item = QListWidgetItem(
                    f"{stamp} · {self._edit_kind_label(event.kind)} · {event.action}"
                )
                item.setData(
                    Qt.ItemDataRole.UserRole,
                    ("edit", event.event_id),
                )
                item.setToolTip(
                    self.tr("工作流 {} · revision {} → {}").format(
                        event.workflow_id,
                        event.before.get("revision", 0),
                        event.after.get("revision", 0),
                    )
                )
            self.run_list.addItem(item)
        self.run_list.blockSignals(False)
        if not self._runs and not self._edits:
            self.summary.setText(self.tr("暂无执行或编辑历史"))
            self.tree.clear()
            self._sync_buttons()
            return
        if not self._timeline:
            self.summary.setText(
                self.tr("没有匹配的记录 · 共 {} 条").format(
                    len(self._runs) + len(self._edits)
                )
            )
            self.tree.clear()
            self._sync_buttons()
            return
        visible_runs = [value for kind, value in self._timeline if kind == "run"]
        available_bytes = sum(
            artifact.size
            for run in visible_runs
            for record in run.records
            for artifact in record.artifacts
            if artifact.status == AVAILABLE
        )
        self.summary.setText(
            self.tr("显示 {} / {} 条时间线记录 · 可用产物 {} · {}").format(
                len(self._timeline),
                len(self._runs) + len(self._edits),
                _format_bytes(available_bytes),
                self.store.root,
            )
        )
        row = 0
        if self.initial_run_id:
            row = next(
                (
                    index
                    for index, (kind, value) in enumerate(self._timeline)
                    if kind == "run" and value.run_id == self.initial_run_id
                ),
                0,
            )
            self.initial_run_id = None
        elif selected_key is not None:
            row = next(
                (
                    index
                    for index, (kind, value) in enumerate(self._timeline)
                    if (kind, getattr(value, "run_id", getattr(value, "event_id", "")))
                    == selected_key
                ),
                0,
            )
        elif current_run:
            row = next(
                (
                    index
                    for index, (kind, value) in enumerate(self._timeline)
                    if kind == "run" and value.run_id == current_run
                ),
                0,
            )
        self.run_list.setCurrentRow(row)
        self._show_timeline_item(row)

    @staticmethod
    def _edit_kind_label(kind: str) -> str:
        return {
            "edit": QCoreApplication.translate("HistoryDialog", "编辑"),
            "undo": QCoreApplication.translate("HistoryDialog", "撤销"),
            "redo": QCoreApplication.translate("HistoryDialog", "重做"),
        }.get(kind, kind)

    @staticmethod
    def _run_matches(
        run: RunHistory, *, state: str, node_id: str, needle: str
    ) -> bool:
        if state and run.state != state:
            return False
        if node_id and not any(record.node_id == node_id for record in run.records):
            return False
        if not needle:
            return True
        values = [run.run_id, run.state, run.error]
        for record in run.records:
            values.extend(
                (
                    record.node_id,
                    record.node_type,
                    record.label,
                    record.message,
                    record.error,
                    record.variant,
                    record.execution_id,
                )
            )
            for artifact in record.artifacts:
                values.extend((artifact.id, artifact.path.name, str(artifact.path)))
        haystack = "\n".join(str(value) for value in values if value).lower()
        return needle in haystack

    def _selected_timeline_item(self) -> tuple[str, RunHistory | EditEvent] | None:
        item = self.run_list.currentItem()
        if item is None:
            return None
        key = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(key, (tuple, list)) or len(key) != 2:
            return None
        kind, identifier = str(key[0]), str(key[1])
        for candidate_kind, value in self._timeline:
            if candidate_kind != kind:
                continue
            value_id = (
                str(value.run_id)
                if isinstance(value, RunHistory)
                else str(value.event_id)
            )
            if value_id == identifier:
                return candidate_kind, value
        return None

    def selected_run(self) -> RunHistory | None:
        selected = self._selected_timeline_item()
        if selected is None or selected[0] != "run":
            return None
        return selected[1]

    def current_run_id(self) -> str | None:
        run = self.selected_run()
        return run.run_id if run is not None else None

    @staticmethod
    def _run_title(run: RunHistory) -> str:
        stamp = datetime.fromtimestamp(run.started_at).strftime("%Y-%m-%d %H:%M:%S")
        return f"{stamp} · {state_label(run.state)} · {run.run_id}"

    def _show_timeline_item(self, row: int) -> None:
        self.tree.clear()
        if row < 0 or row >= len(self._timeline):
            self._sync_buttons()
            return
        kind, value = self._timeline[row]
        if kind == "edit":
            self._show_edit(value)
            return
        self._show_run(value)
        self._sync_buttons()

    def _show_edit(self, event: EditEvent) -> None:
        summary = QTreeWidgetItem(
            [
                self.tr("{} · {}").format(self._edit_kind_label(event.kind), event.action),
                self.tr("工作流"),
                event.workflow_id,
            ]
        )
        summary.setToolTip(
            2,
            self.tr("revision {} → {} · digest {} → {}").format(
                event.before.get("revision", 0),
                event.after.get("revision", 0),
                str(event.before.get("digest", ""))[:12],
                str(event.after.get("digest", ""))[:12],
            ),
        )
        self.tree.addTopLevelItem(summary)
        for label, identifiers in (
            (self.tr("节点"), event.changed_nodes),
            (self.tr("连接"), event.changed_edges),
            (self.tr("节点组"), event.changed_groups),
        ):
            if not identifiers:
                continue
            group = QTreeWidgetItem(
                [label, self.tr("{} 项").format(len(identifiers)), ""]
            )
            summary.addChild(group)
            for identifier in identifiers:
                group.addChild(QTreeWidgetItem([identifier, "", ""]))
        summary.setExpanded(True)
        self.tree.resizeColumnToContents(0)
        self._sync_buttons()

    def _show_run(self, run: RunHistory) -> None:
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
        if record.tool_versions:
            lines.append(self.tr("工具版本:"))
            for key, version in sorted(record.tool_versions.items()):
                if version:
                    value = version
                else:
                    value = self.tr("未探测到版本")
                lines.append(f"  {key}: {value}")
        if record.parameters:
            lines.append(self.tr("参数:"))
            lines.append(json.dumps(record.parameters, ensure_ascii=False, indent=2, default=str))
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
