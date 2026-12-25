"""GPU device selector for the ncnn nodes.

Single-device mode keeps the original combo box.  When the companion
"multi-GPU" checkbox is enabled, the combo is replaced by a scrollable list
with one full device name per row.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import node_text
from .node_combo import NodeComboBox

_MAX_HEIGHT = 120


class _ClickableLabel(QLabel):
    clicked = Signal()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class GpuSelector(QWidget):
    """Combo box for one card, checkable list for several."""

    value_changed = Signal(str)
    cpu_changed = Signal(bool)

    def __init__(self, choices, exclusive, value, multi, parent=None) -> None:
        super().__init__(parent)
        self._choices = tuple(choices)
        self._exclusive = set(exclusive)
        self._value = str(value or "auto")
        self._multi = False
        self._rows: list[tuple[str, QCheckBox]] = []
        self._device_labels: dict[str, QLabel] = {}

        self._combo = NodeComboBox()
        self._combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._combo.setMinimumContentsLength(0)
        self._combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._combo.setMinimumWidth(0)
        for index, (label, stored) in enumerate(self._choices):
            display = node_text.translate(label)
            self._combo.addItem(display, stored)
            self._combo.setItemData(index, display, Qt.ItemDataRole.ToolTipRole)
        self._combo.currentIndexChanged.connect(self._on_combo)
        self._combo.blockSignals(True)
        self._combo.setCurrentIndex(max(self._combo.findData(self._value), 0))
        self._combo.blockSignals(False)

        self._devices = [
            (stored, node_text.translate(label))
            for label, stored in self._choices
            if stored not in self._exclusive
        ]

        content = QWidget()
        content.setMinimumWidth(0)
        content.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        rows = QVBoxLayout(content)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(2)
        for stored, display in self._devices:
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 1, 0, 1)
            line.setSpacing(6)
            box = QCheckBox()
            label = _ClickableLabel(display)
            self._device_labels[stored] = label
            label.setWordWrap(True)
            label.setAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
            )
            label.setCursor(Qt.CursorShape.PointingHandCursor)
            label.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
            )
            label.clicked.connect(
                lambda box=box: box.setChecked(not box.isChecked())
            )
            box.toggled.connect(self._on_row)
            line.addWidget(box, 0, Qt.AlignmentFlag.AlignTop)
            line.addWidget(label, 1)
            rows.addWidget(row)
            self._rows.append((stored, box))
        rows.addStretch(1)

        self._scroll = QScrollArea()
        self._scroll.setObjectName("gpuDeviceList")
        self._scroll.setWidgetResizable(True)
        self._scroll.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._scroll.setMinimumWidth(0)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._scroll.setWidget(content)
        self._scroll.viewport().setAutoFillBackground(False)
        content.setAutoFillBackground(False)

        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self.setMinimumWidth(0)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._combo)
        layout.addWidget(self._scroll)

        self.set_multi(bool(multi) and bool(self._devices), seed_all=False)

    def set_help(self, text: str) -> None:
        """Apply one help tooltip to the selector and its interactive children."""
        self.setToolTip(text)
        self._combo.set_help(text)
        self._scroll.setToolTip(text)
        self._scroll.viewport().setToolTip(text)
        for label in self._device_labels.values():
            label.setToolTip(text)
        for _stored, box in self._rows:
            box.setToolTip(text)

    def retranslate_ui(self) -> None:
        """Refresh choice text without changing the selected device values."""
        for index, (label, _stored) in enumerate(self._choices):
            display = node_text.translate(label)
            self._combo.setItemText(index, display)
            self._combo.setItemData(
                index, display, Qt.ItemDataRole.ToolTipRole
            )
        for label, stored in self._choices:
            widget = self._device_labels.get(stored)
            if widget is not None:
                widget.setText(node_text.translate(label))

    def device_count(self) -> int:
        return len(self._devices)

    def is_multi(self) -> bool:
        return self._multi

    def is_cpu(self) -> bool:
        return not self._multi and self._combo.currentData() == "cpu"

    def set_multi(self, enabled: bool, *, seed_all: bool) -> None:
        if enabled and not self._devices:
            enabled = False
        previous = self._value
        self._multi = enabled
        if enabled:
            device_ids = [stored for stored, _box in self._rows]
            current = [
                part for part in self._value.split(",") if part in device_ids
            ]
            if seed_all or not current:
                current = device_ids
            self._value = ",".join(current)
            for stored, box in self._rows:
                box.blockSignals(True)
                box.setChecked(stored in current)
                box.blockSignals(False)
            self._sync_height()
            self._combo.hide()
            self._scroll.show()
        else:
            first = next(
                (stored for stored, box in self._rows if box.isChecked()), ""
            )
            if first:
                self._value = first
            elif "," in self._value:
                self._value = "auto"
            index = self._combo.findData(self._value)
            if index < 0:
                self._value = "auto"
                index = self._combo.findData("auto")
            self._combo.blockSignals(True)
            self._combo.setCurrentIndex(max(index, 0))
            self._combo.blockSignals(False)
            self._scroll.hide()
            self._combo.show()
        if self._value != previous:
            self.value_changed.emit(self._value)

    def _sync_height(self) -> None:
        content = self._scroll.widget()
        if content is None:
            return
        content.adjustSize()
        height = min(content.sizeHint().height() + 2, _MAX_HEIGHT)
        self._scroll.setFixedHeight(max(24, height))

    def _on_combo(self, _index: int) -> None:
        self._value = str(self._combo.currentData())
        self.cpu_changed.emit(self.is_cpu())
        self.value_changed.emit(self._value)

    def _on_row(self, _checked: bool) -> None:
        values = [stored for stored, box in self._rows if box.isChecked()]
        if not values:
            sender = self.sender()
            if isinstance(sender, QCheckBox):
                sender.blockSignals(True)
                sender.setChecked(True)
                sender.blockSignals(False)
            return
        self._value = ",".join(values)
        self.value_changed.emit(self._value)
