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
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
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


def state_label(state: str) -> str:
    return {
        "idle": QCoreApplication.translate("HistoryDialog", "空闲"),
        "queued": QCoreApplication.translate("HistoryDialog", "排队"),
        "running": QCoreApplication.translate("HistoryDialog", "运行中"),
        "cancelling": QCoreApplication.translate("HistoryDialog", "正在取消"),
        "skipped": QCoreApplication.translate("HistoryDialog", "已跳过"),
        "succeeded": QCoreApplication.translate("HistoryDialog", "成功"),
        "cached": QCoreApplication.translate("HistoryDialog", "缓存命中"),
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


class HistoryDialog(QDialog):
    """Lists runs, node results and the state of their artefacts."""

    def __init__(self, workspace: str | Path, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("执行历史"))
        self.resize(920, 560)
        self.store = HistoryStore(workspace)
        self._runs: list[RunHistory] = []
        self._visible_runs: list[RunHistory] = []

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
        self.state_filter.addItem(self.tr("全部状态"), "")
        for state in ("succeeded", "failed", "cancelled", "interrupted"):
            self.state_filter.addItem(state_label(state), state)
        self.state_filter.currentIndexChanged.connect(self._apply_filter)
        filters.addWidget(self.state_filter, 1)
        self.node_filter = QComboBox()
        self.node_filter.addItem(self.tr("全部节点"), "")
        self.node_filter.currentIndexChanged.connect(self._apply_filter)
        filters.addWidget(self.node_filter, 1)
        layout.addLayout(filters)

        content = QHBoxLayout()
        self.run_list = QListWidget()
        self.run_list.setMinimumWidth(260)
        self.run_list.currentRowChanged.connect(self._show_run)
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
        refresh = QPushButton(self.tr("刷新"))
        refresh.clicked.connect(self.reload)
        close = QPushButton(self.tr("关闭"))
        close.clicked.connect(self.accept)
        buttons.addWidget(self.open_button)
        buttons.addWidget(self.reveal_button)
        buttons.addWidget(self.export_button)
        buttons.addWidget(self.delete_button)
        buttons.addStretch(1)
        buttons.addWidget(refresh)
        buttons.addWidget(close)
        layout.addLayout(buttons)

        self.reload()

    # ------------------------------------------------------------------ data
    def reload(self) -> None:
        current = self.current_run_id()
        self._runs = self.store.load_all()
        self._refresh_node_filter()
        self._apply_filter(current_run=current)

    def _refresh_node_filter(self) -> None:
        selected = self.node_filter.currentData() or ""
        nodes: dict[str, str] = {}
        for run in self._runs:
            for record in run.records:
                nodes.setdefault(
                    record.node_id,
                    f"{record.label} ({record.node_type})",
                )
        self.node_filter.blockSignals(True)
        self.node_filter.clear()
        self.node_filter.addItem(self.tr("全部节点"), "")
        for node_id, label in sorted(nodes.items(), key=lambda item: item[1].lower()):
            self.node_filter.addItem(label, node_id)
        index = self.node_filter.findData(selected)
        self.node_filter.setCurrentIndex(max(0, index))
        self.node_filter.blockSignals(False)

    def _apply_filter(self, *_args, current_run: str | None = None) -> None:
        current = current_run or self.current_run_id()
        state = str(self.state_filter.currentData() or "")
        node_id = str(self.node_filter.currentData() or "")
        needle = self.search_edit.text().strip().lower()
        self._visible_runs = [
            run
            for run in self._runs
            if self._run_matches(run, state=state, node_id=node_id, needle=needle)
        ]
        self.run_list.blockSignals(True)
        self.run_list.clear()
        for run in self._visible_runs:
            item = QListWidgetItem(self._run_title(run))
            item.setData(Qt.ItemDataRole.UserRole, run.run_id)
            item.setToolTip(
                self.tr("{}\n用时 {:.1f}s").format(run.run_id, run.duration)
                + (f"\n{run.error}" if run.error else "")
            )
            self.run_list.addItem(item)
        self.run_list.blockSignals(False)
        if not self._runs:
            self.summary.setText(self.tr("暂无执行历史"))
            self.tree.clear()
            self._sync_buttons()
            return
        if not self._visible_runs:
            self.summary.setText(
                self.tr("没有匹配的记录 · 共 {} 条").format(len(self._runs))
            )
            self.tree.clear()
            self._sync_buttons()
            return
        available_bytes = sum(
            artifact.size
            for run in self._visible_runs
            for record in run.records
            for artifact in record.artifacts
            if artifact.status == AVAILABLE
        )
        self.summary.setText(
            self.tr("显示 {} / {} 条记录 · 可用产物 {} · {}").format(
                len(self._visible_runs),
                len(self._runs),
                _format_bytes(available_bytes),
                self.store.root,
            )
        )
        row = next(
            (
                index
                for index, run in enumerate(self._visible_runs)
                if run.run_id == current
            ),
            0,
        )
        self.run_list.setCurrentRow(row)
        self._show_run(row)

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

    def current_run_id(self) -> str | None:
        item = self.run_list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole)) if item is not None else None

    @staticmethod
    def _run_title(run: RunHistory) -> str:
        stamp = datetime.fromtimestamp(run.started_at).strftime("%Y-%m-%d %H:%M:%S")
        return f"{stamp} · {state_label(run.state)} · {run.run_id}"

    def _show_run(self, row: int) -> None:
        self.tree.clear()
        if row < 0 or row >= len(self._visible_runs):
            self._sync_buttons()
            return
        run = self._visible_runs[row]
        for record in run.records:
            node_item = QTreeWidgetItem(
                [
                    f"{record.label} ({record.node_type})",
                    state_label(record.state),
                    record.message,
                ]
            )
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
