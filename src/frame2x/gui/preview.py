"""Preview dock for the first frame or image in a selected node output."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QLabel, QSizePolicy, QVBoxLayout, QWidget

from ..core.data import FrameSequence, ImageSet
from . import theme


def first_frame_path(frames: FrameSequence) -> Path | None:
    if frames.pattern:
        try:
            return frames.directory / (frames.pattern % frames.first_number)
        except (TypeError, ValueError):
            return None
    paths = frames.frame_paths()
    return paths[0] if paths else None


class PreviewImage(QLabel):
    """Scales the source pixmap to the available width without upscaling much."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(1, 1)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self._source: QPixmap | None = None

    def set_source(self, pixmap: QPixmap | None) -> None:
        self._source = pixmap
        if pixmap is not None:
            self.setText("")
        self._rescale()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._rescale()

    def _rescale(self) -> None:
        if self._source is None:
            # Setting an empty pixmap would wipe a text prompt; show_message()
            # clears the image through setText() instead.
            return
        if self.width() <= 2 or self.height() <= 2:
            return
        self.setPixmap(
            self._source.scaled(
                self.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )


class PreviewPanel(QWidget):
    """Side panel used by the main window."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        self.title = QLabel(self.tr("预览"))
        layout.addWidget(self.title)

        self.image = PreviewImage()
        layout.addWidget(self.image, 1)

        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        self.detail.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.detail)

        self.setMinimumWidth(220)
        self.refresh_theme()
        self.show_prompt()

    # ------------------------------------------------------------------ content
    def show_prompt(self) -> None:
        self.show_message(self.tr("选择要预览的节点"))

    def show_message(self, message: str) -> None:
        self.image.set_source(None)
        self.image.setText(message)
        self.detail.setText("")

    def show_frames(self, label: str, frames: FrameSequence) -> None:
        path = first_frame_path(frames)
        pixmap = QPixmap(str(path)) if path is not None else QPixmap()
        if pixmap.isNull():
            self.show_message(self.tr("首帧文件无法读取"))
            return
        self.image.set_source(pixmap)
        self.detail.setText(
            self.tr("{} 帧 · {}x{} · {:g} fps").format(
                frames.frame_count, frames.width, frames.height, frames.fps
            )
        )

    def show_images(self, label: str, images: ImageSet) -> None:
        first = images.first()
        pixmap = QPixmap(str(first.path)) if first is not None else QPixmap()
        if pixmap.isNull():
            self.show_message(self.tr("首张图片文件无法读取"))
            return
        self.image.set_source(pixmap)
        self.detail.setText(images.summary())

    def clear(self) -> None:
        self.show_message("")

    def refresh_theme(self) -> None:
        self.setStyleSheet(f"background:{theme.PANEL};")
        self.title.setStyleSheet(
            f"color:{theme.TEXT_SOFT}; font-size:12px; font-weight:600; background:transparent;"
        )
        self.image.setStyleSheet(
            f"background:{theme.LOG_BG}; border:1px solid {theme.BORDER}; "
            f"color:{theme.TEXT_MUTED}; border-radius:4px;"
        )
        self.detail.setStyleSheet(
            f"color:{theme.TEXT_MUTED}; font-size:11px; background:transparent;"
        )
