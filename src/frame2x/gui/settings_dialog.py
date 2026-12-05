"""User settings editor for tools, workspace and runtime limits."""

from __future__ import annotations

from pathlib import Path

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
    ModelSettings,
    RuntimeSettings,
    Settings,
    SettingsStore,
    ToolSettings,
    UiSettings,
)
from .translations import LANGUAGES


def _devices_text(devices: list[int]) -> str:
    return ", ".join(str(device) for device in devices)


def _parse_devices(text: str) -> list[int]:
    result: list[int] = []
    for chunk in text.replace("，", ",").split(","):
        for part in chunk.split():
            try:
                device = int(part)
            except ValueError:
                continue
            if device not in result:
                result.append(device)
    return result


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
        cancel = QPushButton(self.tr("取消"))
        cancel.clicked.connect(self.reject)
        save = QPushButton(self.tr("保存"))
        save.setDefault(True)
        save.clicked.connect(self._save)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        layout.addLayout(buttons)

        self._refresh_status()

    # ------------------------------------------------------------------ tabs
    def _build_general_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self.workspace_edit = QLineEdit(self._original.workspace or "")
        self.workspace_edit.setPlaceholderText(str(self.current_workspace))
        form.addRow(
            self.tr("工作区"),
            self._path_row(
                self.workspace_edit,
                directory=True,
                caption=self.tr("选择工作区"),
            ),
        )

        self.language_combo = QComboBox()
        for code, label in LANGUAGES.items():
            if code == "system":
                label = self.tr("跟随系统")
            self.language_combo.addItem(label, code)
        index = self.language_combo.findData(self._original.ui.language)
        self.language_combo.setCurrentIndex(max(0, index))
        form.addRow(self.tr("界面语言"), self.language_combo)

        note = QLabel(
            self.tr(
                "留空使用平台默认目录。工作区、界面语言更改会在下次启动时生效；"
                "旧工作区的运行目录不会被自动迁移。"
            )
        )
        note.setWordWrap(True)
        note.setObjectName("hintLabel")
        form.addRow("", note)

        form.addRow(self.tr("设置文件"), QLabel(str(self.store.path)))
        return page

    def _build_tools_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()

        self.tool_root_edit = QLineEdit(self._original.tool_root)
        form.addRow(
            self.tr("工具根目录"),
            self._path_row(
                self.tool_root_edit,
                directory=True,
                caption=self.tr("选择工具根目录"),
            ),
        )

        self.ffmpeg_edit = QLineEdit(self._original.tools.ffmpeg)
        form.addRow(
            "FFmpeg",
            self._path_row(
                self.ffmpeg_edit, directory=False, caption=self.tr("选择 FFmpeg")
            ),
        )
        self.ffprobe_edit = QLineEdit(self._original.tools.ffprobe)
        form.addRow(
            "FFprobe",
            self._path_row(
                self.ffprobe_edit, directory=False, caption=self.tr("选择 FFprobe")
            ),
        )
        self.rife_edit = QLineEdit(self._original.tools.rife)
        form.addRow(
            "RIFE",
            self._path_row(
                self.rife_edit, directory=False, caption=self.tr("选择 RIFE")
            ),
        )
        self.realcugan_edit = QLineEdit(self._original.tools.realcugan)
        form.addRow(
            "Real-CUGAN",
            self._path_row(
                self.realcugan_edit,
                directory=False,
                caption=self.tr("选择 Real-CUGAN"),
            ),
        )
        self.rife_models_edit = QLineEdit(self._original.models.rife)
        form.addRow(
            self.tr("RIFE 模型目录"),
            self._path_row(
                self.rife_models_edit,
                directory=True,
                caption=self.tr("选择 RIFE 模型目录"),
            ),
        )
        self.realcugan_models_edit = QLineEdit(self._original.models.realcugan)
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

        note = QLabel(
            self.tr(
                "留空表示自动搜索：环境变量、设置路径、工具根目录、"
                "应用/用户数据/当前目录下的 tools/，最后是 PATH。"
                "工具和模型不随应用分发。"
            )
        )
        note.setWordWrap(True)
        note.setObjectName("hintLabel")
        layout.addWidget(note)
        layout.addStretch(1)

        for edit in (
            self.tool_root_edit,
            self.ffmpeg_edit,
            self.ffprobe_edit,
            self.rife_edit,
            self.realcugan_edit,
            self.rife_models_edit,
            self.realcugan_models_edit,
        ):
            edit.textChanged.connect(self._refresh_status)
        return page

    def _build_runtime_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)

        self.cpu_spin = QSpinBox()
        self.cpu_spin.setRange(1, 64)
        self.cpu_spin.setValue(max(1, self._original.runtime.cpu_workers))
        form.addRow(self.tr("CPU 线程"), self.cpu_spin)

        self.gpu_edit = QLineEdit(_devices_text(self._original.runtime.gpu_devices))
        self.gpu_edit.setPlaceholderText(self.tr("留空自动；例如 0, 1"))
        form.addRow(self.tr("GPU 设备"), self.gpu_edit)

        self.cache_spin = QSpinBox()
        self.cache_spin.setRange(0, 1_048_576)
        self.cache_spin.setSuffix(" MiB")
        self.cache_spin.setValue(max(0, self._original.runtime.cache_max_bytes // (1024**2)))
        form.addRow(self.tr("缓存上限"), self.cache_spin)

        self.history_spin = QSpinBox()
        self.history_spin.setRange(0, 100_000)
        self.history_spin.setValue(max(0, self._original.runtime.history_max_runs))
        form.addRow(self.tr("历史保留次数"), self.history_spin)

        self.keep_spin = QSpinBox()
        self.keep_spin.setRange(0, 10_000)
        self.keep_spin.setValue(max(0, self._original.runtime.keep_runs))
        form.addRow(self.tr("运行目录保留数"), self.keep_spin)

        self.failure_spin = QSpinBox()
        self.failure_spin.setRange(1, 1_000_000)
        self.failure_spin.setValue(max(1, self._original.runtime.failure_max_entries))
        form.addRow(self.tr("失败标记上限"), self.failure_spin)

        note = QLabel(
            self.tr(
                "缓存上限 0 表示关闭自动淘汰；历史保留 0 表示不按次数清理。"
                "CPU 线程立即生效；GPU 设备等待 M2.3 多 GPU 调度。"
            )
        )
        note.setWordWrap(True)
        note.setObjectName("hintLabel")
        form.addRow("", note)
        return page

    def _build_about_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        for text in (
            f"frame2x-app {__version__}",
            self.tr("设置文件：{}").format(self.store.path),
            self.tr("当前工作区：{}").format(self.current_workspace),
            "",
            self.tr("外部工具与模型需单独安装，不随应用分发。"),
            self.tr("命令行可用 frame2x-run --check-env 检查解析结果。"),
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
        auto = self.tr("自动搜索")
        found = self.tr("已找到")
        missing = self.tr("未找到")
        candidates = self.tr("个候选目录")
        no_model = self.tr("未找到 .param 模型")
        for label, edit in (
            ("FFmpeg", self.ffmpeg_edit),
            ("FFprobe", self.ffprobe_edit),
            ("RIFE", self.rife_edit),
            ("Real-CUGAN", self.realcugan_edit),
        ):
            text = edit.text().strip()
            if not text:
                lines.append(f"{label}: {auto}")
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
                lines.append(f"{label}: {auto}")
                continue
            path = Path(text).expanduser()
            count = self._model_count(path)
            if count:
                lines.append(f"{label}: {count} {candidates}")
            else:
                lines.append(f"{label}: {no_model}")
        self.status_label.setText(self.tr("；").join(lines))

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
            ),
            models=ModelSettings(
                rife=self.rife_models_edit.text().strip(),
                realcugan=self.realcugan_models_edit.text().strip(),
            ),
            runtime=RuntimeSettings(
                cpu_workers=self.cpu_spin.value(),
                gpu_devices=_parse_devices(self.gpu_edit.text()),
                cache_max_bytes=self.cache_spin.value() * 1024**2,
                history_max_runs=self.history_spin.value(),
                keep_runs=self.keep_spin.value(),
                failure_max_entries=self.failure_spin.value(),
            ),
            ui=UiSettings(
                language=self.language_combo.currentData() or "system",
                theme=self._original.ui.theme,
            ),
            performance=self._original.performance,
        )

    def _save(self) -> None:
        settings = self.collect()
        try:
            self.store.save(settings)
        except OSError as exc:
            QMessageBox.critical(self, self.tr("保存设置失败"), str(exc))
            return
        self.settings = settings
        self.saved = True
        self.accept()
