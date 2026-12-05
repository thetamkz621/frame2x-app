"""Read-only viewer for the persisted execution history."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QCoreApplication, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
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


class HistoryDialog(QDialog):
    """Lists runs, node results and the state of their artefacts."""

    def __init__(self, workspace: str | Path, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("执行历史"))
        self.resize(920, 560)
        self.store = HistoryStore(workspace)
        self._runs: list[RunHistory] = []

        layout = QVBoxLayout(self)
        self.summary = QLabel("")
        self.summary.setObjectName("hintLabel")
        layout.addWidget(self.summary)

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
        refresh = QPushButton(self.tr("刷新"))
        refresh.clicked.connect(self.reload)
        close = QPushButton(self.tr("关闭"))
        close.clicked.connect(self.accept)
        buttons.addWidget(self.open_button)
        buttons.addWidget(self.reveal_button)
        buttons.addStretch(1)
        buttons.addWidget(refresh)
        buttons.addWidget(close)
        layout.addLayout(buttons)

        self.reload()

    # ------------------------------------------------------------------ data
    def reload(self) -> None:
        current = self.current_run_id()
        self._runs = self.store.load_all()
        self.run_list.blockSignals(True)
        self.run_list.clear()
        for run in self._runs:
            item = QListWidgetItem(self._run_title(run))
            item.setData(Qt.ItemDataRole.UserRole, run.run_id)
            item.setToolTip(
                self.tr("{}\n用时 {:.1f}s").format(run.run_id, run.duration)
                + (f"\n{run.error}" if run.error else "")
            )
            self.run_list.addItem(item)
        self.run_list.blockSignals(False)
        if not self._runs:
            self.summary.setText(
                self.tr("暂无执行历史。运行一次工作流后，这里会显示每个节点的结果与产物状态。")
            )
            self.tree.clear()
            self._sync_buttons()
            return
        self.summary.setText(
            self.tr("共 {} 次运行 · {}").format(len(self._runs), self.store.root)
        )
        row = next(
            (index for index, run in enumerate(self._runs) if run.run_id == current),
            0,
        )
        self.run_list.setCurrentRow(row)
        self._show_run(row)

    def current_run_id(self) -> str | None:
        item = self.run_list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole)) if item is not None else None

    @staticmethod
    def _run_title(run: RunHistory) -> str:
        stamp = datetime.fromtimestamp(run.started_at).strftime("%Y-%m-%d %H:%M:%S")
        return f"{stamp} · {state_label(run.state)} · {run.run_id}"

    def _show_run(self, row: int) -> None:
        self.tree.clear()
        if row < 0 or row >= len(self._runs):
            self._sync_buttons()
            return
        run = self._runs[row]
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
            self.tr("耗时: {:.2f}s").format(record.duration),
        ]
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
