"""Ordered editor for explicit media queues."""

from __future__ import annotations

import threading
from collections import Counter, defaultdict, deque
from pathlib import Path

from PySide6.QtCore import (
    QObject,
    QPoint,
    QPointF,
    QRect,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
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
from ..core.video_queue import (
    VideoQueueIssue,
    inspect_video_queue,
    snapshot_video_folder,
    sort_video_paths,
)

_PATH_ROLE = Qt.ItemDataRole.UserRole
_RESOLVED_ROLE = Qt.ItemDataRole.UserRole + 1
_ISSUE_ROLE = Qt.ItemDataRole.UserRole + 2
_STATE_ROLE = Qt.ItemDataRole.UserRole + 3


class _MenuButton(QPushButton):
    """Button that keeps the menu indicator but uses explicit popup placement."""

    menu_requested = Signal()

    def mousePressEvent(self, event) -> None:
        if self.menu() is not None and event.button() == Qt.MouseButton.LeftButton:
            self.setDown(True)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self.menu() is not None and event.button() == Qt.MouseButton.LeftButton:
            inside = self.rect().contains(event.position().toPoint())
            self.setDown(False)
            self.update()
            if inside:
                self.menu_requested.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if self.menu() is not None and event.key() in {
            Qt.Key.Key_Space,
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
            Qt.Key.Key_Down,
        }:
            self.menu_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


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
    """An explicit media queue with batch additions, ordering, and status."""

    value_changed = Signal(object)
    selection_changed = Signal(int)

    def __init__(
        self,
        paths,
        *,
        workspace: Path | None = None,
        dialog_parent: QWidget | None = None,
        file_filter: str = "",
        dialog_title: str = "",
        media: str = "image",
        parent=None,
    ) -> None:
        super().__init__(parent)
        if media not in {"image", "video"}:
            raise ValueError(f"unknown queue media: {media}")
        self._media = media
        self._workspace = Path(workspace) if workspace is not None else Path.cwd()
        self._dialog_parent = dialog_parent
        self._file_filter = file_filter
        self._dialog_title = dialog_title
        self._emit_enabled = True
        self._read_only = False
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
        self.list_widget.itemSelectionChanged.connect(self._on_selection_changed)
        self.list_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_widget.customContextMenuRequested.connect(self._show_context_menu)

        self.add_button = _MenuButton(self.tr("添加…"))
        self.add_menu = self._create_menu()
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
        self.add_button.menu_requested.connect(
            lambda: self._popup_menu(self.add_button, self.add_menu)
        )
        self.add_button.clicked.connect(
            lambda _checked=False: self._popup_menu(self.add_button, self.add_menu)
        )

        self.remove_button = QPushButton(self.tr("移除"))
        self.clear_button = QPushButton(self.tr("清空"))
        self.sort_button = _MenuButton(self.tr("排序…"))
        self.sort_menu = self._create_menu()
        self._sort_name_action = self.sort_menu.addAction(self.tr("按文件名排序"))
        self._sort_path_action = self.sort_menu.addAction(self.tr("按路径排序"))
        self._sort_name_action.triggered.connect(lambda: self._sort_entries("name"))
        self._sort_path_action.triggered.connect(lambda: self._sort_entries("path"))
        self.sort_button.setMenu(self.sort_menu)
        self.sort_button.menu_requested.connect(
            lambda: self._popup_menu(self.sort_button, self.sort_menu)
        )
        self.sort_button.clicked.connect(
            lambda _checked=False: self._popup_menu(self.sort_button, self.sort_menu)
        )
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

    def _create_menu(self) -> QMenu:
        menu = QMenu(self._dialog_parent)
        self.destroyed.connect(menu.deleteLater)
        return menu

    def _widget_global_point(self, widget: QWidget, point: QPoint) -> QPoint:
        owner = widget.parentWidget()
        proxy = None
        while owner is not None:
            proxy = owner.graphicsProxyWidget()
            if proxy is not None:
                break
            owner = owner.parentWidget()
        view = self._dialog_parent
        if proxy is not None and view is not None and hasattr(view, "mapFromScene"):
            try:
                root = proxy.widget()
                scene = proxy.mapToScene(QPointF(widget.mapTo(root, point)))
                return view.viewport().mapToGlobal(view.mapFromScene(scene))
            except (AttributeError, RuntimeError, TypeError):
                pass
        return widget.mapToGlobal(point)

    def _widget_global_rect(self, widget: QWidget) -> QRect:
        return QRect(
            self._widget_global_point(widget, QPoint(0, 0)),
            self._widget_global_point(
                widget, QPoint(widget.width(), widget.height())
            ),
        ).normalized()

    def _menu_position(self, anchor: QRect, menu: QMenu) -> QPoint:
        size = menu.sizeHint()
        screen = QApplication.screenAt(anchor.center()) or QApplication.primaryScreen()
        available = screen.availableGeometry() if screen is not None else QRect()
        x = anchor.left()
        y = anchor.bottom() + 3
        if not available.isEmpty():
            x = max(
                available.left(),
                min(x, available.right() - size.width() + 1),
            )
            if y + size.height() - 1 > available.bottom():
                above = anchor.top() - size.height() - 2
                y = (
                    above
                    if above >= available.top()
                    else max(available.top(), available.bottom() - size.height() + 1)
                )
        return QPoint(x, y)

    def _popup_menu(self, button: QPushButton, menu: QMenu) -> None:
        menu.popup(self._menu_position(self._widget_global_rect(button), menu))

    def set_read_only(self, read_only: bool) -> None:
        """Keep row selection available while disabling queue mutations."""
        self._read_only = bool(read_only)
        self.list_widget.setDragEnabled(not self._read_only)
        self.list_widget.setAcceptDrops(not self._read_only)
        self.list_widget.setContextMenuPolicy(
            Qt.ContextMenuPolicy.NoContextMenu
            if self._read_only
            else Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.add_button.setEnabled(not self._read_only)
        self._refresh_summary()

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

    def _inspect(self, paths):
        if self._media == "video":
            return inspect_video_queue(paths)
        return inspect_image_queue(paths)

    def _select_importable(self, paths):
        if self._media == "video":
            entries = inspect_video_queue(paths)
            accepted = tuple(entry.path for entry in entries if entry.available)
            rejected = tuple(entry for entry in entries if not entry.available)
            return accepted, rejected
        return select_importable_images(paths)

    def _snapshot_folder(self, path: Path, *, recursive: bool):
        if self._media == "video":
            return snapshot_video_folder(path, recursive=recursive)
        return snapshot_image_folder(path, recursive=recursive)

    def _sort_paths(self, paths, *, by: str):
        if self._media == "video":
            return sort_video_paths(paths, by=by)
        return sort_image_paths(paths, by=by)

    def _issue_text(self, issue) -> str:
        labels = {
            ImageQueueIssue.MISSING.value: self.tr("文件不存在"),
            ImageQueueIssue.NOT_FILE.value: self.tr("不是文件"),
            ImageQueueIssue.UNSUPPORTED.value: self.tr("不支持的格式"),
            ImageQueueIssue.UNREADABLE.value: self.tr("无法访问"),
            VideoQueueIssue.MISSING.value: self.tr("文件不存在"),
            VideoQueueIssue.NOT_FILE.value: self.tr("不是文件"),
            VideoQueueIssue.UNREADABLE.value: self.tr("无法访问"),
        }
        return labels[getattr(issue, "value", str(issue))]

    def current_index(self) -> int:
        rows = self._selected_rows()
        return rows[0] if rows else -1

    def current_path(self) -> Path | None:
        index = self.current_index()
        if index < 0:
            return None
        item = self.list_widget.item(index)
        return Path(str(item.data(_RESOLVED_ROLE)))

    def set_item_state(self, index: int, state: str, message: str = "") -> None:
        if index < 0 or index >= self.list_widget.count():
            return
        item = self.list_widget.item(index)
        item.setData(_STATE_ROLE, (state, message))
        self._style_item(item, self._inspect((Path(str(item.data(_RESOLVED_ROLE))),))[0])

    def _clear_item_states(self) -> None:
        for index in range(self.list_widget.count()):
            self.list_widget.item(index).setData(_STATE_ROLE, None)

    def reset_item_states(self) -> None:
        for index in range(self.list_widget.count()):
            self.list_widget.item(index).setData(_STATE_ROLE, None)
        self.refresh_statuses()

    def _make_item(self, raw: str) -> QListWidgetItem:
        resolved = self._resolve(raw)
        item = QListWidgetItem()
        item.setData(_PATH_ROLE, raw)
        item.setData(_RESOLVED_ROLE, str(resolved))
        return item

    def _style_item(self, item: QListWidgetItem, entry) -> None:
        issue = entry.issue
        item.setData(_ISSUE_ROLE, issue.value if issue is not None else "")
        parent = str(entry.path.parent)
        state = item.data(_STATE_ROLE)
        if self._media == "video":
            index = self.list_widget.row(item) + 1
            first = f"{index:04d}  {entry.path.name or str(entry.path)}"
            if issue is not None:
                second = self._issue_text(issue)
            elif isinstance(state, tuple) and state:
                labels = {
                    "pending": self.tr("等待"),
                    "running": self.tr("处理中"),
                    "succeeded": self.tr("成功"),
                    "failed": self.tr("失败"),
                    "cancelled": self.tr("已取消"),
                }
                second = labels.get(str(state[0]), str(state[0]))
            else:
                second = self.tr("就绪")
            text = f"{first}\n{second}"
        else:
            second_line = (
                parent if issue is None else f"{self._issue_text(issue)} · {parent}"
            )
            text = f"{entry.path.name or str(entry.path)}\n{second_line}"
        item.setText(text)
        tooltip = str(entry.path)
        if issue is not None:
            tooltip += f"\n{self._issue_text(issue)}"
        elif isinstance(state, tuple) and len(state) > 1 and state[1]:
            tooltip += f"\n{state[1]}"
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
        self._restyle_all()
        self._refresh_summary()

    def set_paths(self, paths) -> None:
        self._emit_enabled = False
        try:
            raw_paths = [str(raw) for raw in (paths or ()) if str(raw).strip()]
            self._rebuild(raw_paths)
            self._clear_notice()
        finally:
            self._emit_enabled = True

    def _restyle_all(self) -> None:
        for index in range(self.list_widget.count()):
            item = self.list_widget.item(index)
            resolved = Path(str(item.data(_RESOLVED_ROLE)))
            entry = self._inspect((resolved,))[0]
            self._style_item(item, entry)

    def refresh_statuses(self) -> None:
        """Recheck metadata without changing stored paths or queue order."""
        self._restyle_all()
        self._refresh_summary()

    def _on_selection_changed(self) -> None:
        self._refresh_summary()
        self.selection_changed.emit(self.current_index())

    def _refresh_summary(self) -> None:
        count = self.list_widget.count()
        unavailable = sum(
            1
            for index in range(count)
            if self.list_widget.item(index).data(_ISSUE_ROLE)
        )
        if self._media == "video":
            if count == 0:
                text = self.tr("尚未添加视频")
            elif unavailable:
                text = self.tr("{} 个视频 · {} 项不可用").format(count, unavailable)
            else:
                text = self.tr("{} 个视频").format(count)
        elif count == 0:
            text = self.tr("尚未添加图片")
        elif unavailable:
            text = self.tr("{} 张图片 · {} 项不可用").format(count, unavailable)
        else:
            text = self.tr("{} 张图片").format(count)
        self.summary_label.setText(text)
        self.summary_label.setToolTip(text)
        self.remove_button.setEnabled(
            not self._read_only and bool(self.list_widget.selectedItems())
        )
        self.clear_button.setEnabled(not self._read_only and count > 0)
        self.sort_button.setEnabled(not self._read_only and count > 1)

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
        accepted, rejected = self._select_importable(normalized)
        accepted = self._sort_paths(accepted, by="name")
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
        issue_types = (
            (VideoQueueIssue.MISSING, VideoQueueIssue.NOT_FILE, VideoQueueIssue.UNREADABLE)
            if self._media == "video"
            else tuple(ImageQueueIssue)
        )
        for issue in issue_types:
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
        if self._media == "video":
            added = self.tr("已添加 {} 个视频，{} 项未添加")
            none = self.tr("未添加视频（{} 项不可用）")
        else:
            added = self.tr("已添加 {} 张图片，{} 项未添加")
            none = self.tr("未添加图片（{} 项不可用）")
        if accepted:
            short = added.format(accepted, len(rejected))
            detail = self.tr("未添加：{}").format(reason)
            return short, detail
        return none.format(len(rejected)), self.tr("未添加：{}").format(reason)

    def _choose_files(self) -> None:
        parent = self._dialog_parent or self
        paths, _ = QFileDialog.getOpenFileNames(
            parent,
            self._dialog_title or (self.tr("选择视频") if self._media == "video" else self.tr("选择图片")),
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
            self.tr("选择视频文件夹") if self._media == "video" else self.tr("选择图片文件夹"),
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
        self._show_notice(self.tr("正在收集视频…") if self._media == "video" else self.tr("正在收集图片…"))
        root = self._normalize_new(directory)

        def task() -> None:
            try:
                result = self._snapshot_folder(root, recursive=recursive)
                error = ""
            except Exception as exc:  # noqa: BLE001 - reported by the editor
                result = ()
                error = str(exc) or type(exc).__name__
            signals.finished.emit(serial, result, error)

        threading.Thread(
            target=task,
            name=f"frame2x-{self._media}-queue-scan",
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
            self._show_notice(self.tr("所选文件夹中没有受支持的视频") if self._media == "video" else self.tr("所选文件夹中没有受支持的图片"))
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
        self._clear_item_states()
        self._restyle_all()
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
        ordered_paths = self._sort_paths((resolved for resolved, _raw in pairs), by=by)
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
        self._clear_item_states()
        while self.list_widget.count():
            self.list_widget.takeItem(0)
        for item in items:
            self.list_widget.addItem(item)
            item.setSelected(id(item) in selected_ids)
        self._restyle_all()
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
        menu = self._create_menu()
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
        menu.exec(self._widget_global_point(self.list_widget, position))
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
