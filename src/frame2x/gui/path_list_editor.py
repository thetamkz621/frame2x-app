"""Ordered list editor for file-backed node parameters."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class _PathListWidget(QListWidget):
    files_dropped = Signal(list)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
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
            self.files_dropped.emit([])
            return
        paths = [
            url.toLocalFile()
            for url in event.mimeData().urls()
            if url.isLocalFile()
        ]
        if not paths:
            event.ignore()
            return
        self.files_dropped.emit(paths)
        event.acceptProposedAction()


class PathListEditor(QWidget):
    """Compact ordered file list with picking and drag-and-drop reordering."""

    value_changed = Signal(object)

    def __init__(
        self,
        paths,
        *,
        file_filter: str = "",
        dialog_title: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._file_filter = file_filter
        self._dialog_title = dialog_title
        self._emit_enabled = True

        self.list_widget = _PathListWidget()
        self.list_widget.setMinimumHeight(92)
        self.list_widget.setMaximumHeight(112)
        self.list_widget.files_dropped.connect(self._on_files_dropped)

        add_button = QPushButton(self.tr("添加文件…"))
        remove_button = QPushButton(self.tr("移除"))
        clear_button = QPushButton(self.tr("清空"))
        self._translated_buttons = (
            (add_button, "添加文件…"),
            (remove_button, "移除"),
            (clear_button, "清空"),
        )
        add_button.clicked.connect(self._choose_files)
        remove_button.clicked.connect(self._remove_selected)
        clear_button.clicked.connect(self._clear)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(4)
        buttons.addWidget(add_button)
        buttons.addWidget(remove_button)
        buttons.addWidget(clear_button)
        buttons.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.list_widget)
        layout.addLayout(buttons)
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
        for button, source in self._translated_buttons:
            button.setText(self.tr(source))

    def paths(self) -> tuple[str, ...]:
        return tuple(
            str(self.list_widget.item(index).data(Qt.ItemDataRole.UserRole))
            for index in range(self.list_widget.count())
        )

    def set_paths(self, paths) -> None:
        self._emit_enabled = False
        try:
            self.list_widget.clear()
            for raw in paths or ():
                self._append_path(Path(str(raw)))
        finally:
            self._emit_enabled = True

    def _append_path(self, path: Path) -> bool:
        if not path.is_file():
            return False
        resolved = path.expanduser().resolve()
        item = QListWidgetItem(resolved.name)
        item.setData(Qt.ItemDataRole.UserRole, str(resolved))
        item.setToolTip(str(resolved))
        self.list_widget.addItem(item)
        return True

    def _emit_value(self, *_args) -> None:
        if self._emit_enabled:
            self.value_changed.emit(self.paths())

    def _choose_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            self._dialog_title or self.tr("选择图片"),
            str(Path.home()),
            self._file_filter or self.tr("所有文件 (*)"),
            options=QFileDialog.Option.DontUseNativeDialog,
        )
        if paths:
            self._add_paths(paths)

    def _on_files_dropped(self, paths) -> None:
        if paths:
            self._add_paths(paths)
            return
        # Internal moves are reported after Qt has completed the drop.
        self._emit_value()

    def _add_paths(self, paths) -> None:
        added = False
        for raw in paths:
            path = Path(str(raw)).expanduser()
            if self._append_path(path):
                added = True
        if added:
            self._emit_value()

    def _remove_selected(self) -> None:
        rows = sorted(
            {self.list_widget.row(item) for item in self.list_widget.selectedItems()},
            reverse=True,
        )
        if not rows:
            return
        for row in rows:
            self.list_widget.takeItem(row)
        self._emit_value()

    def _clear(self) -> None:
        if self.list_widget.count() == 0:
            return
        self.list_widget.clear()
        self._emit_value()
