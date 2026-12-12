"""User settings editor for tools, workspace and runtime limits."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QValidator
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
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
from ..paths import default_workspace_root
from .translations import LANGUAGES


class DefaultSpinBox(QSpinBox):
    """Spin box that shows a placeholder while its value is the default."""

    def __init__(self, default, minimum, maximum, placeholder, parent=None):
        super().__init__(parent)
        self._default = default
        self.setRange(minimum, maximum)
        self.lineEdit().setPlaceholderText(placeholder)
        self.setValue(default)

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
        self.store = store
        self.settings = settings
        self._original = settings
        self.current_workspace = current_workspace
        self.saved = False

        self.setWindowTitle(self.tr("设置"))
        self.resize(780, 620)

        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs, 1)

        tabs.addTab(self._build_general_tab(), self.tr("常规"))
        tabs.addTab(self._build_tools_tab(), self.tr("工具"))
        tabs.addTab(self._build_runtime_tab(), self.tr("运行"))
        tabs.addTab(self._build_about_tab(), self.tr("关于"))

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.ok_button = QPushButton(self.tr("确定"))
        self.ok_button.setDefault(True)
        self.ok_button.clicked.connect(self._save)
        self.cancel_button = QPushButton(self.tr("取消"))
        self.cancel_button.clicked.connect(self.reject)
        self.apply_button = QPushButton(self.tr("应用"))
        self.apply_button.clicked.connect(self._apply)
        buttons.addWidget(self.ok_button)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.apply_button)
        layout.addLayout(buttons)

        self._refresh_status()

    # ------------------------------------------------------------------ tabs
    def _build_general_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setVerticalSpacing(10)
        self.workspace_edit = QLineEdit(self._original.workspace or "")
        self.workspace_edit.setPlaceholderText(str(default_workspace_root()))
        self.workspace_note = QLabel(
            self.tr("*重启后生效；旧工作区文件不会被自动迁移")
        )
        self.workspace_note.setObjectName("hintLabel")
        form.addRow(
            self.tr("工作区"),
            self._setting_block(
                self._path_row(
                    self.workspace_edit,
                    directory=True,
                    caption=self.tr("选择工作区"),
                ),
                self.workspace_note,
            ),
        )

        self.language_combo = QComboBox()
        for code, label in LANGUAGES.items():
            if code == "system":
                label = self.tr("跟随系统")
            self.language_combo.addItem(label, code)
        index = self.language_combo.findData(self._original.ui.language)
        self.language_combo.setCurrentIndex(max(0, index))
        self.language_note = QLabel(self.tr("*重启后生效"))
        self.language_note.setObjectName("hintLabel")
        form.addRow(
            self.tr("界面语言"),
            self._setting_block(self.language_combo, self.language_note),
        )

        self.workspace_edit.textChanged.connect(self._refresh_general_notes)
        self.language_combo.currentIndexChanged.connect(self._refresh_general_notes)
        self._refresh_general_notes()

        form.addRow(self.tr("设置文件"), QLabel(str(self.store.path)))
        return page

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
        language = self.language_combo.currentData() or "system"
        self.language_note.setVisible(language != self._original.ui.language)

    def _build_tools_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()

        self.tool_root_edit = QLineEdit(self._original.tool_root)
        self.tool_root_edit.setPlaceholderText(self.tr("可选的额外搜索目录"))
        form.addRow(
            self.tr("工具根目录"),
            self._path_row(
                self.tool_root_edit,
                directory=True,
                caption=self.tr("选择工具根目录"),
            ),
        )

        self.ffmpeg_edit = QLineEdit(self._original.tools.ffmpeg)
        self.ffmpeg_edit.setPlaceholderText(self.tr("自动搜索"))
        form.addRow(
            "FFmpeg",
            self._path_row(
                self.ffmpeg_edit, directory=False, caption=self.tr("选择 FFmpeg")
            ),
        )
        self.ffprobe_edit = QLineEdit(self._original.tools.ffprobe)
        self.ffprobe_edit.setPlaceholderText(self.tr("自动搜索"))
        form.addRow(
            "FFprobe",
            self._path_row(
                self.ffprobe_edit, directory=False, caption=self.tr("选择 FFprobe")
            ),
        )
        self.rife_edit = QLineEdit(self._original.tools.rife)
        self.rife_edit.setPlaceholderText(self.tr("自动搜索"))
        form.addRow(
            "RIFE",
            self._path_row(
                self.rife_edit, directory=False, caption=self.tr("选择 RIFE")
            ),
        )
        self.realcugan_edit = QLineEdit(self._original.tools.realcugan)
        self.realcugan_edit.setPlaceholderText(self.tr("自动搜索"))
        form.addRow(
            "Real-CUGAN",
            self._path_row(
                self.realcugan_edit,
                directory=False,
                caption=self.tr("选择 Real-CUGAN"),
            ),
        )
        tool_rows = (
            ("realesrgan", "Real-ESRGAN"),
            ("realsr", "RealSR"),
            ("srmd", "SRMD"),
            ("waifu2x", "waifu2x"),
            ("cain", "CAIN"),
            ("dain", "DAIN"),
            ("ifrnet", "IFRNet"),
        )
        self.extra_tool_edits: dict[str, QLineEdit] = {}
        for key, label in tool_rows:
            edit = QLineEdit(getattr(self._original.tools, key))
            edit.setPlaceholderText(self.tr("自动搜索"))
            self.extra_tool_edits[key] = edit
            form.addRow(
                label,
                self._path_row(
                    edit,
                    directory=False,
                    caption=self.tr("选择 {}").format(label),
                ),
            )
        self.rife_models_edit = QLineEdit(self._original.models.rife)
        self.rife_models_edit.setPlaceholderText(self.tr("自动搜索"))
        form.addRow(
            self.tr("RIFE 模型目录"),
            self._path_row(
                self.rife_models_edit,
                directory=True,
                caption=self.tr("选择 RIFE 模型目录"),
            ),
        )
        self.realcugan_models_edit = QLineEdit(self._original.models.realcugan)
        self.realcugan_models_edit.setPlaceholderText(self.tr("自动搜索"))
        form.addRow(
            self.tr("Real-CUGAN 模型目录"),
            self._path_row(
                self.realcugan_models_edit,
                directory=True,
                caption=self.tr("选择 Real-CUGAN 模型目录"),
            ),
        )
        layout.addLayout(form)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setObjectName("hintLabel")
        layout.addWidget(self.status_label)

        layout.addStretch(1)

        for edit in (
            self.tool_root_edit,
            self.ffmpeg_edit,
            self.ffprobe_edit,
            self.rife_edit,
            self.realcugan_edit,
            self.rife_models_edit,
            self.realcugan_models_edit,
            *self.extra_tool_edits.values(),
        ):
            edit.textChanged.connect(self._refresh_status)
        return page

    def _build_runtime_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)

        self.cpu_spin = DefaultSpinBox(
            DEFAULT_CPU_WORKERS,
            1,
            64,
            self.tr("默认 {}").format(DEFAULT_CPU_WORKERS),
        )
        self.cpu_spin.setValue(max(1, self._original.runtime.cpu_workers))
        form.addRow(self.tr("并发节点数"), self.cpu_spin)

        cache_default = DEFAULT_CACHE_LIMIT_BYTES // (1024**2)
        self.cache_spin = DefaultSpinBox(
            cache_default,
            0,
            1_048_576,
            self.tr("默认 {}（0 不淘汰）").format(cache_default),
        )
        self.cache_spin.setValue(
            max(0, self._original.runtime.cache_max_bytes // (1024**2))
        )
        cache_row = QWidget()
        cache_layout = QHBoxLayout(cache_row)
        cache_layout.setContentsMargins(0, 0, 0, 0)
        cache_layout.addWidget(self.cache_spin, 1)
        cache_layout.addWidget(QLabel("MiB"))
        form.addRow(self.tr("缓存上限"), cache_row)

        self.history_spin = DefaultSpinBox(
            DEFAULT_MAX_RUNS,
            0,
            100_000,
            self.tr("默认 {}（0 保留全部）").format(DEFAULT_MAX_RUNS),
        )
        self.history_spin.setValue(
            max(0, self._original.runtime.history_max_runs)
        )
        form.addRow(self.tr("历史保留次数"), self.history_spin)

        self.keep_spin = DefaultSpinBox(
            DEFAULT_KEEP_RUNS,
            0,
            10_000,
            self.tr("默认 {}（0 不保留）").format(DEFAULT_KEEP_RUNS),
        )
        self.keep_spin.setValue(max(0, self._original.runtime.keep_runs))
        form.addRow(self.tr("运行目录保留数"), self.keep_spin)
        return page

    def _build_about_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        for text in (
            f"frame2x-app {__version__}",
            self.tr("设置文件：{}").format(self.store.path),
            self.tr("当前工作区：{}").format(self.current_workspace),
        ):
            label = QLabel(text)
            label.setWordWrap(True)
            layout.addWidget(label)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ helpers
    def _path_row(self, edit: QLineEdit, *, directory: bool, caption: str) -> QWidget:
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        browse = QPushButton(self.tr("浏览…"))
        browse.clicked.connect(
            lambda: self._browse(edit, directory=directory, caption=caption)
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
        if not hasattr(self, "status_label"):
            return
        lines: list[str] = []
        found = self.tr("已找到")
        missing = self.tr("未找到")
        candidates = self.tr("个候选目录")
        no_model = self.tr("未找到 .param 模型")
        for label, edit in (
            ("FFmpeg", self.ffmpeg_edit),
            ("FFprobe", self.ffprobe_edit),
            ("RIFE", self.rife_edit),
            ("Real-CUGAN", self.realcugan_edit),
            *(
                (label, self.extra_tool_edits[key])
                for key, label in (
                    ("realesrgan", "Real-ESRGAN"),
                    ("realsr", "RealSR"),
                    ("srmd", "SRMD"),
                    ("waifu2x", "waifu2x"),
                    ("cain", "CAIN"),
                    ("dain", "DAIN"),
                    ("ifrnet", "IFRNet"),
                )
            ),
        ):
            text = edit.text().strip()
            if not text:
                continue
            path = Path(text).expanduser()
            if path.is_file():
                lines.append(f"{label}: {found} {path}")
            else:
                lines.append(f"{label}: {missing} {path}")
        for label, edit in (
            (self.tr("RIFE 模型"), self.rife_models_edit),
            (self.tr("Real-CUGAN 模型"), self.realcugan_models_edit),
        ):
            text = edit.text().strip()
            if not text:
                continue
            path = Path(text).expanduser()
            count = self._model_count(path)
            if count:
                lines.append(f"{label}: {count} {candidates}")
            else:
                lines.append(f"{label}: {no_model}")
        self.status_label.setText(self.tr("；").join(lines))
        self.status_label.setVisible(bool(lines))

    @staticmethod
    def _model_count(path: Path) -> int:
        try:
            if not path.is_dir():
                return 0
            if any(path.glob("*.param")):
                return 1
            return sum(
                1
                for child in path.iterdir()
                if child.is_dir() and any(child.glob("*.param"))
            )
        except OSError:
            return 0

    # ------------------------------------------------------------------ save
    def collect(self) -> Settings:
        return Settings(
            workspace=self.workspace_edit.text().strip() or None,
            tool_root=self.tool_root_edit.text().strip(),
            tools=ToolSettings(
                ffmpeg=self.ffmpeg_edit.text().strip(),
                ffprobe=self.ffprobe_edit.text().strip(),
                rife=self.rife_edit.text().strip(),
                realcugan=self.realcugan_edit.text().strip(),
                realesrgan=self.extra_tool_edits["realesrgan"].text().strip(),
                realsr=self.extra_tool_edits["realsr"].text().strip(),
                srmd=self.extra_tool_edits["srmd"].text().strip(),
                waifu2x=self.extra_tool_edits["waifu2x"].text().strip(),
                cain=self.extra_tool_edits["cain"].text().strip(),
                dain=self.extra_tool_edits["dain"].text().strip(),
                ifrnet=self.extra_tool_edits["ifrnet"].text().strip(),
            ),
            models=ModelSettings(
                rife=self.rife_models_edit.text().strip(),
                realcugan=self.realcugan_models_edit.text().strip(),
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
            self.store.save(settings)
        except OSError as exc:
            QMessageBox.critical(self, self.tr("保存设置失败"), str(exc))
            return False
        self.settings = settings
        self.saved = True
        return True

    def _save(self) -> None:
        if self._store():
            self.accept()

    def _apply(self) -> None:
        self._store()
