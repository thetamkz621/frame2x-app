"""User settings editor for tools, workspace and runtime limits."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QFontMetrics, QValidator
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, anime4kcpp, tools, vulkan
from ..core.settings import (
    DEFAULT_CACHE_LIMIT_BYTES,
    DEFAULT_CPU_WORKERS,
    DEFAULT_KEEP_RUNS,
    DEFAULT_MAX_RUNS,
    ModelSettings,
    RuntimeSettings,
    Settings,
    SettingsStore,
    ToolSettings,
    UiSettings,
)
from ..paths import app_root, default_workspace_root, user_data_root
from .elided_label import ElidedLabel
from .formatting import format_timestamp
from .layout import fit_dialog_to_screen
from .retranslation import TranslationBindings
from .translations import (
    LANGUAGES,
    LanguageController,
    TranslationResourceError,
    language_controller,
    subscribe_language_changes,
)

_TOOL_GROUPS = (
    ("基础", ("ffmpeg", "ffprobe")),
    ("超分", ("realcugan", "anime4kcpp", "realesrgan", "realsr", "srmd", "waifu2x")),
    ("插帧", ("rife", "cain", "dain", "ifrnet")),
)

_TOOL_LABELS = {
    "ffmpeg": "FFmpeg",
    "ffprobe": "FFprobe",
    "realcugan": "Real-CUGAN",
    "anime4kcpp": "Anime4KCPP",
    "realesrgan": "Real-ESRGAN",
    "realsr": "RealSR",
    "srmd": "SRMD",
    "waifu2x": "waifu2x",
    "rife": "RIFE",
    "cain": "CAIN",
    "dain": "DAIN",
    "ifrnet": "IFRNet",
}

_MODEL_TOOLS = {
    "realcugan",
    "realesrgan",
    "realsr",
    "srmd",
    "waifu2x",
    "rife",
    "cain",
    "dain",
    "ifrnet",
}

_VULKAN_TOOLS = {
    "realcugan",
    "realesrgan",
    "realsr",
    "srmd",
    "waifu2x",
    "rife",
    "cain",
    "dain",
    "ifrnet",
}


class HardwareProbeBridge(QObject):
    finished = Signal(object)
    failed = Signal(str)


class DefaultSpinBox(QSpinBox):
    """Spin box that shows a placeholder while its value is the default."""

    def __init__(self, default, minimum, maximum, placeholder, parent=None):
        super().__init__(parent)
        self._default = default
        self.setRange(minimum, maximum)
        self.set_placeholder(placeholder)
        self.setValue(default)

    def set_placeholder(self, placeholder: str) -> None:
        self.lineEdit().setPlaceholderText(placeholder)

    def textFromValue(self, value):
        if value == self._default:
            return ""
        return super().textFromValue(value)

    def valueFromText(self, text):
        if not text.strip():
            return self._default
        return super().valueFromText(text)

    def validate(self, text, pos):
        if not text.strip():
            return (QValidator.Acceptable, text, pos)
        return super().validate(text, pos)

    def fixup(self, text):
        if not text.strip():
            self.setValue(self._default)
            return ""
        return super().fixup(text)


class SettingsDialog(QDialog):
    """Edit the persisted settings and save them atomically."""

    def __init__(
        self,
        store: SettingsStore,
        settings: Settings,
        current_workspace: Path,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._translations = TranslationBindings()
        self._language_controller: LanguageController = language_controller()
        self._language_subscription = subscribe_language_changes(
            self._language_controller, self, "_retranslate_ui"
        )
        self.store = store
        self.settings = settings
        self._original = settings
        self.current_workspace = current_workspace
        self.saved = False
        self._hardware_probe_running = False
        self._hardware_probe_path: Path | None = None
        self._hardware_result: tools.HardwareCapabilities | None = None
        self._hardware_error = ""
        self._hardware_bridge = HardwareProbeBridge(self)
        self._hardware_bridge.finished.connect(self._on_hardware_probe_finished)
        self._hardware_bridge.failed.connect(self._on_hardware_probe_failed)
        self._anime4kcpp_probe_running = False
        self._anime4kcpp_probe_path: Path | None = None
        self._anime4kcpp_result: anime4kcpp.Anime4KCPPCapabilities | None = None
        self._anime4kcpp_error = ""
        self._anime4kcpp_bridge = HardwareProbeBridge(self)
        self._anime4kcpp_bridge.finished.connect(self._on_anime4kcpp_probe_finished)
        self._anime4kcpp_bridge.failed.connect(self._on_anime4kcpp_probe_failed)
        self._vulkan_probe_running = False
        self._vulkan_result: vulkan.VulkanCapabilities | None = None
        self._vulkan_error = ""
        self.vulkan_probed = False
        self._vulkan_bridge = HardwareProbeBridge(self)
        self._vulkan_bridge.finished.connect(self._on_vulkan_probe_finished)
        self._vulkan_bridge.failed.connect(self._on_vulkan_probe_failed)

        self._translations.bind(self.setWindowTitle, lambda: self.tr("设置"))

        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)

        tabs = (
            (self._build_general_tab, lambda: self.tr("常规")),
            (self._build_tools_tab, lambda: self.tr("工具")),
            (self._build_runtime_tab, lambda: self.tr("运行")),
            (self._build_about_tab, lambda: self.tr("关于")),
        )
        for builder, render in tabs:
            index = self.tabs.addTab(builder(), "")
            self._translations.bind(
                lambda text, i=index: self.tabs.setTabText(i, text), render
            )

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.ok_button = QPushButton()
        self._translations.bind(self.ok_button.setText, lambda: self.tr("确定"))
        self.ok_button.setDefault(True)
        self.ok_button.clicked.connect(self._save)
        self.cancel_button = QPushButton()
        self._translations.bind(
            self.cancel_button.setText, lambda: self.tr("取消")
        )
        self.cancel_button.clicked.connect(self.reject)
        self.apply_button = QPushButton()
        self._translations.bind(self.apply_button.setText, lambda: self.tr("应用"))
        self.apply_button.clicked.connect(self._apply)
        buttons.addWidget(self.ok_button)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.apply_button)
        layout.addLayout(buttons)

        self._retranslate_ui()
        self._fit_initial_size()

    def _retranslate_ui(self, _language: str | None = None) -> None:
        """Refresh the open dialog after its saved language setting changes."""
        self._translations.refresh()
        self._refresh_language_combo()
        self.tool_tree.setHeaderLabels(
            (self.tr("工具"), self.tr("状态"))
        )
        for index, (source, _keys) in enumerate(_TOOL_GROUPS):
            group = self.tool_tree.topLevelItem(index)
            if group is not None:
                group.setText(0, self._tool_group_label(source))
        column0, column1 = self._tool_column_widths()
        self.tool_tree.setColumnWidth(0, column0)
        self.tool_tree.setColumnWidth(1, column1)
        self.tool_tree.setMinimumWidth(min(520, column0 + column1 + 40))
        self._refresh_general_notes()
        self._refresh_status()

    def _fit_initial_size(self) -> None:
        self.ensurePolished()
        preferred = (
            max(920, self.sizeHint().width() + 24),
            max(650, self.sizeHint().height() + 16),
        )
        fit_dialog_to_screen(self, preferred, minimum=(520, 360))

    def done(self, result: int) -> None:
        self._language_subscription.disconnect()
        self._translations.clear()
        super().done(result)

    # ------------------------------------------------------------------ tabs
    def _build_general_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setVerticalSpacing(10)
        self.workspace_edit = QLineEdit(self._original.workspace or "")
        self.workspace_edit.setPlaceholderText(str(default_workspace_root()))
        self.workspace_note = QLabel("")
        self._translations.bind(
            self.workspace_note.setText,
            lambda: self.tr("*重启后生效；旧工作区文件不会被自动迁移"),
        )
        self.workspace_note.setObjectName("hintLabel")
        self._add_form_row(
            form,
            lambda: self.tr("工作区"),
            self._setting_block(
                self._path_row(
                    self.workspace_edit,
                    directory=True,
                    caption=lambda: self.tr("选择工作区"),
                ),
                self.workspace_note,
            ),
        )

        self.language_combo = QComboBox()
        for code, label in LANGUAGES.items():
            self.language_combo.addItem(label, code)
        index = self.language_combo.findData(self._original.ui.language)
        self.language_combo.setCurrentIndex(max(0, index))
        self._refresh_language_combo()
        self._add_form_row(form, lambda: self.tr("界面语言"), self.language_combo)

        self.workspace_edit.textChanged.connect(self._refresh_general_notes)
        self._refresh_general_notes()

        path_label = ElidedLabel(
            str(self.store.path), mode=Qt.TextElideMode.ElideMiddle
        )
        path_label.setToolTip(str(self.store.path))
        path_label.setMinimumWidth(220)
        self._add_form_row(form, lambda: self.tr("设置文件"), path_label)
        return page

    def _add_form_row(self, form: QFormLayout, render, field: QWidget) -> None:
        label = QLabel("")
        self._translations.bind(label.setText, render)
        form.addRow(label, field)

    def _refresh_language_combo(self) -> None:
        for index in range(self.language_combo.count()):
            code = self.language_combo.itemData(index)
            if code == "system":
                self.language_combo.setItemText(index, self.tr("跟随系统"))
            else:
                self.language_combo.setItemText(index, LANGUAGES.get(code, code))

    @staticmethod
    def _setting_block(field: QWidget, note: QWidget) -> QWidget:
        """Keep a field and its hint at group spacing, not row spacing."""
        block = QWidget()
        layout = QVBoxLayout(block)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(field)
        layout.addWidget(note)
        return block

    def _refresh_general_notes(self) -> None:
        workspace = self.workspace_edit.text().strip()
        self.workspace_note.setVisible(
            workspace != (self._original.workspace or "").strip()
        )

    def _build_tools_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        search_box = QGroupBox("")
        self._translations.bind(
            search_box.setTitle, lambda: self.tr("搜索设置")
        )
        search_layout = QFormLayout(search_box)
        self.tool_root_edit = QLineEdit(self._original.tool_root)
        self._translations.bind(
            self.tool_root_edit.setPlaceholderText,
            lambda: self.tr("自动搜索 tools/"),
        )
        roots: list[Path] = []
        seen: set[Path] = set()
        for candidate in (
            app_root() / "tools",
            user_data_root() / "tools",
            Path.cwd() / "tools",
        ):
            resolved = candidate.resolve()
            if resolved not in seen:
                seen.add(resolved)
                roots.append(resolved)
        self._tool_roots = tuple(roots)
        self._translations.bind(
            self.tool_root_edit.setToolTip,
            lambda: self.tr("留空时搜索以下位置：\n{}").format(
                "\n".join(str(path) for path in self._tool_roots)
            ),
        )
        self._add_form_row(
            search_layout,
            lambda: self.tr("工具根目录"),
            self._path_row(
                self.tool_root_edit,
                directory=True,
                caption=lambda: self.tr("选择工具根目录"),
            ),
        )
        layout.addWidget(search_box)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        browser = QWidget()
        browser_layout = QVBoxLayout(browser)
        browser_layout.setContentsMargins(0, 0, 0, 0)
        self.tool_filter_edit = QLineEdit()
        self._translations.bind(
            self.tool_filter_edit.setPlaceholderText,
            lambda: self.tr("筛选工具…"),
        )
        self.tool_filter_edit.setClearButtonEnabled(True)
        browser_layout.addWidget(self.tool_filter_edit)

        self.tool_tree = QTreeWidget()
        self.tool_tree.setHeaderLabels(("", ""))
        self.tool_tree.setRootIsDecorated(True)
        self.tool_tree.setIndentation(14)
        self.tool_tree.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.tool_tree.setAlternatingRowColors(True)
        self.tool_tree.setMinimumWidth(200)
        browser_layout.addWidget(self.tool_tree, 1)

        self.tool_stack = QStackedWidget()
        self.tool_stack.setMinimumWidth(320)
        splitter.addWidget(browser)
        splitter.addWidget(self.tool_stack)
        layout.addWidget(splitter, 1)

        self.tool_edits: dict[str, QLineEdit] = {}
        self.model_edits: dict[str, QLineEdit] = {}
        self.tool_pages: dict[str, QWidget] = {}
        self.tool_items: dict[str, QTreeWidgetItem] = {}
        self.tool_status_labels: dict[str, QLabel] = {}
        self.vulkan_status_labels: dict[str, QLabel] = {}
        self.vulkan_probe_buttons: dict[str, QPushButton] = {}

        for group_label, keys in _TOOL_GROUPS:
            group = QTreeWidgetItem((self._tool_group_label(group_label), ""))
            group.setFlags(group.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self.tool_tree.addTopLevelItem(group)
            group.setExpanded(True)
            for key in keys:
                label = _TOOL_LABELS[key]
                item = QTreeWidgetItem((label, self.tr("自动")))
                item.setData(0, Qt.ItemDataRole.UserRole, key)
                group.addChild(item)
                self.tool_items[key] = item
                detail = self._build_tool_detail(key, label)
                self.tool_pages[key] = detail
                self.tool_stack.addWidget(detail)

        # Keep the historical attribute names available to GUI tests and any
        # external automation while the manager uses key-indexed mappings.
        self.ffmpeg_edit = self.tool_edits["ffmpeg"]
        self.ffprobe_edit = self.tool_edits["ffprobe"]
        self.rife_edit = self.tool_edits["rife"]
        self.realcugan_edit = self.tool_edits["realcugan"]
        self.extra_tool_edits = {
            key: edit
            for key, edit in self.tool_edits.items()
            if key not in {"ffmpeg", "ffprobe", "rife", "realcugan"}
        }
        self.rife_models_edit = self.model_edits["rife"]
        self.realcugan_models_edit = self.model_edits["realcugan"]
        self.status_label = self.tool_status_labels["ffmpeg"]

        self.tool_root_edit.textChanged.connect(self._refresh_status)
        self.tool_tree.currentItemChanged.connect(self._show_tool)
        self.tool_filter_edit.textChanged.connect(self._filter_tools)
        for key, edit in self.tool_edits.items():
            edit.textChanged.connect(
                lambda _text, tool_key=key: self._refresh_tool_status(tool_key)
            )
        for key, edit in self.model_edits.items():
            edit.textChanged.connect(
                lambda _text, tool_key=key: self._refresh_tool_status(tool_key)
            )

        column0, column1 = self._tool_column_widths()
        self.tool_tree.setColumnWidth(0, column0)
        self.tool_tree.setColumnWidth(1, column1)
        self.tool_tree.setMinimumWidth(min(520, column0 + column1 + 40))
        stack_width = max(
            (page.minimumSizeHint().width() for page in self.tool_pages.values()),
            default=320,
        )
        self.tool_stack.setMinimumWidth(min(560, max(320, stack_width + 8)))
        splitter.setSizes(
            [
                max(240, column0 + column1 + 40),
                max(420, self.tool_stack.minimumWidth()),
            ]
        )

        self._select_tool("ffmpeg")
        return page

    def _tool_column_widths(self) -> tuple[int, int]:
        metrics = QFontMetrics(self.tool_tree.font())
        group_width = max(
            metrics.horizontalAdvance(self._tool_group_label(group_label))
            for group_label, _keys in _TOOL_GROUPS
        )
        tool_width = max(
            metrics.horizontalAdvance(label) for label in _TOOL_LABELS.values()
        )
        status_width = max(
            metrics.horizontalAdvance(self.tr(label))
            for label in ("状态", "自动", "正常", "需检查", "缺少")
        )
        column0 = min(340, max(150, max(group_width, tool_width) + 36))
        column1 = min(180, max(72, status_width + 28))
        return column0, column1

    def _tool_group_label(self, label: str) -> str:
        return {
            "基础": self.tr("基础"),
            "超分": self.tr("超分"),
            "插帧": self.tr("插帧"),
        }.get(label, label)

    def _build_tool_detail(self, key: str, label: str) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 4, 8, 4)

        title = QLabel(label)
        font = title.font()
        font.setBold(True)
        font.setPointSize(font.pointSize() + 1)
        title.setFont(font)
        layout.addWidget(title)

        form = QFormLayout()
        edit = QLineEdit(getattr(self._original.tools, key, ""))
        self._translations.bind(
            edit.setPlaceholderText, lambda: self.tr("自动查找")
        )
        edit.setClearButtonEnabled(True)
        self.tool_edits[key] = edit
        self._add_form_row(
            form,
            lambda: self.tr("可执行文件"),
            self._path_row(
                edit,
                directory=False,
                caption=lambda tool=label: self.tr("选择 {}").format(tool),
            ),
        )

        if key in _MODEL_TOOLS:
            model_edit = QLineEdit(getattr(self._original.models, key, ""))
            self._translations.bind(
                model_edit.setPlaceholderText, lambda: self.tr("自动查找")
            )
            model_edit.setClearButtonEnabled(True)
            self.model_edits[key] = model_edit
            self._add_form_row(
                form,
                lambda: self.tr("模型目录"),
                self._path_row(
                    model_edit,
                    directory=True,
                    caption=lambda tool=label: self.tr(
                        "选择 {} 模型目录"
                    ).format(tool),
                ),
            )
        layout.addLayout(form)

        status = QLabel("")
        status.setObjectName("hintLabel")
        status.setWordWrap(True)
        self.tool_status_labels[key] = status
        layout.addWidget(status)

        if key == "ffmpeg":
            probe_box = QGroupBox("")
            self._translations.bind(
                probe_box.setTitle, lambda: self.tr("编码器探测")
            )
            probe_layout = QVBoxLayout(probe_box)
            probe_header = QHBoxLayout()
            self.hardware_status_label = QLabel("")
            self.hardware_status_label.setObjectName("hintLabel")
            self.hardware_status_label.setWordWrap(True)
            self.hardware_probe_button = QPushButton()
            self._translations.bind(
                self.hardware_probe_button.setText,
                lambda: self.tr("重新探测"),
            )
            self.hardware_probe_button.clicked.connect(
                self._start_hardware_probe
            )
            probe_header.addWidget(self.hardware_status_label, 1)
            probe_header.addWidget(self.hardware_probe_button)
            probe_layout.addLayout(probe_header)
            layout.addWidget(probe_box)
        elif key == "anime4kcpp":
            probe_box = QGroupBox("")
            self._translations.bind(
                probe_box.setTitle, lambda: self.tr("后端探测")
            )
            probe_layout = QVBoxLayout(probe_box)
            probe_header = QHBoxLayout()
            self.anime4kcpp_status_label = QLabel("")
            self.anime4kcpp_status_label.setObjectName("hintLabel")
            self.anime4kcpp_status_label.setWordWrap(True)
            self.anime4kcpp_probe_button = QPushButton()
            self._translations.bind(
                self.anime4kcpp_probe_button.setText,
                lambda: self.tr("重新探测"),
            )
            self.anime4kcpp_probe_button.clicked.connect(self._start_anime4kcpp_probe)
            probe_header.addWidget(self.anime4kcpp_status_label, 1)
            probe_header.addWidget(self.anime4kcpp_probe_button)
            probe_layout.addLayout(probe_header)
            layout.addWidget(probe_box)
        elif key in _VULKAN_TOOLS:
            probe_box = QGroupBox("")
            self._translations.bind(
                probe_box.setTitle, lambda: self.tr("Vulkan 设备探测")
            )
            probe_layout = QVBoxLayout(probe_box)
            probe_header = QHBoxLayout()
            status = QLabel("")
            status.setObjectName("hintLabel")
            status.setWordWrap(True)
            button = QPushButton()
            self._translations.bind(
                button.setText, lambda: self.tr("重新探测")
            )
            button.clicked.connect(self._start_vulkan_probe)
            probe_header.addWidget(status, 1)
            probe_header.addWidget(button)
            probe_layout.addLayout(probe_header)
            layout.addWidget(probe_box)
            self.vulkan_status_labels[key] = status
            self.vulkan_probe_buttons[key] = button

        layout.addStretch(1)
        return page

    def _show_tool(
        self,
        current: QTreeWidgetItem | None,
        _previous: QTreeWidgetItem | None = None,
    ) -> None:
        if current is None:
            return
        key = current.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(key, str) and key in self.tool_pages:
            self.tool_stack.setCurrentWidget(self.tool_pages[key])
            if key in _VULKAN_TOOLS:
                self._refresh_vulkan_status()

    def _select_tool(self, key: str) -> None:
        item = self.tool_items.get(key)
        if item is None:
            return
        self.tool_tree.setCurrentItem(item)
        item.setSelected(True)
        parent = item.parent()
        if parent is not None:
            parent.setExpanded(True)

    def _filter_tools(self, text: str) -> None:
        query = text.strip().casefold()
        first_visible: QTreeWidgetItem | None = None
        for index in range(self.tool_tree.topLevelItemCount()):
            group = self.tool_tree.topLevelItem(index)
            visible = False
            for child_index in range(group.childCount()):
                item = group.child(child_index)
                key = item.data(0, Qt.ItemDataRole.UserRole)
                label = _TOOL_LABELS.get(key, "")
                matched = not query or query in label.casefold()
                item.setHidden(not matched)
                visible = visible or matched
                if matched and first_visible is None:
                    first_visible = item
            group.setHidden(not visible)
        if first_visible is not None:
            current = self.tool_tree.currentItem()
            if current is None or current.isHidden():
                self._select_tool(first_visible.data(0, Qt.ItemDataRole.UserRole))

    def _build_runtime_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)

        self.cpu_spin = DefaultSpinBox(
            DEFAULT_CPU_WORKERS, 1, 64, ""
        )
        self._translations.bind(
            self.cpu_spin.set_placeholder,
            lambda: self.tr("默认 {}").format(DEFAULT_CPU_WORKERS),
        )
        self.cpu_spin.setValue(max(1, self._original.runtime.cpu_workers))
        self._add_form_row(form, lambda: self.tr("并发节点数"), self.cpu_spin)

        cache_default = DEFAULT_CACHE_LIMIT_BYTES // (1024**2)
        self.cache_spin = DefaultSpinBox(
            cache_default, 0, 1_048_576, ""
        )
        self._translations.bind(
            self.cache_spin.set_placeholder,
            lambda: self.tr("默认 {}（0 不淘汰）").format(cache_default),
        )
        self.cache_spin.setValue(
            max(0, self._original.runtime.cache_max_bytes // (1024**2))
        )
        cache_row = QWidget()
        cache_layout = QHBoxLayout(cache_row)
        cache_layout.setContentsMargins(0, 0, 0, 0)
        cache_layout.addWidget(self.cache_spin, 1)
        cache_layout.addWidget(QLabel("MiB"))
        self._add_form_row(form, lambda: self.tr("缓存上限"), cache_row)

        self.history_spin = DefaultSpinBox(
            DEFAULT_MAX_RUNS, 0, 100_000, ""
        )
        self._translations.bind(
            self.history_spin.set_placeholder,
            lambda: self.tr("默认 {}（0 保留全部）").format(DEFAULT_MAX_RUNS),
        )
        self.history_spin.setValue(
            max(0, self._original.runtime.history_max_runs)
        )
        self._add_form_row(
            form, lambda: self.tr("历史保留次数"), self.history_spin
        )

        self.keep_spin = DefaultSpinBox(
            DEFAULT_KEEP_RUNS, 0, 10_000, ""
        )
        self._translations.bind(
            self.keep_spin.set_placeholder,
            lambda: self.tr("默认 {}（0 不保留）").format(DEFAULT_KEEP_RUNS),
        )
        self.keep_spin.setValue(max(0, self._original.runtime.keep_runs))
        self._add_form_row(
            form, lambda: self.tr("运行目录保留数"), self.keep_spin
        )
        return page

    def _build_about_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        labels = (
            (lambda: f"frame2x-app {__version__}"),
            lambda: self.tr("设置文件：{}").format(self.store.path),
            lambda: self.tr("当前工作区：{}").format(self.current_workspace),
        )
        for render in labels:
            label = QLabel("")
            self._translations.bind(label.setText, render)
            label.setWordWrap(True)
            layout.addWidget(label)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ helpers
    def _path_row(
        self,
        edit: QLineEdit,
        *,
        directory: bool,
        caption: Callable[[], str],
    ) -> QWidget:
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        browse = QPushButton()
        self._translations.bind(browse.setText, lambda: self.tr("浏览…"))
        browse.clicked.connect(
            lambda: self._browse(edit, directory=directory, caption=caption())
        )
        layout.addWidget(edit, 1)
        layout.addWidget(browse)
        return container

    def _browse(self, edit: QLineEdit, *, directory: bool, caption: str) -> None:
        if directory:
            chosen = QFileDialog.getExistingDirectory(self, caption, edit.text())
        else:
            chosen, _filter = QFileDialog.getOpenFileName(self, caption, edit.text())
        if chosen:
            edit.setText(chosen)

    def _refresh_status(self) -> None:
        for key in self.tool_items:
            self._refresh_tool_status(key)

    def _refresh_tool_status(self, key: str) -> None:
        item = self.tool_items.get(key)
        status = self.tool_status_labels.get(key)
        edit = self.tool_edits.get(key)
        if item is None or status is None or edit is None:
            return

        current = self.collect()
        report = tools.inspect_tool(key, current, self.store.path.parent)
        explicit = bool(edit.text().strip())
        details: list[str] = []
        if report.error:
            details.append(report.error)
        if report.path is not None and report.source != "settings":
            details.append(
                f"{self._source_label(report.source)}：{report.path}"
            )

        model_edit = self.model_edits.get(key)
        if model_edit is not None:
            explicit = explicit or bool(model_edit.text().strip())
            if report.models:
                details.append(
                    self.tr("模型目录：{} 个").format(len(report.models))
                )

        if report.ok:
            state = self.tr("正常")
        elif explicit:
            state = self.tr("需检查")
        else:
            state = self.tr("缺少")

        detail = "\n".join(details)
        item.setText(1, state)
        status_width = self.tool_tree.fontMetrics().horizontalAdvance(state) + 16
        item.setToolTip(1, state if status_width > self.tool_tree.columnWidth(1) else "")
        status.setText(detail)
        status.setProperty("state", "error" if report.error else "")
        status.style().unpolish(status)
        status.style().polish(status)
        status.setVisible(bool(detail))

        if key == "ffmpeg":
            self._refresh_hardware_status()
        elif key == "anime4kcpp":
            self._refresh_anime4kcpp_status()
        elif key in _VULKAN_TOOLS:
            self._refresh_vulkan_status()

    def _current_ffmpeg(self) -> tuple[Settings, Path | None]:
        current = self.collect()
        report = tools.inspect_tool("ffmpeg", current, self.store.path.parent)
        return current, report.path

    def _hardware_snapshot_for_current(
        self, settings: Settings, ffmpeg: Path
    ) -> tools.HardwareCapabilities | None:
        if (
            self._hardware_result is not None
            and self._hardware_result.ffmpeg_path == ffmpeg
        ):
            return self._hardware_result
        snapshot = tools.hardware_capabilities()
        if snapshot.ffmpeg_path == ffmpeg:
            return snapshot
        return tools.load_hardware_capabilities_for(
            settings, self.store.path.parent
        )

    def _refresh_hardware_status(self) -> None:
        if not hasattr(self, "hardware_status_label"):
            return
        if self._hardware_probe_running:
            self.hardware_status_label.setText(
                self.tr("正在探测 FFmpeg 编码器…")
            )
            self.hardware_probe_button.setEnabled(False)
            return

        settings, ffmpeg = self._current_ffmpeg()
        if (
            self._hardware_probe_path is not None
            and self._hardware_probe_path != ffmpeg
        ):
            self._hardware_error = ""
        self.hardware_probe_button.setEnabled(ffmpeg is not None)
        if ffmpeg is None:
            self.hardware_status_label.setText(
                self.tr("未找到 FFmpeg，无法探测编码器。")
            )
            return
        if self._hardware_error and self._hardware_probe_path == ffmpeg:
            self.hardware_status_label.setText(
                self.tr("探测失败：{}").format(self._hardware_error)
            )
            return

        capabilities = self._hardware_snapshot_for_current(settings, ffmpeg)
        if capabilities is None:
            self.hardware_status_label.setText(
                self.tr(
                    "尚未探测；点击「重新探测」检查当前 FFmpeg 的编码能力。"
                )
            )
            return

        if (
            capabilities.software_video_encoders is None
            or capabilities.audio_encoders is None
        ):
            details = [
                self.tr(
                    "未能读取 FFmpeg 编码器列表；节点仍保留已知软件编码器选项"
                )
            ]
        else:
            unavailable = self.tr("无")
            details = [
                self.tr("软件视频编码器：{}").format(
                    ", ".join(sorted(capabilities.software_video_encoders))
                    or unavailable
                ),
                self.tr("音频编码器：{}").format(
                    ", ".join(sorted(capabilities.audio_encoders)) or unavailable
                ),
            ]
            if capabilities.encoders:
                details.append(self.tr("硬件编码器："))
                details.extend(
                    f"{encoder}: {', '.join(sorted(formats))}"
                    for encoder, formats in sorted(
                        capabilities.encoders.items()
                    )
                    if formats
                )
            else:
                details.append(self.tr("未检测到可用的硬件编码器"))
        result_text = "\n".join(details)
        source = self.tr("已缓存") if capabilities.from_cache else self.tr("已探测")
        if capabilities.probed_at:
            timestamp = format_timestamp(capabilities.probed_at, "yyyy-MM-dd HH:mm")
            if timestamp:
                source += f"（{timestamp}）"
        self.hardware_status_label.setText(f"{source}\n{result_text}")

    def _start_hardware_probe(self) -> None:
        if self._hardware_probe_running:
            return
        settings, ffmpeg = self._current_ffmpeg()
        if ffmpeg is None:
            self._refresh_hardware_status()
            return
        base = self.store.path.parent
        self._hardware_probe_running = True
        self._hardware_probe_path = ffmpeg
        self._hardware_error = ""
        self._hardware_result = None
        self._refresh_hardware_status()
        bridge = self._hardware_bridge

        def work() -> None:
            try:
                capabilities = tools.probe_hardware_capabilities_for(settings, base)
            except (OSError, RuntimeError) as exc:
                try:
                    bridge.failed.emit(str(exc) or type(exc).__name__)
                except RuntimeError:
                    pass
                return
            try:
                bridge.finished.emit(capabilities)
            except RuntimeError:
                pass

        threading.Thread(
            target=work,
            name="frame2x-settings-hardware-probe",
            daemon=True,
        ).start()

    def _on_hardware_probe_finished(self, capabilities) -> None:
        self._hardware_probe_running = False
        self._hardware_result = capabilities
        self._hardware_error = ""
        self._refresh_hardware_status()

    def _on_hardware_probe_failed(self, message: str) -> None:
        self._hardware_probe_running = False
        self._hardware_error = message
        self._refresh_hardware_status()

    def _current_anime4kcpp(self) -> tuple[Settings, Path | None]:
        current = self.collect()
        report = tools.inspect_tool("anime4kcpp", current, self.store.path.parent)
        return current, report.path

    def _anime4kcpp_snapshot_for_current(
        self, settings: Settings, binary: Path
    ) -> anime4kcpp.Anime4KCPPCapabilities | None:
        if self._anime4kcpp_result is not None and self._anime4kcpp_result.binary_path == binary:
            return self._anime4kcpp_result
        snapshot = anime4kcpp.capabilities()
        if snapshot is not None and snapshot.binary_path == binary:
            return snapshot
        return anime4kcpp.load_capabilities_for(settings, self.store.path.parent)

    def _refresh_anime4kcpp_status(self) -> None:
        if not hasattr(self, "anime4kcpp_status_label"):
            return
        if self._anime4kcpp_probe_running:
            self.anime4kcpp_status_label.setText(
                self.tr("正在探测 Anime4KCPP 后端与设备…")
            )
            self.anime4kcpp_probe_button.setEnabled(False)
            return

        settings, binary = self._current_anime4kcpp()
        if self._anime4kcpp_probe_path is not None and self._anime4kcpp_probe_path != binary:
            self._anime4kcpp_error = ""
        self.anime4kcpp_probe_button.setEnabled(binary is not None)
        if binary is None:
            self.anime4kcpp_status_label.setText(
                self.tr("未找到 Anime4KCPP，无法探测后端与设备。")
            )
            return
        if self._anime4kcpp_error and self._anime4kcpp_probe_path == binary:
            self.anime4kcpp_status_label.setText(
                self.tr("探测失败：{}").format(self._anime4kcpp_error)
            )
            return

        capabilities = self._anime4kcpp_snapshot_for_current(settings, binary)
        if capabilities is None:
            self.anime4kcpp_status_label.setText(
                self.tr(
                    "尚未探测；点击「重新探测」检查当前 Anime4KCPP 的后端与设备。"
                )
            )
            return

        source = self.tr("已缓存") if capabilities.from_cache else self.tr("已探测")
        if capabilities.probed_at:
            timestamp = format_timestamp(capabilities.probed_at, "yyyy-MM-dd HH:mm")
            if timestamp:
                source += f"（{timestamp}）"
        details: list[str] = []
        if capabilities.version:
            details.append(self.tr("版本：{}").format(capabilities.version))
        backend_names = {"cpu": "CPU", "opencl": "OpenCL", "cuda": "CUDA"}
        backends = [
            backend_names[name]
            for name in capabilities.available_backends()
            if name in backend_names
        ]
        details.append(self.tr("可用后端：{}").format(", ".join(backends)))
        for backend in ("opencl", "cuda"):
            for device in capabilities.devices_for(backend):
                description = device.description or f"GPU {device.index}"
                details.append(f"{backend_names[backend]} {device.index}: {description}")
        details.append(self.tr("内置模型：{} 个").format(len(capabilities.models)))
        self.anime4kcpp_status_label.setText(f"{source}\n" + "\n".join(details))

    def _start_anime4kcpp_probe(self) -> None:
        if self._anime4kcpp_probe_running:
            return
        settings, binary = self._current_anime4kcpp()
        if binary is None:
            self._refresh_anime4kcpp_status()
            return
        base = self.store.path.parent
        self._anime4kcpp_probe_running = True
        self._anime4kcpp_probe_path = binary
        self._anime4kcpp_error = ""
        self._anime4kcpp_result = None
        self._refresh_anime4kcpp_status()
        bridge = self._anime4kcpp_bridge

        def work() -> None:
            try:
                capabilities = anime4kcpp.probe_capabilities_for(settings, base)
            except (OSError, RuntimeError) as exc:
                try:
                    bridge.failed.emit(str(exc) or type(exc).__name__)
                except RuntimeError:
                    pass
                return
            try:
                bridge.finished.emit(capabilities)
            except RuntimeError:
                pass

        threading.Thread(
            target=work,
            name="frame2x-settings-anime4kcpp-probe",
            daemon=True,
        ).start()

    def _on_anime4kcpp_probe_finished(self, capabilities) -> None:
        self._anime4kcpp_probe_running = False
        self._anime4kcpp_result = capabilities
        self._anime4kcpp_error = ""
        self._refresh_anime4kcpp_status()

    def _on_anime4kcpp_probe_failed(self, message: str) -> None:
        self._anime4kcpp_probe_running = False
        self._anime4kcpp_error = message
        self._refresh_anime4kcpp_status()

    def _set_vulkan_status(self, text: str, *, enabled: bool = True) -> None:
        for label in self.vulkan_status_labels.values():
            label.setText(text)
        for button in self.vulkan_probe_buttons.values():
            button.setEnabled(enabled)

    def _refresh_vulkan_status(self) -> None:
        if not self.vulkan_status_labels:
            return
        if self._vulkan_probe_running:
            self._set_vulkan_status(
                self.tr("正在探测 Vulkan 设备…"), enabled=False
            )
            return
        if self._vulkan_error:
            self._set_vulkan_status(
                self.tr("探测失败：{}").format(self._vulkan_error)
            )
            return

        snapshot = self._vulkan_result
        if snapshot is None:
            snapshot = vulkan.capabilities()
        if snapshot is None:
            self._set_vulkan_status(
                self.tr("尚未探测；点击「重新探测」检查 Vulkan 设备。")
            )
            return
        if snapshot.disabled:
            self._set_vulkan_status(
                self.tr("Vulkan 探测已被禁用"), enabled=False
            )
            return
        if snapshot.error:
            self._set_vulkan_status(
                self.tr("探测失败：{}").format(snapshot.error)
            )
            return

        source = self.tr("已缓存") if snapshot.from_cache else self.tr("已探测")
        if snapshot.probed_at:
            timestamp = format_timestamp(snapshot.probed_at, "yyyy-MM-dd HH:mm")
            if timestamp:
                source += f"（{timestamp}）"
        if not snapshot.devices:
            missing = self.tr("未检测到 Vulkan 设备")
            self._set_vulkan_status(f"{source}\n{missing}")
            return

        kind_labels = {
            0: self.tr("其他"),
            1: self.tr("核显"),
            2: self.tr("独显"),
            3: self.tr("虚拟"),
            4: self.tr("软件渲染"),
        }
        lines: list[str] = []
        has_software = False
        for device in snapshot.devices:
            metadata = [kind_labels.get(device.kind, self.tr("其他"))]
            if device.memory_mb > 0:
                metadata.append(f"{device.memory_mb} MB")
            lines.append(f"{device.describe()} ({', '.join(metadata)})")
            has_software = has_software or device.kind == 4
        if has_software:
            lines.append(
                self.tr("软件渲染设备不会出现在节点的设备选项中。")
            )
        self._set_vulkan_status(f"{source}\n" + "\n".join(lines))

    def _start_vulkan_probe(self) -> None:
        if self._vulkan_probe_running:
            return
        self._vulkan_probe_running = True
        self._vulkan_error = ""
        self._vulkan_result = None
        self._refresh_vulkan_status()
        bridge = self._vulkan_bridge

        def work() -> None:
            try:
                capabilities = vulkan.probe_capabilities(force=True)
            except (OSError, RuntimeError) as exc:
                try:
                    bridge.failed.emit(str(exc) or type(exc).__name__)
                except RuntimeError:
                    pass
                return
            try:
                bridge.finished.emit(capabilities)
            except RuntimeError:
                pass

        threading.Thread(
            target=work,
            name="frame2x-settings-vulkan-probe",
            daemon=True,
        ).start()

    def _on_vulkan_probe_finished(self, capabilities) -> None:
        self._vulkan_probe_running = False
        self._vulkan_result = capabilities
        self._vulkan_error = ""
        self.vulkan_probed = True
        self._refresh_vulkan_status()

    def _on_vulkan_probe_failed(self, message: str) -> None:
        self._vulkan_probe_running = False
        self._vulkan_error = message
        self._refresh_vulkan_status()

    def _source_label(self, source: str) -> str:
        return {
            "env": self.tr("环境变量"),
            "ffmpeg-sibling": self.tr("FFmpeg 同目录"),
            "env-tools": self.tr("自动发现"),
            "settings-tools": self.tr("自动发现"),
            "app-tools": self.tr("自动发现"),
            "user-tools": self.tr("自动发现"),
            "cwd-tools": self.tr("自动发现"),
            "path": "PATH",
        }.get(source, self.tr("自动发现"))

    # ------------------------------------------------------------------ save
    def collect(self) -> Settings:
        return Settings(
            workspace=self.workspace_edit.text().strip() or None,
            tool_root=self.tool_root_edit.text().strip(),
            tools=ToolSettings(
                **{key: edit.text().strip() for key, edit in self.tool_edits.items()}
            ),
            models=ModelSettings(
                **{
                    key: edit.text().strip()
                    for key, edit in self.model_edits.items()
                }
            ),
            runtime=RuntimeSettings(
                cpu_workers=self.cpu_spin.value(),
                cache_max_bytes=self.cache_spin.value() * 1024**2,
                history_max_runs=self.history_spin.value(),
                keep_runs=self.keep_spin.value(),
            ),
            ui=UiSettings(
                language=self.language_combo.currentData() or "system",
                theme=self._original.ui.theme,
                snap_to_nodes=self._original.ui.snap_to_nodes,
            ),
            performance=self._original.performance,
        )

    def _store(self) -> bool:
        settings = self.collect()
        try:
            prepared = self._language_controller.prepare(settings.ui.language)
        except TranslationResourceError as exc:
            QMessageBox.warning(
                self,
                self.tr("无法切换语言"),
                self.tr("无法加载语言资源：{}").format(exc.locale),
            )
            return False
        try:
            self.store.save(settings)
        except OSError as exc:
            QMessageBox.critical(self, self.tr("保存设置失败"), str(exc))
            return False
        self._language_controller.commit(prepared)
        self.settings = settings
        self.saved = True
        return True

    def _save(self) -> None:
        if self._store():
            self.accept()

    def _apply(self) -> None:
        self._store()
