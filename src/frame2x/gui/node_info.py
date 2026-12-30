"""Node-local data summaries shown without running the workflow."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QGridLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core.data import VideoData, format_duration
from . import node_text, theme
from .elided_label import ElidedLabel

if TYPE_CHECKING:
    from .node_item import NodeItem


class NodeInfoPanel(QWidget):
    """Base class for data summaries embedded in a node."""

    height_changed = Signal()

    def __init__(self, item: NodeItem) -> None:
        super().__init__()
        self.item = item
        self.setFixedWidth(int(item.WIDTH) - 20)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

    def refresh(self) -> None:
        """Refresh the summary from the current node parameters."""

    def on_parameters_changed(self, param_id: str) -> None:
        """React to a parameter edit; most panels only care about one field."""

    def retranslate_ui(self) -> None:
        """Refresh translated labels while retaining displayed data."""

    def _notify_layout(self) -> None:
        layout = self.layout()
        if layout is not None:
            layout.activate()
        self.adjustSize()
        self.height_changed.emit()


class VideoSourceInfoPanel(NodeInfoPanel):
    """Immediate metadata preview for the video source node."""

    def __init__(self, item: NodeItem) -> None:
        super().__init__(item)
        self._last_key: tuple[str, int, int] | None = None
        self._display_state = "empty"
        self._display_video: VideoData | None = None
        self._display_path: Path | None = None
        self._display_error = ""
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(300)
        self._timer.timeout.connect(self.refresh)
        self._build_ui()
        self._show_empty()

    def _build_ui(self) -> None:
        self.setObjectName("node_info")
        self._set_panel_error(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 7, 8, 7)
        layout.setSpacing(3)

        self.name = ElidedLabel(mode=Qt.TextElideMode.ElideMiddle)
        name_font = QFont()
        name_font.setPointSizeF(9.5)
        name_font.setBold(True)
        self.name.setFont(name_font)
        layout.addWidget(self.name)


        self.grid_widget = QWidget()
        grid = QGridLayout(self.grid_widget)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(2)
        self._values: dict[str, QLabel] = {}
        self._key_labels: list[tuple[QLabel, str]] = []
        rows = (
            (
                ("resolution", "分辨率"),
                ("fps", "帧率"),
            ),
            (
                ("frames", "帧数"),
                ("duration", "时长"),
            ),
            (
                ("codec", "视频"),
                ("audio", "音频"),
            ),
        )
        for row, pair in enumerate(rows):
            for column, (key, label) in enumerate(pair):
                key_label = QLabel("")
                self._key_labels.append((key_label, label))
                key_label.setStyleSheet(f"color:{theme.TEXT_MUTED}; font-size:10px;")
                key_label.setMinimumWidth(32)
                value_label = QLabel("—")
                value_label.setStyleSheet(f"color:{theme.TEXT}; font-size:10px;")
                grid.addWidget(key_label, row, column * 2)
                grid.addWidget(value_label, row, column * 2 + 1)
                self._values[key] = value_label
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        layout.addWidget(self.grid_widget)

        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        self.error.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum
        )
        self.error.setStyleSheet(f"color:{theme.ERROR}; font-size:10px;")
        layout.addWidget(self.error)

    def _set_panel_error(self, error: bool) -> None:
        border = theme.ERROR if error else theme.INFO_BORDER
        self.setStyleSheet(
            f"QWidget#node_info {{ background: {theme.INFO_BG}; "
            f"border: 1px solid {border}; border-radius: 5px; }}"
            "QWidget#node_info QLabel { background: transparent; border: none; }"
        )

    def _raw_path(self) -> str:
        value = self.item.node.parameters.get("path", "")
        return "" if value is None else str(value).strip()

    def _path_editor(self) -> QLineEdit | None:
        widget = self.item.param_editor("path")
        if isinstance(widget, QLineEdit):
            return widget
        if widget is not None:
            return widget.findChild(QLineEdit)
        return None

    def _set_editor_error(self, message: str | None) -> None:
        editor = self._path_editor()
        if editor is None:
            return
        if message:
            editor.setStyleSheet(
                f"QLineEdit {{ border: 1px solid {theme.ERROR}; "
                "background: rgba(224, 108, 117, 0.10); }"
            )
            editor.setToolTip(message)
        else:
            editor.setStyleSheet("")
            editor.setToolTip("")

    @staticmethod
    def _break_long_tokens(text: str, limit: int = 28) -> str:
        chunks: list[str] = []
        for token in text.split(" "):
            if len(token) > limit:
                token = "\u200b".join(
                    token[index : index + limit] for index in range(0, len(token), limit)
                )
            chunks.append(token)
        return " ".join(chunks)

    def _set_value(self, key: str, value: str) -> None:
        self._values[key].setText(value or "—")

    def _show_empty(self) -> None:
        self._last_key = None
        self._display_state = "empty"
        self._display_video = None
        self._display_path = None
        self._display_error = ""
        self._set_editor_error(None)
        self._set_panel_error(False)
        self.name.setText(node_text.translate("未选择视频"))
        self.name.setToolTip(self.name.fullText())
        self.name.setStyleSheet(f"color:{theme.TEXT_MUTED}; font-size:11px; font-weight:600;")
        self.grid_widget.hide()
        self.error.hide()
        self.error.setMinimumHeight(0)
        self._notify_layout()

    def _show_video(self, video: VideoData, path: Path) -> None:
        self._display_state = "video"
        self._display_video = video
        self._display_path = path
        self._display_error = ""
        self._set_editor_error(None)
        self._set_panel_error(False)
        self.name.setText(path.name)
        self.name.setToolTip(str(path))
        self.name.setStyleSheet(f"color:{theme.TEXT}; font-size:11px; font-weight:600;")
        self._set_value(
            "resolution",
            f"{video.width}×{video.height}"
            if video.width and video.height
            else node_text.translate("未知"),
        )
        unknown = node_text.translate("未知")
        self._set_value("fps", f"{video.fps:.3g} fps" if video.fps else unknown)
        self._set_value("frames", str(video.frame_count) if video.frame_count else unknown)
        self._set_value(
            "duration", format_duration(video.duration) if video.duration else unknown
        )
        self._set_value("codec", video.codec.upper() if video.codec else unknown)
        if video.has_audio:
            self._set_value("audio", video.audio_codec.upper() or node_text.translate("有音频"))
        else:
            self._set_value("audio", node_text.translate("无音频"))
        self.grid_widget.show()
        self.error.hide()
        self.error.setMinimumHeight(0)
        self._notify_layout()

    def _show_error(self, message: str) -> None:
        self._display_state = "error"
        self._display_video = None
        self._display_path = None
        self._display_error = message
        self._set_editor_error(message)
        self._set_panel_error(True)
        self.name.setText(node_text.translate("无法解析视频"))
        self.name.setToolTip(self.name.fullText())
        self.name.setStyleSheet(f"color:{theme.ERROR}; font-size:11px; font-weight:600;")
        self.error.setText(self._break_long_tokens(message))
        self.error.setToolTip(message)
        self.grid_widget.hide()
        self.error.show()
        required = self.error.heightForWidth(max(1, self.width() - 16))
        self.error.setMinimumHeight(max(0, required) + 2)
        self._notify_layout()

    def on_parameters_changed(self, param_id: str) -> None:
        if param_id != "path":
            return
        if not self._raw_path():
            self._show_empty()
            return
        self._timer.start()

    def refresh(self) -> None:
        raw = self._raw_path()
        if not raw:
            self._show_empty()
            return

        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = self.item.canvas.workspace / path
        path = path.resolve()

        try:
            stat = path.stat()
        except OSError:
            self._last_key = None
            self._show_error(
                node_text.translate("文件不存在: {}").format(path.name)
            )
            return
        if not path.is_file():
            self._last_key = None
            self._show_error(
                node_text.translate("不是视频文件: {}").format(path.name)
            )
            return

        key = (str(path), stat.st_mtime_ns, stat.st_size)
        if key == self._last_key:
            return
        self._last_key = key
        try:
            video = VideoData.from_path(path)
        except Exception as exc:  # noqa: BLE001 - surface probe errors on the node
            text = (
                str(exc).strip().splitlines()[0]
                if str(exc).strip()
                else node_text.translate("无法读取视频信息")
            )
            if len(text) > 110:
                text = text[:107] + "..."
            self._show_error(text)
            return
        self._show_video(video, path)

    def retranslate_ui(self) -> None:
        for label, source in self._key_labels:
            label.setText(node_text.translate(source))
        if self._display_state == "video" and self._display_video is not None:
            if self._display_path is not None:
                self._show_video(self._display_video, self._display_path)
            return
        if self._display_state == "error":
            self._show_error(self._display_error)
            return
        self._show_empty()


class VideoQueueInfoPanel(NodeInfoPanel):
    """Compact details for the selected video without probing the whole queue."""

    def __init__(self, item: NodeItem) -> None:
        super().__init__(item)
        self.setObjectName("node_info")
        self.setFixedHeight(44)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh)
        self._key: tuple[str, int, int] | None = None
        self._cache: dict[tuple[str, int, int], VideoData | None] = {}
        self._text = ""
        self._error = False
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.label.setFixedHeight(32)
        self.label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 5, 8, 5)
        layout.addWidget(self.label)
        editor = self._editor()
        if editor is not None:
            editor.selection_changed.connect(lambda _index: self._schedule())
            editor.value_changed.connect(lambda _paths: self._schedule())
        self._show(self.tr("选择队列项以查看视频信息"), error=False)

    def _editor(self):
        from .path_list_editor import PathListEditor

        widget = self.item.param_editor("paths")
        return widget if isinstance(widget, PathListEditor) else None

    def _show(self, text: str, *, error: bool) -> None:
        self._text = text
        self._error = error
        self.label.setText(text)
        self.label.setToolTip(text)
        color = theme.ERROR if error else theme.TEXT
        border = theme.ERROR if error else theme.INFO_BORDER
        self.setStyleSheet(
            f"QWidget#node_info {{ background: {theme.INFO_BG}; "
            f"border: 1px solid {border}; border-radius: 5px; }}"
            "QWidget#node_info QLabel { background: transparent; border: none; "
            f"color: {color}; font-size: 10px; }}"
        )

    def _schedule(self) -> None:
        self._key = None
        self._show(self.tr("正在读取视频信息…"), error=False)
        self._timer.start()

    def refresh(self) -> None:
        editor = self._editor()
        path = editor.current_path() if editor is not None else None
        if path is None:
            self._key = None
            self._show(self.tr("选择队列项以查看视频信息"), error=False)
            return
        try:
            stat = path.stat()
        except OSError:
            self._key = None
            self._show(self.tr("文件不存在: {}").format(path.name), error=True)
            return
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        if key == self._key:
            return
        self._key = key
        if key in self._cache:
            cached = self._cache[key]
            if cached is not None:
                self._show(self._format_video(cached), error=False)
                return
        try:
            video = VideoData.from_path(path)
        except Exception as exc:  # noqa: BLE001 - surface probe errors in the node
            text = str(exc).strip().splitlines()
            message = text[0] if text else self.tr("无法读取视频信息")
            self._cache[key] = None
            self._show(message, error=True)
            return
        self._cache[key] = video
        self._show(self._format_video(video), error=False)

    def _format_video(self, video: VideoData) -> str:
        parts = []
        if video.width and video.height:
            parts.append(f"{video.width}×{video.height}")
        if video.fps:
            parts.append(f"{video.fps:.3g} fps")
        if video.duration:
            parts.append(format_duration(video.duration))
        if video.codec:
            parts.append(video.codec.upper())
        if video.has_audio:
            parts.append(video.audio_codec.upper() or self.tr("含音频"))
        else:
            parts.append(self.tr("无音频"))
        return " · ".join(parts)

    def on_parameters_changed(self, param_id: str) -> None:
        if param_id == "paths":
            self._schedule()

    def retranslate_ui(self) -> None:
        if self._error:
            self.refresh()
        elif self._key is not None:
            self._key = None
            self.refresh()
        else:
            self._show(self.tr("选择队列项以查看视频信息"), error=False)


def create_node_info(item: NodeItem) -> NodeInfoPanel | None:
    if item.definition.type == "video_source":
        if item.node.variant == "queue":
            return VideoQueueInfoPanel(item)
        return VideoSourceInfoPanel(item)
    return None
