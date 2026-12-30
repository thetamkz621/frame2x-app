"""Main application window."""

from __future__ import annotations

import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QDockWidget,
    QFileDialog,
    QInputDialog,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QSizePolicy,
    QStyle,
    QToolBar,
    QToolButton,
)

from .. import __version__, capabilities, tools
from ..capabilities import ProbeKind
from ..core.artifacts import cleanup_old_runs, directory_size, run_cleanup_candidates
from ..core.batch import (
    BatchError,
    BatchHooks,
    BatchPlan,
    BatchReport,
    BatchRunner,
    prepare_batch,
)
from ..core.cache import OutputCache
from ..core.demo import demo_graph
from ..core.failures import migrate_legacy_failures
from ..core.graph import (
    GROUP_INPUT_NODE,
    GROUP_OUTPUT_NODE,
    GraphError,
    WorkflowGraph,
    new_workflow_id,
)
from ..core.groups import (
    expand_workflow,
    load_group_preset,
    save_group_preset,
)
from ..core.history import DELETED, HistoryStore
from ..core.i18n import tr as core_tr
from ..core.logging import LOGGER, log_environment, set_context, set_crash_callback
from ..core.node_search import NodeSearchEntry
from ..core.pseudo import (
    PseudoPinStore,
    pseudo_pin_owners,
    pseudo_snapshot,
)
from ..core.registry import REGISTRY
from ..core.scheduler import NodeState, RunReport, Scheduler, SchedulerHooks
from ..core.session import SessionStore
from ..core.settings import Settings, SettingsError, SettingsStore, workspace_path
from ..paths import default_workspace, ensure_workspace, logs_dir
from . import node_text, theme
from .canvas import NodeCanvas
from .elided_label import ElidedLabel
from .history import HistoryDialog
from .node_search import NodeSearchPopup
from .notices import NoticeStack, Toast
from .preview import PreviewPanel
from .preview_controller import PreviewController
from .probe_runner import ProbeTaskRunner
from .pseudo import PseudoPinManagerDialog, PseudoProvenanceDialog
from .retranslation import TranslationBindings
from .settings_dialog import SettingsDialog
from .translations import language_controller, subscribe_language_changes

APP_TITLE = "frame2x-app"
DEFAULT_WINDOW_SIZE = (1520, 940)
MIN_WINDOW_SIZE = (1024, 700)


def environment_problem_lines(
    report: tools.EnvironmentReport,
    settings_template: str,
    tool_template: str,
) -> list[str]:
    """Return concise run-log lines for only the unavailable environment items."""
    messages: list[str] = []
    if report.settings_error:
        messages.append(settings_template.format(report.settings_error))
    for status in report.tools:
        if not status.ok:
            messages.append(
                tool_template.format(status.label, status.error)
            )
    return messages


class RunBridge(QObject):
    node_state = Signal(str, str, str)
    batch_job_state = Signal(int, str, str)
    batch_progress = Signal(int, int, str)
    node_progress = Signal(str, object)
    node_progress_text = Signal(str, str)
    node_output = Signal(str, object)
    preview_stream = Signal(object)
    log = Signal(str, str, str)
    finished = Signal(object)


class MainWindow(QMainWindow):
    crash_dialog_requested = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self._translations = TranslationBindings()
        self._language_controller = language_controller()
        self._language_subscription = subscribe_language_changes(
            self._language_controller, self, "_retranslate_ui"
        )
        self.registry = REGISTRY
        self.settings_store = SettingsStore()
        self.settings_error = ""
        try:
            self.settings = self.settings_store.load()
        except SettingsError as exc:
            self.settings = Settings()
            self.settings_error = str(exc)
        selected_workspace = workspace_path(self.settings, self.settings_store.path.parent)
        self.workspace = (
            ensure_workspace(selected_workspace)
            if selected_workspace is not None
            else default_workspace()
        )
        set_context(workspace=self.workspace)
        self.session = SessionStore(self.workspace)
        self._stale_session = self.session.read()
        self.session.start()
        self.pin_store = PseudoPinStore(
            self.workspace,
            session_id=self.session.session_id,
        )
        try:
            self._stale_runs = HistoryStore(self.workspace).mark_stale_running()
        except OSError:
            self._stale_runs = 0
        self._current_path: Path | None = None
        self._dirty = False
        self._running = False
        self._scheduler: Scheduler | None = None
        self._batch_runner: BatchRunner | None = None
        self._thread: threading.Thread | None = None
        self._run_started = 0.0
        self._node_total = 0
        self._node_done = 0
        self._node_states: dict[str, str] = {}
        self._last_report: RunReport | None = None
        self._batch_plan: BatchPlan | None = None
        self._node_search_popup: NodeSearchPopup | None = None
        self._dismissed_failures: set[str] = set()
        self._pending_document_action: tuple[str, object] | None = None
        self._screen_connected = False
        self._bound_screen = None

        theme.apply(QApplication.instance())
        self._apply_window_limits(resize=True)

        self.canvas = NodeCanvas(demo_graph(), self.registry, workspace=self.workspace)
        self.setCentralWidget(self.canvas)
        self.notices = NoticeStack(self.canvas)
        self.notices.log_requested.connect(self._show_log)
        self.notices.log_directory_requested.connect(self.open_log_directory)
        self.crash_dialog_requested.connect(self._show_crash)
        self.canvas.graph_changed.connect(self._on_graph_changed)
        self.canvas.clipboard_changed.connect(self._update_edit_actions)
        self.canvas.pseudo_source_requested.connect(self.show_pseudo_source)
        self.canvas.graph_changed.connect(self._sync_pseudo_pins)
        self.canvas.status_message.connect(self._show_hint)
        self.canvas.run_node_requested.connect(self._run_node)
        self.canvas.rerun_node_requested.connect(self._rerun_node)
        self.canvas.retry_branch_requested.connect(self.retry_failed_branch)
        self.canvas.reset_failure_requested.connect(self.reset_failure_state)
        self.canvas.source_selection_changed.connect(lambda _node_id: self._update_preview())
        self.canvas.node_search_requested.connect(self.show_node_search)
        self.canvas.scene().selectionChanged.connect(self._on_selection_changed)
        self.canvas.context_changed.connect(self._on_context_changed)

        self._bridge = RunBridge()
        self._bridge.node_state.connect(self._on_node_state)
        self._bridge.batch_job_state.connect(self._on_batch_job_state)
        self._bridge.batch_progress.connect(self._on_batch_progress)
        self._bridge.node_progress.connect(self._on_node_progress)
        self._bridge.node_progress_text.connect(self._on_node_progress_text)
        self._bridge.node_output.connect(self._on_node_output)
        self._bridge.preview_stream.connect(self._on_preview_stream)
        self._bridge.log.connect(self._on_log)
        self._bridge.finished.connect(self._on_run_finished)
        self._probe_runner = ProbeTaskRunner(self)
        self._probe_runner.finished.connect(self._on_probe_finished)
        self._probe_runner.failed.connect(self._on_probe_failed)
        QTimer.singleShot(250, self._start_startup_probes)
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.dataChanged.connect(self._update_edit_actions)

        self._create_actions()
        self._create_menus()
        self._create_toolbar()
        self._create_log_dock()
        self._create_preview_dock()
        self._create_status_bar()
        set_crash_callback(self._schedule_crash_dialog)
        self._update_title()
        self._refresh_environment(log_problems=True)
        self._update_hint()
        if not self._environment_report.ok:
            self._show_hint(
                self.tr("外部工具、模型或设置未就绪；\n可在「编辑 → 设置…」中检查"), "warning"
            )
        if self._stale_session is not None:
            LOGGER.warning(
                "%s",
                core_tr(
                    "上次未正常退出: pid={} started_at={} workspace={}",
                    self._stale_session.pid,
                    self._stale_session.started_at,
                    self._stale_session.workspace,
                ),
            )
            self._show_hint(
                self.tr("上次未正常退出；详情见日志"),
                "warning",
                timeout=0,
                show_log_directory=True,
            )
        if self._stale_runs:
            LOGGER.warning(
                "%s",
                core_tr("已将 {} 条未完成的执行历史标记为中断", self._stale_runs),
            )
            self._show_hint(self.tr("上次运行记录已标记为中断"), "warning")
        try:
            migrate_legacy_failures(self.workspace)
        except OSError:
            pass
        self._update_failure_actions()
        persisted = OutputCache(self.workspace).failed_count()
        if persisted:
            self._append_log(
                "工作区",
                self.tr(
                    "有 {} 个失败标记；可在「运行 → 清除失败状态」清除"
                ).format(persisted),
            )

    # ----------------------------------------------------------- capabilities
    def _start_startup_probes(self) -> None:
        for kind in (ProbeKind.FFMPEG, ProbeKind.ANIME4KCPP):
            self._start_probe(kind)

    def _start_probe(
        self,
        kind: ProbeKind,
        *,
        force: bool = False,
    ) -> None:
        node_types = capabilities.affected_node_types(kind)
        if not force and capabilities.complete(kind):
            self.canvas.refresh_runtime_choices(node_types)
            return
        if (
            kind is ProbeKind.ANIME4KCPP
            and tools.binary_path("anime4kcpp") is None
        ):
            return
        self._probe_runner.start(kind, force=force)

    def _on_probe_finished(self, kind: ProbeKind, _snapshot) -> None:
        self.canvas.refresh_runtime_choices(
            capabilities.affected_node_types(kind)
        )

    def _on_probe_failed(self, kind: ProbeKind, message: str) -> None:
        LOGGER.warning("%s capability probe failed: %s", kind.value, message)
        self.canvas.refresh_runtime_choices(
            capabilities.affected_node_types(kind)
        )

    # ------------------------------------------------------------------ window
    def _bind_screen(self, screen) -> None:
        if screen is None:
            return
        if screen is not self._bound_screen:
            previous = self._bound_screen
            if previous is not None:
                try:
                    previous.availableGeometryChanged.disconnect(self._on_screen_metrics_changed)
                    previous.logicalDotsPerInchChanged.disconnect(self._on_screen_metrics_changed)
                except (RuntimeError, TypeError):
                    pass
            self._bound_screen = screen
            screen.availableGeometryChanged.connect(self._on_screen_metrics_changed)
            screen.logicalDotsPerInchChanged.connect(self._on_screen_metrics_changed)
        self._apply_window_limits(screen)

    def _on_screen_metrics_changed(self, *_args) -> None:
        self._apply_window_limits(self._bound_screen)

    def _available_window_size(self, screen=None) -> tuple[int, int]:
        """Usable logical size of the screen.

        Qt reports screen geometry in logical pixels, so OS display scaling is
        already folded into these values. An uninitialized screen (0×0) must
        not collapse the minimum size, so fall back to the primary screen and
        finally to the designed default.
        """
        screen = screen or self.screen() or QApplication.primaryScreen()
        if screen is None:
            return DEFAULT_WINDOW_SIZE
        available = screen.availableGeometry()
        if not available.isValid():
            primary = QApplication.primaryScreen()
            available = primary.availableGeometry() if primary is not None else None
        if available is None or not available.isValid():
            return DEFAULT_WINDOW_SIZE
        return (available.width(), available.height())

    def _apply_window_limits(self, screen=None, *, resize: bool = False) -> None:
        limit_w, limit_h = self._available_window_size(screen)
        min_w = min(MIN_WINDOW_SIZE[0], limit_w)
        min_h = min(MIN_WINDOW_SIZE[1], limit_h)
        self.setMinimumSize(min_w, min_h)
        # Keep the native window hint in sync as well; some platforms read it
        # directly when the user drags a window border.
        handle = self.windowHandle()
        if handle is not None:
            handle.setMinimumSize(QSize(min_w, min_h))
        if resize:
            self.resize(
                min(DEFAULT_WINDOW_SIZE[0], limit_w),
                min(DEFAULT_WINDOW_SIZE[1], limit_h),
            )

    # ------------------------------------------------------------------ setup
    def _action(
        self,
        text: Callable[[], str],
        slot,
        shortcut: str | None = None,
        icon=None,
    ) -> QAction:
        action = QAction("", self)
        self._translations.bind(action.setText, text)
        self._translations.bind(action.setToolTip, text)
        if icon is not None:
            action.setIcon(self.style().standardIcon(icon))
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        action.triggered.connect(slot)
        return action

    def _create_actions(self) -> None:
        style = QStyle.StandardPixmap
        self.action_new = self._action(
            lambda: self.tr("新建"),
            lambda: self._request_document_action(
                self.tr("新建"), self.new_workflow
            ),
            "Ctrl+N",
            style.SP_FileIcon,
        )
        self.action_open = self._action(
            lambda: self.tr("打开…"),
            lambda: self._request_document_action(
                self.tr("打开工作流"), self.open_workflow
            ),
            "Ctrl+O",
            style.SP_DialogOpenButton,
        )
        self.action_demo = self._action(
            lambda: self.tr("载入示例工作流"),
            lambda: self._request_document_action(
                self.tr("载入示例工作流"), self.load_demo
            ),
        )
        self.action_save = self._action(lambda: self.tr("保存"), self.save_workflow, "Ctrl+S", style.SP_DialogSaveButton)
        self.action_save_as = self._action(lambda: self.tr("另存为…"), self.save_workflow_as, "Ctrl+Shift+S")
        self.action_quit = self._action(lambda: self.tr("退出"), self.close, "Ctrl+Q")

        self.action_undo = self._action(
            lambda: self._undo_action_text(),
            self.canvas.undo_stack.undo,
        )
        self.action_undo.setShortcut(QKeySequence(QKeySequence.StandardKey.Undo))
        self.action_redo = self._action(
            lambda: self._redo_action_text(),
            self.canvas.undo_stack.redo,
        )
        self.action_redo.setShortcut(QKeySequence(QKeySequence.StandardKey.Redo))
        self.action_copy = self._action(
            lambda: self.tr("复制"), lambda: self.canvas.copy_selection()
        )
        self.action_paste = self._action(
            lambda: self.tr("粘贴"), lambda: self.canvas.paste_clipboard()
        )
        self.action_delete_selected = self._action(
            lambda: self.tr("删除选中"), self.canvas.delete_selected
        )
        self.action_search_nodes = self._action(
            lambda: self.tr("搜索节点…"), lambda: self.show_node_search()
        )
        self.action_search_nodes.setShortcut(QKeySequence("Ctrl+K"))
        self.action_search_nodes.setShortcutContext(
            Qt.ShortcutContext.WidgetShortcut
        )
        self.action_align_left = self._action(
            lambda: self.tr("左对齐"), lambda: self.canvas.align_selected("left")
        )
        self.action_align_hcenter = self._action(
            lambda: self.tr("水平居中"), lambda: self.canvas.align_selected("hcenter")
        )
        self.action_align_right = self._action(
            lambda: self.tr("右对齐"), lambda: self.canvas.align_selected("right")
        )
        self.action_align_top = self._action(
            lambda: self.tr("上对齐"), lambda: self.canvas.align_selected("top")
        )
        self.action_align_vcenter = self._action(
            lambda: self.tr("垂直居中"), lambda: self.canvas.align_selected("vcenter")
        )
        self.action_align_bottom = self._action(
            lambda: self.tr("下对齐"), lambda: self.canvas.align_selected("bottom")
        )
        self.action_distribute_h = self._action(
            lambda: self.tr("水平等距"), lambda: self.canvas.distribute_selected("horizontal")
        )
        self.action_distribute_v = self._action(
            lambda: self.tr("垂直等距"), lambda: self.canvas.distribute_selected("vertical")
        )
        self.action_run = self._action(lambda: self.tr("运行全部"), self.run_all, "F5", style.SP_MediaPlay)
        self.action_run_selected = self._action(
            lambda: self.tr("运行选中节点"), self.run_selected, "Shift+F5"
        )
        self.action_rerun_selected = self._action(
            lambda: self.tr("重跑选中节点（忽略缓存）"), self.rerun_selected, "Ctrl+Shift+F5"
        )
        self.action_run_skip = self._action(
            lambda: self.tr("跳过选中并运行"), self.run_skipping_selected
        )
        self.action_group_create = self._action(
            lambda: self.tr("创建节点组…"), self.create_group, "Ctrl+G"
        )
        self.action_group_ungroup = self._action(
            lambda: self.tr("解散节点组"), self.ungroup_selected
        )
        self.action_group_export = self._action(
            lambda: self.tr("另存为节点组预设…"), self.export_group_preset
        )
        self.action_group_import = self._action(
            lambda: self.tr("添加节点组预设…"), self.import_group_preset
        )
        self.action_cancel = self._action(
            lambda: self.tr("取消运行"), self.cancel_run, "Ctrl+.", style.SP_MediaStop
        )
        self.action_settings = self._action(lambda: self.tr("设置…"), self.open_settings, "Ctrl+,")
        self.action_cancel.setEnabled(False)
        self.action_retry_failed = self._action(
            lambda: self.tr("重试失败分支"), lambda: self.retry_failed_branch()
        )
        self.action_retry_failed_upstream = self._action(
            lambda: self.tr("重试失败分支并重跑上游"),
            lambda: self.retry_failed_branch(include_upstream=True),
        )
        self.action_reset_failed = self._action(
            lambda: self.tr("清除全部失败状态"), lambda: self.reset_failure_state()
        )
        self.action_reset_selected = self._action(
            lambda: self.tr("清除选中子图失败状态"), self.reset_selected_failure_state
        )
        self.action_retry_failed.setEnabled(False)
        self.action_retry_failed_upstream.setEnabled(False)
        self.action_reset_failed.setEnabled(False)
        self.action_reset_selected.setEnabled(False)
        self.action_history = self._action(lambda: self.tr("执行历史…"), self.show_history)
        self.action_back = self._action(
            lambda: self.tr("退出节点组"), self.canvas.exit_group, "Alt+Up"
        )
        self.action_back.setEnabled(False)
        self.action_fit = self._action(lambda: self.tr("适应视图"), self.canvas.fit_view, "Ctrl+0")
        self.action_snap_to_nodes = QAction("", self)
        self._translations.bind(
            self.action_snap_to_nodes.setText, lambda: self.tr("节点吸附")
        )
        self._translations.bind(
            self.action_snap_to_nodes.setToolTip, lambda: self.tr("节点吸附")
        )
        self.action_snap_to_nodes.setCheckable(True)
        snap_enabled = bool(self.settings.ui.snap_to_nodes)
        self.action_snap_to_nodes.setChecked(snap_enabled)
        self.canvas.set_snap_enabled(snap_enabled)
        self.action_snap_to_nodes.toggled.connect(self._set_snapping_enabled)
        self.action_zoom_in = self._action(lambda: self.tr("放大"), self.canvas.zoom_in, "Ctrl+=")
        self.action_zoom_out = self._action(lambda: self.tr("缩小"), self.canvas.zoom_out, "Ctrl+-")
        self.action_open_workspace = self._action(
            lambda: self.tr("打开工作区"), self.open_workspace
        )
        self.action_open_logs = self._action(
            lambda: self.tr("打开日志目录"), self.open_log_directory
        )
        self.action_pin_manager = self._action(
            lambda: self.tr("历史产物固定…"), self.show_pin_manager
        )
        self.action_cleanup = self._action(
            lambda: self.tr("清理旧的中间产物…"), self.cleanup_runs
        )
        self.action_cleanup_cache = self._action(
            lambda: self.tr("清理输出缓存…"), self.cleanup_cache
        )

        self.action_theme_dark = QAction("", self)
        self._translations.bind(
            self.action_theme_dark.setText, lambda: self.tr("深色模式")
        )
        self._translations.bind(
            self.action_theme_dark.setToolTip, lambda: self.tr("深色模式")
        )
        self.action_theme_dark.setCheckable(True)
        self.action_theme_dark.triggered.connect(lambda: self.set_theme("dark"))
        self.action_theme_light = QAction("", self)
        self._translations.bind(
            self.action_theme_light.setText, lambda: self.tr("浅色模式")
        )
        self._translations.bind(
            self.action_theme_light.setToolTip, lambda: self.tr("浅色模式")
        )
        self.action_theme_light.setCheckable(True)
        self.action_theme_light.triggered.connect(lambda: self.set_theme("light"))
        self.theme_group = QActionGroup(self)
        self.theme_group.setExclusive(True)
        self.theme_group.addAction(self.action_theme_dark)
        self.theme_group.addAction(self.action_theme_light)
        self._sync_theme_actions()
        self._update_edit_actions()

    def _undo_action_text(self) -> str:
        command = self.canvas.undo_stack.undoText()
        if command:
            return self.tr("撤销 {}").format(command)
        return self.tr("撤销")

    def _redo_action_text(self) -> str:
        command = self.canvas.undo_stack.redoText()
        if command:
            return self.tr("重做 {}").format(command)
        return self.tr("重做")

    def _sync_theme_actions(self) -> None:
        light = theme.current_mode() == "light"
        self.action_theme_light.setChecked(light)
        self.action_theme_dark.setChecked(not light)

    def set_theme(self, mode: str) -> None:
        if mode not in theme.MODES or mode == theme.current_mode():
            self._sync_theme_actions()
            return
        theme.apply(QApplication.instance(), mode)
        theme.save_mode(mode)
        self.canvas.refresh_theme()
        self.preview_panel.refresh_theme()
        self._sync_theme_actions()
        label = self.tr("深色") if mode == "dark" else self.tr("浅色")
        self._append_log("界面", self.tr("已切换到{}模式").format(label))
        self._show_hint(self.tr("已切换到{}模式").format(label))

    def _create_menus(self) -> None:
        bar = self.menuBar()

        def add_menu(parent, render: Callable[[], str]) -> QMenu:
            menu = parent.addMenu("")
            self._translations.bind(menu.setTitle, render)
            return menu

        file_menu = add_menu(bar, lambda: self.tr("文件"))
        file_menu.addAction(self.action_new)
        file_menu.addAction(self.action_open)
        file_menu.addAction(self.action_demo)
        file_menu.addSeparator()
        file_menu.addAction(self.action_save)
        file_menu.addAction(self.action_save_as)
        file_menu.addSeparator()
        file_menu.addAction(self.action_open_workspace)
        file_menu.addAction(self.action_pin_manager)
        file_menu.addAction(self.action_cleanup)
        file_menu.addAction(self.action_cleanup_cache)
        file_menu.addSeparator()
        file_menu.addAction(self.action_quit)

        edit_menu = add_menu(bar, lambda: self.tr("编辑"))
        edit_menu.addAction(self.action_undo)
        edit_menu.addAction(self.action_redo)
        edit_menu.addSeparator()
        edit_menu.addAction(self.action_copy)
        edit_menu.addAction(self.action_paste)
        edit_menu.addAction(self.action_search_nodes)
        edit_menu.addSeparator()
        edit_menu.addAction(self.action_delete_selected)
        edit_menu.addSeparator()
        layout_menu = add_menu(edit_menu, lambda: self.tr("对齐与分布"))
        layout_menu.addAction(self.action_align_left)
        layout_menu.addAction(self.action_align_hcenter)
        layout_menu.addAction(self.action_align_right)
        layout_menu.addSeparator()
        layout_menu.addAction(self.action_align_top)
        layout_menu.addAction(self.action_align_vcenter)
        layout_menu.addAction(self.action_align_bottom)
        layout_menu.addSeparator()
        layout_menu.addAction(self.action_distribute_h)
        layout_menu.addAction(self.action_distribute_v)
        edit_menu.addSeparator()
        edit_menu.addAction(self.action_group_create)
        edit_menu.addAction(self.action_group_ungroup)
        edit_menu.addSeparator()
        edit_menu.addAction(self.action_group_export)
        edit_menu.addAction(self.action_group_import)
        edit_menu.addSeparator()
        edit_menu.addAction(self.action_settings)

        self.view_menu = add_menu(bar, lambda: self.tr("视图"))
        self.view_menu.addAction(self.action_back)
        self.view_menu.addSeparator()
        self.view_menu.addAction(self.action_fit)
        self.view_menu.addAction(self.action_zoom_in)
        self.view_menu.addAction(self.action_zoom_out)
        self.view_menu.addSeparator()
        self.view_menu.addAction(self.action_snap_to_nodes)
        self.view_menu.addSeparator()
        appearance_menu = add_menu(self.view_menu, lambda: self.tr("外观"))
        appearance_menu.addAction(self.action_theme_dark)
        appearance_menu.addAction(self.action_theme_light)

        run_menu = add_menu(bar, lambda: self.tr("运行"))
        run_menu.addAction(self.action_run)
        run_menu.addAction(self.action_run_selected)
        run_menu.addAction(self.action_rerun_selected)
        run_menu.addAction(self.action_run_skip)
        run_menu.addAction(self.action_cancel)
        run_menu.addSeparator()
        run_menu.addAction(self.action_retry_failed)
        run_menu.addAction(self.action_retry_failed_upstream)
        run_menu.addAction(self.action_reset_failed)
        run_menu.addAction(self.action_reset_selected)
        run_menu.addSeparator()
        run_menu.addAction(self.action_history)

        help_menu = add_menu(bar, lambda: self.tr("帮助"))
        help_menu.addAction(self.action_open_logs)
        help_menu.addSeparator()
        about = QAction("", self)
        self._translations.bind(
            about.setText, lambda: self.tr("关于 frame2x-app")
        )
        help_menu.addAction(about)
        about.triggered.connect(self._show_about)

    def _create_toolbar(self) -> None:
        toolbar = QToolBar("", self)
        self._translations.bind(
            toolbar.setWindowTitle, lambda: self.tr("主工具栏")
        )
        toolbar.setObjectName("main_toolbar")
        toolbar.setMovable(False)
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(toolbar)

        toolbar.addAction(self.action_new)
        toolbar.addAction(self.action_open)
        toolbar.addAction(self.action_save)
        toolbar.addSeparator()

        self.add_button = QToolButton()
        self._translations.bind(
            self.add_button.setText, lambda: self.tr("＋ 添加节点")
        )
        self.add_menu = QMenu(self)
        self.add_menu.aboutToShow.connect(self._populate_add_menu)
        self.add_button.setMenu(self.add_menu)
        self.add_button.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup
        )
        toolbar.addWidget(self.add_button)

        toolbar.addAction(self.action_fit)
        toolbar.addSeparator()
        toolbar.addAction(self.action_run)
        toolbar.addAction(self.action_run_selected)
        toolbar.addAction(self.action_cancel)

    def _node_search_entries(self) -> list[NodeSearchEntry]:
        reserved = {GROUP_INPUT_NODE, GROUP_OUTPUT_NODE}
        entries = []
        for definition in self.registry.all():
            if definition.missing or definition.type in reserved:
                continue
            entries.append(
                NodeSearchEntry(
                    type_id=definition.type,
                    name=node_text.translate(definition.label),
                    category=node_text.translate(definition.category),
                    description=node_text.translate(definition.description),
                )
            )
        return entries

    def _close_node_search(self) -> None:
        popup = self._node_search_popup
        self._node_search_popup = None
        if popup is not None:
            try:
                popup.close()
            except RuntimeError:
                pass

    def _insert_search_node(
        self,
        node_type: str,
        scene_pos,
    ) -> None:
        if self._running or self.canvas.run_locked:
            return
        self.canvas.add_node_at(node_type, scene_pos)

    def _clear_node_search(self, popup: NodeSearchPopup) -> None:
        if self._node_search_popup is popup:
            self._node_search_popup = None

    def show_node_search(
        self,
        scene_pos=None,
        *,
        anchor_widget=None,
    ) -> None:
        if self._running or self.canvas.run_locked:
            self._show_hint(self.tr("运行期间画布为只读，不能修改"), "warning")
            return
        self._close_node_search()
        popup = NodeSearchPopup(self._node_search_entries(), self)
        popup.node_selected.connect(
            lambda node_type: QTimer.singleShot(
                0, lambda: self._insert_search_node(node_type, scene_pos)
            )
        )
        popup.finished.connect(
            lambda _result, item=popup: self._clear_node_search(item)
        )
        self._node_search_popup = popup

        if anchor_widget is not None:
            anchor = QRect(
                anchor_widget.mapToGlobal(QPoint(0, 0)),
                anchor_widget.mapToGlobal(
                    QPoint(anchor_widget.width(), anchor_widget.height())
                ),
            ).normalized()
        elif scene_pos is not None:
            viewport_pos = self.canvas.mapFromScene(scene_pos)
            global_pos = self.canvas.viewport().mapToGlobal(viewport_pos)
            anchor = QRect(global_pos, global_pos)
        else:
            global_pos = self.canvas.viewport().mapToGlobal(
                self.canvas.viewport().rect().center()
            )
            anchor = QRect(global_pos, global_pos)
        popup.show_near(anchor)

    def _populate_add_menu(self) -> None:
        self.add_menu.clear()
        search = self.add_menu.addAction(self.tr("搜索节点…"))
        search.triggered.connect(
            lambda _checked=False: self.show_node_search(
                anchor_widget=self.add_button
            )
        )
        self.add_menu.addSeparator()
        for category, definitions in self.registry.by_category().items():
            submenu = self.add_menu.addMenu(node_text.translate(category))
            for definition in definitions:
                action = submenu.addAction(node_text.translate(definition.label))
                action.setToolTip(node_text.translate(definition.description))
                action.triggered.connect(
                    lambda _checked=False, node_type=definition.type: self.canvas.add_node(node_type)
                )
        presets = self.canvas.available_presets()
        submenu = self.add_menu.addMenu(self.tr("节点组预设"))
        if not presets:
            empty = submenu.addAction(self.tr("暂无节点组预设"))
            empty.setEnabled(False)
        else:
            for path, preset in presets:
                action = submenu.addAction(node_text.translate(preset.label))
                action.setToolTip(str(path))
                action.triggered.connect(
                    lambda _checked=False, item=preset: self.canvas.instantiate_preset(item)
                )

    def _create_log_dock(self) -> None:
        self.log_view = QPlainTextEdit()
        self.log_view.setFont(theme.editor_font())
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(6000)
        self.log_dock = QDockWidget("", self)
        self._translations.bind(
            self.log_dock.setWindowTitle, lambda: self.tr("运行日志")
        )
        self.log_dock.setObjectName("log_dock")
        self.log_dock.setWidget(self.log_view)
        self.log_dock.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetMovable
            | QDockWidget.DockWidgetFeature.DockWidgetFloatable
            | QDockWidget.DockWidgetFeature.DockWidgetClosable
        )
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.log_dock)
        self.log_dock.resize(self.log_dock.width(), 160)
        toggle = self.log_dock.toggleViewAction()
        self._translations.bind(toggle.setText, lambda: self.tr("运行日志"))
        self.view_menu.addSeparator()
        self.view_menu.addAction(toggle)

    def _create_preview_dock(self) -> None:
        self.preview_panel = PreviewPanel()
        self.preview_dock = QDockWidget("", self)
        self._translations.bind(
            self.preview_dock.setWindowTitle, lambda: self.tr("预览")
        )
        self.preview_dock.setObjectName("preview_dock")
        self.preview_dock.setWidget(self.preview_panel)
        self.preview_dock.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetMovable
            | QDockWidget.DockWidgetFeature.DockWidgetFloatable
            | QDockWidget.DockWidgetFeature.DockWidgetClosable
        )
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.preview_dock)
        self.resizeDocks([self.preview_dock], [300], Qt.Orientation.Horizontal)
        self.preview_controller = PreviewController(
            self.canvas, self.preview_panel, self
        )
        self.preview_dock.visibilityChanged.connect(self._on_preview_visibility)
        toggle = self.preview_dock.toggleViewAction()
        self._translations.bind(toggle.setText, lambda: self.tr("预览"))
        self.view_menu.addAction(toggle)

    def _on_preview_visibility(self, visible: bool) -> None:
        if not hasattr(self, "preview_panel"):
            return
        self.preview_panel.set_active(visible)
        if visible and hasattr(self, "preview_controller"):
            self.preview_controller.refresh()

    def _apply_group_states(self, report) -> None:
        grouped: dict[str, list] = {}
        for node_id, record in report.records.items():
            root, separator, _ = node_id.partition("::")
            if separator:
                grouped.setdefault(root, []).append(record)
        for root, records in grouped.items():
            states = {record.state.value for record in records}
            if "failed" in states:
                state = "failed"
                message = next(r.message for r in records if r.state.value == "failed")
            elif "cancelling" in states:
                state = "cancelling"
                message = self.tr("正在取消…")
            elif "cancelled" in states:
                state = "cancelled"
                message = self.tr("已取消")
            elif "skipped" in states and states <= {"skipped"}:
                state = "skipped"
                message = self.tr("已跳过")
            elif "blocked" in states:
                state = "blocked"
                message = self.tr("上游失败，已阻断")
            elif states & {"running", "queued"}:
                state = "running"
                message = self.tr("执行中")
            else:
                state = "succeeded"
                message = self.tr("{} 个内部节点完成").format(len(records))
            self.canvas.set_node_state(root, state, message)

    def _update_preview(self, *, delay_source: bool = False) -> None:
        controller = getattr(self, "preview_controller", None)
        if controller is None:
            return
        controller.refresh(delay_source=delay_source)

    def _on_context_changed(self, breadcrumb: str) -> None:
        self._update_hint()
        self.action_back.setEnabled(bool(self.canvas.path))
        self._update_failure_actions()
        self._update_edit_actions()
        self._update_preview()

    def _create_status_bar(self) -> None:
        self.hint_label = ElidedLabel("")
        self.hint_label.setObjectName("hintLabel")
        self.hint_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.status_label = ElidedLabel("")
        self.status_label.setObjectName("runStatus")
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred
        )
        self.status_label.setMinimumWidth(120)
        self.status_label.setMaximumWidth(320)
        self._set_run_status(self.tr("就绪"), "idle")
        self.progress_bar = QProgressBar()
        self.progress_bar.setMinimumWidth(120)
        self.progress_bar.setMaximumWidth(220)
        self.progress_bar.setFixedHeight(14)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.hide()
        self.workspace_label = ElidedLabel("")
        self._translations.bind(
            self.workspace_label.setText,
            lambda: self.tr("工作区: {}").format(self.workspace),
        )
        self.workspace_label.setObjectName("workspaceLabel")
        self.workspace_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.workspace_label.setMinimumWidth(120)
        self.workspace_label.setMaximumWidth(520)
        self.workspace_label.setToolTip(str(self.workspace))
        bar = self.statusBar()
        bar.addWidget(self.hint_label, 1)
        bar.addWidget(self.status_label, 0)
        bar.addWidget(self.progress_bar, 0)
        bar.addPermanentWidget(self.workspace_label, 1)

    # ------------------------------------------------------------------ logging
    def _log_label(self, label: str) -> str:
        return {
            "界面": self.tr("界面"),
            "环境": self.tr("环境"),
            "编辑": self.tr("编辑"),
            "文件": self.tr("文件"),
            "工作区": self.tr("工作区"),
            "运行": self.tr("运行"),
        }.get(label, label)

    def _append_log(self, label: str, message: str) -> None:
        label = self._log_label(label)
        stamp = time.strftime("%H:%M:%S")
        prefix = f"[{stamp}]"
        if label:
            prefix += f" [{label}]"
        self.log_view.appendPlainText(f"{prefix} {message}")
        scrollbar = self.log_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _on_log(self, node_id: str, label: str, message: str) -> None:
        self._append_log(label, message)

    def _show_hint(
        self,
        message: str,
        level: str = "info",
        *,
        timeout: int | None = None,
        show_log_directory: bool = False,
    ) -> Toast:
        """Show a transient message without touching the persistent hint."""
        return self.notices.notify(
            message,
            level,
            timeout=timeout,
            show_log_directory=show_log_directory,
        )

    def _update_hint(self) -> None:
        if self.canvas.path:
            text = self.tr(
                "[左键] 选择 · [中键] 平移视图 · [右键] 选项"
                " · [Alt] 反转节点吸附 · [Alt+Up] 退出节点组"
            )
        else:
            text = self.tr(
                "[左键] 选择 · [中键] 平移视图 · [右键] 选项"
                " · [Alt] 反转节点吸附"
            )
        self.hint_label.setText(text)
        self.hint_label.setToolTip(text)

    def _set_run_status(self, text: str, state: str = "idle") -> None:
        self.status_label.setText(text)
        self.status_label.setToolTip(text)
        if self.status_label.property("state") == state:
            return
        self.status_label.setProperty("state", state)
        style = self.status_label.style()
        style.unpolish(self.status_label)
        style.polish(self.status_label)

    def _retranslate_ui(self, _language: str | None = None) -> None:
        """Refresh persistent GUI text without rebuilding editors or the graph."""
        self._translations.refresh()
        self._update_title()
        self._update_hint()
        if self.status_label.property("state") == "idle":
            self._set_run_status(self.tr("就绪"), "idle")
        self.canvas.retranslate_ui()
        self.preview_controller.retranslate_current()

    def _show_log(self) -> None:
        self.log_dock.show()
        self.log_dock.raise_()

    def _refresh_environment(self, *, log_problems: bool = False) -> None:
        report = tools.check_environment()
        self._environment_report = report
        if log_problems:
            for message in environment_problem_lines(
                report,
                self.tr("设置文件错误: {}"),
                self.tr("{} 不可用：{}"),
            ):
                self._append_log("环境", message)
        log_environment(self.workspace, report)

    # ------------------------------------------------------------------ run
    def run_all(self) -> None:
        self._start_run(None)

    def run_selected(self) -> None:
        selected = [
            item.node.id
            for item in self.canvas.scene().selectedItems()
            if hasattr(item, "node")
        ]
        if not selected:
            self._show_hint(self.tr("没有选中的节点"), "warning")
            return
        self._start_run(selected)

    def run_skipping_selected(self) -> None:
        selected = self.canvas.selected_node_ids()
        if not selected:
            self._show_hint(self.tr("先选择要跳过的节点"), "warning")
            return
        self._start_run(None, skip=selected)

    def _on_selection_changed(self) -> None:
        self._update_preview()
        self._update_failure_actions()
        self._update_edit_actions()

    def _set_snapping_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self.canvas.set_snap_enabled(enabled)
        self.settings.ui.snap_to_nodes = enabled
        try:
            self.settings_store.save(self.settings)
        except OSError as exc:
            LOGGER.warning("Could not persist node snapping preference: %s", exc)
        self._show_hint(
            self.tr("节点吸附已开启")
            if enabled
            else self.tr("节点吸附已关闭"),
            "info",
        )

    def _update_edit_actions(self) -> None:
        if not hasattr(self, "action_copy"):
            return
        selected = [
            node_id
            for node_id in self.canvas.selected_node_ids()
            if node_id not in (GROUP_INPUT_NODE, GROUP_OUTPUT_NODE)
        ]
        editable = not self._running and not self.canvas.run_locked
        undo_text = self._undo_action_text()
        redo_text = self._redo_action_text()
        self.action_undo.setText(undo_text)
        self.action_undo.setToolTip(undo_text)
        self.action_redo.setText(redo_text)
        self.action_redo.setToolTip(redo_text)
        self.action_copy.setEnabled(editable and bool(selected))
        self.action_paste.setEnabled(
            editable and self.canvas.has_clipboard_payload()
        )
        self._update_layout_actions()

    def _update_layout_actions(self) -> None:
        if not hasattr(self, "action_align_left"):
            return
        selected = len(self.canvas.selected_layout_items())
        editable = not self._running and not self.canvas.run_locked
        for action in (
            self.action_align_left,
            self.action_align_hcenter,
            self.action_align_right,
            self.action_align_top,
            self.action_align_vcenter,
            self.action_align_bottom,
        ):
            action.setEnabled(editable and selected >= 2)
        self.action_distribute_h.setEnabled(editable and selected >= 3)
        self.action_distribute_v.setEnabled(editable and selected >= 3)

    def _request_document_action(self, label: str, callback) -> None:
        """Run a document-replacing action, interrupting an active run if needed."""
        if not self._running:
            callback()
            return
        if self._pending_document_action is not None:
            self._show_hint(
                self.tr("已有操作等待当前运行结束后执行"), "warning"
            )
            return
        reply = QMessageBox.question(
            self,
            self.tr("运行中"),
            self.tr(
                "“{}”会中断当前运行。是否取消运行并继续？"
            ).format(label),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._pending_document_action = (label, callback)
        self._show_hint(
            self.tr("正在取消当前运行，完成后将执行“{}”").format(label),
            "info",
        )
        self.cancel_run()

    def _set_run_edit_lock(self, locked: bool) -> None:
        self.canvas.set_run_locked(locked)
        editable = not locked
        self.action_undo.setEnabled(editable and self.canvas.undo_stack.canUndo())
        self.action_redo.setEnabled(editable and self.canvas.undo_stack.canRedo())
        self.action_delete_selected.setEnabled(editable)
        self.action_group_create.setEnabled(editable)
        self.action_group_ungroup.setEnabled(editable)
        self.action_group_export.setEnabled(editable)
        self.action_group_import.setEnabled(editable)
        self.action_history.setEnabled(editable)
        self.action_pin_manager.setEnabled(editable)
        self.action_cleanup.setEnabled(editable)
        self.action_cleanup_cache.setEnabled(editable)
        self.action_search_nodes.setEnabled(editable)
        if locked:
            self._close_node_search()
        # Settings remain available during a run so the interface language can
        # change without waiting for the workflow to finish.
        self.action_settings.setEnabled(True)
        self.add_button.setEnabled(editable)
        for action in (
            self.action_align_left,
            self.action_align_hcenter,
            self.action_align_right,
            self.action_align_top,
            self.action_align_vcenter,
            self.action_align_bottom,
            self.action_distribute_h,
            self.action_distribute_v,
        ):
            action.setEnabled(False)
        if not editable:
            self.action_copy.setEnabled(False)
            self.action_paste.setEnabled(False)
        else:
            self._update_edit_actions()
            self._update_failure_actions()

    def create_group(self) -> None:
        selected = self.canvas.selected_node_ids()
        if not selected:
            self._show_hint(self.tr("先选择要分组的节点"), "warning")
            return
        title, accepted = QInputDialog.getText(
            self, self.tr("创建节点组"), self.tr("节点组名称："), text=self.tr("节点组")
        )
        if not accepted:
            return
        label = title.strip() or self.tr("节点组")
        group_node = self.canvas.create_group(label)
        if group_node is not None:
            self._append_log("编辑", self.tr("已创建节点组「{}」").format(label))
            self._show_hint(self.tr("已创建节点组「{}」").format(label), "success")

    def export_group_preset(self) -> None:
        group = None
        for node_id in self.canvas.selected_node_ids():
            node = self.canvas.root_graph.nodes.get(node_id)
            if node is not None and node.type in self.canvas.root_graph.groups:
                group = self.canvas.root_graph.groups[node.type]
                break
        if group is None:
            self._show_hint(self.tr("先选择一个节点组"), "warning")
            return
        directory = self.workspace / "groups"
        directory.mkdir(parents=True, exist_ok=True)
        filename, _ = QFileDialog.getSaveFileName(
            self,
            self.tr("另存为节点组预设…"),
            str(directory / f"{group.label}.json"),
            self.tr("节点组预设 (*.json)"),
        )
        if not filename:
            return
        try:
            path = save_group_preset(self.canvas.root_graph, group.id, filename)
        except (OSError, GraphError) as exc:
            QMessageBox.critical(self, self.tr("无法保存预设"), str(exc))
            return
        self._append_log("编辑", self.tr("已保存节点组预设: {}").format(path))
        self._show_hint(self.tr("节点组预设已保存"), "success")

    def import_group_preset(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("添加节点组预设"),
            str(self.workspace / "groups"),
            self.tr("节点组预设 (*.json);;所有文件 (*)"),
        )
        if not filename:
            return
        try:
            preset = load_group_preset(filename)
        except (OSError, GraphError, ValueError) as exc:
            QMessageBox.critical(self, self.tr("无法读取预设"), str(exc))
            return
        if self.canvas.instantiate_preset(preset) is None:
            return
        self._append_log(
            "编辑", self.tr("已添加节点组预设「{}」").format(preset.label)
        )
        self._show_hint(self.tr("已添加节点组预设「{}」").format(preset.label), "success")

    def ungroup_selected(self) -> None:
        count = self.canvas.ungroup()
        if count:
            self._append_log("编辑", self.tr("已解散 {} 个节点组").format(count))
            self._show_hint(self.tr("节点组已解散"), "success")
        else:
            self._show_hint(self.tr("请选择要解散的节点组"), "warning")

    def rerun_selected(self) -> None:
        selected = [
            item.node.id
            for item in self.canvas.scene().selectedItems()
            if hasattr(item, "node")
        ]
        if not selected:
            self._show_hint(self.tr("没有选中的节点"), "warning")
            return
        self._start_run(selected, force=selected)

    def _run_node(self, node_id: str) -> None:
        self._start_run([node_id])

    def _rerun_node(self, node_id: str) -> None:
        self._start_run([node_id], force=[node_id])

    def showEvent(self, event) -> None:
        super().showEvent(event)
        handle = self.windowHandle()
        if handle is not None and not self._screen_connected:
            handle.screenChanged.connect(self._bind_screen)
            self._screen_connected = True
        self._bind_screen(self.screen())
        # Some platforms only report the real work area after the first show.
        QTimer.singleShot(0, lambda: self._apply_window_limits(self.screen()))
        if not getattr(self, "_first_show", False):
            self._first_show = True
            QTimer.singleShot(0, self.canvas.fit_view)

    def _start_run(
        self,
        targets: list[str] | None,
        force: list[str] | None = None,
        skip: list[str] | None = None,
    ) -> None:
        if self._running:
            self._show_hint(self.tr("已有运行在进行中"), "warning")
            return
        if targets is None:
            targets = self.canvas.root_graph.terminal_nodes()
        if not targets:
            self._show_hint(self.tr("工作流中没有可运行的节点"), "warning")
            return
        snapshot = WorkflowGraph.from_dict(self.canvas.root_graph.to_dict())
        batch_plan: BatchPlan | None = None
        try:
            batch_plan = prepare_batch(
                snapshot,
                targets,
                registry=self.registry,
                workspace=self.workspace,
                output_parent=self.workspace / "outputs",
                force=force or (),
                skip=skip or (),
            )
        except BatchError as exc:
            self._show_hint(str(exc), "error")
            return
        if batch_plan is not None:
            start = self.workspace / "outputs"
            chosen = QFileDialog.getExistingDirectory(
                self,
                self.tr("选择批量输出目录"),
                str(start if start.exists() else self.workspace),
                QFileDialog.Option.ShowDirsOnly
                | QFileDialog.Option.DontUseNativeDialog,
            )
            if not chosen:
                return
            batch_plan = prepare_batch(
                snapshot,
                targets,
                registry=self.registry,
                workspace=self.workspace,
                output_parent=Path(chosen),
                force=force or (),
                skip=skip or (),
                batch_id=batch_plan.batch_id,
            )
        plan_graph = batch_plan.expanded_graph if batch_plan is not None else snapshot
        plan_targets = list(batch_plan.targets) if batch_plan is not None else list(targets)
        if batch_plan is None and snapshot.groups:
            try:
                plan_graph, target_map = expand_workflow(snapshot)
            except GraphError as exc:
                self._show_hint(str(exc), "error")
                return
            plan_targets = [
                node_id
                for target in targets
                for node_id in target_map.get(target, [target])
            ]
        plan = plan_graph.ancestors(plan_targets)
        if batch_plan is not None:
            forced = sorted(batch_plan.force)
            skipped = sorted(batch_plan.skip)
        else:
            forced = [node_id for node_id in (force or []) if node_id in plan]
            skipped = []
            for node_id in skip or []:
                mapped = (
                    target_map.get(node_id, [node_id])
                    if snapshot.groups
                    else [node_id]
                )
                skipped.extend(item for item in mapped if item in plan)
            skipped = sorted(set(skipped))
        self.canvas.reset_states()
        self._batch_plan = batch_plan
        self._reset_batch_queue_states()
        self._node_states.clear()
        self._dismissed_failures.clear()
        self._running = True
        self._set_run_edit_lock(True)
        self.preview_controller.on_run_started()
        if not self.preview_controller.selected_is_live_source():
            # Outputs may be cache-managed or cleaned when the run completes.
            # Source inputs belong to the user and may stay playing.
            self.preview_panel.release_media()
        self._update_failure_actions()
        self._node_total = len(plan)
        self._node_done = 0
        self._run_started = time.monotonic()
        self._run_targets = list(targets)
        self.progress_bar.setRange(0, max(1, self._node_total))
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat(f"%v / {self._node_total}")
        self.progress_bar.show()
        self.action_run.setEnabled(False)
        self.action_run_selected.setEnabled(False)
        self.action_rerun_selected.setEnabled(False)
        self.action_run_skip.setEnabled(False)
        self.action_cancel.setEnabled(True)
        self._set_run_status(
            self.tr("运行中 {}/{}").format(0, self._node_total), "running"
        )
        mode = self.tr("DAG") if len(plan) > 1 else self.tr("单节点")
        detail = self.tr("；强制重跑 {} 个").format(len(forced)) if forced else ""
        self._append_log(
            "运行",
            self.tr("开始运行 {} 个节点（{}{}）").format(
                self._node_total, mode, detail
            ),
        )

        hooks = SchedulerHooks(
            node_state=lambda node_id, state, message: self._bridge.node_state.emit(node_id, state, message),
            node_progress=lambda node_id, value: self._bridge.node_progress.emit(node_id, value),
            node_progress_text=lambda node_id, text: self._bridge.node_progress_text.emit(
                node_id, text
            ),
            preview=lambda stream: self._bridge.preview_stream.emit(stream),
            output=lambda node_id, outputs: self._bridge.node_output.emit(
                node_id, outputs
            ),
            log=lambda node_id, label, message: self._bridge.log.emit(node_id, label, message),
        )
        if batch_plan is not None:
            batch_hooks = BatchHooks(
                node_state=hooks.node_state,
                node_progress=hooks.node_progress,
                node_progress_text=hooks.node_progress_text,
                log=hooks.emit_log,
                job_state=lambda index, state, message: self._bridge.batch_job_state.emit(index, state, message),
                progress=lambda done, total, label: self._bridge.batch_progress.emit(done, total, label),
            )
            self._scheduler = None
            self._batch_runner = BatchRunner(
                workspace=self.workspace,
                hooks=batch_hooks,
                max_workers=self.settings.runtime.cpu_workers,
                workflow_path=self._current_path,
                session_id=self.session.session_id,
            )
            self._thread = threading.Thread(
                target=self._run_batch_worker,
                args=(batch_plan,),
                name="frame2x-batch",
                daemon=True,
            )
        else:
            self._scheduler = Scheduler(
                workspace=self.workspace,
                hooks=hooks,
                max_workers=self.settings.runtime.cpu_workers,
                workflow_path=self._current_path,
                session_id=self.session.session_id,
            )
            self._batch_runner = None
            self._thread = threading.Thread(
                target=self._run_worker,
                args=(snapshot, list(targets), forced, skipped),
                name="frame2x-run",
                daemon=True,
            )
        self._thread.start()

    def _run_worker(
        self, graph: WorkflowGraph, targets: list[str], force: list[str], skip: list[str]
    ) -> None:
        scheduler = self._scheduler
        assert scheduler is not None
        try:
            report = scheduler.run(graph, targets=targets, force=force, skip=skip)
            payload = {"report": report, "state": report.state, "error": report.error}
        except Exception as exc:  # noqa: BLE001 - GraphError or an unexpected engine failure
            self._bridge.log.emit("", "运行", self.tr("运行失败: {}").format(exc))
            payload = {"report": None, "state": "failed", "error": str(exc)}
        self._bridge.finished.emit(payload)

    def _batch_queue_editor(self):
        if self._batch_plan is None:
            return None
        expanded_id = self._batch_plan.source_node_id
        item = self.canvas.node_items.get(expanded_id)
        if item is None:
            item = self.canvas.node_items.get(expanded_id.rsplit("::", 1)[-1])
        if item is None:
            return None
        return item.param_editor("paths")

    def _reset_batch_queue_states(self) -> None:
        editor = self._batch_queue_editor()
        if editor is not None and hasattr(editor, "reset_item_states"):
            editor.reset_item_states()

    def _on_batch_job_state(self, index: int, state: str, message: str) -> None:
        editor = self._batch_queue_editor()
        if editor is not None and hasattr(editor, "set_item_state"):
            editor.set_item_state(index - 1, state, message)

    def _on_batch_progress(self, done: int, total: int, label: str) -> None:
        self.progress_bar.setRange(0, max(1, total))
        self.progress_bar.setValue(min(done, total))
        self.progress_bar.setFormat(f"%v / {total}")
        self._set_run_status(
            self.tr("批量运行 {}/{} · {}").format(done, total, label),
            "running",
        )

    def _run_batch_worker(self, plan: BatchPlan) -> None:
        runner = self._batch_runner
        assert runner is not None
        try:
            report = runner.run(plan)
            payload = {
                "report": report,
                "state": report.state,
                "error": report.error,
                "batch": True,
            }
        except Exception as exc:  # noqa: BLE001 - report unexpected batch failures
            self._bridge.log.emit("", "运行", self.tr("批量运行失败: {}").format(exc))
            payload = {
                "report": None,
                "state": "failed",
                "error": str(exc),
                "batch": True,
            }
        self._bridge.finished.emit(payload)

    def cancel_run(self) -> None:
        if not self._running or (self._scheduler is None and self._batch_runner is None):
            return
        self.action_cancel.setEnabled(False)
        self._set_run_status(self.tr("正在取消…"), "running")
        self._append_log("运行", self.tr("已请求取消"))
        if self._batch_runner is not None:
            self._batch_runner.cancel()
        elif self._scheduler is not None:
            self._scheduler.cancel()

    def _on_node_state(self, node_id: str, state: str, message: str) -> None:
        root, separator, _ = node_id.partition("::")
        if separator:
            # Expanded members roll their state into the visible container.
            container_state = (
                state
                if state
                in {
                    "succeeded",
                    "cached",
                    "replayed",
                    "failed",
                    "cancelled",
                    "blocked",
                    "skipped",
                }
                else "running"
            )
            self.canvas.set_node_state(
                root,
                container_state,
                message or self.tr("执行中"),
            )
        self.canvas.set_node_state(node_id, state, message)
        previous = self._node_states.get(node_id)
        self._node_states[node_id] = state
        if state in {"succeeded", "cached", "replayed", "failed", "cancelled", "blocked", "skipped"}:
            self.preview_controller.on_node_state(node_id, state)
        if state in {"succeeded", "cached", "replayed", "failed", "cancelled", "blocked", "skipped"} and previous not in {
            "succeeded",
            "cached",
            "replayed",
            "failed",
            "cancelled",
            "blocked",
            "skipped",
        } and self._batch_plan is None:
            self._node_done += 1
            self.progress_bar.setValue(min(self._node_done, self._node_total))
            if self._running:
                self._set_run_status(
                    self.tr("运行中 {}/{}").format(self._node_done, self._node_total),
                    "running",
                )

    def _on_node_progress(self, node_id: str, value) -> None:
        self.canvas.set_node_progress(node_id, value)

    def _on_node_progress_text(self, node_id: str, text: str) -> None:
        self.canvas.set_node_progress_text(node_id, text)

    def _on_node_output(self, node_id: str, outputs: dict) -> None:
        self.preview_controller.on_node_output(node_id, outputs)

    def _on_preview_stream(self, stream) -> None:
        self.preview_controller.on_preview_stream(stream)

    def show_history(self) -> None:
        if self._running:
            self._show_hint(self.tr("运行期间不能打开执行历史"), "warning")
            return
        self.preview_panel.release_media()
        dialog = HistoryDialog(
            self.workspace,
            self,
            workflow_id=self.canvas.root_graph.workflow_id,
            session_id=self.session.session_id,
            workflow_graph=self.canvas.root_graph,
        )
        dialog.exec()
        if dialog.restored_run is not None:
            self.restore_from_history(dialog.restored_run)
        elif dialog.pseudo_snapshot is not None:
            if self._running:
                self._show_hint(self.tr("运行期间不能实例化历史节点"), "warning")
            else:
                self.canvas.add_pseudo_node(dialog.pseudo_snapshot)
        self._update_preview()

    def show_pseudo_source(self, node_id: str) -> None:
        node = self.canvas.graph.nodes.get(node_id)
        snapshot = pseudo_snapshot(node) if node is not None else None
        if snapshot is None:
            self._show_hint(self.tr("该历史节点缺少来源信息"), "warning")
            return
        PseudoProvenanceDialog(snapshot, self).exec()

    def _sync_pseudo_pins(self) -> None:
        try:
            self.pin_store.set_context(
                workflow_id=self.canvas.root_graph.workflow_id,
                workflow_path=self._current_path,
                session_id=self.session.session_id,
                workflow_graph=self.canvas.root_graph,
            )
            self.pin_store.sync_workflow(
                self.canvas.root_graph.workflow_id,
                pseudo_pin_owners(
                    self.canvas.root_graph,
                    workspace=self.workspace,
                ),
                workflow_path=self._current_path,
                session_id=self.session.session_id,
            )
        except (OSError, TypeError, ValueError):
            pass

    def _release_session_pins(self) -> None:
        try:
            self.pin_store.release_session(self.session.session_id)
        except (OSError, TypeError, ValueError):
            pass

    def restore_from_history(self, run) -> None:
        if self._running:
            self._show_hint(self.tr("运行期间不能恢复历史工作流"), "warning")
            return
        if not self._maybe_save():
            return
        snapshot = run.workflow_snapshot
        if not isinstance(snapshot, dict):
            self._show_hint(self.tr("该历史记录没有可恢复的工作流快照"), "warning")
            return
        try:
            graph = WorkflowGraph.from_dict(snapshot)
        except (GraphError, TypeError, ValueError) as exc:
            QMessageBox.critical(self, self.tr("无法恢复历史工作流"), str(exc))
            return
        source_workflow_id = graph.workflow_id
        graph.workflow_id = new_workflow_id()
        graph.revision = 0
        graph.metadata = {
            **graph.metadata,
            "restored_from": {
                "run_id": run.run_id,
                "workflow_id": source_workflow_id,
                "workflow_revision": run.workflow_revision,
                "graph_digest": run.graph_digest,
                "restored_at": time.time(),
            },
        }
        self._release_session_pins()
        self._current_path = None
        self.canvas.set_graph(graph)
        self._sync_pseudo_pins()
        self._clear_failure_tracking()
        self._update_preview()
        self._dirty = True
        self._update_title()
        self._append_log(
            "历史",
            self.tr("已从运行 {} 恢复工作流副本").format(run.run_id),
        )
        self._show_hint(self.tr("已恢复历史工作流，尚未运行"), "success")

    def _on_run_finished(self, payload: dict) -> None:
        self._running = False
        self._set_run_edit_lock(False)
        self.action_run.setEnabled(True)
        self.action_run_selected.setEnabled(True)
        self.action_rerun_selected.setEnabled(True)
        self.action_run_skip.setEnabled(True)
        self.action_cancel.setEnabled(False)
        self.progress_bar.hide()
        is_batch = bool(payload.get("batch"))
        report = payload.get("report")
        self._last_report = None if is_batch else report
        self._update_failure_actions()
        state = payload.get("state", "failed")
        error = payload.get("error", "")
        elapsed = report.elapsed if report is not None else 0.0
        if is_batch:
            self.preview_controller.on_run_finished({})
            if isinstance(report, BatchReport):
                succeeded = sum(job.state == "succeeded" for job in report.jobs)
                failed = sum(job.state == "failed" for job in report.jobs)
                cancelled = sum(job.state == "cancelled" for job in report.jobs)
                detail = self.tr("成功 {} · 失败 {} · 取消 {}").format(
                    succeeded, failed, cancelled
                )
                if state == "succeeded":
                    self._set_run_status(
                        self.tr("批量运行成功 · {:.1f}s").format(elapsed), "success"
                    )
                    self._show_hint(
                        self.tr("批量运行完成：{}").format(detail), "success"
                    )
                elif state == "cancelled":
                    self._set_run_status(self.tr("批量运行已取消"))
                    self._show_hint(detail, "info")
                else:
                    self._set_run_status(
                        self.tr("批量运行失败 · {:.1f}s").format(elapsed), "error"
                    )
                    first_error = error.strip().splitlines()[0] if error.strip() else ""
                    self._show_hint(
                        first_error or self.tr("批量运行结束：{}").format(detail),
                        "error",
                    )
                self._append_log(
                    "运行", self.tr("批量运行结束：{}。输出目录：{}").format(
                        detail, report.output_root
                    )
                )
                if state == "failed" and error:
                    self._append_log("运行", self.tr("批量失败原因: {}").format(error))
            else:
                self._set_run_status(self.tr("批量运行失败"), "error")
                self._show_hint(self.tr("批量运行失败"), "error")
                self._append_log("运行", self.tr("批量运行失败"))
        else:
            if report is not None:
                self.canvas.set_outputs(report.outputs)
                for node_id, record in report.records.items():
                    self.canvas.set_node_state(node_id, record.state.value, record.message)
                self._apply_group_states(report)
                self.canvas.record_execution_snapshots(report.records)
            self.preview_controller.on_run_finished(
                report.outputs if report is not None else {}
            )
            if state == "succeeded":
                cached = (
                    sum(
                        1
                        for record in report.records.values()
                        if record.state.value == "cached"
                    )
                    if report is not None
                    else 0
                )
                suffix = self.tr(" · {} 个命中缓存").format(cached) if cached else ""
                self._set_run_status(
                    self.tr("运行成功 · {:.1f}s{}").format(elapsed, suffix), "success"
                )
                self._show_hint(
                    self.tr("运行完成 · {:.1f}s{}").format(elapsed, suffix), "success"
                )
                self._append_log(
                    "运行", self.tr("完成，用时 {:.1f}s{}").format(elapsed, suffix)
                )
            elif state == "cancelled":
                self._set_run_status(self.tr("已取消"))
                self._show_hint(self.tr("运行已取消"), "info")
                self._append_log("运行", self.tr("运行已取消"))
            else:
                self._set_run_status(
                    self.tr("运行失败 · {:.1f}s").format(elapsed), "error"
                )
                self._show_hint(
                    self.tr("运行失败：{}").format(error)
                    if error
                    else self.tr("运行失败"),
                    "error",
                )
                self._append_log("运行", self.tr("失败: {}").format(error))
        if report is not None and report.history_path is not None:
            self._append_log(
                "运行", self.tr("执行历史: {}").format(report.history_path)
            )
        self._scheduler = None
        self._batch_runner = None
        self._thread = None
        self.canvas.setFocus()
        pending = self._pending_document_action
        self._pending_document_action = None
        if pending is not None:
            QTimer.singleShot(0, pending[1])

    # ---------------------------------------------------------------- failures
    def _retry_expanded_graph(self) -> WorkflowGraph:
        snapshot = WorkflowGraph.from_dict(self.canvas.root_graph.to_dict())
        if snapshot.groups:
            expanded, _target_map = expand_workflow(snapshot)
            return expanded
        return snapshot

    def _failure_records(self) -> tuple[dict, dict]:
        report = self._last_report
        if report is None:
            return {}, {}
        failed: dict = {}
        blocked: dict = {}
        for node_id, record in report.records.items():
            if node_id in self._dismissed_failures:
                continue
            if record.state is NodeState.FAILED:
                failed[node_id] = record
            elif record.state is NodeState.BLOCKED:
                blocked[node_id] = record
        return failed, blocked

    @staticmethod
    def _ancestors(graph: WorkflowGraph, node_ids) -> set[str]:
        parents: dict[str, list[str]] = {}
        for edge in graph.edges:
            parents.setdefault(edge.target_node, []).append(edge.source_node)
        seen = set(node_ids)
        stack = list(seen)
        while stack:
            for parent in parents.get(stack.pop(), []):
                if parent not in seen:
                    seen.add(parent)
                    stack.append(parent)
        return seen

    @staticmethod
    def _descendants(graph: WorkflowGraph, node_ids) -> set[str]:
        children: dict[str, list[str]] = {}
        for edge in graph.edges:
            children.setdefault(edge.source_node, []).append(edge.target_node)
        seen = set(node_ids)
        stack = list(seen)
        while stack:
            for child in children.get(stack.pop(), []):
                if child not in seen:
                    seen.add(child)
                    stack.append(child)
        return seen

    @staticmethod
    def _branch_ids(graph: WorkflowGraph, node_id: str) -> set[str]:
        prefix = f"{node_id}::"
        return {
            candidate
            for candidate in graph.nodes
            if candidate == node_id or candidate.startswith(prefix)
        }

    def retry_failed_branch(
        self, node_id: str | None = None, *, include_upstream: bool = False
    ) -> None:
        if self._running:
            self._show_hint(self.tr("运行期间不能重试失败分支"), "warning")
            return
        failed, blocked = self._failure_records()
        if not failed:
            message = (
                self.tr("只有被阻断的节点，没有可重试的失败节点")
                if blocked
                else self.tr("没有可重试的失败节点")
            )
            self._show_hint(message, "info")
            return
        try:
            expanded = self._retry_expanded_graph()
        except GraphError as exc:
            self._show_hint(str(exc), "error")
            return
        failed = {node_id for node_id in failed if node_id in expanded.nodes}
        if not failed:
            self._show_hint(self.tr("没有可重试的失败节点"), "info")
            return
        if node_id is not None:
            branch = self._branch_ids(expanded, node_id)
            seeds = (failed & self._ancestors(expanded, branch)) | (failed & branch)
        else:
            seeds = failed
        if not seeds:
            self._show_hint(self.tr("该分支没有可重试的失败节点"), "info")
            return
        affected = seeds | self._descendants(expanded, seeds)
        terminals = {
            candidate
            for candidate in affected
            if not any(
                edge.source_node == candidate and edge.target_node in affected
                for edge in expanded.edges
            )
        }
        targets = sorted({candidate.split("::", 1)[0] for candidate in terminals})
        self._append_log(
            "运行",
            self.tr("重试 {} 个失败节点（运行 {} 个目标）").format(
                len(seeds), len(targets)
            ),
        )
        self._show_hint(self.tr("重试 {} 个失败节点").format(len(seeds)), "info")
        forced = set(seeds)
        if include_upstream:
            forced |= self._ancestors(expanded, seeds)
        self._start_run(targets, sorted(forced))

    def reset_selected_failure_state(self) -> None:
        selected = self.canvas.selected_node_ids()
        if not selected:
            self._show_hint(self.tr("先选择要清除失败的子图"), "warning")
            return
        try:
            expanded = self._retry_expanded_graph()
        except GraphError as exc:
            self._show_hint(str(exc), "error")
            return
        branch: set[str] = set()
        for node_id in selected:
            branch |= self._branch_ids(expanded, node_id)
        self._reset_failure_targets(branch)

    def reset_failure_state(self, node_id: str | None = None) -> None:
        if node_id is None:
            self._reset_failure_targets(None)
            return
        try:
            expanded = self._retry_expanded_graph()
        except GraphError as exc:
            self._show_hint(str(exc), "error")
            return
        self._reset_failure_targets(self._branch_ids(expanded, node_id))

    def _reset_failure_targets(self, node_ids: set[str] | None) -> None:
        failed, blocked = self._failure_records()
        targets = set(failed) | set(blocked)
        cache = OutputCache(self.workspace)
        persisted = cache.failed_count()
        if node_ids is not None:
            targets &= node_ids
        if not targets and not (node_ids is None and persisted):
            self._show_hint(
                self.tr("该子图没有失败状态")
                if node_ids is not None
                else self.tr("没有可清除的失败状态"),
                "info",
            )
            return

        if node_ids is None:
            cleared = cache.clear_all_failed()
        else:
            keys = {
                self._last_report.records[target].cache_key
                for target in targets
                if self._last_report is not None
                and target in self._last_report.records
            }
            cleared = cache.clear_failed_keys(keys)
        if targets:
            self._dismissed_failures.update(targets)
            for target in targets:
                self.canvas.set_node_state(target, "idle", "")
            for root in {target.split("::", 1)[0] for target in targets}:
                self._refresh_root_state(root)
        self._update_failure_actions()
        if targets:
            message = self.tr("已清除 {} 个失败/阻断状态").format(len(targets))
            if cleared:
                message += self.tr("，以及 {} 个持久化失败标记").format(cleared)
        else:
            message = self.tr("已清除 {} 个持久化失败标记").format(cleared)
        self._show_hint(message, "info")

    def _refresh_root_state(self, root: str) -> None:
        report = self._last_report
        if report is None:
            return
        prefix = f"{root}::"
        records = [
            record
            for node_id, record in report.records.items()
            if (node_id == root or node_id.startswith(prefix))
            and node_id not in self._dismissed_failures
        ]
        states = {record.state for record in records}
        if NodeState.FAILED in states:
            record = next(record for record in records if record.state is NodeState.FAILED)
            state, message = "failed", record.message
        elif NodeState.BLOCKED in states:
            state, message = "blocked", self.tr("上游失败，已阻断")
        elif states == {NodeState.SKIPPED}:
            state, message = "skipped", self.tr("已跳过")
        elif states & {NodeState.SUCCEEDED, NodeState.CACHED, NodeState.REPLAYED}:
            state, message = (
                "succeeded",
                self.tr("{} 个内部节点完成").format(len(records)),
            )
        else:
            state, message = "idle", ""
        self.canvas.set_node_state(root, state, message)

    def _update_failure_actions(self) -> None:
        failed, blocked = self._failure_records()
        persisted = OutputCache(self.workspace).failed_count()
        enabled = bool(failed) and not self._running
        self.action_retry_failed.setEnabled(enabled)
        self.action_retry_failed_upstream.setEnabled(enabled)
        self.action_reset_failed.setEnabled(
            bool(failed or blocked or persisted) and not self._running
        )
        selected = set(self.canvas.selected_node_ids())
        failed_or_blocked = set(failed) | set(blocked)
        selected_has_failure = any(
            target == selected_id or target.startswith(f"{selected_id}::")
            for selected_id in selected
            for target in failed_or_blocked
        )
        self.action_reset_selected.setEnabled(
            selected_has_failure and not self._running
        )

    def _clear_failure_tracking(self) -> None:
        self._last_report = None
        self._dismissed_failures.clear()
        self._update_failure_actions()

    # ------------------------------------------------------------------ files
    def _on_graph_changed(self) -> None:
        self._update_edit_actions()
        self._update_preview(delay_source=True)
        if not self._dirty:
            self._dirty = True
            self._update_title()

    def _update_title(self) -> None:
        name = self._current_path.name if self._current_path else self.tr("未命名工作流")
        marker = " *" if self._dirty else ""
        self.setWindowTitle(f"{name}{marker} — {APP_TITLE}")

    def _maybe_save(self) -> bool:
        if not self._dirty:
            return True
        reply = QMessageBox.question(
            self,
            self.tr("未保存的更改"),
            self.tr("当前工作流有未保存的更改，是否保存？"),
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
        )
        if reply == QMessageBox.StandardButton.Save:
            return self.save_workflow()
        return reply == QMessageBox.StandardButton.Discard

    def new_workflow(self) -> None:
        if not self._maybe_save():
            return
        self._release_session_pins()
        self._current_path = None
        self.canvas.set_graph(WorkflowGraph())
        self._sync_pseudo_pins()
        self._clear_failure_tracking()
        self._update_preview()
        self._dirty = False
        self._update_title()
        self._show_hint(self.tr("已新建空白工作流"), "success")

    def open_workflow(self) -> None:
        if not self._maybe_save():
            return
        filename, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("打开工作流"),
            str(Path.home()),
            self.tr("frame2x-app 工作流 (*.json);;所有文件 (*)"),
            options=QFileDialog.Option.DontUseNativeDialog,
        )
        if not filename:
            return
        try:
            graph = WorkflowGraph.load(filename)
        except (OSError, GraphError, ValueError) as exc:
            QMessageBox.critical(self, self.tr("无法打开"), str(exc))
            return
        self._release_session_pins()
        self._current_path = Path(filename)
        self.canvas.set_graph(graph)
        self._sync_pseudo_pins()
        self._clear_failure_tracking()
        self._update_preview()
        self._dirty = False
        self._update_title()
        self._append_log("文件", self.tr("已打开 {}").format(filename))
        self._show_hint(self.tr("已打开 {}").format(Path(filename).name), "success")

    def save_workflow(self) -> bool:
        if self._current_path is None:
            return self.save_workflow_as()
        try:
            self.canvas.root_graph.save(self._current_path)
            self.pin_store.set_context(
                workflow_id=self.canvas.root_graph.workflow_id,
                workflow_path=self._current_path,
                session_id=self.session.session_id,
            )
            self._sync_pseudo_pins()
        except OSError as exc:
            QMessageBox.critical(self, self.tr("保存失败"), str(exc))
            return False
        self._dirty = False
        self._update_title()
        self._append_log(
            "文件", self.tr("已保存 {}").format(self._current_path)
        )
        self._show_hint(self.tr("已保存"), "success")
        return True

    def save_workflow_as(self) -> bool:
        filename, _ = QFileDialog.getSaveFileName(
            self,
            self.tr("另存为"),
            str(Path.home() / "workflow.json"),
            self.tr("frame2x-app 工作流 (*.json)"),
            options=QFileDialog.Option.DontUseNativeDialog,
        )
        if not filename:
            return False
        path = Path(filename)
        if path.suffix.lower() != ".json":
            path = path.with_suffix(".json")
        try:
            self.canvas.root_graph.save(path)
            self._current_path = path
            self.pin_store.set_context(
                workflow_id=self.canvas.root_graph.workflow_id,
                workflow_path=path,
                session_id=self.session.session_id,
            )
            self._sync_pseudo_pins()
        except OSError as exc:
            QMessageBox.critical(self, self.tr("保存失败"), str(exc))
            return False
        self._dirty = False
        self._update_title()
        self._append_log("文件", self.tr("已保存 {}").format(path))
        return True

    def open_workspace(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.workspace)))

    def open_log_directory(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        QDesktopServices.openUrl(QUrl.fromLocalFile(str(logs_dir())))

    def show_pin_manager(self) -> None:
        if self._running:
            self._show_hint(self.tr("运行期间不能管理历史产物固定"), "warning")
            return
        self.pin_store.set_context(
            workflow_id=self.canvas.root_graph.workflow_id,
            workflow_path=self._current_path,
            session_id=self.session.session_id,
        )
        dialog = PseudoPinManagerDialog(self.pin_store, self)
        dialog.locate_requested.connect(self._locate_pin_owner)
        dialog.exec()

    def _locate_pin_owner(
        self, workflow_path: str, node_id: str, scope: str
    ) -> None:
        path = (
            Path(workflow_path).expanduser().resolve()
            if workflow_path
            else self._current_path
        )
        if path is not None and (
            self._current_path is None or self._current_path.resolve() != path
        ):
            if not self._maybe_save():
                return
            try:
                graph = WorkflowGraph.load(path)
            except (OSError, GraphError, ValueError) as exc:
                QMessageBox.critical(self, self.tr("无法打开"), str(exc))
                return
            self._release_session_pins()
            self._current_path = path
            self.canvas.set_graph(graph)
            self._sync_pseudo_pins()
            self._clear_failure_tracking()
            self._update_preview()
            self._dirty = False
            self._update_title()
        if scope.startswith("group:"):
            group_id = scope[6:]
            group_node_id = next(
                (
                    node.id
                    for node in self.canvas.root_graph.nodes.values()
                    if node.type == group_id
                ),
                "",
            )
            if group_node_id:
                self.canvas.enter_group(group_node_id)
        item = self.canvas.node_items.get(node_id)
        if item is None:
            QMessageBox.warning(
                self,
                self.tr("无法定位节点"),
                self.tr("当前工作流中没有找到历史节点: {}").format(node_id),
            )
            return
        self.canvas.scene().clearSelection()
        item.setSelected(True)
        self.canvas.centerOn(item)

    def open_settings(self) -> None:
        dialog = SettingsDialog(
            self.settings_store, self.settings, self.workspace, self
        )
        accepted = bool(dialog.exec())
        if ProbeKind.VULKAN in dialog.probed_kinds:
            self.canvas.refresh_runtime_choices(
                capabilities.affected_node_types(ProbeKind.VULKAN)
            )
        if not dialog.saved:
            return
        old_workspace = self.workspace
        self.settings = dialog.settings
        tools.clear_tool_cache()
        capabilities.clear_memory(ProbeKind.ANIME4KCPP)
        self._refresh_environment()
        self._start_probe(ProbeKind.FFMPEG)
        self._start_probe(ProbeKind.ANIME4KCPP)

        selected = workspace_path(self.settings, self.settings_store.path.parent)
        effective = selected if selected is not None else default_workspace()
        messages: list[str] = []
        if effective.resolve() != old_workspace.resolve():
            messages.append(self.tr("工作区更改在重启后生效"))
        if not self._environment_report.ok:
            messages.append(self.tr("外部工具仍未配置完整"))
        if messages:
            lead = self.tr("设置已保存；") if accepted else self.tr("设置已应用；")
            self._show_hint(lead + self.tr("；").join(messages), "warning")
        else:
            message = self.tr("设置已保存") if accepted else self.tr("设置已应用")
            self._show_hint(message, "success")

    def load_demo(self) -> None:
        if not self._maybe_save():
            return
        self._release_session_pins()
        self._current_path = None
        self.canvas.set_graph(demo_graph())
        self._sync_pseudo_pins()
        self._clear_failure_tracking()
        self._update_preview()
        self._dirty = False
        self._update_title()
        self._append_log("文件", self.tr("已载入示例工作流"))
        self._show_hint(self.tr("已载入示例工作流"), "success")

    def cleanup_runs(self) -> None:
        if self._running:
            self._show_hint(self.tr("运行期间不能清理中间产物"), "warning")
            return
        protected_paths = self.pin_store.protected_paths()
        all_candidates = run_cleanup_candidates(self.workspace)
        candidates = [
            candidate
            for candidate in all_candidates
            if not any(
                path == candidate.resolve() or path.is_relative_to(candidate.resolve())
                for path in protected_paths
            )
        ]
        if not candidates:
            self._show_hint(
                self.tr("旧运行目录仍被历史节点固定")
                if all_candidates
                else self.tr("仅保留最近一次运行，没有可清理的中间产物"),
                "info",
            )
            return
        freed = sum(directory_size(path) for path in candidates)
        reply = QMessageBox.question(
            self,
            self.tr("清理旧的中间产物"),
            self.tr(
                "将删除 {} 个较旧的运行目录（约 {:.1f} MB）：\n{}\n\n"
                "最近一次运行将保留，供预览与排查；最终输出和输出缓存不受影响。确定继续？"
            ).format(len(candidates), freed / (1024 * 1024), self.workspace / "runs"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.preview_panel.release_media()
        result = cleanup_old_runs(
            self.workspace,
            history=HistoryStore(self.workspace),
            protected_paths=protected_paths,
        )
        if not result.removed:
            if result.skipped_pinned:
                self._show_hint(self.tr("旧运行目录仍被历史节点固定"), "info")
            else:
                self._show_hint(self.tr("没有可清理的中间产物"), "info")
            return
        text = self.tr("已清理 {} 个旧运行目录（释放 {:.1f} MB）").format(
            len(result.removed), result.freed_bytes / (1024 * 1024)
        )
        if result.skipped_pinned:
            text += self.tr("，{} 个因历史节点固定而保留").format(
                len(result.skipped_pinned)
            )
        if result.failures:
            text += self.tr("，{} 个未能删除").format(result.failures)
        self._append_log("工作区", text)
        self._show_hint(text, "success" if not result.failures else "warning")

    def cleanup_cache(self) -> None:
        if self._running:
            self._show_hint(self.tr("运行期间不能清理输出缓存"), "warning")
            return
        cache_dir = self.workspace / "cache"
        if not cache_dir.is_dir() or not any(cache_dir.iterdir()):
            self._show_hint(self.tr("没有需要清理的缓存"), "info")
            return
        reply = QMessageBox.question(
            self,
            self.tr("清理输出缓存"),
            self.tr(
                "以下目录中的全部缓存结果将被删除：\n{}\n\n"
                "下次运行将重新执行所有节点；已输出的最终视频不受影响。确定继续？"
            ).format(cache_dir),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.preview_panel.release_media()
        protected_keys = self.pin_store.protected_cache_keys()
        removed_paths: list[Path] = []
        failures = 0
        for child in list(cache_dir.iterdir()):
            if child.is_dir() and child.name in protected_keys:
                continue
            try:
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
                removed_paths.append(child)
            except OSError:
                failures += 1
        try:
            HistoryStore(self.workspace).release_under(
                removed_paths, status=DELETED, reason="cache-cleared"
            )
        except OSError:
            pass
        text = self.tr("已清理输出缓存")
        if protected_keys:
            text += self.tr("，保留了 {} 个历史节点固定的缓存项（约 {:.1f} MB）").format(
                len(protected_keys),
                self.pin_store.pinned_size() / (1024 * 1024),
            )
        if failures:
            text += self.tr("（{} 项失败）").format(failures)
        self._append_log("工作区", text)
        self._show_hint(text, "success" if not failures else "warning")

    @staticmethod
    def _clear_directory(directory) -> int:
        failures = 0
        for child in list(directory.iterdir()):
            try:
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
            except OSError:
                failures += 1
        return failures

    # ------------------------------------------------------------------ crash
    def _schedule_crash_dialog(self, path: Path | None) -> None:
        # Signals emitted by worker threads are delivered on the GUI thread.
        self.crash_dialog_requested.emit(path)

    def _show_crash(self, path: Path | None) -> None:
        if path is None:
            QMessageBox.critical(
                self,
                self.tr("发生严重错误"),
                self.tr(
                    "frame2x-app 遇到无法恢复的错误，即将关闭。崩溃日志无法写入。"
                ),
            )
        else:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices

            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Critical)
            box.setWindowTitle(self.tr("发生严重错误"))
            box.setText(
                self.tr("frame2x-app 遇到无法恢复的错误，即将关闭。崩溃日志已写入。")
            )
            box.setInformativeText(str(path))
            open_button = box.addButton(
                self.tr("打开日志目录"), QMessageBox.ButtonRole.ActionRole
            )
            copy_button = box.addButton(
                self.tr("复制诊断信息"), QMessageBox.ButtonRole.ActionRole
            )
            box.addButton(QMessageBox.StandardButton.Close)
            box.exec()
            if box.clickedButton() is open_button:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
            elif box.clickedButton() is copy_button:
                try:
                    QApplication.clipboard().setText(
                        path.read_text(encoding="utf-8")
                    )
                except OSError:
                    pass
        set_crash_callback(None)
        app = QApplication.instance()
        if app is not None:
            app.quit()

    # ------------------------------------------------------------------ misc
    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            self.tr("关于 frame2x-app"),
            self.tr(
                "frame2x-app {}\n\n节点式视频拆分 / 插帧 / 超分 / 编码工作台"
            ).format(__version__),
        )

    def closeEvent(self, event) -> None:
        LOGGER.info("main window close requested; running=%s", self._running)
        if self._running:
            reply = QMessageBox.question(
                self,
                self.tr("运行中"),
                self.tr("任务仍在运行，退出将取消当前任务。确定退出？"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            if self._scheduler is not None:
                self._scheduler.cancel()
            if self._thread is not None:
                self._thread.join(timeout=3.0)
        if not self._maybe_save():
            event.ignore()
            return
        self._release_session_pins()
        self.preview_controller.shutdown()
        self.canvas.close_active_popup()
        self._language_subscription.disconnect()
        self._translations.clear()
        set_crash_callback(None)
        self.session.finish()
        LOGGER.info("main window closed")
        event.accept()
