"""Ordered editor for explicit image queues."""

from __future__ import annotations

import threading
from collections import Counter, defaultdict, deque
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from ..core.data import resolve_path
from ..core.image_queue import (
    ImageQueueIssue,
    inspect_image_queue,
    select_importable_images,
    snapshot_image_folder,
    sort_image_paths,
)

_PATH_ROLE = Qt.ItemDataRole.UserRole
_RESOLVED_ROLE = Qt.ItemDataRole.UserRole + 1
_ISSUE_ROLE = Qt.ItemDataRole.UserRole + 2


class _PathListWidget(QListWidget):
    files_dropped = Signal(list)
    order_changed = Signal()
    refresh_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setAcceptDrops(True)
        self.setAlternatingRowColors(True)

    def dragEnterEvent(self, event) -> None:
        if event.source() is self or event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        if event.source() is self:
            super().dropEvent(event)
            self.order_changed.emit()
            return
        paths = [
            url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()
        ]
        if not paths:
            event.ignore()
            return
        self.files_dropped.emit(paths)
        event.acceptProposedAction()

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.refresh_requested.emit()


class _FolderScanSignals(QObject):
    finished = Signal(int, object, str)


class PathListEditor(QWidget):
    """An explicit image queue with batch additions, ordering, and status."""

    value_changed = Signal(object)

    def __init__(
        self,
        paths,
        *,
        workspace: Path | None = None,
        dialog_parent: QWidget | None = None,
        file_filter: str = "",
        dialog_title: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._workspace = Path(workspace) if workspace is not None else Path.cwd()
        self._dialog_parent = dialog_parent
        self._file_filter = file_filter
        self._dialog_title = dialog_title
        self._emit_enabled = True
        self._folder_scan_serial = 0
        self._folder_scan_signals: _FolderScanSignals | None = None

        self.list_widget = _PathListWidget()
        self.list_widget.setFixedHeight(140)
        self.list_widget.files_dropped.connect(
            self._on_files_dropped, Qt.ConnectionType.QueuedConnection
        )
        self.list_widget.order_changed.connect(
            self._on_order_changed, Qt.ConnectionType.QueuedConnection
        )
        self.list_widget.refresh_requested.connect(self.refresh_statuses)
        self.list_widget.itemSelectionChanged.connect(self._refresh_summary)
        self.list_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_widget.customContextMenuRequested.connect(self._show_context_menu)

        self.add_button = QPushButton(self.tr("添加…"))
        self.add_menu = QMenu(self.add_button)
        self._add_file_action = self.add_menu.addAction(self.tr("添加文件…"))
        self._add_folder_action = self.add_menu.addAction(self.tr("添加文件夹…"))
        self._add_recursive_action = self.add_menu.addAction(
            self.tr("添加文件夹（含子目录）…")
        )
        self._add_file_action.triggered.connect(self._choose_files_after_menu)
        self._add_folder_action.triggered.connect(
            lambda _checked=False: self._choose_folder_after_menu(recursive=False)
        )
        self._add_recursive_action.triggered.connect(
            lambda _checked=False: self._choose_folder_after_menu(recursive=True)
        )
        self.add_button.setMenu(self.add_menu)

        self.remove_button = QPushButton(self.tr("移除"))
        self.clear_button = QPushButton(self.tr("清空"))
        self.sort_button = QPushButton(self.tr("排序…"))
        self.sort_menu = QMenu(self.sort_button)
        self._sort_name_action = self.sort_menu.addAction(self.tr("按文件名排序"))
        self._sort_path_action = self.sort_menu.addAction(self.tr("按路径排序"))
        self._sort_name_action.triggered.connect(lambda: self._sort_entries("name"))
        self._sort_path_action.triggered.connect(lambda: self._sort_entries("path"))
        self.sort_button.setMenu(self.sort_menu)
        self.remove_button.clicked.connect(self._remove_selected)
        self.clear_button.clicked.connect(self._clear)

        self.summary_label = QLabel()
        self.summary_label.setFixedHeight(20)
        self.notice_label = QLabel()
        self.notice_label.setFixedHeight(20)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(4)
        buttons.addWidget(self.add_button)
        buttons.addWidget(self.remove_button)
        buttons.addWidget(self.clear_button)
        buttons.addWidget(self.sort_button)
        buttons.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.list_widget)
        layout.addWidget(self.summary_label)
        layout.addLayout(buttons)
        layout.addWidget(self.notice_label)
        self.set_paths(paths)

    def set_help(self, text: str) -> None:
        """Show parameter help over the list while keeping item path tooltips."""
        self.setToolTip(text)
        self.list_widget.setToolTip(text)
        self.list_widget.viewport().setToolTip(text)

    def retranslate_ui(
        self,
        *,
        file_filter: str | None = None,
        dialog_title: str | None = None,
    ) -> None:
        if file_filter is not None:
            self._file_filter = file_filter
        if dialog_title is not None:
            self._dialog_title = dialog_title
        self.add_button.setText(self.tr("添加…"))
        self._add_file_action.setText(self.tr("添加文件…"))
        self._add_folder_action.setText(self.tr("添加文件夹…"))
        self._add_recursive_action.setText(self.tr("添加文件夹（含子目录）…"))
        self.remove_button.setText(self.tr("移除"))
        self.clear_button.setText(self.tr("清空"))
        self.sort_button.setText(self.tr("排序…"))
        self._sort_name_action.setText(self.tr("按文件名排序"))
        self._sort_path_action.setText(self.tr("按路径排序"))
        self.refresh_statuses()

    def paths(self) -> tuple[str, ...]:
        return tuple(
            str(self.list_widget.item(index).data(_PATH_ROLE))
            for index in range(self.list_widget.count())
        )

    # ------------------------------------------------------------- item building
    def _resolve(self, raw: str) -> Path:
        try:
            return resolve_path(raw, self._workspace)
        except (OSError, RuntimeError):
            path = Path(raw).expanduser()
            return path if path.is_absolute() else self._workspace / path

    def _issue_text(self, issue: ImageQueueIssue) -> str:
        labels = {
            ImageQueueIssue.MISSING: self.tr("文件不存在"),
            ImageQueueIssue.NOT_FILE: self.tr("不是文件"),
            ImageQueueIssue.UNSUPPORTED: self.tr("不支持的格式"),
            ImageQueueIssue.UNREADABLE: self.tr("无法访问"),
        }
        return labels[issue]

    def _make_item(self, raw: str) -> QListWidgetItem:
        resolved = self._resolve(raw)
        entry = inspect_image_queue((resolved,))[0]
        item = QListWidgetItem()
        item.setData(_PATH_ROLE, raw)
        item.setData(_RESOLVED_ROLE, str(resolved))
        self._style_item(item, entry)
        return item

    def _style_item(self, item: QListWidgetItem, entry) -> None:
        issue = entry.issue
        item.setData(_ISSUE_ROLE, issue.value if issue is not None else "")
        parent = str(entry.path.parent)
        second_line = (
            parent if issue is None else f"{self._issue_text(issue)} · {parent}"
        )
        item.setText(f"{entry.path.name or str(entry.path)}\n{second_line}")
        tooltip = str(entry.path)
        if issue is not None:
            tooltip += f"\n{self._issue_text(issue)}"
        item.setToolTip(tooltip)
        if issue is None:
            item.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon))
            item.setSizeHint(QSize(0, 40))
        else:
            item.setIcon(
                self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning)
            )
            item.setSizeHint(QSize(0, 48))

    def _rebuild(self, paths: list[str], selected: set[str] | None = None) -> None:
        self.list_widget.clear()
        for raw in paths:
            item = self._make_item(raw)
            self.list_widget.addItem(item)
            if selected is not None and raw in selected:
                item.setSelected(True)
        self._refresh_summary()

    def set_paths(self, paths) -> None:
        self._emit_enabled = False
        try:
            raw_paths = [str(raw) for raw in (paths or ()) if str(raw).strip()]
            self._rebuild(raw_paths)
            self._clear_notice()
        finally:
            self._emit_enabled = True

    def refresh_statuses(self) -> None:
        """Recheck metadata without changing stored paths or queue order."""
        for index in range(self.list_widget.count()):
            item = self.list_widget.item(index)
            resolved = Path(str(item.data(_RESOLVED_ROLE)))
            entry = inspect_image_queue((resolved,))[0]
            self._style_item(item, entry)
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        count = self.list_widget.count()
        unavailable = sum(
            1
            for index in range(count)
            if self.list_widget.item(index).data(_ISSUE_ROLE)
        )
        if count == 0:
            text = self.tr("尚未添加图片")
        elif unavailable:
            text = self.tr("{} 张图片 · {} 项不可用").format(count, unavailable)
        else:
            text = self.tr("{} 张图片").format(count)
        self.summary_label.setText(text)
        self.summary_label.setToolTip(text)
        self.remove_button.setEnabled(bool(self.list_widget.selectedItems()))
        self.clear_button.setEnabled(count > 0)
        self.sort_button.setEnabled(count > 1)

    def _show_notice(self, text: str) -> None:
        self.notice_label.setText(text)
        self.notice_label.setToolTip(text)

    def _clear_notice(self) -> None:
        self.notice_label.clear()
        self.notice_label.setToolTip("")

    # --------------------------------------------------------------- additions
    def _normalize_new(self, raw: str | Path) -> Path:
        path = Path(str(raw)).expanduser()
        try:
            return path.resolve()
        except (OSError, RuntimeError):
            return path if path.is_absolute() else self._workspace / path

    def _add_paths(self, paths) -> None:
        normalized = [self._normalize_new(raw) for raw in paths]
        accepted, rejected = select_importable_images(normalized)
        accepted = sort_image_paths(accepted, by="name")
        if accepted:
            self._rebuild(list(self.paths()) + [str(path) for path in accepted])
            self._emit_value()
        if rejected:
            short, detail = self._rejected_notice(len(accepted), rejected)
            self._show_notice(short)
            self.notice_label.setToolTip(detail)
        elif accepted:
            self._clear_notice()

    def _rejected_notice(self, accepted: int, rejected) -> tuple[str, str]:
        counts = Counter(entry.issue for entry in rejected)
        parts = []
        for issue in ImageQueueIssue:
            count = counts.get(issue)
            if not count:
                continue
            labels = {
                ImageQueueIssue.MISSING: self.tr("{} 个文件不存在"),
                ImageQueueIssue.NOT_FILE: self.tr("{} 个项目不是文件"),
                ImageQueueIssue.UNSUPPORTED: self.tr("{} 个文件格式不受支持"),
                ImageQueueIssue.UNREADABLE: self.tr("{} 个项目无法访问"),
            }
            parts.append(labels[issue].format(count))
        reason = self.tr("；").join(parts)
        if accepted:
            short = self.tr("已添加 {} 张图片，{} 项未添加").format(
                accepted, len(rejected)
            )
            detail = self.tr("未添加：{}").format(reason)
            return short, detail
        return (
            self.tr("未添加图片（{} 项不可用）").format(len(rejected)),
            self.tr("未添加：{}").format(reason),
        )

    def _choose_files(self) -> None:
        parent = self._dialog_parent or self
        paths, _ = QFileDialog.getOpenFileNames(
            parent,
            self._dialog_title or self.tr("选择图片"),
            str(Path.home()),
            self._file_filter or self.tr("所有文件 (*)"),
            options=QFileDialog.Option.DontUseNativeDialog,
        )
        if paths:
            self._add_paths(paths)

    def _choose_files_after_menu(self, _checked: bool = False) -> None:
        # Let the button menu release its popup grab before opening a modal dialog.
        QTimer.singleShot(0, self, self._choose_files)

    def _choose_folder_after_menu(self, *, recursive: bool) -> None:
        QTimer.singleShot(
            0,
            self,
            lambda: self._choose_folder(recursive=recursive),
        )

    def _choose_folder(self, *, recursive: bool) -> None:
        parent = self._dialog_parent or self
        directory = QFileDialog.getExistingDirectory(
            parent,
            self.tr("选择图片文件夹"),
            str(Path.home()),
            QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontUseNativeDialog,
        )
        if directory:
            self._start_folder_scan(Path(directory), recursive=recursive)

    def _start_folder_scan(self, directory: Path, *, recursive: bool) -> None:
        if self._folder_scan_signals is not None:
            return
        self._folder_scan_serial += 1
        serial = self._folder_scan_serial
        signals = _FolderScanSignals()
        signals.finished.connect(self._on_folder_scan_finished)
        self._folder_scan_signals = signals
        self.add_button.setEnabled(False)
        self._show_notice(self.tr("正在收集图片…"))
        root = self._normalize_new(directory)

        def task() -> None:
            try:
                result = snapshot_image_folder(root, recursive=recursive)
                error = ""
            except Exception as exc:  # noqa: BLE001 - reported by the editor
                result = ()
                error = str(exc) or type(exc).__name__
            signals.finished.emit(serial, result, error)

        threading.Thread(
            target=task,
            name="frame2x-image-queue-scan",
            daemon=True,
        ).start()

    def _on_folder_scan_finished(self, serial: int, result, error: str) -> None:
        if serial != self._folder_scan_serial:
            return
        signals = self._folder_scan_signals
        self._folder_scan_signals = None
        if signals is not None:
            signals.deleteLater()
        self.add_button.setEnabled(True)
        if error:
            self._show_notice(self.tr("无法读取所选文件夹"))
            self.notice_label.setToolTip(error)
            return
        paths = tuple(map(str, result))
        if not paths:
            self._show_notice(self.tr("所选文件夹中没有受支持的图片"))
            return
        self._rebuild(list(self.paths()) + list(paths))
        self._emit_value()
        self._clear_notice()

    def _on_files_dropped(self, paths) -> None:
        if paths:
            self._add_paths(paths)
            return
        self._on_order_changed()

    def _on_order_changed(self) -> None:
        self._refresh_summary()
        self._emit_value()

    # ----------------------------------------------------------------- ordering
    def _sort_entries(self, by: str) -> None:
        if self.list_widget.count() < 2:
            return
        pairs = [
            (self._resolve(self.paths()[index]), self.paths()[index])
            for index in range(self.list_widget.count())
        ]
        buckets: dict[Path, deque[str]] = defaultdict(deque)
        for resolved, raw in pairs:
            buckets[resolved].append(raw)
        ordered_paths = sort_image_paths((resolved for resolved, _raw in pairs), by=by)
        ordered_raw = [buckets[path].popleft() for path in ordered_paths]
        self._rebuild(ordered_raw)
        self._clear_notice()
        self._emit_value()

    def _selected_rows(self) -> list[int]:
        return sorted(
            {self.list_widget.row(item) for item in self.list_widget.selectedItems()}
        )

    def _move_selected(self, operation: str) -> None:
        selected_items = self.list_widget.selectedItems()
        if not selected_items:
            return
        selected_ids = {id(item) for item in selected_items}
        items = [self.list_widget.item(i) for i in range(self.list_widget.count())]
        before = list(items)
        if operation == "up":
            for index in range(1, len(items)):
                if (
                    id(items[index]) in selected_ids
                    and id(items[index - 1]) not in selected_ids
                ):
                    items[index - 1], items[index] = items[index], items[index - 1]
        elif operation == "down":
            for index in range(len(items) - 2, -1, -1):
                if (
                    id(items[index]) in selected_ids
                    and id(items[index + 1]) not in selected_ids
                ):
                    items[index], items[index + 1] = items[index + 1], items[index]
        elif operation == "top":
            items = [item for item in items if id(item) in selected_ids] + [
                item for item in items if id(item) not in selected_ids
            ]
        elif operation == "bottom":
            items = [item for item in items if id(item) not in selected_ids] + [
                item for item in items if id(item) in selected_ids
            ]
        else:
            return
        if items == before:
            return
        while self.list_widget.count():
            self.list_widget.takeItem(0)
        for item in items:
            self.list_widget.addItem(item)
            item.setSelected(id(item) in selected_ids)
        self._refresh_summary()
        self._emit_value()

    def _show_context_menu(self, position) -> None:
        item = self.list_widget.itemAt(position)
        if item is None:
            return
        if not item.isSelected():
            self.list_widget.clearSelection()
            item.setSelected(True)
        rows = self._selected_rows()
        count = self.list_widget.count()
        menu = QMenu(self)
        actions = (
            ("上移", "up", any(row > 0 for row in rows)),
            ("下移", "down", any(row < count - 1 for row in rows)),
            ("移至顶部", "top", bool(rows) and rows != list(range(len(rows)))),
            (
                "移至底部",
                "bottom",
                bool(rows) and rows != list(range(count - len(rows), count)),
            ),
        )
        for source, operation, enabled in actions:
            action = menu.addAction(self.tr(source))
            action.setEnabled(enabled)
            action.triggered.connect(
                lambda _checked=False, op=operation: self._move_selected(op)
            )
        menu.exec(self.list_widget.mapToGlobal(position))
        menu.deleteLater()

    # ------------------------------------------------------------- removal/value
    def _remove_selected(self) -> None:
        rows = set(self._selected_rows())
        if not rows:
            return
        remaining = [
            self.paths()[index]
            for index in range(self.list_widget.count())
            if index not in rows
        ]
        self._rebuild(remaining)
        self._clear_notice()
        self._emit_value()

    def _clear(self) -> None:
        if self.list_widget.count() == 0:
            return
        self._rebuild([])
        self._clear_notice()
        self._emit_value()

    def _emit_value(self, *_args) -> None:
        if self._emit_enabled:
            self.value_changed.emit(self.paths())
