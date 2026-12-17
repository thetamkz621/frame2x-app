"""Theme-aware Qt standard icon helpers."""

from __future__ import annotations

from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QStyle, QWidget

from . import theme


def tinted_standard_icon(
    widget: QWidget,
    standard: QStyle.StandardPixmap,
    color: str | None = None,
    *,
    size: int = 18,
) -> QIcon:
    """Return a Qt standard icon tinted for the active application theme."""
    source = widget.style().standardIcon(standard)
    normal_source = source.pixmap(QSize(size, size))
    if normal_source.isNull():
        return source
    normal_color = color or theme.TEXT_SOFT

    def tinted(pixmap: QPixmap, tint: str) -> QPixmap:
        image = pixmap.toImage().convertToFormat(
            QImage.Format.Format_ARGB32
        )
        painter = QPainter(image)
        painter.setCompositionMode(
            QPainter.CompositionMode.CompositionMode_SourceIn
        )
        painter.fillRect(image.rect(), QColor(tint))
        painter.end()
        return QPixmap.fromImage(image)

    icon = QIcon()
    icon.addPixmap(
        tinted(normal_source, normal_color),
        QIcon.Mode.Normal,
        QIcon.State.Off,
    )
    icon.addPixmap(
        tinted(normal_source, theme.TEXT),
        QIcon.Mode.Active,
        QIcon.State.Off,
    )
    icon.addPixmap(
        tinted(normal_source, theme.DISABLED_TEXT),
        QIcon.Mode.Disabled,
        QIcon.State.Off,
    )
    return icon
