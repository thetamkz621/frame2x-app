"""Media preview dock and its lightweight, off-thread image loader."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import (
    QAbstractListModel,
    QModelIndex,
    QObject,
    QPointF,
    QRectF,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QIcon,
    QImage,
    QImageReader,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListView,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from ..core.data import FrameSequence, ImageSet
from ..core.logging import LOGGER
from . import theme
from .icons import tinted_standard_icon
from .preview_video import VideoBackend, create_video_backend

_VIEWER_POOL = QThreadPool()
_VIEWER_POOL.setMaxThreadCount(1)
_THUMBNAIL_POOL = QThreadPool()
_THUMBNAIL_POOL.setMaxThreadCount(1)
_THUMBNAIL_CACHE_SIZE = 64
_THUMBNAIL_SIZE = QSize(96, 72)
_VIEWER_SIZE = QSize(1600, 1200)


class PathSequence:
    """A bounded-size way to look up ordered image paths by index."""

    def __init__(
        self,
        count: int,
        path_at: Callable[[int], Path | None],
        *,
        values: tuple[Path, ...] | None = None,
    ) -> None:
        self.count = max(0, int(count))
        self._path_at = path_at
        self._values = values

    @classmethod
    def from_paths(cls, paths: Sequence[Path]) -> PathSequence:
        # Preview streams already own a Path tuple; avoid rebuilding every Path
        # on the UI thread for large 4K frame sequences.
        values = tuple(paths)
        return cls(
            len(values),
            lambda index: values[index] if 0 <= index < len(values) else None,
            values=values,
        )

    def is_prefix_of(self, other: PathSequence) -> bool:
        if (
            self._values is None
            or other._values is None
            or self.count > other.count
        ):
            return False
        return other._values[: self.count] == self._values

    def path_at(self, index: int) -> Path | None:
        if not 0 <= index < self.count:
            return None
        return self._path_at(index)


def frame_path_sequence(frames: FrameSequence) -> PathSequence:
    """Resolve numbered frames without scanning directories twice when possible."""
    if frames.pattern and frames.contiguous:

        def resolve(index: int) -> Path | None:
            try:
                number = frames.first_number + index
                return frames.directory / (frames.pattern % number)
            except (TypeError, ValueError):
                return None

        return PathSequence(frames.frame_count, resolve)
    return PathSequence.from_paths(frames.frame_paths())


def first_frame_path(frames: FrameSequence) -> Path | None:
    return frame_path_sequence(frames).path_at(0)


@dataclass(frozen=True)
class DecodedImage:
    image: QImage | None
    width: int = 0
    height: int = 0
    error: str = ""


class _DecodeSignals(QObject):
    finished = Signal(int, object)


class _DecodeTask(QRunnable):
    def __init__(
        self,
        request_id: int,
        path: Path,
        maximum: QSize,
        signals: _DecodeSignals,
    ) -> None:
        super().__init__()
        self._request_id = request_id
        self._path = path
        self._maximum = maximum
        self._signals = signals

    def run(self) -> None:
        result = decode_image(self._path, self._maximum)
        self._signals.finished.emit(self._request_id, result)


def decode_image(path: Path, maximum: QSize) -> DecodedImage:
    """Decode a preview-sized QImage; safe to call on a worker thread."""
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    size = reader.size()
    original_width = size.width() if size.isValid() else 0
    original_height = size.height() if size.isValid() else 0
    if size.isValid() and (
        size.width() > maximum.width() or size.height() > maximum.height()
    ):
        reader.setScaledSize(
            size.scaled(maximum, Qt.AspectRatioMode.KeepAspectRatio)
        )
    image = reader.read()
    if image.isNull():
        message = reader.errorString() or "unreadable image"
        return DecodedImage(
            image=None,
            width=original_width,
            height=original_height,
            error=message,
        )
    if original_width <= 0 or original_height <= 0:
        original_width, original_height = image.width(), image.height()
    return DecodedImage(image=image, width=original_width, height=original_height)


class PreviewImage(QLabel):
    """Scales the source image to the available space with aspect preserved."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(1, 1)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self._source: QImage | None = None

    def set_source(self, source: QPixmap | QImage | None) -> None:
        if isinstance(source, QPixmap):
            self._source = source.toImage() if not source.isNull() else None
        elif isinstance(source, QImage):
            self._source = source if not source.isNull() else None
        else:
            self._source = None
        if self._source is not None:
            self.setText("")
        self._rescale()

    def clear_content(self) -> None:
        """Clear both image and text before showing a new message."""
        self._source = None
        self.setPixmap(QPixmap())
        self.setText("")

    def has_image(self) -> bool:
        return self._source is not None

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._rescale()

    def _rescale(self) -> None:
        if self._source is None:
            return
        if self.width() <= 2 or self.height() <= 2:
            return
        self.setPixmap(
            QPixmap.fromImage(self._source).scaled(
                self.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )


class ThumbnailModel(QAbstractListModel):
    """Virtual thumbnail strip; only visible icons are requested from the panel."""

    def __init__(
        self,
        panel: PreviewPanel,
        paths: PathSequence,
        generation: int,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._panel = panel
        self._paths = paths
        self._generation = generation

    def rowCount(self, parent: QModelIndex | None = None) -> int:
        if parent is not None and parent.isValid():
            return 0
        return self._paths.count

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < self._paths.count:
            return None
        if role == Qt.ItemDataRole.DecorationRole:
            return self._panel._thumbnail_icon(self._generation, index.row())
        if role == Qt.ItemDataRole.ToolTipRole:
            path = self._paths.path_at(index.row())
            return str(path) if path is not None else ""
        if role == Qt.ItemDataRole.UserRole:
            return index.row()
        return None

    def set_paths(
        self, paths: PathSequence, old_count: int, new_count: int
    ) -> None:
        """Extend the model in place while processing appends frames."""
        if new_count > old_count:
            self.beginInsertRows(QModelIndex(), old_count, new_count - 1)
            self._paths = paths
            self.endInsertRows()
        else:
            self._paths = paths

    def thumbnail_ready(self, index: int) -> None:
        if 0 <= index < self._paths.count:
            model_index = self.index(index, 0)
            self.dataChanged.emit(
                model_index, model_index, [Qt.ItemDataRole.DecorationRole]
            )


class _VideoStateIcon(QAbstractButton):
    """Painted play/slash badge that acts as a button in the ready state."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(54, 54)
        self.setCheckable(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._unavailable = True
        self._clickable = False

    def set_state(
        self,
        *,
        unavailable: bool,
        clickable: bool,
        label: str = "",
    ) -> None:
        self._unavailable = bool(unavailable)
        self._clickable = bool(clickable)
        self.setEnabled(self._clickable)
        self.setFocusPolicy(
            Qt.FocusPolicy.StrongFocus
            if self._clickable
            else Qt.FocusPolicy.NoFocus
        )
        self.setCursor(
            Qt.CursorShape.PointingHandCursor
            if self._clickable
            else Qt.CursorShape.ArrowCursor
        )
        self.setToolTip(label if self._clickable else "")
        self.setAccessibleName(label if self._clickable else "")
        self.update()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        if self._clickable:
            self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        if self._clickable:
            self.update()

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        if self._clickable:
            self.update()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        if self._clickable:
            self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        active = self._clickable and self.isEnabled()
        hovered = active and self.underMouse()
        pressed = active and self.isDown()
        focused = active and self.hasFocus()

        if pressed:
            surface = theme.SURFACE_PRESSED
        elif hovered:
            surface = theme.SURFACE_HOVER
        else:
            surface = theme.SURFACE
        border = theme.FOCUS_BORDER if (hovered or pressed or focused) else theme.BORDER
        painter.setPen(QPen(QColor(border), 1.2 if not focused else 1.8))
        painter.setBrush(QColor(surface))
        painter.drawEllipse(QRectF(7.0, 7.0, 40.0, 40.0))

        triangle = QPolygonF(
            [QPointF(23.0, 18.0), QPointF(23.0, 36.0), QPointF(37.0, 27.0)]
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(
            QColor(theme.TEXT if active else theme.TEXT_MUTED)
        )
        painter.drawPolygon(triangle)

        if self._unavailable:
            # A surface-colored halo keeps the slash clear over the play icon.
            painter.setPen(
                QPen(
                    QColor(surface),
                    4.2,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawLine(QPointF(17.0, 17.0), QPointF(37.0, 37.0))
            painter.setPen(
                QPen(
                    QColor(theme.WARNING),
                    1.8,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawLine(QPointF(17.0, 17.0), QPointF(37.0, 37.0))
        painter.end()


class VideoFallback(QFrame):
    """Centered empty/error state used instead of an unplayable video surface."""

    play_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._title = ""
        self._description = ""
        self._detail = ""
        self._state = "empty"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(0)
        layout.addStretch(1)
        self.icon = _VideoStateIcon()
        self.icon.clicked.connect(self.play_requested.emit)
        layout.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(8)
        self.title_label = QLabel("")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setWordWrap(True)
        layout.addWidget(self.title_label)
        layout.addSpacing(5)
        self.description_label = QLabel("")
        self.description_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.description_label.setWordWrap(True)
        layout.addWidget(self.description_label)
        layout.addSpacing(9)
        self.detail_label = QLabel("")
        self.detail_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail_label.setWordWrap(True)
        self.detail_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.detail_label)
        layout.addStretch(1)
        self.refresh_theme()

    def show_ready(self, play_label: str = "") -> None:
        self._state = "ready"
        self._show_state(
            unavailable=False,
            clickable=True,
            play_label=play_label,
            title=self.tr("视频预览"),
            description=self.tr("点击播放以加载视频画面。"),
            detail="",
        )

    def show_unavailable(self, technical: str = "") -> None:
        self._state = "unavailable"
        self._show_state(
            unavailable=True,
            title=self.tr("无法播放视频"),
            description=self.tr(
                "缺少可用的视频播放组件"
            ),
            detail=technical,
        )

    def show_error(self, technical: str = "") -> None:
        self._state = "error"
        self._show_state(
            unavailable=True,
            title=self.tr("无法播放此视频"),
            description=self.tr("请检查文件格式或系统解码组件。"),
            detail=technical,
        )

    def show_paused(self) -> None:
        self._state = "paused"
        self._show_state(
            unavailable=False,
            title=self.tr("预览已暂停"),
            description=self.tr("运行结束后会自动刷新当前结果。"),
            detail="",
        )

    def _show_state(
        self,
        *,
        unavailable: bool,
        title: str,
        description: str,
        detail: str,
        clickable: bool = False,
        play_label: str = "",
    ) -> None:
        technical = str(detail or "").strip()
        shown = technical if len(technical) <= 140 else f"{technical[:137]}…"
        self._title = title
        self._description = description
        self._detail = technical
        self.icon.set_state(
            unavailable=unavailable,
            clickable=clickable,
            label=play_label,
        )
        self.title_label.setText(title)
        self.description_label.setText(description)
        self.description_label.setVisible(bool(description))
        self.detail_label.setText(shown)
        self.detail_label.setVisible(bool(shown))
        self.detail_label.setToolTip(technical)
        self.setToolTip(technical)

    def text(self) -> str:
        """Return all visible copy; useful for accessibility and tests."""
        return "\n".join(
            part for part in (self._title, self._description, self._detail) if part
        )

    def setText(self, message: str) -> None:
        self._state = "message"
        self._show_state(
            unavailable=True, title=str(message), description="", detail=""
        )

    def retranslate_ui(self) -> None:
        """Refresh fallback copy without changing the video backend state."""
        if self._state == "ready":
            self.show_ready(self.tr("播放"))
        elif self._state == "unavailable":
            self.show_unavailable(self._detail)
        elif self._state == "error":
            self.show_error(self._detail)
        elif self._state == "paused":
            self.show_paused()

    def refresh_theme(self) -> None:
        self.setStyleSheet(
            f"VideoFallback {{ background:{theme.LOG_BG}; "
            f"border:1px solid {theme.BORDER}; border-radius:6px; }}"
        )
        self.title_label.setStyleSheet(
            f"color:{theme.TEXT_SOFT}; font-size:13px; font-weight:600; "
            "background:transparent; border:none;"
        )
        self.description_label.setStyleSheet(
            f"color:{theme.TEXT_MUTED}; font-size:11px; "
            "background:transparent; border:none;"
        )
        self.detail_label.setStyleSheet(
            f"color:{theme.TEXT_MUTED}; font-size:10px; "
            "background:transparent; border:none;"
        )
        self.icon.update()


class PreviewPanel(QWidget):
    """Right-side dock content supporting images, sequences and video."""

    def __init__(self, parent=None, *, video_backend: VideoBackend | None = None) -> None:
        super().__init__(parent)
        self.setMinimumWidth(250)
        self._kind = ""
        self._paths: PathSequence | None = None
        self._label = ""
        self._fps = 0.0
        self._current_index = -1
        self._generation = 0
        self._detail_base = ""
        self._append_dimensions = False
        self._active = True
        self._seeking = False
        self._video_path: Path | None = None
        self._video_released = False
        self._video_loaded = False
        self._video_playing = False
        self._video_duration = 0
        self._video_position = 0
        self._video_backend_installed = False

        self._decode_signals = _DecodeSignals(self)
        self._decode_signals.finished.connect(self._on_decoded)
        self._next_decode_id = 1
        self._viewer_request = 0
        self._viewer_cutoff = 0
        self._viewer_inflight = False
        self._viewer_inflight_id = 0
        self._viewer_active: tuple[int, int, int] | None = None
        self._viewer_pending: tuple[Path, QSize, int, int, int] | None = None
        self._thumb_cache: OrderedDict[tuple[int, int], QIcon] = OrderedDict()
        self._thumb_pending: dict[tuple[int, int], int] = {}
        self._request_target: dict[int, tuple[str, int, int]] = {}

        self._play_timer = QTimer(self)
        self._play_timer.timeout.connect(self._advance_frame)

        self._build_ui(video_backend)
        self.refresh_theme()
        self.show_prompt()

    # ------------------------------------------------------------------ layout
    def _build_ui(self, video_backend: VideoBackend | None) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(7)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel(self.tr("预览"))
        header.addWidget(self.title)
        header.addStretch(1)
        self.status = QLabel("")
        self.status.setObjectName("previewStatus")
        self.status.hide()
        header.addWidget(self.status)
        layout.addLayout(header)

        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)

        # Image / image-set / frame-sequence page.
        self.image_page = QWidget()
        image_layout = QVBoxLayout(self.image_page)
        image_layout.setContentsMargins(0, 0, 0, 0)
        image_layout.setSpacing(6)
        self.image = PreviewImage()
        image_layout.addWidget(self.image, 1)

        self.navigation = QWidget()
        navigation_layout = QHBoxLayout(self.navigation)
        navigation_layout.setContentsMargins(0, 0, 0, 0)
        navigation_layout.setSpacing(4)
        self.previous_button = QPushButton()
        self._configure_icon_button(
            self.previous_button,
            QStyle.StandardPixmap.SP_ArrowLeft,
            self.tr("上一项"),
            width=32,
        )
        self.index_label = QLabel("")
        self.index_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.play_button = QPushButton()
        self._configure_icon_button(
            self.play_button,
            QStyle.StandardPixmap.SP_MediaPlay,
            self.tr("播放"),
            width=32,
        )
        self.next_button = QPushButton()
        self._configure_icon_button(
            self.next_button,
            QStyle.StandardPixmap.SP_ArrowRight,
            self.tr("下一项"),
            width=32,
        )
        navigation_layout.addWidget(self.previous_button)
        navigation_layout.addWidget(self.index_label, 1)
        navigation_layout.addWidget(self.play_button)
        navigation_layout.addWidget(self.next_button)
        image_layout.addWidget(self.navigation)

        self.frame_slider = QSlider(Qt.Orientation.Horizontal)
        image_layout.addWidget(self.frame_slider)

        self.thumbnails = QListView()
        self.thumbnails.setFlow(QListView.Flow.LeftToRight)
        self.thumbnails.setWrapping(False)
        self.thumbnails.setResizeMode(QListView.ResizeMode.Adjust)
        self.thumbnails.setMovement(QListView.Movement.Static)
        self.thumbnails.setUniformItemSizes(True)
        self.thumbnails.setIconSize(_THUMBNAIL_SIZE)
        self.thumbnails.setFixedHeight(_THUMBNAIL_SIZE.height() + 24)
        self.thumbnails.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.thumbnails.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.thumbnails.setSelectionMode(
            QListView.SelectionMode.SingleSelection
        )
        image_layout.addWidget(self.thumbnails)
        self.stack.addWidget(self.image_page)

        # Video page.
        self.video_page = QWidget()
        video_layout = QVBoxLayout(self.video_page)
        video_layout.setContentsMargins(0, 0, 0, 0)
        video_layout.setSpacing(6)
        self.video_stack = QStackedWidget()
        self.video_stack.setMinimumHeight(150)
        self.video_fallback = VideoFallback()
        self.video_stack.addWidget(self.video_fallback)
        self.video_backend: VideoBackend | None = None
        video_layout.addWidget(self.video_stack, 1)

        video_controls = QHBoxLayout()
        video_controls.setContentsMargins(0, 0, 0, 0)
        video_controls.setSpacing(4)
        self.video_play_button = QPushButton()
        self._configure_icon_button(
            self.video_play_button,
            QStyle.StandardPixmap.SP_MediaPlay,
            self.tr("播放"),
        )
        self.video_slider = QSlider(Qt.Orientation.Horizontal)
        self.video_slider.setRange(0, 0)
        self.video_time = QLabel("00:00 / 00:00")
        self.video_time.setMinimumWidth(82)
        video_controls.addWidget(self.video_play_button)
        video_controls.addWidget(self.video_slider, 1)
        video_controls.addWidget(self.video_time)
        video_layout.addLayout(video_controls)

        volume_controls = QHBoxLayout()
        volume_controls.setContentsMargins(0, 0, 0, 0)
        volume_controls.setSpacing(5)
        self.mute_button = QPushButton()
        self.mute_button.setCheckable(True)
        self._configure_icon_button(
            self.mute_button,
            QStyle.StandardPixmap.SP_MediaVolume,
            self.tr("静音"),
        )
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(80)
        self.volume_slider.setToolTip(self.tr("音量"))
        volume_controls.addWidget(self.mute_button)
        volume_controls.addWidget(self.volume_slider, 1)
        video_layout.addLayout(volume_controls)
        self.stack.addWidget(self.video_page)

        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setAlignment(
            Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
        )
        layout.addWidget(self.detail)

        self.previous_button.clicked.connect(lambda: self.step(-1))
        self.next_button.clicked.connect(lambda: self.step(1))
        self.play_button.clicked.connect(self.toggle_frame_playback)
        self.frame_slider.valueChanged.connect(self._on_slider_changed)
        self.video_play_button.clicked.connect(self.toggle_video_playback)
        self.video_slider.sliderPressed.connect(self._begin_video_seek)
        self.video_slider.sliderReleased.connect(self._finish_video_seek)
        self.video_slider.sliderMoved.connect(self._show_video_seek_position)
        self.video_slider.valueChanged.connect(self._on_video_slider_value_changed)
        self.mute_button.toggled.connect(self._toggle_mute)
        self.volume_slider.valueChanged.connect(self._change_volume)
        self.video_fallback.play_requested.connect(self.toggle_video_playback)
        self._set_play_state(self.play_button, False)
        self._set_play_state(self.video_play_button, False)
        self._set_mute_state(False)

        self._thumb_model: ThumbnailModel | None = None
        self._thumbnail_selection = None
        self._create_shortcuts()
        if video_backend is not None:
            self._install_video_backend(video_backend)

    def _tinted_standard_icon(
        self,
        standard: QStyle.StandardPixmap,
        color: str | None = None,
    ) -> QIcon:
        """Tint a Qt standard icon so it remains visible in both app themes."""
        return tinted_standard_icon(self, standard, color)

    def _configure_icon_button(
        self,
        button: QPushButton,
        icon: QStyle.StandardPixmap,
        label: str,
        *,
        width: int = 30,
    ) -> None:
        """Make a compact icon-only button with a stable, non-shifting size."""
        button.setText("")
        button.setProperty("iconOnly", True)
        button.setIcon(self._tinted_standard_icon(icon))
        button.setIconSize(QSize(18, 18))
        button.setFixedSize(width, 28)
        button.setToolTip(label)
        button.setAccessibleName(label)

    def _set_play_state(self, button: QPushButton, playing: bool) -> None:
        icon = (
            QStyle.StandardPixmap.SP_MediaPause
            if playing
            else QStyle.StandardPixmap.SP_MediaPlay
        )
        label = self.tr("暂停") if playing else self.tr("播放")
        button.setText("")
        button.setIcon(self._tinted_standard_icon(icon, theme.TEXT))
        button.setToolTip(label)
        button.setAccessibleName(label)
        button.setProperty("playing", bool(playing))

    def _set_mute_state(self, muted: bool) -> None:
        muted = bool(muted)
        self.mute_button.blockSignals(True)
        self.mute_button.setChecked(muted)
        self.mute_button.blockSignals(False)
        icon = (
            QStyle.StandardPixmap.SP_MediaVolumeMuted
            if muted
            else QStyle.StandardPixmap.SP_MediaVolume
        )
        label = self.tr("取消静音") if muted else self.tr("静音")
        self.mute_button.setText("")
        self.mute_button.setIcon(
            self._tinted_standard_icon(
                icon,
                theme.TEXT_MUTED if muted else theme.TEXT_SOFT,
            )
        )
        self.mute_button.setToolTip(label)
        self.mute_button.setAccessibleName(label)
        self.mute_button.setProperty("muted", muted)

    def _install_video_backend(self, backend: VideoBackend) -> None:
        """Attach a backend without importing Qt Multimedia at startup."""
        if self._video_backend_installed:
            return
        backend.position_changed.connect(self._on_video_position)
        backend.duration_changed.connect(self._on_video_duration)
        backend.playing_changed.connect(self._on_video_playing)
        backend.error_changed.connect(self._on_video_error)
        self.video_backend = backend
        if backend.available:
            # QStackedWidget keeps non-current pages hidden. Avoid an immediate
            # setCurrentWidget()+hide() pair here: remapping QVideoWidget's
            # native X11 window twice in one event turn can deadlock KWin.
            self.video_stack.addWidget(backend.widget())
        else:
            # Backend implementations may still expose a placeholder widget;
            # it is not part of the stack and must never float over the panel.
            backend.widget().hide()
        self._video_backend_installed = True

    def _ensure_video_backend(self) -> VideoBackend:
        if self.video_backend is None:
            self._install_video_backend(create_video_backend(self))
        assert self.video_backend is not None
        return self.video_backend

    def _create_shortcuts(self) -> None:
        self._shortcut_previous = QShortcut(QKeySequence(Qt.Key.Key_Left), self)
        self._shortcut_previous.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self._shortcut_previous.activated.connect(lambda: self.step(-1))
        self._shortcut_next = QShortcut(QKeySequence(Qt.Key.Key_Right), self)
        self._shortcut_next.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self._shortcut_next.activated.connect(lambda: self.step(1))
        self._shortcut_previous.setEnabled(False)
        self._shortcut_next.setEnabled(False)

    # --------------------------------------------------------------- messages
    def show_prompt(self) -> None:
        self.show_message(self.tr("选择要预览的节点"))

    def show_message(self, message: str) -> None:
        self.show_waiting(message)

    def show_waiting(
        self,
        message: str,
        *,
        status: str = "",
        status_kind: str = "neutral",
        detail: str = "",
    ) -> None:
        """Show a neutral/waiting prompt while retaining an optional badge."""
        self._stop_gallery()
        self._release_video(clear_source=True)
        self._kind = "message"
        self._paths = None
        self._set_status(status, status_kind)
        self.stack.setCurrentWidget(self.image_page)
        self.image.clear_content()
        self.image.setText(message)
        self._hide_gallery_controls()
        self.detail.setText(detail)

    def _show_collection(
        self,
        kind: str,
        paths: PathSequence,
        detail: str,
        *,
        status: str = "",
        status_kind: str = "neutral",
        fps: float = 0.0,
        start_index: int = 0,
        append_dimensions: bool = False,
    ) -> None:
        self._stop_gallery()
        self._release_video(clear_source=True)
        self._kind = kind
        self._paths = paths
        self._fps = float(fps) if fps and fps > 0 else 24.0
        self._detail_base = detail
        self._append_dimensions = append_dimensions
        self.detail.setText(detail)
        self._generation += 1
        self._viewer_cutoff = 0
        self._viewer_pending = None
        self._thumb_cache.clear()
        self._thumb_pending.clear()
        self._request_target.clear()
        self._set_status(status, status_kind)
        self.stack.setCurrentWidget(self.image_page)
        self.image.clear_content()

        count = paths.count
        if count <= 0:
            self._hide_gallery_controls()
            self.image.setText(self.tr("没有可预览的图片"))
            self.detail.setText(detail)
            return
        index = min(max(0, start_index), count - 1)
        self._current_index = index
        self.index_label.setText(self.tr("{} / {}").format(index + 1, count))
        self._configure_gallery_controls(count)
        self.frame_slider.blockSignals(True)
        self.frame_slider.setRange(0, max(0, count - 1))
        self.frame_slider.setValue(index)
        self.frame_slider.blockSignals(False)
        # Register the viewer decode before the model can request the same
        # frame as a thumbnail.
        self._load_current_image(opportunistic=False)
        self._replace_thumbnail_model(paths)
        self._sync_thumbnail_selection(index)

    def _replace_thumbnail_model(self, paths: PathSequence) -> None:
        old = self._thumb_model
        if self._thumbnail_selection is not None:
            try:
                self._thumbnail_selection.currentChanged.disconnect(
                    self._on_thumbnail_changed
                )
            except (RuntimeError, TypeError):
                pass
        self._thumb_model = ThumbnailModel(
            self, paths, self._generation, self
        )
        self.thumbnails.setModel(self._thumb_model)
        self._thumbnail_selection = self.thumbnails.selectionModel()
        if self._thumbnail_selection is not None:
            self._thumbnail_selection.currentChanged.connect(
                self._on_thumbnail_changed
            )
        if old is not None:
            old.deleteLater()

    def _configure_gallery_controls(self, count: int) -> None:
        self._sync_gallery_controls(count)
        self._set_play_state(self.play_button, False)

    def _sync_gallery_controls(self, count: int) -> None:
        is_frames = self._kind == "frames"
        multiple = count > 1
        if not (is_frames and multiple):
            self._stop_frame_playback()
        self.navigation.setVisible(multiple)
        self.frame_slider.setVisible(is_frames and multiple)
        self.thumbnails.setVisible(multiple)
        self.play_button.setVisible(is_frames)
        self.play_button.setEnabled(is_frames and multiple)
        self.previous_button.setEnabled(multiple)
        self.next_button.setEnabled(multiple)
        self._shortcut_previous.setEnabled(multiple)
        self._shortcut_next.setEnabled(multiple)

    def _hide_gallery_controls(self) -> None:
        self.navigation.hide()
        self.frame_slider.hide()
        self.thumbnails.hide()
        self._shortcut_previous.setEnabled(False)
        self._shortcut_next.setEnabled(False)

    # --------------------------------------------------------------- adapters
    def show_frames(
        self,
        label: str,
        frames: FrameSequence,
        *,
        status: str = "",
        status_kind: str = "neutral",
    ) -> None:
        self._label = label
        self._show_collection(
            "frames",
            frame_path_sequence(frames),
            frames.summary(),
            status=status,
            status_kind=status_kind,
            fps=frames.fps,
        )

    def show_images(
        self,
        label: str,
        images: ImageSet,
        *,
        status: str = "",
        status_kind: str = "neutral",
    ) -> None:
        self._label = label
        self._show_collection(
            "images",
            PathSequence.from_paths(images.paths()),
            images.summary(),
            status=status,
            status_kind=status_kind,
        )

    def show_image_paths(
        self,
        label: str,
        paths: Sequence[Path],
        detail: str,
        *,
        status: str | None = None,
        status_kind: str = "live",
        fps: float = 0.0,
        start_index: int = 0,
        append_dimensions: bool = True,
    ) -> None:
        if status is None:
            status = self.tr("即时预览")
        self._label = label
        self._show_collection(
            "frames" if fps > 0 else "images",
            PathSequence.from_paths(paths),
            detail,
            status=status,
            status_kind=status_kind,
            fps=fps,
            start_index=start_index,
            append_dimensions=append_dimensions,
        )

    def show_video_path(
        self,
        label: str,
        path: Path,
        detail: str,
        *,
        status: str | None = None,
        status_kind: str = "neutral",
    ) -> None:
        if status is None:
            status = self.tr("当前结果")
        if not Path(path).is_file():
            self.show_message(self.tr("视频文件不存在或无法读取"))
            self.detail.setText(detail)
            return
        # Keep the native video page in place while replacing its source;
        # hiding and showing QVideoWidget in the same event turn can deadlock
        # KWin/X11.  Only callers leaving the video page hide the surface.
        self._release_video(clear_source=True, keep_surface=True)
        self._stop_gallery()
        self._kind = "video"
        self._paths = None
        self._label = label
        self._detail_base = detail
        self._append_dimensions = False
        self._set_status(status, status_kind)
        self.frame_slider.hide()
        self._hide_gallery_controls()
        self.stack.setCurrentWidget(self.video_page)
        self.detail.setText(detail)
        self._video_path = Path(path)
        self._video_released = False
        self._video_loaded = False
        self._video_duration = 0
        self._video_position = 0
        self.video_slider.blockSignals(True)
        self.video_slider.setRange(0, 0)
        self.video_slider.setValue(0)
        self.video_slider.blockSignals(False)
        self.video_time.setText("00:00 / 00:00")
        self._video_playing = False
        self._set_play_state(self.video_play_button, False)
        self._set_mute_state(False)
        backend = self.video_backend
        if backend is None:
            # Avoid loading Qt Multimedia merely to show the video pane. On
            # remote/headless systems the media plugin can block or crash
            # during initialization; activate it only on an explicit play.
            self._set_video_controls_enabled(False)
            self.video_play_button.setEnabled(True)
            self.video_stack.setCurrentWidget(self.video_fallback)
            self.video_fallback.show_ready(self.tr("播放"))
        else:
            self._set_video_controls_enabled(backend.available)
            if backend.available:
                self._load_video_into_backend(play=False)
            else:
                self.video_stack.setCurrentWidget(self.video_fallback)
                self.video_fallback.show_unavailable(backend.unavailable_reason)

    def show_video_data(
        self,
        label: str,
        video,
        *,
        status: str = "",
        status_kind: str = "neutral",
    ) -> None:
        self.show_video_path(
            label,
            video.path,
            video.summary(),
            status=status,
            status_kind=status_kind,
        )

    def _can_extend_collection(self, kind: str, paths: PathSequence) -> bool:
        return (
            self._kind == kind
            and self._paths is not None
            and self._paths.count > 0
            and self._paths.is_prefix_of(paths)
            and self.stack.currentWidget() is self.image_page
        )

    def _extend_collection(
        self,
        paths: PathSequence,
        detail: str,
        *,
        fps: float = 0.0,
        append_dimensions: bool = False,
    ) -> None:
        """Append newly produced frames without rebuilding the gallery."""
        old_count = self._paths.count if self._paths is not None else 0
        new_count = paths.count
        was_at_end = self._current_index >= max(0, old_count - 1)
        self._paths = paths
        if fps and fps > 0:
            self._fps = float(fps)
        self._detail_base = detail
        self._append_dimensions = append_dimensions
        if self._thumb_model is not None and self.thumbnails.model() is self._thumb_model:
            self._thumb_model.set_paths(paths, old_count, new_count)
        self.frame_slider.blockSignals(True)
        self.frame_slider.setRange(0, max(0, new_count - 1))
        self.frame_slider.blockSignals(False)
        self._sync_gallery_controls(new_count)
        self.detail.setText(detail)
        if (
            was_at_end
            and not self._play_timer.isActive()
            and self._current_index != new_count - 1
        ):
            self._select_index(new_count - 1, opportunistic=True)
            return
        if 0 <= self._current_index < new_count:
            self.index_label.setText(
                self.tr("{} / {}").format(self._current_index + 1, new_count)
            )
            self.frame_slider.blockSignals(True)
            self.frame_slider.setValue(self._current_index)
            self.frame_slider.blockSignals(False)

    def show_processing(
        self,
        label: str,
        kind: str,
        paths: Sequence[Path],
        *,
        expected: int | None = None,
        stage: str = "",
        fps: float = 0.0,
        append_dimensions: bool = False,
    ) -> None:
        discovered = len(paths)
        count = (
            f"{discovered} / {expected}" if expected is not None else str(discovered)
        )
        unit = self.tr("帧") if kind == "frames" else self.tr("张")
        parts = [self.tr("已生成 {} {}").format(count, unit)]
        if stage:
            parts.append(stage)
        detail = " · ".join(parts)
        if not paths:
            self.show_message(self.tr("等待首个结果…"))
            self._kind = "processing"
            self._detail_base = detail
            self._append_dimensions = False
            self._set_status(self.tr("处理中"), "processing")
            self.detail.setText(detail)
            self._paths = None
            return
        self._label = label
        sequence = PathSequence.from_paths(paths)
        if self._can_extend_collection(kind, sequence):
            self._extend_collection(
                sequence,
                detail,
                fps=fps,
                append_dimensions=append_dimensions,
            )
            self._set_status(self.tr("处理中"), "processing")
            return
        self._show_collection(
            kind,
            sequence,
            detail,
            status=self.tr("处理中"),
            status_kind="processing",
            fps=fps,
            start_index=len(paths) - 1,
            append_dimensions=append_dimensions,
        )
        self._detail_base = detail
        self._set_status(self.tr("处理中"), "processing")

    # --------------------------------------------------------------- gallery
    def _select_index(self, index: int, *, opportunistic: bool = False) -> None:
        if self._paths is None:
            return
        if not 0 <= index < self._paths.count:
            return
        self._current_index = index
        self.index_label.setText(
            self.tr("{} / {}").format(index + 1, self._paths.count)
        )
        self.frame_slider.blockSignals(True)
        self.frame_slider.setValue(index)
        self.frame_slider.blockSignals(False)
        # Start the viewer request before scrolling the list: QListView then
        # sees an in-flight viewer decode and does not decode the same frame a
        # second time as a thumbnail.
        self._load_current_image(opportunistic=opportunistic)
        self._sync_thumbnail_selection(index)

    def _sync_thumbnail_selection(self, index: int) -> None:
        if self._thumb_model is None or self.thumbnails.model() is not self._thumb_model:
            return
        model_index = self._thumb_model.index(index, 0)
        if not model_index.isValid():
            return
        self.thumbnails.setCurrentIndex(model_index)
        # Select via the selection model to avoid changing the hidden current
        # item before keyboard navigation and to keep scrolling predictable.
        selection = self.thumbnails.selectionModel()
        if selection is not None:
            from PySide6.QtCore import QItemSelectionModel

            selection.setCurrentIndex(
                model_index,
                QItemSelectionModel.SelectionFlag.ClearAndSelect
                | QItemSelectionModel.SelectionFlag.Rows,
            )
        self.thumbnails.scrollTo(model_index, QListView.ScrollHint.EnsureVisible)

    def step(self, delta: int) -> None:
        if self._paths is None or self._paths.count <= 0:
            return
        target = self._current_index + delta
        if 0 <= target < self._paths.count:
            self._select_index(target)

    def _on_slider_changed(self, value: int) -> None:
        if self._kind == "frames" and value != self._current_index:
            self._select_index(value)

    def _on_thumbnail_changed(self, current: QModelIndex, _previous: QModelIndex) -> None:
        if current.isValid() and current.row() != self._current_index:
            self._select_index(current.row())

    def toggle_frame_playback(self) -> None:
        if self._kind != "frames" or self._paths is None or self._paths.count <= 1:
            return
        if self._play_timer.isActive():
            self._stop_frame_playback()
            return
        if self._current_index >= self._paths.count - 1:
            self._select_index(0)
        interval = max(16, round(1000.0 / max(1.0, self._fps)))
        self._play_timer.start(interval)
        self._set_play_state(self.play_button, True)

    def _advance_frame(self) -> None:
        if self._paths is None or self._current_index + 1 >= self._paths.count:
            self._stop_frame_playback()
            return
        self._select_index(self._current_index + 1, opportunistic=True)

    def _stop_frame_playback(self) -> None:
        was_playing = self._play_timer.isActive()
        self._play_timer.stop()
        self._set_play_state(self.play_button, False)
        if was_playing and self._paths is not None:
            # Thumbnail decoding is suppressed while frames advance quickly;
            # fill the few visible neighbours once playback settles.
            start = max(0, self._current_index - 2)
            stop = min(self._paths.count, self._current_index + 3)
            for index in range(start, stop):
                self._ensure_thumbnail(index)

    def _stop_gallery(self) -> None:
        self._stop_frame_playback()
        self._generation += 1
        self._paths = None
        self._current_index = -1
        self._viewer_request += 1
        self._viewer_pending = None

    def _viewer_target_size(self) -> QSize:
        dpr = max(1.0, float(self.image.devicePixelRatioF() or 1.0))
        width = max(480, round(self.image.width() * dpr))
        height = max(360, round(self.image.height() * dpr))
        return QSize(
            min(_VIEWER_SIZE.width(), width),
            min(_VIEWER_SIZE.height(), height),
        )

    def _load_current_image(self, *, opportunistic: bool = False) -> None:
        if self._paths is None:
            return
        path = self._paths.path_at(self._current_index)
        if path is None:
            self.image.clear_content()
            self.image.setText(self.tr("图片路径无效"))
            return
        if not self.image.has_image():
            self.image.clear_content()
            self.image.setText(self.tr("正在载入…"))
        self.detail.setText(self._detail_base)
        self._viewer_request += 1
        request_id = self._viewer_request
        if not opportunistic:
            # Interactive jumps discard older in-flight results. Playback and
            # live-frame updates keep showing every completed decode so a slow
            # 4K decoder advances at its own speed instead of never displaying.
            self._viewer_cutoff = max(self._viewer_cutoff, request_id)
        self._viewer_pending = (
            path,
            self._viewer_target_size(),
            self._generation,
            request_id,
            self._current_index,
        )
        if not self._viewer_inflight:
            self._start_pending_viewer()

    def _start_pending_viewer(self) -> None:
        pending = self._viewer_pending
        if pending is None:
            return
        self._viewer_pending = None
        path, maximum, generation, request_id, index = pending
        decode_id = self._submit_decode(path, maximum, _VIEWER_POOL)
        self._viewer_inflight = True
        self._viewer_inflight_id = decode_id
        self._viewer_active = (generation, request_id, index)

    def _submit_decode(self, path: Path, maximum: QSize, pool: QThreadPool) -> int:
        decode_id = self._next_decode_id
        self._next_decode_id += 1
        task = _DecodeTask(decode_id, path, maximum, self._decode_signals)
        pool.start(task)
        return decode_id

    def _on_decoded(self, decode_id: int, result: DecodedImage) -> None:
        if decode_id == self._viewer_inflight_id:
            self._viewer_inflight = False
            self._viewer_inflight_id = 0
            active = self._viewer_active
            self._viewer_active = None
            self._display_viewer_result(active, result)
            self._start_pending_viewer()
            return
        target = self._request_target.pop(decode_id, None)
        if target is None:
            return
        kind, generation, value = target
        if (
            kind != "thumbnail"
            or generation != self._generation
            or result.image is None
            or result.image.isNull()
        ):
            return
        key = (generation, value)
        self._thumb_pending.pop(key, None)
        self._remember_thumbnail(key, result.image)

    def _display_viewer_result(
        self,
        active: tuple[int, int, int] | None,
        result: DecodedImage,
    ) -> None:
        if active is None:
            return
        generation, request_id, index = active
        if (
            generation != self._generation
            or self._kind not in {"images", "frames"}
            or request_id < self._viewer_cutoff
        ):
            return
        if result.image is None or result.image.isNull():
            if request_id == self._viewer_request and self._viewer_pending is None:
                self.image.clear_content()
                self.image.setText(self.tr("图片文件无法读取"))
            return
        self.image.set_source(result.image)
        detail = self._detail_base
        if self._append_dimensions and result.width and result.height:
            dimensions = f"{result.width}x{result.height}"
            detail = f"{detail} · {dimensions}" if detail else dimensions
        self.detail.setText(detail)
        self._remember_thumbnail((generation, index), result.image)

    def _remember_thumbnail(self, key: tuple[int, int], image: QImage) -> None:
        self._thumb_pending.pop(key, None)
        if key not in self._thumb_cache:
            thumbnail = image.scaled(
                _THUMBNAIL_SIZE,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._thumb_cache[key] = QIcon(QPixmap.fromImage(thumbnail))
        else:
            self._thumb_cache.move_to_end(key)
        while len(self._thumb_cache) > _THUMBNAIL_CACHE_SIZE:
            self._thumb_cache.popitem(last=False)
        if self._thumb_model is not None:
            self._thumb_model.thumbnail_ready(key[1])

    def _viewer_covers(self, index: int) -> bool:
        if self._viewer_pending is not None:
            _path, _maximum, generation, _request, pending_index = self._viewer_pending
            if generation == self._generation and pending_index == index:
                return True
        if self._viewer_active is not None:
            generation, _request, active_index = self._viewer_active
            if generation == self._generation and active_index == index:
                return True
        return False

    def _thumbnail_icon(self, generation: int, index: int) -> QIcon:
        key = (generation, index)
        icon = self._thumb_cache.get(key)
        if icon is not None:
            self._thumb_cache.move_to_end(key)
            return icon
        self._ensure_thumbnail(index)
        return QIcon()

    def _ensure_thumbnail(self, index: int) -> None:
        if (
            self._paths is None
            or not 0 <= index < self._paths.count
            or self._kind not in {"images", "frames"}
            or self._play_timer.isActive()
            or self._viewer_covers(index)
        ):
            return
        key = (self._generation, index)
        if key in self._thumb_cache or key in self._thumb_pending:
            return
        path = self._paths.path_at(index)
        if path is None:
            return
        decode_id = self._submit_decode(path, _THUMBNAIL_SIZE, _THUMBNAIL_POOL)
        self._thumb_pending[key] = decode_id
        self._request_target[decode_id] = ("thumbnail", self._generation, index)

    # ----------------------------------------------------------------- video
    def _set_video_controls_enabled(self, enabled: bool) -> None:
        self.video_play_button.setEnabled(enabled)
        self.video_slider.setEnabled(enabled)
        self.mute_button.setEnabled(enabled)
        self.volume_slider.setEnabled(enabled)

    def _load_video_into_backend(self, *, play: bool) -> bool:
        if self._video_path is None or not self._video_path.is_file():
            self._video_loaded = False
            self._set_video_controls_enabled(False)
            self.video_fallback.show_error("")
            self.video_stack.setCurrentWidget(self.video_fallback)
            return False
        backend = self._ensure_video_backend()
        if not backend.available:
            self._video_loaded = False
            self._set_video_controls_enabled(False)
            self.video_fallback.show_unavailable(backend.unavailable_reason)
            self.video_stack.setCurrentWidget(self.video_fallback)
            return False
        backend.set_muted(False)
        backend.set_volume(self.volume_slider.value())
        # setCurrentWidget() shows the page; do not separately hide/show the
        # native video window (see _install_video_backend).
        LOGGER.info("preview video: switching to video surface")
        self.video_stack.setCurrentWidget(backend.widget())
        LOGGER.info("preview video: video surface visible")
        self._video_loaded = True
        self._video_released = False
        self._set_video_controls_enabled(True)
        try:
            backend.load(self._video_path)
        except (OSError, RuntimeError) as exc:
            self._on_video_error(str(exc) or type(exc).__name__)
            return False
        if not self._video_loaded:
            return False
        if play:
            try:
                backend.play()
            except (OSError, RuntimeError) as exc:
                self._on_video_error(str(exc) or type(exc).__name__)
                return False
        return True

    def toggle_video_playback(self) -> None:
        if self._kind != "video" or self._video_released:
            return
        if not self._video_loaded:
            self._load_video_into_backend(play=True)
            return
        backend = self.video_backend
        if backend is None or not backend.available:
            return
        if self._video_playing:
            backend.pause()
        else:
            backend.play()

    def _on_video_playing(self, playing: bool) -> None:
        if self._kind != "video":
            return
        self._video_playing = bool(playing)
        self._set_play_state(self.video_play_button, self._video_playing)

    def _on_video_duration(self, duration: int) -> None:
        self._video_duration = max(0, int(duration))
        self.video_slider.blockSignals(True)
        self.video_slider.setRange(0, self._video_duration)
        self.video_slider.blockSignals(False)
        self._update_video_time(self._video_position)

    def _on_video_position(self, position: int) -> None:
        self._video_position = max(0, int(position))
        if not self._seeking:
            self.video_slider.blockSignals(True)
            self.video_slider.setValue(self._video_position)
            self.video_slider.blockSignals(False)
            self._update_video_time(self._video_position)

    def _begin_video_seek(self) -> None:
        self._seeking = True

    def _show_video_seek_position(self, value: int) -> None:
        self._update_video_time(value)

    def _finish_video_seek(self) -> None:
        self._seeking = False
        value = self.video_slider.value()
        backend = self.video_backend
        if not self._video_released and backend is not None and backend.available:
            backend.set_position(value)
        self._update_video_time(value)

    def _toggle_mute(self, muted: bool) -> None:
        self._set_mute_state(muted)
        backend = self.video_backend
        if backend is not None and backend.available:
            backend.set_muted(muted)

    def _change_volume(self, value: int) -> None:
        backend = self.video_backend
        if backend is not None and backend.available:
            backend.set_volume(value)

    def _on_video_slider_value_changed(self, value: int) -> None:
        """Seek for track clicks and keyboard changes, not programmatic updates."""
        if self._kind != "video" or self._seeking:
            return
        self._update_video_time(value)
        backend = self.video_backend
        if not self._video_released and backend is not None and backend.available:
            backend.set_position(value)

    def _on_video_error(self, message: str) -> None:
        if self._kind != "video":
            return
        self._video_loaded = False
        self._video_playing = False
        self._set_play_state(self.video_play_button, False)
        self._set_video_controls_enabled(False)
        backend = self.video_backend
        if backend is not None and backend.available:
            self.video_fallback.show_error(message)
        else:
            self.video_fallback.show_unavailable(message)
        self.video_stack.setCurrentWidget(self.video_fallback)

    def _restore_video_fallback_surface(self) -> None:
        """Explicitly hide the native video surface, not only its outer page."""
        if self.video_stack.currentWidget() is not self.video_fallback:
            self.video_stack.setCurrentWidget(self.video_fallback)

    def _release_video(
        self, *, clear_source: bool, keep_surface: bool = False
    ) -> None:
        backend = self.video_backend
        if backend is not None and (self._video_loaded or self._kind == "video"):
            if clear_source and not keep_surface:
                self._restore_video_fallback_surface()
            backend.release()
        self._video_loaded = False
        self._video_playing = False
        self._set_play_state(self.video_play_button, False)
        self._video_released = True
        if clear_source:
            self._video_path = None
            self._video_released = False
            self._kind = "" if self._kind == "video" else self._kind
            if not keep_surface:
                self._restore_video_fallback_surface()
        elif self._kind == "video":
            self._set_video_controls_enabled(False)
            self.video_fallback.show_paused()
            self._restore_video_fallback_surface()

    def release_media(self) -> None:
        """Release playback handles before files may be replaced or deleted."""
        self._release_video(clear_source=False)

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if not self._active:
            self._stop_frame_playback()
            self._release_video(clear_source=False)

    def _update_video_time(self, milliseconds: int) -> None:
        self.video_time.setText(
            f"{_format_time(milliseconds)} / {_format_time(self._video_duration)}"
        )

    # ----------------------------------------------------------------- events
    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)

    def retranslate_ui(self) -> None:
        """Refresh chrome and control labels while preserving media state."""
        self.title.setText(self.tr("预览"))
        self._configure_icon_button(
            self.previous_button,
            QStyle.StandardPixmap.SP_ArrowLeft,
            self.tr("上一项"),
            width=32,
        )
        self._configure_icon_button(
            self.next_button,
            QStyle.StandardPixmap.SP_ArrowRight,
            self.tr("下一项"),
            width=32,
        )
        self._set_play_state(self.play_button, self._play_timer.isActive())
        self._set_play_state(self.video_play_button, self._video_playing)
        self._set_mute_state(self.mute_button.isChecked())
        self.volume_slider.setToolTip(self.tr("音量"))
        self.video_fallback.retranslate_ui()

    def refresh_theme(self) -> None:
        self.setStyleSheet(f"background:{theme.PANEL};")
        self.title.setStyleSheet(
            f"color:{theme.TEXT_SOFT}; font-size:12px; font-weight:600; "
            "background:transparent;"
        )
        self.image.setStyleSheet(
            f"background:{theme.LOG_BG}; border:1px solid {theme.BORDER}; "
            f"color:{theme.TEXT_MUTED}; border-radius:4px;"
        )
        self.thumbnails.setStyleSheet(
            f"background:{theme.PANEL}; border:1px solid {theme.BORDER}; "
            "border-radius:4px;"
        )
        self.video_fallback.refresh_theme()
        self.detail.setStyleSheet(
            f"color:{theme.TEXT_MUTED}; font-size:11px; background:transparent;"
        )
        for label in (self.index_label, self.video_time):
            label.setStyleSheet(
                f"color:{theme.TEXT_SOFT}; font-size:11px; background:transparent;"
            )
        self._style_status()

    def _set_status(self, text: str, kind: str) -> None:
        self.status.setText(text)
        self.status.setToolTip(text)
        self.status.setProperty("kind", kind)
        self.status.setVisible(bool(text))
        self._style_status()

    def _style_status(self) -> None:
        kind = str(self.status.property("kind") or "neutral")
        colors = {
            "live": theme.FOCUS_BORDER,
            "processing": theme.WARNING,
            "warning": theme.WARNING,
            "final": theme.SUCCESS,
            "stale": theme.WARNING,
            "error": theme.ERROR,
            "neutral": theme.TEXT_MUTED,
        }
        color = colors.get(kind, theme.TEXT_MUTED)
        self.status.setStyleSheet(
            f"color:{color}; border:1px solid {color}; border-radius:8px; "
            "padding:1px 6px; font-size:10px; background:transparent;"
        )

    def closeEvent(self, event) -> None:
        self._stop_gallery()
        self._release_video(clear_source=True)
        super().closeEvent(event)


def _format_time(milliseconds: int) -> str:
    total = max(0, int(milliseconds)) // 1000
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"
