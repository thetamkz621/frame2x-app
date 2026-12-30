"""Canvas item that renders one node instance and its inline parameters."""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QRegularExpression, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
    QRegularExpressionValidator,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGraphicsItem,
    QGraphicsObject,
    QGraphicsProxyWidget,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core.data_types import DATA_TYPES
from ..core.graph import GROUP_INPUT_NODE, GROUP_OUTPUT_NODE, NodeInstance
from ..core.pseudo import PSEUDO_NODE_TYPE, pseudo_snapshot
from ..core.registry import NodeDefinition, NodeRegistry, ParamDef
from . import node_text, theme
from .gpu_selector import GpuSelector
from .node_combo import NodeComboBox
from .node_info import NodeInfoPanel, create_node_info
from .path_list_editor import PathListEditor


class NodeItem(QGraphicsObject):
    WIDTH = 264.0
    MIN_WIDTH = 264.0
    MAX_WIDTH = 460.0
    HEADER_H = 30.0
    PORT_ROW = 21.0
    PORT_HIT_RADIUS = 18.0
    FOOTER_H = 26.0
    Z_BASE = 1.0
    Z_SELECTED = 2.0

    def __init__(self, node: NodeInstance, definition: NodeDefinition, canvas) -> None:
        super().__init__()
        self.node = node
        self.definition = definition
        self.canvas = canvas
        self._status = "idle"
        self._message = ""
        self._progress: float | None = None
        self._progress_detail = ""
        self._hover_port: tuple[str, bool] | None = None
        self._drag_active = False
        self._drag_start_scene = QPointF()
        self._drag_start_positions: dict[NodeItem, QPointF] = {}
        self.interface = definition.interface(node.variant)
        self._inputs = self.interface.inputs
        self._outputs = self.interface.outputs
        self._params = definition.params_for(node.variant)
        self._defaults = NodeRegistry.default_parameters(definition, node.variant)
        self._variant_combo: NodeComboBox | None = None
        self._variant_label: QLabel | None = None
        self._pseudo = node.type == PSEUDO_NODE_TYPE
        self._pseudo_snapshot = pseudo_snapshot(node) if self._pseudo else None
        self._run_locked = False

        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setAcceptHoverEvents(True)
        self.setZValue(self.Z_BASE)
        self._refresh_tooltip()

        self._sections = definition.sections_for(node.variant)
        self.WIDTH = self._preferred_width()
        self._section_layout: dict[str, dict] = {}
        self._param_proxies: list[QGraphicsProxyWidget] = []
        self._param_editors: dict[str, QWidget] = {}
        self._param_labels: dict[str, QLabel] = {}
        self._browse_buttons: dict[str, QPushButton] = {}
        self._param_rows: dict[str, tuple[QWidget, ...]] = {}
        self._multi_toggle_available: dict[str, bool] = {}
        self._info_panel: NodeInfoPanel | None = None
        self._info_proxy: QGraphicsProxyWidget | None = None
        self._info_y = 0.0
        self._build_section_layout()
        self._normalize_dependent_choices()
        self._wire_multi_choices()
        self._param_widget = self._section_layout[self._sections[0]].get("widget")
        self._apply_command_mode()
        self._store_variant_parameters()
        self.setPos(QPointF(*node.position))

    # ------------------------------------------------------------ parameters
    def _value(self, param: ParamDef):
        value = self.node.parameters.get(param.id, self._defaults.get(param.id, param.default))
        if param.kind == "path_list":
            if isinstance(value, (list, tuple)):
                return tuple(str(item) for item in value)
            return ()
        if param.kind == "int":
            try:
                return int(float(str(value)))
            except (TypeError, ValueError):
                return int(param.default or 0)
        if param.kind == "float":
            try:
                return float(str(value))
            except (TypeError, ValueError):
                return float(param.default or 0.0)
        if param.kind == "bool":
            if isinstance(value, bool):
                return value
            return str(value).strip().lower() in {"1", "true", "yes", "on"}
        return "" if value is None else str(value)

    def _param_values(self, overrides: dict | None = None) -> dict:
        values = {param.id: self._value(param) for param in self._params}
        if overrides:
            values.update(overrides)
        return values

    def _section_for(self, section: str) -> str:
        return section if section in self._sections else self._sections[0]

    def _build_section_layout(self) -> None:
        y = self.HEADER_H
        for section in self._sections:
            inputs = tuple(
                port for port in self._inputs if self._section_for(port.section) == section
            )
            outputs = tuple(
                port for port in self._outputs if self._section_for(port.section) == section
            )
            rows = max(1, len(inputs), len(outputs))
            ports_height = rows * self.PORT_ROW + 4.0
            params = tuple(
                param for param in self._params if self._section_for(param.section) == section
            )
            widget = self._build_parameters(params)
            if widget is not None and section == self._sections[0]:
                self._add_variant_selector(widget)
            proxy = None
            param_height = 0.0
            param_y: float | None = None
            if widget is not None:
                layout = widget.layout()
                if layout is not None:
                    layout.activate()
                param_height = float(widget.sizeHint().height())
                param_y = y + ports_height + 3.0
                proxy = QGraphicsProxyWidget(self)
                proxy.setWidget(widget)
                proxy.setPos(10.0, param_y)
                self._param_proxies.append(proxy)
            self._section_layout[section] = {
                "inputs": inputs,
                "outputs": outputs,
                "rows": rows,
                "section_y": y,
                "param_y": param_y,
                "param_height": param_height,
                "widget": widget,
                "proxy": proxy,
            }
            y += ports_height
            if widget is not None:
                y += param_height + 6.0

        panel = create_node_info(self)
        if panel is not None:
            self._info_panel = panel
            panel.height_changed.connect(self._on_info_height_changed)
            self._info_y = y + 2.0
            proxy = QGraphicsProxyWidget(self)
            proxy.setWidget(panel)
            proxy.setPos(10.0, self._info_y)
            self._info_proxy = proxy
            self._param_proxies.append(proxy)
            panel.blockSignals(True)
            panel.refresh()
            panel.blockSignals(False)
            panel.adjustSize()
            info_height = float(panel.sizeHint().height())
            proxy.resize(float(self.WIDTH) - 20.0, info_height)
            y = self._info_y + info_height + 6.0
        self._height = y + self.FOOTER_H + 4.0

    def _preferred_width(self) -> float:
        """Choose a readable width for the translated node content."""
        title_font = QFont()
        title_font.setPointSizeF(10.0)
        title_font.setBold(True)
        title_metrics = QFontMetrics(title_font)
        title_reserve = 68.0 if self._pseudo else 42.0
        needed = (
            title_metrics.horizontalAdvance(node_text.translate(self.definition.label))
            + title_reserve
            + 16.0
        )

        port_font = QFont()
        port_font.setPointSizeF(8.5)
        port_metrics = QFontMetrics(port_font)
        for section in self._sections:
            inputs = tuple(
                port
                for port in self._inputs
                if self._section_for(port.section) == section
            )
            outputs = tuple(
                port
                for port in self._outputs
                if self._section_for(port.section) == section
            )
            for row in range(max(1, len(inputs), len(outputs))):
                left = (
                    port_metrics.horizontalAdvance(
                        node_text.translate(inputs[row].label)
                    )
                    if row < len(inputs)
                    else 0
                )
                right = (
                    port_metrics.horizontalAdvance(
                        node_text.translate(outputs[row].label)
                    )
                    if row < len(outputs)
                    else 0
                )
                required = 24.0 + left + right + (12.0 if left and right else 0.0)
                needed = max(needed, required)

        label_font = QFont(QApplication.font())
        label_font.setPixelSize(11)
        label_metrics = QFontMetrics(label_font)
        editor_metrics = QFontMetrics(QApplication.font())
        values = self._param_values()
        for param in self._params:
            label = node_text.translate(param.resolved_label(values))
            if param.kind == "bool":
                needed = max(
                    needed, editor_metrics.horizontalAdvance(label) + 34.0
                )
            else:
                needed = max(needed, label_metrics.horizontalAdvance(label) + 24.0)

        if self.definition.type == "video_source":
            info_font = QFont(QApplication.font())
            info_font.setPixelSize(10)
            info_metrics = QFontMetrics(info_font)
            label_width = max(
                info_metrics.horizontalAdvance(node_text.translate(text))
                for text in ("分辨率", "帧率", "帧数", "时长", "视频", "音频")
            )
            value_width = max(
                info_metrics.horizontalAdvance(text)
                for text in (
                    "1920×1080",
                    "30.000 fps",
                    "000000",
                    "00:00:00",
                    "H265",
                    "AAC",
                    node_text.translate("未知"),
                    node_text.translate("无音频"),
                )
            )
            needed = max(
                needed,
                2.0 * (label_width + value_width) + 64.0,
            )
        return float(max(self.MIN_WIDTH, min(self.MAX_WIDTH, math.ceil(needed))))

    def _on_info_height_changed(self) -> None:
        if self._info_panel is not None and self._info_proxy is not None:
            self._relayout()

    def _relayout(self) -> None:
        """Recompute section heights after a parameter widget is hidden/shown."""
        self.prepareGeometryChange()
        y = self.HEADER_H
        for section in self._sections:
            layout = self._section_layout[section]
            ports_height = layout["rows"] * self.PORT_ROW + 4.0
            widget = layout["widget"]
            proxy = layout.get("proxy")
            param_height = 0.0
            param_y: float | None = None
            if widget is not None and proxy is not None:
                inner = widget.layout()
                if inner is not None:
                    inner.invalidate()
                    inner.activate()
                param_height = float(widget.sizeHint().height())
                param_y = y + ports_height + 3.0
                proxy.resize(float(self.WIDTH) - 20.0, param_height)
                proxy.setPos(10.0, param_y)
            layout["section_y"] = y
            layout["param_y"] = param_y
            layout["param_height"] = param_height
            y += ports_height
            if widget is not None:
                y += param_height + 6.0
        if self._info_proxy is not None and self._info_panel is not None:
            self._info_y = y + 2.0
            self._info_proxy.setPos(10.0, self._info_y)
            info_height = float(self._info_panel.sizeHint().height())
            self._info_proxy.resize(float(self.WIDTH) - 20.0, info_height)
            y = self._info_y + info_height + 6.0
        self._height = y + self.FOOTER_H + 4.0
        self.update()

    def _add_variant_selector(self, container: QWidget) -> None:
        if len(self.definition.interfaces) < 2:
            return
        layout = container.layout()
        if layout is None:
            return
        label = QLabel("")
        label.setWordWrap(True)
        self._variant_label = label
        self._refresh_variant_selector()
        label.setStyleSheet(
            f"color:{theme.TEXT_MUTED}; font-size:11px; background:transparent;"
        )
        combo = NodeComboBox()
        for index, interface in enumerate(self.definition.interfaces):
            display = node_text.translate(interface.label)
            combo.addItem(display, interface.id)
            combo.setItemData(index, display, Qt.ItemDataRole.ToolTipRole)
        index = combo.findData(self.interface.id)
        combo.setCurrentIndex(max(0, index))
        def apply_variant() -> None:
            self.canvas.set_node_variant(self.node.id, combo.currentData())

        combo.currentIndexChanged.connect(
            lambda _index: QTimer.singleShot(0, apply_variant)
        )
        self._variant_combo = combo
        layout.insertWidget(0, label)
        layout.insertWidget(1, combo)

    def _refresh_variant_selector(self) -> None:
        if self._variant_label is not None:
            label_text = self.tr("输入模式")
            self._variant_label.setText(label_text)
            self._variant_label.setToolTip(label_text)
        combo = self._variant_combo
        if combo is None:
            return
        current = combo.currentData()
        combo.blockSignals(True)
        for index, interface in enumerate(self.definition.interfaces):
            display = node_text.translate(interface.label)
            combo.setItemText(index, display)
            combo.setItemData(index, display, Qt.ItemDataRole.ToolTipRole)
        combo.setCurrentIndex(max(combo.findData(current), 0))
        combo.blockSignals(False)

    def _param_tooltip(self, param: ParamDef, fallback: str = "") -> str:
        return node_text.translate(param.help) or fallback

    def _apply_param_tooltip(self, param: ParamDef, editor: QWidget) -> None:
        """Apply the parameter help to every interactive control it owns."""
        help_text = node_text.translate(param.help)
        if isinstance(editor, QCheckBox):
            editor.setToolTip(help_text or node_text.translate(param.label))
            return
        if isinstance(editor, GpuSelector):
            editor.set_help(help_text)
            return
        if isinstance(editor, NodeComboBox):
            editor.set_help(help_text)
            return
        if isinstance(editor, PathListEditor):
            editor.set_help(help_text)
            return
        if param.kind == "path":
            tooltip = help_text or node_text.translate(param.placeholder)
            editor.setToolTip(tooltip)
            edit = editor.findChild(QLineEdit)
            if edit is not None:
                edit.setToolTip(tooltip)
            return
        if isinstance(editor, (QLineEdit, QPlainTextEdit)):
            editor.setToolTip(help_text or node_text.translate(param.placeholder))
            return
        editor.setToolTip(help_text)

    def _build_parameters(self, params: tuple[ParamDef, ...]) -> QWidget | None:
        if not params:
            return None
        container = QWidget()
        container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        container.setFixedWidth(int(self.WIDTH) - 20)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)

        # Parent widgets through the layout before changing visibility.
        # Showing a parentless QWidget maps a top-level window on Windows;
        # doing that before addWidget() makes every parameter flash briefly.
        for param in params:
            value = self._value(param)
            if param.kind == "bool":
                label_text = node_text.translate(param.label)
                checkbox = QCheckBox(label_text)
                checkbox.setChecked(bool(value))
                checkbox.toggled.connect(
                    lambda checked, pid=param.id: self._set_param(pid, bool(checked))
                )
                self._param_editors[param.id] = checkbox
                self._param_rows[param.id] = (checkbox,)
                self._apply_param_tooltip(param, checkbox)
                layout.addWidget(checkbox)
                checkbox.setVisible(param.is_visible(self._param_values()))
                continue

            label_text = node_text.translate(
                param.resolved_label(self._param_values())
            )
            label = QLabel(label_text)
            label.setWordWrap(True)
            label.setToolTip(self._param_tooltip(param, label_text))
            label.setSizePolicy(
                QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred
            )
            label.setStyleSheet(
                f"color:{theme.TEXT_MUTED}; font-size:11px; background:transparent;"
            )
            self._param_labels[param.id] = label
            layout.addWidget(label)
            editor = self._make_editor(param, value)
            if editor is not None:
                self._param_editors[param.id] = editor
                self._param_rows[param.id] = (label, editor)
                self._apply_param_tooltip(param, editor)
                layout.addWidget(editor)
                visible = param.is_visible(self._param_values())
                label.setVisible(visible)
                editor.setVisible(visible)
        layout.addStretch(1)
        return container

    def _make_editor(self, param: ParamDef, value) -> QWidget | None:
        if param.kind == "choice":
            combo = NodeComboBox()
            values = self._param_values()
            choices = param.resolved_choices(values)
            for index, (label, stored) in enumerate(choices):
                display = node_text.translate(label)
                combo.addItem(display, stored)
                combo.setItemData(index, display, Qt.ItemDataRole.ToolTipRole)
            index = combo.findData(value)
            if index < 0 and choices:
                # The saved value is not supported by the selected codec or
                # mode; select the dependency's contextual default.
                default = str(param.resolved_default(values))
                index = max(combo.findData(default), 0)
                self.node.parameters[param.id] = combo.itemData(index)
            combo.setCurrentIndex(max(index, 0))
            combo.currentIndexChanged.connect(
                lambda _index, cb=combo, pid=param.id: self._set_param(pid, cb.currentData())
            )
            return combo

        if param.kind == "multi_choice":
            choices = param.resolved_choices(self._param_values())
            multi = "," in str(value)
            if param.toggle_param:
                toggle = self.definition.param(
                    param.toggle_param, self.node.variant
                )
                if toggle is not None:
                    multi = multi or bool(self._value(toggle))
            selector = GpuSelector(
                choices, param.exclusive_values, str(value), multi
            )
            selector.value_changed.connect(
                lambda new_value, pid=param.id: self._set_param(pid, new_value)
            )
            return selector

        if param.kind == "int":
            spin = QSpinBox()
            values = self._param_values()
            minimum = param.resolved_minimum(values)
            maximum = param.resolved_maximum(values)
            spin.setRange(
                int(minimum) if minimum is not None else -1_000_000,
                int(maximum) if maximum is not None else 1_000_000,
            )
            spin.setSingleStep(int(param.step) if param.step else 1)
            spin.setValue(int(value))
            spin.valueChanged.connect(lambda v, pid=param.id: self._set_param(pid, int(v)))
            return spin

        if param.kind == "float":
            spin = QDoubleSpinBox()
            spin.setDecimals(3)
            values = self._param_values()
            minimum = param.resolved_minimum(values)
            maximum = param.resolved_maximum(values)
            spin.setRange(
                float(minimum) if minimum is not None else -1_000_000.0,
                float(maximum) if maximum is not None else 1_000_000.0,
            )
            spin.setSingleStep(float(param.step) if param.step else 0.1)
            spin.setValue(float(value))
            spin.valueChanged.connect(lambda v, pid=param.id: self._set_param(pid, float(v)))
            return spin

        if param.kind == "path":
            row = QWidget()
            row.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(4)
            placeholder = node_text.translate(param.placeholder)
            edit = QLineEdit(str(value))
            edit.setPlaceholderText(placeholder)
            edit.setMinimumWidth(0)
            button = QPushButton("…")
            button.setObjectName("pathBrowse")
            button.setFixedSize(28, edit.sizeHint().height())
            button.setToolTip(self.tr("浏览文件"))
            self._browse_buttons[param.id] = button

            def browse(_checked=False, edit=edit, param=param) -> None:
                current = edit.text().strip()
                start = str(Path(current).expanduser()) if current else str(Path.home())
                options = QFileDialog.Option.DontUseNativeDialog
                title = node_text.translate(param.label)
                file_filter = (
                    node_text.translate(param.file_filter)
                    if param.file_filter
                    else self.tr("所有文件 (*)")
                )
                if param.path_mode == "directory":
                    selected = QFileDialog.getExistingDirectory(
                        self.canvas, title, start, options=options
                    )
                elif param.path_mode == "save_file":
                    selected, _ = QFileDialog.getSaveFileName(
                        self.canvas,
                        title,
                        start,
                        file_filter,
                        options=options,
                    )
                else:
                    selected, _ = QFileDialog.getOpenFileName(
                        self.canvas,
                        title,
                        start,
                        file_filter,
                        options=options,
                    )
                if selected:
                    edit.setText(selected)

            button.clicked.connect(browse)
            edit.textChanged.connect(lambda text, pid=param.id: self._set_param(pid, text))
            layout.addWidget(edit, 1)
            layout.addWidget(button, 0)
            return row

        if param.kind == "path_list":
            editor = PathListEditor(
                self._value(param),
                workspace=self.canvas.workspace,
                dialog_parent=self.canvas,
                file_filter=(
                    node_text.translate(param.file_filter)
                    if param.file_filter
                    else ""
                ),
                dialog_title=node_text.translate(param.label),
                media="video" if self.node.type == "video_source" else "image",
            )
            editor.selection_changed.connect(
                lambda _index, node_id=self.node.id: self.canvas.on_source_selection_changed(node_id)
            )
            editor.value_changed.connect(
                lambda paths, pid=param.id: self._set_param(pid, tuple(paths))
            )
            return editor

        if param.multiline:
            text_edit = QPlainTextEdit()
            text_edit.setFont(theme.editor_font())
            text_edit.setPlainText(str(value))
            placeholder = node_text.translate(param.placeholder)
            text_edit.setPlaceholderText(placeholder)
            text_edit.setFixedHeight(120)
            text_edit.setTabChangesFocus(True)
            text_edit.textChanged.connect(
                lambda pid=param.id, editor=text_edit: self._set_param(pid, editor.toPlainText())
            )
            return text_edit

        edit = QLineEdit(str(value))
        placeholder = node_text.translate(param.placeholder)
        edit.setPlaceholderText(placeholder)
        if param.pattern:
            edit.setValidator(
                QRegularExpressionValidator(QRegularExpression(param.pattern))
            )
        edit.textChanged.connect(lambda text, pid=param.id: self._set_param(pid, text))
        return edit

    def _wire_multi_choices(self) -> None:
        for param in self._params:
            if param.kind != "multi_choice" or not param.toggle_param:
                continue
            selector = self._param_editors.get(param.id)
            editor = self._param_editors.get(param.toggle_param)
            if not isinstance(selector, GpuSelector) or not isinstance(
                editor, QCheckBox
            ):
                continue
            if (
                "," in self._value(param)
                and not editor.isChecked()
                and selector.device_count() > 1
            ):
                editor.blockSignals(True)
                editor.setChecked(True)
                editor.blockSignals(False)
                self.node.parameters[param.toggle_param] = True
            editor.toggled.connect(
                lambda checked, target=selector: self._on_multi_toggled(
                    checked, target
                )
            )
            selector.cpu_changed.connect(
                lambda cpu, box=editor: box.setEnabled(not cpu)
            )
            editor.setEnabled(not selector.is_cpu())
            selector.set_multi(editor.isChecked(), seed_all=False)
            self._multi_toggle_available[param.toggle_param] = (
                selector.device_count() >= 2
            )
            if selector.device_count() < 2:
                if editor.isChecked():
                    editor.blockSignals(True)
                    editor.setChecked(False)
                    editor.blockSignals(False)
                    self.node.parameters[param.toggle_param] = False
                    selector.set_multi(False, seed_all=False)
                self._apply_param_visibility(param.toggle_param)
        self._relayout()

    def _on_multi_toggled(self, checked: bool, selector: GpuSelector) -> None:
        selector.set_multi(checked, seed_all=checked)
        self._store_variant_parameters()
        self._relayout()

    def _dependent_updates(self, param_id: str, value) -> dict:
        dependent = [p for p in self._params if param_id in p.depends_on]
        if not dependent:
            return {}
        prospective = self._param_values({param_id: value})
        updates: dict[str, str] = {}
        for param in dependent:
            choices = param.resolved_choices(prospective)
            allowed = [stored for _, stored in choices]
            current = prospective.get(param.id)
            if allowed and current not in allowed:
                default = str(param.resolved_default(prospective))
                chosen = default if default in allowed else allowed[0]
                updates[param.id] = chosen
                prospective[param.id] = chosen
        return updates

    def _normalize_dependent_choices(self) -> None:
        for source in self._params:
            if not any(source.id in param.depends_on for param in self._params):
                continue
            self._refresh_dependents(source.id)
        self._relayout()

    def _refresh_param_ui(self, param_id: str) -> None:
        param = next((item for item in self._params if item.id == param_id), None)
        if param is None:
            return
        values = self._param_values()
        editor = self._param_editors.get(param.id)
        if isinstance(editor, QComboBox):
            if editor.view().isVisible():
                # Rebuilding a model under an open native popup can delete the
                # popup before Qt tears it down. The next rebuild will refresh.
                return
            choices = param.resolved_choices(values)
            current = self.node.parameters.get(param.id, self._value(param))
            allowed = [stored for _label, stored in choices]
            if allowed and current not in allowed:
                default = str(param.resolved_default(values))
                current = default if default in allowed else allowed[0]
                self.node.parameters[param.id] = current
            editor.blockSignals(True)
            editor.clear()
            for index, (label, stored) in enumerate(choices):
                display = node_text.translate(label)
                editor.addItem(display, stored)
                editor.setItemData(index, display, Qt.ItemDataRole.ToolTipRole)
            editor.setCurrentIndex(max(editor.findData(current), 0))
            editor.blockSignals(False)
        elif isinstance(editor, QCheckBox):
            editor.setText(node_text.translate(param.label))
        elif isinstance(editor, GpuSelector):
            editor.retranslate_ui()
        elif isinstance(editor, PathListEditor):
            editor.retranslate_ui(
                file_filter=(
                    node_text.translate(param.file_filter)
                    if param.file_filter
                    else ""
                ),
                dialog_title=node_text.translate(param.label),
            )
        elif param.kind == "path":
            path_edit = editor.findChild(QLineEdit)
            if path_edit is not None:
                path_edit.setPlaceholderText(node_text.translate(param.placeholder))
        elif isinstance(editor, (QPlainTextEdit, QLineEdit)):
            editor.setPlaceholderText(node_text.translate(param.placeholder))
        elif isinstance(editor, (QSpinBox, QDoubleSpinBox)):
            minimum = param.resolved_minimum(values)
            maximum = param.resolved_maximum(values)
            low = float(minimum) if minimum is not None else -1_000_000.0
            high = float(maximum) if maximum is not None else 1_000_000.0
            current_value = editor.value()
            clamped = max(low, min(high, current_value))
            editor.blockSignals(True)
            editor.setRange(low, high)
            editor.setValue(clamped)
            editor.blockSignals(False)
            if clamped != current_value:
                self.node.parameters[param.id] = (
                    int(clamped)
                    if param.kind == "int"
                    else float(clamped)
                )
        if editor is not None:
            self._apply_param_tooltip(param, editor)
        label = self._param_labels.get(param.id)
        if label is not None:
            label_text = node_text.translate(param.resolved_label(values))
            label.setText(label_text)
            label.setToolTip(self._param_tooltip(param, label_text))
        self._apply_param_visibility(param.id)

    def _refresh_tooltip(self) -> None:
        tooltip = " · ".join(
            part
            for part in (
                node_text.translate(self.definition.label),
                node_text.translate(self.definition.category),
                node_text.translate(self.definition.description),
            )
            if part
        )
        if self._pseudo_snapshot is not None:
            tooltip = " · ".join(
                part
                for part in (
                    tooltip,
                    self.tr("来源运行 {}").format(
                        self._pseudo_snapshot.source_run_id
                    ),
                    self.tr("只读历史产物"),
                )
                if part
            )
        self.setToolTip(tooltip)

    def retranslate_ui(self) -> None:
        """Refresh node-owned text while retaining controls and their values."""
        self._refresh_tooltip()
        width = self._preferred_width()
        if width != self.WIDTH:
            self.prepareGeometryChange()
            self.WIDTH = width
            for layout in self._section_layout.values():
                widget = layout.get("widget")
                if widget is not None:
                    widget.setFixedWidth(int(self.WIDTH) - 20)
        self._refresh_variant_selector()
        for param in self._params:
            self._refresh_param_ui(param.id)
            button = self._browse_buttons.get(param.id)
            if button is not None:
                button.setToolTip(self.tr("浏览文件"))
        if self._info_panel is not None:
            self._info_panel.setFixedWidth(int(self.WIDTH) - 20)
            self._info_panel.retranslate_ui()
        self._relayout()
        self.update()

    def _refresh_dependents(self, param_id: str) -> None:
        """Refresh choices, ranges, labels and visibility after a dependency."""
        for param in self._params:
            if param_id in param.depends_on:
                self._refresh_param_ui(param.id)

    def refresh_dynamic_ui(self) -> bool:
        """Refresh runtime-dependent choices after hardware capability discovery."""
        before = dict(self.node.parameters)
        for param in self._params:
            self._refresh_param_ui(param.id)
        self._store_variant_parameters()
        self._apply_command_mode()
        return before != self.node.parameters

    def _param_visible(self, param: ParamDef) -> bool:
        values = self._param_values()
        visible = param.is_visible(values)
        if param.id == "template":
            mode = self.definition.param("template_mode", self.node.variant)
            visible = bool(self._value(mode)) if mode is not None else visible
        if param.id in self._multi_toggle_available:
            visible = visible and self._multi_toggle_available[param.id]
        return visible

    def _apply_param_visibility(self, param_id: str) -> None:
        param = next((item for item in self._params if item.id == param_id), None)
        if param is None:
            return
        visible = self._param_visible(param)
        for widget in self._param_rows.get(param.id, ()):
            widget.setVisible(visible)
        editor = self._param_editors.get(param.id)
        if editor is not None and not visible and editor.hasFocus():
            editor.clearFocus()

    def _apply_all_visibility(self) -> None:
        for param in self._params:
            self._apply_param_visibility(param.id)

    def _store_variant_parameters(self) -> None:
        interface_id = self.interface.id
        self.node.variant_parameters[interface_id] = dict(self.node.parameters)

    def _set_param(self, param_id: str, value) -> None:
        if self.node.parameters.get(param_id) == value:
            return
        updates = self._dependent_updates(param_id, value)
        self.canvas.begin_parameter_edit(self.node.id, param_id)
        self.node.parameters[param_id] = value
        for dependent_id, dependent_value in updates.items():
            self.node.parameters[dependent_id] = dependent_value
        if param_id == "template_mode" and value:
            self._prefill_template()
        self._refresh_dependents(param_id)
        self._store_variant_parameters()
        self.canvas.on_node_parameters_changed(self.node.id)
        self._apply_command_mode()
        if self._info_panel is not None:
            self._info_panel.on_parameters_changed(param_id)

    def _connected_input_ports(self) -> set[str]:
        graph = getattr(self.canvas, "graph", None)
        if graph is None:
            return set()
        return set(graph.incoming(self.node.id))

    def _prefill_template(self) -> None:
        builder = self.definition.template_builder
        if builder is None:
            return
        if str(self.node.parameters.get("template") or "").strip():
            return
        text = builder(dict(self.node.parameters), self._connected_input_ports())
        self.node.parameters["template"] = text
        editor = self._param_editors.get("template")
        if isinstance(editor, QPlainTextEdit):
            editor.blockSignals(True)
            editor.setPlainText(text)
            editor.blockSignals(False)
            editor.viewport().update()
        self._store_variant_parameters()
        self.update()
        self.canvas.viewport().update()

    def _apply_command_mode(self) -> None:
        mode = self.definition.param("template_mode", self.node.variant)
        if mode is not None:
            active = bool(self._value(mode))
            keep = {"template_mode", *self.definition.template_active_params}
            for param_id, editor in self._param_editors.items():
                if param_id == "template":
                    enabled = active
                elif active:
                    enabled = param_id in keep
                else:
                    enabled = True
                editor.setEnabled(enabled)
                if not enabled and editor.hasFocus():
                    editor.clearFocus()
                label = self._param_labels.get(param_id)
                if label is not None:
                    label.setEnabled(enabled)
                    color = theme.TEXT_MUTED if enabled else theme.DISABLED_TEXT
                    label.setStyleSheet(
                        f"color:{color}; font-size:11px; background:transparent;"
                    )
        self._apply_all_visibility()
        self._relayout()

    def param_editor(self, param_id: str) -> QWidget | None:
        return self._param_editors.get(param_id)

    # ---------------------------------------------------------------- geometry
    def boundingRect(self) -> QRectF:
        margin = self.PORT_HIT_RADIUS
        return QRectF(-margin, -margin, self.WIDTH + margin * 2, self._height + margin * 2)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addRoundedRect(QRectF(0.0, 0.0, self.WIDTH, self._height), 8.0, 8.0)
        for section in self._sections:
            layout = self._section_layout[section]
            for is_input in (True, False):
                ports = layout["inputs"] if is_input else layout["outputs"]
                for port in ports:
                    center = self.port_center(port.id, is_input)
                    if center is not None:
                        path.addEllipse(
                            center,
                            self.PORT_HIT_RADIUS,
                            self.PORT_HIT_RADIUS,
                        )
        return path

    def port_center(self, port_id: str, is_input: bool) -> QPointF | None:
        for section in self._sections:
            layout = self._section_layout[section]
            ports = layout["inputs"] if is_input else layout["outputs"]
            for index, port in enumerate(ports):
                if port.id == port_id:
                    y = layout["section_y"] + 12.0 + index * self.PORT_ROW
                    x = 0.0 if is_input else self.WIDTH
                    return QPointF(x, y)
        return None

    def port_at(self, pos: QPointF) -> tuple[str, bool] | None:
        best: tuple[str, bool] | None = None
        best_distance = self.PORT_HIT_RADIUS
        for section in self._sections:
            layout = self._section_layout[section]
            for is_input in (True, False):
                ports = layout["inputs"] if is_input else layout["outputs"]
                for index, port in enumerate(ports):
                    y = layout["section_y"] + 12.0 + index * self.PORT_ROW
                    x = 0.0 if is_input else self.WIDTH
                    distance = math.hypot(pos.x() - x, pos.y() - y)
                    if distance <= best_distance:
                        best = (port.id, is_input)
                        best_distance = distance
        return best

    # ------------------------------------------------------------------- paint
    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self.WIDTH - 1.0, self._height - 1.0)
        body = QPainterPath()
        body.addRoundedRect(rect, 8.0, 8.0)
        painter.fillPath(body, QColor(theme.NODE_BODY))
        if self._pseudo:
            tint = QColor(self.definition.color)
            tint.setAlpha(28)
            painter.fillPath(body, tint)

        painter.save()
        painter.setClipPath(body)
        painter.fillRect(QRectF(0.0, 0.0, self.WIDTH, self.HEADER_H), QColor(self.definition.color))
        painter.restore()

        selected = self.isSelected()
        border = (
            QColor(self.definition.color)
            if self._pseudo and not selected
            else QColor(theme.NODE_SELECTED)
            if selected
            else QColor(theme.NODE_BORDER)
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        pen = QPen(border, 2.0 if selected or self._pseudo else 1.0)
        if self._pseudo:
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawPath(body)

        painter.setPen(QPen(QColor(0, 0, 0, 70), 1.0))
        painter.drawLine(QPointF(0, self.HEADER_H), QPointF(self.WIDTH, self.HEADER_H))

        title_font = QFont()
        title_font.setPointSizeF(10.0)
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(QColor(theme.HEADER_TEXT))
        title_rect = QRectF(
            12.0,
            0.0,
            self.WIDTH - (68.0 if self._pseudo else 42.0),
            self.HEADER_H,
        )
        title_text = QFontMetrics(title_font).elidedText(
            node_text.translate(self.definition.label),
            Qt.TextElideMode.ElideRight,
            int(title_rect.width()),
        )
        painter.drawText(
            title_rect,
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            title_text,
        )

        if self._pseudo:
            badge = QRectF(self.WIDTH - 56.0, 8.0, 26.0, 14.0)
            painter.setPen(QPen(QColor(255, 255, 255, 150), 1.0))
            painter.setBrush(QColor(255, 255, 255, 35))
            painter.drawRoundedRect(badge, 3.0, 3.0)
            badge_font = QFont(title_font)
            badge_font.setPointSizeF(7.5)
            badge_font.setBold(True)
            painter.setFont(badge_font)
            painter.setPen(QColor(theme.HEADER_TEXT))
            painter.drawText(
                badge, int(Qt.AlignmentFlag.AlignCenter), "HIST"
            )

        status_color = QColor(theme.STATUS_COLORS.get(self._status, "#6b7280"))
        status_center = QPointF(self.WIDTH - 17.0, self.HEADER_H / 2.0)
        painter.setPen(QPen(QColor(255, 255, 255, 92), 1.0))
        painter.setBrush(QColor(14, 16, 19, 135))
        painter.drawEllipse(status_center, 7.4, 7.4)
        painter.setPen(QPen(QColor(255, 255, 255, 205), 1.1))
        painter.setBrush(status_color)
        painter.drawEllipse(status_center, 4.7, 4.7)

        # section separators
        for section in self._sections[1:]:
            section_y = self._section_layout[section]["section_y"]
            painter.setPen(QPen(QColor(theme.NODE_BORDER), 1.0))
            painter.drawLine(
                QPointF(8.0, section_y + 1.0),
                QPointF(self.WIDTH - 8.0, section_y + 1.0),
            )

        # ports
        label_font = QFont()
        label_font.setPointSizeF(8.5)
        painter.setFont(label_font)
        port_groups = []
        for section in self._sections:
            layout = self._section_layout[section]
            port_groups.append(
                (True, layout["inputs"], layout["section_y"], layout["outputs"])
            )
            port_groups.append(
                (False, layout["outputs"], layout["section_y"], layout["inputs"])
            )
        port_metrics = QFontMetrics(label_font)
        for is_input, ports, section_y, opposite in port_groups:
            for index, port in enumerate(ports):
                y = section_y + 12.0 + index * self.PORT_ROW
                x = 0.0 if is_input else self.WIDTH
                center = QPointF(x, y)
                hovering = self._hover_port == (port.id, is_input)
                spec = DATA_TYPES.get(port.type)
                color_key = spec.color_key if spec is not None else port.type
                color = QColor(theme.PORT_COLORS.get(color_key, "#9aa1a9"))
                painter.setPen(QPen(QColor(theme.PORT_RING), 1.0))
                painter.setBrush(QColor(theme.NODE_BODY))
                painter.drawEllipse(center, 6.5 if hovering else 5.5, 6.5 if hovering else 5.5)
                if port.optional:
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.setPen(QPen(color, 1.8))
                else:
                    painter.setBrush(color.lighter(110) if hovering else color)
                    painter.setPen(QPen(color, 1.0))
                painter.drawEllipse(center, 3.6 if hovering else 3.0, 3.6 if hovering else 3.0)
                painter.setPen(QColor(theme.PORT_LABEL))
                opposite_text = (
                    node_text.translate(opposite[index].label)
                    if index < len(opposite)
                    else ""
                )
                available = max(
                    24.0,
                    self.WIDTH
                    - 24.0
                    - (
                        port_metrics.horizontalAdvance(opposite_text) + 12.0
                        if opposite_text
                        else 0.0
                    ),
                )
                label_text = port_metrics.elidedText(
                    node_text.translate(port.label),
                    Qt.TextElideMode.ElideRight,
                    int(available),
                )
                if is_input:
                    painter.drawText(
                        QRectF(12.0, y - 9.0, available, 18.0),
                        int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                        label_text,
                    )
                else:
                    painter.drawText(
                        QRectF(
                            self.WIDTH - 12.0 - available,
                            y - 9.0,
                            available,
                            18.0,
                        ),
                        int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight),
                        label_text,
                    )

        # footer status
        footer_font = QFont()
        footer_font.setPointSizeF(8.0)
        painter.setFont(footer_font)
        painter.setPen(QColor(theme.TEXT_MUTED))
        metrics = QFontMetrics(footer_font)
        message = self._message or (
            {
                "idle": self.tr("就绪"),
                "queued": self.tr("等待执行"),
                "running": self.tr("执行中…"),
                "cancelling": self.tr("正在取消…"),
                "skipped": self.tr("已跳过"),
                "succeeded": self.tr("完成"),
                "cached": self.tr("缓存命中"),
                "replayed": self.tr("历史产物"),
                "failed": self.tr("失败"),
                "cancelled": self.tr("已取消"),
                "blocked": self.tr("已阻断"),
                "missing": self.tr("缺失"),
            }.get(self._status, "")
        )
        if self._status == "running" and self._progress_detail:
            label = self.tr("执行中…").rstrip("…")
            message = f"{label} · {self._progress_detail}"
        message = metrics.elidedText(message, Qt.TextElideMode.ElideRight, int(self.WIDTH) - 22)
        painter.drawText(
            QRectF(11.0, self._height - self.FOOTER_H + 2.0, self.WIDTH - 22.0, 14.0),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            message,
        )

        if self._status == "running":
            bar_rect = QRectF(11.0, self._height - 9.0, self.WIDTH - 22.0, 3.5)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.PROGRESS_TRACK))
            painter.drawRoundedRect(bar_rect, 1.5, 1.5)
            value = self._progress
            if value is None:
                value = 0.35
            fill = QRectF(bar_rect)
            fill.setWidth(max(3.0, bar_rect.width() * max(0.0, min(1.0, value))))
            painter.setBrush(QColor(theme.STATUS_COLORS["running"]))
            painter.drawRoundedRect(fill, 1.5, 1.5)

    # ------------------------------------------------------------------ status
    def set_status(self, state: str, message: str = "") -> None:
        self._status = state
        self._message = message
        if state != "running":
            self._progress = None
            self._progress_detail = ""
        self.update()

    def set_progress(self, value: float | None) -> None:
        self._progress = value
        self.update()

    def set_progress_detail(self, text: str) -> None:
        self._progress_detail = text
        self.update()

    # ------------------------------------------------------------------ events
    def hoverMoveEvent(self, event) -> None:
        hit = self.port_at(event.pos())
        if hit != self._hover_port:
            self._hover_port = hit
            self.update()
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event) -> None:
        self._hover_port = None
        self.update()
        super().hoverLeaveEvent(event)

    def set_run_locked(self, locked: bool) -> None:
        self._run_locked = bool(locked)
        self.setFlag(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable,
            False,
        )
        self.setAcceptHoverEvents(not self._run_locked)
        for proxy in self._param_proxies:
            widget = proxy.widget()
            editors = (
                [widget]
                if isinstance(widget, PathListEditor)
                else list(widget.findChildren(PathListEditor))
                if widget is not None
                else []
            )
            if editors:
                # Keep row selection available for source preview without edits.
                for editor in editors:
                    editor.set_read_only(self._run_locked)
                proxy.setEnabled(True)
            else:
                proxy.setEnabled(not self._run_locked)
        if self._variant_combo is not None:
            self._variant_combo.setEnabled(not self._run_locked)

    def _sync_z_value(self, selected: bool | None = None) -> None:
        if selected is None:
            selected = self.isSelected()
        self.setZValue(self.Z_SELECTED if selected else self.Z_BASE)

    def prepare_context_selection(self) -> None:
        """Apply right-click selection rules before opening a node menu."""
        if self.isSelected():
            return
        self.scene().clearSelection()
        self.setSelected(True)

    def show_context_menu(self, global_pos) -> None:
        """Open the standard node menu for an owned overlay or child item."""
        self.prepare_context_selection()
        self._build_node_menu().exec(global_pos)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            selection = tuple(self.scene().selectedItems())
            was_selected = self.isSelected()
            super().mousePressEvent(event)
            if was_selected:
                # Keep the existing multi-selection when opening the context
                # menu on one of its nodes.
                for item in selection:
                    item.setSelected(True)
            else:
                # Match common desktop behavior: right-clicking an unselected
                # node makes it the sole selection before showing its menu.
                self.prepare_context_selection()
            event.accept()
            return
        if self._run_locked:
            super().mousePressEvent(event)
            return
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self.port_at(event.pos())
            if hit is not None:
                self.canvas.begin_link(self, hit[0], hit[1])
                event.accept()
                return
        super().mousePressEvent(event)
        if event.button() != Qt.MouseButton.LeftButton or not self.isSelected():
            return
        selected = [
            item
            for item in self.scene().selectedItems()
            if isinstance(item, NodeItem)
        ]
        if not selected:
            return
        self._drag_active = True
        self._drag_start_scene = event.scenePos()
        self._drag_start_positions = {
            item: QPointF(item.pos()) for item in selected
        }
        self.canvas.begin_move()
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._run_locked:
            super().mouseMoveEvent(event)
            return
        if self._drag_active:
            delta = event.scenePos() - self._drag_start_scene
            proposed = {
                item: position + delta
                for item, position in self._drag_start_positions.items()
            }
            snapped = self.canvas.snap_node_positions(
                proposed,
                invert_enabled=bool(
                    event.modifiers() & Qt.KeyboardModifier.AltModifier
                ),
            )
            for item, position in snapped.items():
                item.setPos(position)
            event.accept()
            return
        if self.canvas.link_active:
            self.canvas.update_link(event.scenePos())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._run_locked:
            super().mouseReleaseEvent(event)
            return
        if self._drag_active:
            self._drag_active = False
            self._drag_start_positions.clear()
            self.canvas.finish_move()
            event.accept()
            return
        if self.canvas.link_active:
            self.canvas.finish_link(event.scenePos())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            self.node.position = (float(self.pos().x()), float(self.pos().y()))
            if self.scene() is not None:
                self.canvas.update_edges()
        elif change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
            promote = getattr(self.canvas, "promote_selected_nodes", None)
            if callable(promote):
                promote()
            else:
                # Read-only provenance canvases keep transient selection raise.
                self._sync_z_value(selected=bool(value))
        return super().itemChange(change, value)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self.node.type == PSEUDO_NODE_TYPE:
                self.canvas.request_pseudo_source(self.node.id)
            elif self.node.type in self.canvas.root_graph.groups:
                self.canvas.enter_group(self.node.id)
            elif self.node.type not in (GROUP_INPUT_NODE, GROUP_OUTPUT_NODE):
                self.canvas.open_output(self.node.id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _build_node_menu(self) -> QMenu:
        menu = QMenu()
        selected_nodes = [
            item
            for item in self.scene().selectedItems()
            if isinstance(item, NodeItem)
        ]
        multi_selection = len(selected_nodes) > 1 and self in selected_nodes
        if multi_selection:
            if self._run_locked:
                action = menu.addAction(
                    self.tr("已选择 {} 个节点").format(len(selected_nodes))
                )
                action.setEnabled(False)
            else:
                action_copy = menu.addAction(self.tr("复制选中节点"))
                action_copy.triggered.connect(lambda: self.canvas.copy_selection())
                action_delete = menu.addAction(self.tr("删除选中节点"))
                action_delete.triggered.connect(self.canvas.delete_selected)
            return menu
        if self._run_locked:
            if self._pseudo:
                action_source = menu.addAction(self.tr("查看来源图…"))
                action_source.triggered.connect(
                    lambda: self.canvas.request_pseudo_source(self.node.id)
                )
                menu.addSeparator()
            action_open = menu.addAction(self.tr("打开输出"))
            action_open.triggered.connect(
                lambda: self.canvas.open_output(self.node.id)
            )
            return menu
        action_copy = menu.addAction(self.tr("复制节点"))
        action_copy.triggered.connect(lambda: self.canvas.copy_selection())
        if self._pseudo:
            action_source = menu.addAction(self.tr("查看来源图…"))
            action_source.triggered.connect(
                lambda: self.canvas.request_pseudo_source(self.node.id)
            )
        menu.addSeparator()
        action_run = menu.addAction(self.tr("运行到此节点"))
        action_run.triggered.connect(lambda: self.canvas.request_run_node(self.node.id))
        action_rerun = menu.addAction(self.tr("重跑此节点（忽略缓存）"))
        action_rerun.triggered.connect(
            lambda: self.canvas.request_rerun_node(self.node.id)
        )
        action_open = menu.addAction(self.tr("打开输出"))
        action_open.triggered.connect(lambda: self.canvas.open_output(self.node.id))
        if self.node.type in self.canvas.root_graph.groups:
            action_enter = menu.addAction(self.tr("进入节点组"))
            action_enter.triggered.connect(lambda: self.canvas.enter_group(self.node.id))
        if self.node.type in self.canvas.graph.groups:
            action_ungroup = menu.addAction(self.tr("解散节点组"))
            action_ungroup.triggered.connect(lambda: self.canvas.ungroup([self.node.id]))
        state = self.canvas.node_states.get(self.node.id, ("idle", ""))[0]
        if state in {"failed", "blocked"}:
            menu.addSeparator()
            action_retry = menu.addAction(self.tr("重试此分支"))
            action_retry.triggered.connect(
                lambda: self.canvas.request_retry_branch(self.node.id)
            )
            action_reset = menu.addAction(self.tr("清除失败状态"))
            action_reset.triggered.connect(
                lambda: self.canvas.request_reset_failure(self.node.id)
            )
        menu.addSeparator()
        action_delete = menu.addAction(self.tr("删除节点"))
        action_delete.triggered.connect(lambda: self.canvas.delete_nodes([self.node.id]))
        return menu

    def contextMenuEvent(self, event) -> None:
        self.prepare_context_selection()
        menu = QMenu()
        if self.node.type in (GROUP_INPUT_NODE, GROUP_OUTPUT_NODE):
            if self._run_locked:
                event.accept()
                return
            hit = self.port_at(event.pos())
            if hit is not None:
                port_id, is_input = hit
                port = (
                    self.definition.input_port(port_id, self.node.variant)
                    if is_input
                    else self.definition.output_port(port_id, self.node.variant)
                )
                action_up = menu.addAction(self.tr("上移端点"))
                action_down = menu.addAction(self.tr("下移端点"))
                menu.addSeparator()
                action_rename = menu.addAction(self.tr("重命名端点…"))
                action_delete = menu.addAction(self.tr("删除端点"))
                chosen = menu.exec(event.screenPos())
                if chosen is action_up:
                    self.canvas.move_endpoint(self.node.type, port_id, -1)
                elif chosen is action_down:
                    self.canvas.move_endpoint(self.node.type, port_id, 1)
                elif chosen is action_rename:
                    label, accepted = QInputDialog.getText(
                        self.canvas,
                        self.tr("重命名端点"),
                        self.tr("名称："),
                        text=port.label if port is not None else port_id,
                    )
                    if accepted and label.strip():
                        self.canvas.rename_endpoint(self.node.type, port_id, label.strip())
                elif chosen is action_delete:
                    self.canvas.delete_endpoint(self.node.type, port_id)
            else:
                action_add = menu.addAction(
                    self.tr("添加输入端点")
                    if self.node.type == GROUP_INPUT_NODE
                    else self.tr("添加输出端点")
                )
                if menu.exec(event.screenPos()) is action_add:
                    self.canvas.add_endpoint(self.node.type)
            event.accept()
            return
        menu = self._build_node_menu()
        menu.exec(event.screenPos())
        event.accept()
