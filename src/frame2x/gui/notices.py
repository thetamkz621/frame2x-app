"""Transient toast notifications overlaid on the canvas."""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

LEVELS = ("info", "success", "warning", "error")
DEFAULT_TIMEOUTS = {"info": 3500, "success": 3500, "warning": 7000, "error": 0}
MAX_VISIBLE = 3
MARGIN = 12
MIN_CARD_WIDTH = 280
MAX_CARD_WIDTH = 420
CARD_WIDTH_RATIO = 0.3
MIN_MESSAGE_WIDTH = 140


class Toast(QFrame):
    """One message card; errors stay until dismissed or replaced."""

    dismissed = Signal(object)
    log_requested = Signal()
    log_directory_requested = Signal()

    def __init__(
        self,
        text: str,
        level: str = "info",
        timeout: int | None = None,
        show_log_directory: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.level = level if level in LEVELS else "info"
        self.text = text
        self.setObjectName("toast")
        self.setProperty("level", self.level)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 6, 6, 6)
        row.setSpacing(8)

        prefix = {
            "success": self.tr("成功："),
            "warning": self.tr("警告："),
            "error": self.tr("错误："),
        }.get(self.level, "")
        label = QLabel(prefix + text)
        label.setObjectName("toastText")
        label.setProperty("level", self.level)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(label, 1)
        self.label = label
        self.log_button: QToolButton | None = None
        self.log_directory_button: QToolButton | None = None

        if self.level == "error":
            action = QToolButton(self)
            action.setObjectName("toastAction")
            action.setText(self.tr("查看日志"))
            action.setToolTip(self.tr("在运行日志中查看完整错误"))
            action.clicked.connect(self.log_requested.emit)
            action.setMinimumWidth(action.sizeHint().width())
            row.addWidget(action, 0, Qt.AlignmentFlag.AlignTop)
            self.log_button = action
        if show_log_directory:
            action = QToolButton(self)
            action.setObjectName("toastAction")
            action.setText(self.tr("打开日志目录"))
            action.clicked.connect(self.log_directory_requested.emit)
            action.setMinimumWidth(action.sizeHint().width())
            row.addWidget(action, 0, Qt.AlignmentFlag.AlignTop)
            self.log_directory_button = action

        close = QToolButton(self)
        close.setObjectName("toastClose")
        close.setText("×")
        close.setToolTip(self.tr("关闭提示"))
        close.clicked.connect(self.dismiss)
        close.setMinimumWidth(close.sizeHint().width())
        row.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)
        self.close_button = close

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.dismiss)
        self.restart(timeout)

    def restart(self, timeout: int | None = None) -> None:
        if timeout is None:
            timeout = DEFAULT_TIMEOUTS.get(self.level, 0)
        self._timer.stop()
        if timeout > 0:
            self._timer.start(timeout)

    def is_sticky(self) -> bool:
        return not self._timer.isActive()

    def minimum_content_width(self) -> int:
        """Width needed to keep action buttons from squeezing the message."""
        buttons = [
            button
            for button in (
                self.log_button,
                self.log_directory_button,
                self.close_button,
            )
            if button is not None
        ]
        button_width = sum(
            max(button.minimumWidth(), button.sizeHint().width())
            for button in buttons
        )
        gaps = 8 * (len(buttons) + 1)
        return 16 + button_width + gaps + MIN_MESSAGE_WIDTH

    def dismiss(self) -> None:
        self._timer.stop()
        self.dismissed.emit(self)


class NoticeStack(QWidget):
    """Stacks toasts at the top-right corner of its parent canvas."""

    log_requested = Signal()
    log_directory_requested = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._toasts: list[Toast] = []
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)
        self._layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.hide()
        parent.installEventFilter(self)

    # ------------------------------------------------------------------ public
    def notify(
        self,
        text: str,
        level: str = "info",
        timeout: int | None = None,
        show_log_directory: bool = False,
    ) -> Toast:
        """Show a message, coalescing identical text already on screen."""
        level = level if level in LEVELS else "info"
        for toast in self._toasts:
            if toast.text == text and toast.level == level:
                toast.restart(timeout)
                self._reposition()
                return toast
        while len(self._toasts) >= MAX_VISIBLE:
            victim = next(
                (toast for toast in self._toasts if toast.level != "error"),
                self._toasts[0],
            )
            victim.dismiss()
        toast = Toast(
            text,
            level,
            timeout,
            show_log_directory=show_log_directory,
            parent=self,
        )
        toast.setFixedWidth(self._card_width())
        toast.dismissed.connect(self._remove)
        toast.log_requested.connect(self.log_requested.emit)
        toast.log_directory_requested.connect(self.log_directory_requested.emit)
        self._toasts.append(toast)
        self._layout.addWidget(toast)
        self.show()
        self._reposition()
        QTimer.singleShot(0, self._reposition)
        return toast

    def count(self) -> int:
        return len(self._toasts)

    def toasts(self) -> list[Toast]:
        return list(self._toasts)

    # ----------------------------------------------------------------- private
    def _remove(self, toast: Toast) -> None:
        if toast not in self._toasts:
            return
        self._toasts.remove(toast)
        self._layout.removeWidget(toast)
        toast.hide()
        toast.deleteLater()
        if self._toasts:
            self._reposition()
            QTimer.singleShot(0, self._reposition)
        else:
            self.hide()

    def _card_width(self) -> int:
        parent = self.parentWidget()
        if parent is None or parent.width() <= 0:
            return MIN_CARD_WIDTH
        available = max(160, parent.width() - 2 * MARGIN)
        target = int(available * CARD_WIDTH_RATIO)
        width = max(MIN_CARD_WIDTH, min(MAX_CARD_WIDTH, target))
        required = max(
            (toast.minimum_content_width() for toast in self._toasts),
            default=MIN_CARD_WIDTH,
        )
        return min(available, max(width, required))

    def _reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None or not self._toasts or not self.isVisible():
            return
        width = self._card_width()
        for toast in self._toasts:
            if toast.width() != width:
                toast.setFixedWidth(width)
        self._layout.activate()
        hint = self.sizeHint()
        if hint.width() <= 0 or hint.height() <= 0:
            QTimer.singleShot(0, self._reposition)
            return
        self.resize(hint)
        x = max(MARGIN, parent.width() - self.width() - MARGIN)
        self.move(x, MARGIN)
        self.raise_()

    def eventFilter(self, watched, event) -> bool:
        if watched is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self._reposition()
        return super().eventFilter(watched, event)
