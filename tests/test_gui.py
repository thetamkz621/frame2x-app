from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

import json
import threading
import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QHelpEvent,
    QPalette,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QGraphicsSceneMouseEvent,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QToolTip,
)

from frame2x import (
    anime4kcpp,
    nodes,  # noqa: F401
    tools,
    vulkan,
)
from frame2x import capabilities as probe_api
from frame2x.capabilities import ProbeKind, affected_node_types
from frame2x.core.cache import OutputCache
from frame2x.core.data import FrameSequence, ImageItem, ImageSet, VideoData
from frame2x.core.execution_signature import execution_signatures
from frame2x.core.graph import (
    GROUP_INPUT_NODE,
    GROUP_OUTPUT_NODE,
    Edge,
    GroupDefinition,
    GroupEndpoint,
    NodeInstance,
    WorkflowGraph,
)
from frame2x.core.groups import (
    GroupPreset,
    expand_workflow,
    load_group_preset,
    save_group_preset,
)
from frame2x.core.registry import REGISTRY
from frame2x.core.scheduler import NodeRecord, NodeState, RunReport
from frame2x.core.session import SessionStore
from frame2x.core.settings import Settings, SettingsStore, UiSettings
from frame2x.gui import node_info, node_text, theme
from frame2x.gui.history import HistoryDialog
from frame2x.gui.main_window import MIN_WINDOW_SIZE, MainWindow
from frame2x.gui.notices import MAX_CARD_WIDTH, MIN_CARD_WIDTH
from frame2x.gui.path_list_editor import PathListEditor
from frame2x.gui.preview import PreviewPanel
from frame2x.gui.probe_runner import ProbeTaskRunner


def make_group_graph() -> WorkflowGraph:
    graph = WorkflowGraph()
    graph.groups["g1"] = GroupDefinition(
        id="g1",
        label="拆分组",
        inputs=(GroupEndpoint("video", "视频"),),
        outputs=(GroupEndpoint("frames", "帧序列"),),
        nodes=(NodeInstance("split", "frame_extract"),),
        edges=(
            Edge(GROUP_INPUT_NODE, "video", "split", "video"),
            Edge("split", "frames", GROUP_OUTPUT_NODE, "frames"),
        ),
    )
    graph.add_node("g1", node_id="group")
    return graph


def close_window(window) -> None:
    # avoid the "unsaved changes" modal dialog in a headless test run
    window._dirty = False
    window.close()
    # Hidden top-level windows stay alive through Qt signal connections and
    # pile up across the suite; delete the C++ side right away.
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
    QCoreApplication.processEvents()


def wait_until(app, predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def send_wheel(canvas, position: QPoint, delta_y: int = -120) -> None:
    event = QWheelEvent(
        QPointF(position),
        QPointF(canvas.viewport().mapToGlobal(position)),
        QPoint(),
        QPoint(0, delta_y),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.ScrollUpdate,
        False,
    )
    QApplication.sendEvent(canvas.viewport(), event)
    QApplication.processEvents()


def right_press_node(item) -> None:
    from frame2x.gui.node_item import NodeItem

    scene_pos = item.mapToScene(
        QPointF(NodeItem.WIDTH / 2.0, NodeItem.HEADER_H / 2.0)
    )
    event = QGraphicsSceneMouseEvent(QEvent.Type.GraphicsSceneMousePress)
    event.setButton(Qt.MouseButton.RightButton)
    event.setButtons(Qt.MouseButton.RightButton)
    event.setScenePos(scene_pos)
    event.setPos(item.mapFromScene(scene_pos))
    event.setButtonDownScenePos(Qt.MouseButton.RightButton, scene_pos)
    item.mousePressEvent(event)


def send_context_menu(canvas, scene_pos: QPointF) -> None:
    point = canvas.mapFromScene(scene_pos)
    event = QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse,
        point,
        canvas.viewport().mapToGlobal(point),
    )
    canvas.contextMenuEvent(event)


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance()
    if instance is None:
        instance = QApplication([])
    return instance


@pytest.fixture(autouse=True)
def reset_theme(app):
    theme.apply(app, "dark")
    yield
    theme.apply(app, "dark")


@pytest.fixture(autouse=True)
def ready_environment(monkeypatch, tmp_path):
    """Keep window tests independent from locally installed external tools."""
    report = tools.EnvironmentReport(
        settings_path=tmp_path / "settings.json",
        settings_error="",
        tools=(),
    )

    def check_environment(refresh=False):
        return report

    monkeypatch.setattr(tools, "check_environment", check_environment)


def test_window_builds_demo(app):
    window = MainWindow()
    try:
        assert len(window.canvas.node_items) == 5
        assert len(window.canvas.edge_items) == 5
        assert window.log_view.font().families() == theme.editor_font().families()
        assert window.preview_panel.image.text() == "选择要预览的节点"
        assert window.canvas.graph.validate(window.registry) == []
        assert window.action_open_logs.text() == "打开日志目录"
        split_def = window.registry.require("frame_extract")
        assert [port.type for port in split_def.outputs] == ["frame_sequence", "audio"]
        assert split_def.output_port("frames").optional is False
        assert split_def.output_port("audio").optional is True
        encode_def = window.registry.require("encode_video")
        assert encode_def.input_port("audio").type == "audio"
        split = next(n for n in window.canvas.graph.nodes.values() if n.type == "frame_extract")
        template = window.canvas.node_items[split.id]._param_editors["template"]
        assert template.font().families() == theme.editor_font().families()
        encode = next(n for n in window.canvas.graph.nodes.values() if n.type == "encode_video")
        encode_item = window.canvas.node_items[encode.id]
        video_layout = encode_item._section_layout["video"]
        audio_layout = encode_item._section_layout["audio"]
        audio_port_y = encode_item.port_center("audio", True).y()
        assert video_layout["param_y"] + video_layout["param_height"] < audio_port_y
        assert audio_layout["param_y"] > audio_port_y
    finally:
        close_window(window)


def test_probe_runner_delivers_failure_on_gui_thread(app, monkeypatch):
    monkeypatch.setattr(
        probe_api,
        "probe_current",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    runner = ProbeTaskRunner()
    failures: list[tuple[ProbeKind, str, bool]] = []
    runner.failed.connect(
        lambda kind, message: failures.append(
            (kind, message, threading.current_thread() is threading.main_thread())
        )
    )

    assert runner.start(ProbeKind.ANIME4KCPP) is True
    assert wait_until(app, lambda: bool(failures))
    assert failures == [(ProbeKind.ANIME4KCPP, "boom", True)]
    assert not runner.running(ProbeKind.ANIME4KCPP)


def test_probe_runner_coalesces_and_delivers_on_gui_thread(app, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    worker_threads: list[str] = []
    snapshot = object()

    def fake_probe(kind, *, force=False):
        worker_threads.append(threading.current_thread().name)
        assert kind is ProbeKind.FFMPEG
        assert force is False
        started.set()
        assert release.wait(timeout=2.0)
        return snapshot

    monkeypatch.setattr(probe_api, "probe_current", fake_probe)
    runner = ProbeTaskRunner()
    results: list[tuple[ProbeKind, object, bool]] = []
    runner.finished.connect(
        lambda kind, result: results.append(
            (kind, result, threading.current_thread() is threading.main_thread())
        )
    )

    assert runner.start(ProbeKind.FFMPEG) is True
    assert runner.start(ProbeKind.FFMPEG) is False
    assert started.wait(timeout=2.0)
    release.set()
    assert wait_until(app, lambda: bool(results))
    assert results == [(ProbeKind.FFMPEG, snapshot, True)]
    assert worker_threads == ["frame2x-probe-ffmpeg"]
    assert not runner.running(ProbeKind.FFMPEG)


def test_startup_schedules_only_ffmpeg_and_anime_probes(app):
    window = MainWindow()
    calls: list[ProbeKind] = []
    try:
        window._start_probe = (
            lambda kind, *, force=False: calls.append(kind)
        )
        window._start_startup_probes()
        assert calls == [ProbeKind.FFMPEG, ProbeKind.ANIME4KCPP]
    finally:
        close_window(window)


def test_startup_log_omits_ready_environment_and_hardware_probe(
    app, tmp_path, monkeypatch
):
    report = tools.EnvironmentReport(
        settings_path=tmp_path / "settings.json",
        settings_error="",
        tools=(
            tools.ToolStatus(
                "ffmpeg",
                "FFmpeg",
                tmp_path / "ffmpeg",
                "app-tools",
            ),
            tools.ToolStatus(
                "rife",
                "RIFE",
                tmp_path / "rife",
                "app-tools",
                models=(tmp_path / "model",),
            ),
        ),
    )
    monkeypatch.setattr(tools, "check_environment", lambda refresh=False: report)

    window = MainWindow()
    try:
        assert window._environment_report is report
        assert window.log_view.toPlainText() == ""

        window._on_probe_finished(
            ProbeKind.FFMPEG,
            tools.HardwareCapabilities(encoders={}),
        )
        assert window.log_view.toPlainText() == ""

        window._on_probe_finished(
            ProbeKind.FFMPEG,
            tools.HardwareCapabilities(
                encoders={"h264_nvenc": frozenset({"yuv420p"})}
            ),
        )
        assert window.log_view.toPlainText() == ""
    finally:
        close_window(window)


def test_startup_log_only_lists_missing_environment_items(
    app, tmp_path, monkeypatch
):
    missing_binary = tools.ToolStatus(
        "rife",
        "RIFE",
        None,
        "search",
        error="未找到可执行文件",
    )
    missing_models = tools.ToolStatus(
        "realcugan",
        "Real-CUGAN",
        tmp_path / "realcugan",
        "settings",
        error="未找到模型目录（需包含 .param）",
    )
    invalid_env = tools.ToolStatus(
        "dain",
        "DAIN",
        None,
        "env",
        error="环境变量 FRAME2X_DAIN 指定的文件不存在",
    )
    report = tools.EnvironmentReport(
        settings_path=tmp_path / "settings.json",
        settings_error="无法解析设置文件",
        tools=(
            tools.ToolStatus(
                "ffmpeg",
                "FFmpeg",
                tmp_path / "ffmpeg",
                "app-tools",
                models=(tmp_path / "models",),
            ),
            missing_binary,
            missing_models,
            invalid_env,
        ),
    )
    monkeypatch.setattr(tools, "check_environment", lambda refresh=False: report)

    window = MainWindow()
    try:
        text = window.log_view.toPlainText()
        messages = [
            line.split("[环境] ", 1)[1]
            for line in text.splitlines()
            if "[环境] " in line
        ]
        assert messages == [
            "设置文件错误: 无法解析设置文件",
            "RIFE 不可用：未找到可执行文件",
            "Real-CUGAN 不可用：未找到模型目录（需包含 .param）",
            "DAIN 不可用：环境变量 FRAME2X_DAIN 指定的文件不存在",
        ]
        assert "FFmpeg" not in text
        assert str(tmp_path) not in text
        assert "[search]" not in text
        assert "[settings]" not in text
        assert "模型 1 个" not in text
        assert "设置文件:" not in text
        assert "工作区:" not in text

        before_refresh = window.log_view.toPlainText()
        window._refresh_environment()
        assert window.log_view.toPlainText() == before_refresh
    finally:
        close_window(window)


def test_node_canvas_parents_parameter_widgets_before_visibility(app, monkeypatch):
    from PySide6.QtWidgets import QWidget

    from frame2x.core.demo import demo_graph
    from frame2x.gui.canvas import NodeCanvas
    from frame2x.gui.node_item import NodeItem

    monkeypatch.setattr(vulkan, "list_vulkan_devices", lambda: ())
    original_set_visible = QWidget.setVisible
    original_build_parameters = NodeItem._build_parameters
    in_build_parameters = False
    visibility_calls: list[bool] = []
    visible_without_parent: list[str] = []

    def tracked_build_parameters(self, params):
        nonlocal in_build_parameters
        in_build_parameters = True
        try:
            return original_build_parameters(self, params)
        finally:
            in_build_parameters = False

    def tracked_set_visible(self, visible):
        if in_build_parameters:
            visibility_calls.append(bool(visible))
            if visible and self.parent() is None:
                visible_without_parent.append(type(self).__name__)
        return original_set_visible(self, visible)

    monkeypatch.setattr(NodeItem, "_build_parameters", tracked_build_parameters)
    monkeypatch.setattr(QWidget, "setVisible", tracked_set_visible)
    NodeCanvas(demo_graph(), REGISTRY)

    assert any(visibility_calls)
    assert visible_without_parent == []


def test_stale_session_notice_offers_log_directory(app, tmp_path):
    SessionStore(tmp_path / "workspace").start()

    window = MainWindow()
    try:
        toast = next(
            item
            for item in window.notices.toasts()
            if "上次未正常退出" in item.text
        )
        assert toast.is_sticky()
        assert toast.log_directory_button is not None
        assert toast.log_directory_button.text() == "打开日志目录"
    finally:
        close_window(window)


def test_worker_crash_callback_is_delivered_on_gui_thread(app, monkeypatch):
    calls: list[tuple[str, Path | None]] = []

    def capture_crash(_window, path):
        calls.append((threading.current_thread().name, path))

    monkeypatch.setattr(MainWindow, "_show_crash", capture_crash)
    window = MainWindow()
    try:
        report = Path("/tmp/crash-test.log")
        worker = threading.Thread(
            target=window._schedule_crash_dialog,
            args=(report,),
            name="crash-worker",
        )
        worker.start()
        worker.join()
        QTest.qWait(50)

        assert calls == [(threading.main_thread().name, report)]
    finally:
        close_window(window)


def test_crash_dialog_requests_application_exit(app, tmp_path, monkeypatch):
    quits: list[bool] = []
    monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: quits.append(True)))
    monkeypatch.setattr(QMessageBox, "exec", lambda _box: 0)
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda *_args: QMessageBox.StandardButton.Close),
    )
    window = MainWindow()
    try:
        path = tmp_path / "crash.log"
        path.write_text("traceback", encoding="utf-8")
        window._show_crash(path)
        window._show_crash(None)
        assert quits == [True, True]
    finally:
        close_window(window)


def test_realcugan_choices_follow_the_model(app, tmp_path, monkeypatch):
    from frame2x import tools as tools_module

    pro = tmp_path / "models-pro"
    pro.mkdir()
    for name in (
        "up2x-no-denoise.param",
        "up2x-conservative.param",
        "up2x-denoise3x.param",
        "up3x-no-denoise.param",
        "up3x-conservative.param",
        "up3x-denoise3x.param",
    ):
        (pro / name).write_bytes(b"")
    se = tmp_path / "models-se"
    se.mkdir()
    for name in (
        "up2x-no-denoise.param",
        "up2x-conservative.param",
        "up2x-denoise1x.param",
        "up2x-denoise2x.param",
        "up2x-denoise3x.param",
        "up3x-no-denoise.param",
        "up3x-conservative.param",
        "up3x-denoise3x.param",
        "up4x-no-denoise.param",
        "up4x-conservative.param",
        "up4x-denoise3x.param",
    ):
        (se / name).write_bytes(b"")
    monkeypatch.setattr(
        tools_module,
        "model_choice_pairs",
        lambda _kind: [("models-pro", str(pro)), ("models-se", str(se))],
    )

    window = MainWindow()
    try:
        item = next(
            item
            for item in window.canvas.node_items.values()
            if item.node.type == "realcugan"
        )
        model = item._param_editors["model"]
        scale = item._param_editors["scale"]
        denoise = item._param_editors["denoise"]

        assert [scale.itemData(index) for index in range(scale.count())] == ["2", "3"]
        assert [denoise.itemData(index) for index in range(denoise.count())] == [
            "-1",
            "0",
            "3",
        ]
        syncgap = item._param_editors["syncgap"]
        assert [syncgap.itemData(index) for index in range(syncgap.count())] == [
            "0",
            "1",
            "2",
            "3",
        ]
        assert syncgap.currentData() == "2"
        jobs = item._param_editors["jobs"]
        assert jobs.text() == ""
        assert jobs.placeholderText() == "自动"
        assert jobs.validator() is not None

        model.setCurrentIndex(model.findData(str(se)))
        assert [scale.itemData(index) for index in range(scale.count())] == [
            "2",
            "3",
            "4",
        ]
        assert [denoise.itemData(index) for index in range(denoise.count())] == [
            "-1",
            "0",
            "1",
            "2",
            "3",
        ]

        scale.setCurrentIndex(scale.findData("4"))
        assert [denoise.itemData(index) for index in range(denoise.count())] == [
            "-1",
            "0",
            "3",
        ]

        denoise.setCurrentIndex(denoise.findData("1"))
        model.setCurrentIndex(model.findData(str(pro)))
        assert item.node.parameters["scale"] == "2"
        assert item.node.parameters["denoise"] == "-1"
    finally:
        close_window(window)


def test_preview_prompt_survives_the_initial_layout(app):
    window = MainWindow()
    try:
        window.show()
        QCoreApplication.processEvents()
        assert window.preview_panel.image.text() == "选择要预览的节点"
    finally:
        close_window(window)


def test_run_lock_makes_canvas_read_only(app):
    from frame2x.gui.node_item import NodeItem

    window = MainWindow()
    try:
        canvas = window.canvas
        rife = next(node for node in canvas.graph.nodes.values() if node.type == "rife")
        item = canvas.node_items[rife.id]
        item.setSelected(True)
        before_count = len(canvas.graph.nodes)

        window._running = True
        window._set_run_edit_lock(True)

        assert canvas.run_locked
        assert not item.flags() & NodeItem.GraphicsItemFlag.ItemIsMovable
        assert all(not proxy.isEnabled() for proxy in item._param_proxies)
        assert not canvas.copy_selection()
        assert canvas.add_node("realcugan") is None
        canvas.delete_selected()
        assert len(canvas.graph.nodes) == before_count
        assert not window.action_copy.isEnabled()
        assert not window.action_paste.isEnabled()
        assert not window.action_undo.isEnabled()
        assert not window.action_redo.isEnabled()
        assert not window.action_history.isEnabled()
        assert not window.action_align_left.isEnabled()
        assert not window.action_distribute_h.isEnabled()
        assert not window.action_cleanup.isEnabled()
        assert not window.action_cleanup_cache.isEnabled()
        assert not window.add_button.isEnabled()
        assert window.action_new.isEnabled()
        assert window.action_open.isEnabled()
        assert window.action_demo.isEnabled()

        window._running = False
        window._set_run_edit_lock(False)
        assert not canvas.run_locked
        assert canvas.add_node("realcugan") is not None
    finally:
        close_window(window)


def test_run_interrupting_document_action_waits_for_finish(app, monkeypatch):
    window = MainWindow()
    try:
        cancelled = []

        class FakeScheduler:
            def cancel(self):
                cancelled.append(True)

        completed = []
        window._running = True
        window._scheduler = FakeScheduler()
        window._set_run_edit_lock(True)
        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
        )
        window._request_document_action("新建", lambda: completed.append(True))
        assert cancelled == [True]
        assert window._pending_document_action is not None
        assert completed == []

        window._on_run_finished(
            {"report": None, "state": "cancelled", "error": ""}
        )
        app.processEvents()
        assert completed == [True]
        assert window._pending_document_action is None
        assert not window.canvas.run_locked
    finally:
        close_window(window)


def test_add_and_delete_node(app):
    window = MainWindow()
    try:
        before = len(window.canvas.node_items)
        node_id = window.canvas.add_node("realcugan")
        assert node_id is not None
        assert len(window.canvas.node_items) == before + 1
        window.canvas.delete_nodes([node_id])
        assert len(window.canvas.node_items) == before
    finally:
        close_window(window)


def test_dark_theme_uses_light_text_on_dark_fields(app):
    window = MainWindow()
    try:
        palette = app.palette()
        assert palette.color(QPalette.ColorRole.Window).lightness() < 70
        assert palette.color(QPalette.ColorRole.Base).lightness() < 70
        assert palette.color(QPalette.ColorRole.WindowText).lightness() > 170
        assert palette.color(QPalette.ColorRole.Text).lightness() > 170
        assert palette.color(QPalette.ColorRole.ButtonText).lightness() > 170
        assert app.styleSheet() == theme.STYLESHEET
        assert 'QPlainTextEdit[contextMenuActive="true"]' in app.styleSheet()
        assert "QPlainTextEdit:focus" in app.styleSheet()
        assert 'QSpinBox[contextMenuActive="true"]' in app.styleSheet()
        assert 'QComboBox:disabled[contextMenuActive="true"]' in app.styleSheet()
        encode = next(
            n for n in window.canvas.graph.nodes.values() if n.type == "encode_video"
        )
        combo = window.canvas.node_items[encode.id]._param_widget.findChild(QComboBox)
        assert combo is not None
        assert combo.palette().color(QPalette.ColorRole.Text).lightness() > 170

        source = next(
            n for n in window.canvas.graph.nodes.values() if n.type == "video_source"
        )
        source_widget = window.canvas.node_items[source.id]._param_widget
        edit = source_widget.findChild(QLineEdit)
        browse = source_widget.findChild(QPushButton)
        assert edit is not None and browse is not None
        assert browse.height() == edit.height()
        assert browse.width() >= browse.sizeHint().width()
    finally:
        close_window(window)


def test_ncnn_node_build_resolves_device_choices(app, monkeypatch):
    calls: list[bool] = []
    monkeypatch.setattr(
        vulkan, "list_vulkan_devices", lambda: calls.append(True) or ()
    )
    window = MainWindow()
    try:
        assert calls
    finally:
        close_window(window)


def test_theme_switch_updates_palette_and_canvas(app, monkeypatch):
    monkeypatch.setattr(theme, "save_mode", lambda mode: None)
    window = MainWindow()
    try:
        assert theme.current_mode() == "dark"
        assert window.action_theme_dark.isChecked()
        assert not window.action_theme_light.isChecked()

        source = next(
            n for n in window.canvas.graph.nodes.values() if n.type == "video_source"
        )
        old_item = window.canvas.node_items[source.id]

        window.set_theme("light")
        assert theme.current_mode() == "light"
        assert window.action_theme_light.isChecked()
        assert not window.action_theme_dark.isChecked()
        light = app.palette()
        assert light.color(QPalette.ColorRole.Window).lightness() > 200
        assert light.color(QPalette.ColorRole.WindowText).lightness() < 80
        assert theme.NODE_BODY == "#ffffff"
        assert window.canvas.node_items[source.id] is not old_item
        assert window.canvas.node_items[source.id]._info_panel is not None

        window.set_theme("dark")
        assert theme.current_mode() == "dark"
        assert window.action_theme_dark.isChecked()
        assert app.palette().color(QPalette.ColorRole.Window).lightness() < 70
    finally:
        theme.apply(app, "dark")
        close_window(window)


def test_video_source_info_panel(app, tmp_path, monkeypatch):
    def fake_from_path(cls, path):
        return VideoData(
            path=tmp_path / "clip.mp4",
            width=1920,
            height=1080,
            fps=23.976,
            frame_count=240,
            duration=10.0,
            has_audio=True,
            audio_codec="aac",
            codec="h264",
        )

    monkeypatch.setattr(node_info.VideoData, "from_path", classmethod(fake_from_path))
    window = MainWindow()
    try:
        source = next(
            n for n in window.canvas.graph.nodes.values() if n.type == "video_source"
        )
        item = window.canvas.node_items[source.id]
        panel = item._info_panel
        assert panel is not None
        assert panel.name.text() == "未选择视频"

        missing = tmp_path / (
            "this is a very long missing video file name with many words "
            "to force three lines.mp4"
        )
        item._set_param("path", str(missing))
        QTest.qWait(450)
        assert panel.name.text() == "无法解析视频"
        assert not panel.error.isHidden()
        required = panel.error.heightForWidth(panel.error.width())
        assert panel.error.height() >= required
        assert panel.error.geometry().bottom() <= panel.height() - 7
        editor = panel._path_editor()
        assert editor is not None and "#e06c75" in editor.styleSheet()

        valid = tmp_path / "clip.mp4"
        valid.write_bytes(b"")
        item._set_param("path", str(valid))
        QTest.qWait(450)
        assert panel.name.text() == "clip.mp4"
        assert not panel.grid_widget.isHidden()
        assert panel.error.isHidden()
        assert panel._values["resolution"].text() == "1920×1080"
        assert panel._values["audio"].text() == "AAC"
        assert editor.styleSheet() == ""
    finally:
        close_window(window)


def test_incompatible_connection_is_kept_as_error(app):
    window = MainWindow()
    try:
        graph = window.canvas.graph
        source = next(n for n in graph.nodes.values() if n.type == "video_source")
        encode = next(n for n in graph.nodes.values() if n.type == "encode_video")
        existing = next(
            e
            for e in graph.edges
            if e.target_node == encode.id and e.target_port == "frames"
        )
        assert existing.enabled
        error = window.canvas.connect_ports(source.id, "video", encode.id, "frames")
        assert error is None
        connections = [
            e
            for e in graph.edges
            if e.target_node == encode.id and e.target_port == "frames"
        ]
        assert len(connections) == 1
        edge = connections[0]
        assert edge.source_node == source.id
        assert not edge.enabled
        assert existing.id not in {item.id for item in graph.edges}
        first_id = edge.id
        assert window.canvas.connect_ports(
            source.id, "video", encode.id, "frames"
        ) is None
        connections = [
            e
            for e in graph.edges
            if e.target_node == encode.id and e.target_port == "frames"
        ]
        assert len(connections) == 1
        edge = connections[0]
        assert edge.id != first_id
        item = next(
            candidate
            for candidate in window.canvas.edge_items
            if candidate.edge.id == edge.id
        )
        assert item.state == "invalid"
        assert item.summary == "端口类型不匹配"
        assert item.toolTip() == "端口类型不匹配"
        assert item.pen().style() == Qt.PenStyle.DashLine
        assert item.pen().color() == QColor(theme.ERROR)
        assert item.zValue() < min(
            window.canvas.node_items[source.id].zValue(),
            window.canvas.node_items[encode.id].zValue(),
        )
        overlay = window.canvas._badge_overlay
        assert overlay is not None
        assert overlay.zValue() > max(
            window.canvas.node_items[source.id].zValue(),
            window.canvas.node_items[encode.id].zValue(),
        )
        item.setSelected(True)
        assert not item._label_rect().isEmpty()
        assert item.boundingRect().contains(item._label_rect())
    finally:
        close_window(window)


def test_port_connection_hit_area_selects_the_nearest_port(app):
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        graph = WorkflowGraph()
        graph.add_node("frame_extract", node_id="split", position=(0, 0))
        window.canvas.set_graph(graph)
        app.processEvents()
        item = window.canvas.node_items["split"]
        frames = item.port_center("frames", False)
        audio = item.port_center("audio", False)
        assert frames is not None and audio is not None

        forgiving = frames + QPointF(16.0, 0.0)
        assert item.shape().contains(forgiving)
        assert item.port_at(forgiving) == ("frames", False)
        viewport_point = window.canvas.mapFromScene(item.mapToScene(forgiving))
        assert window.canvas.viewport().rect().contains(viewport_point)
        QTest.mousePress(
            window.canvas.viewport(),
            Qt.MouseButton.LeftButton,
            pos=viewport_point,
        )
        assert window.canvas.link_active
        QTest.mouseRelease(
            window.canvas.viewport(),
            Qt.MouseButton.LeftButton,
            pos=viewport_point,
        )
        assert not window.canvas.link_active

        toward_audio = QPointF(frames.x(), frames.y() + 14.0)
        assert item.port_at(toward_audio) == ("audio", False)
        assert item.port_at(frames + QPointF(19.0, 0.0)) is None
    finally:
        close_window(window)


def test_connection_guide_snaps_to_a_nearby_compatible_port(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        graph = WorkflowGraph()
        graph.add_node("video_source", node_id="source", position=(0, 0))
        graph.add_node("frame_extract", node_id="split", position=(400, 0))
        canvas.set_graph(graph)
        app.processEvents()

        source = canvas.node_items["source"]
        split = canvas.node_items["split"]
        split_center = split.port_center("video", True)
        assert split_center is not None
        canvas.begin_link(source, "video", False)
        assert canvas.link_active

        cursor_scene = split.mapToScene(split_center + QPointF(12.0, 0.0))
        canvas.update_link(cursor_scene)
        path = canvas._link_item.path()
        assert path.pointAtPercent(1.0) == split.mapToScene(split_center)

        free_scene = split.mapToScene(split_center + QPointF(30.0, 0.0))
        canvas.update_link(free_scene)
        assert canvas._link_item.path().pointAtPercent(1.0) == free_scene
        canvas.cancel_link()
    finally:
        close_window(window)


def test_connection_guide_and_edges_use_opposite_node_stacking(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        graph = WorkflowGraph()
        graph.add_node("video_source", node_id="source", position=(0, 0))
        graph.add_node("frame_extract", node_id="split", position=(400, 0))
        canvas.set_graph(graph)
        app.processEvents()

        source = canvas.node_items["source"]
        split = canvas.node_items["split"]
        source.setSelected(True)
        canvas.begin_link(source, "video", False)
        assert canvas._link_item is not None
        assert canvas._link_item.zValue() > max(
            source.zValue(), split.zValue()
        )

        target = split.port_center("video", True)
        assert target is not None
        canvas.finish_link(split.mapToScene(target))
        assert len(canvas.edge_items) == 1
        edge = canvas.edge_items[0]
        assert edge.zValue() < min(source.zValue(), split.zValue())
    finally:
        close_window(window)


def test_parameter_edit_marks_node_stale(app):
    window = MainWindow()
    try:
        graph = window.canvas.graph
        rife = next(n for n in graph.nodes.values() if n.type == "rife")
        item = window.canvas.node_items[rife.id]
        window.canvas.set_node_state(rife.id, "succeeded", "done")
        item._set_param("multiplier", "4")
        assert rife.parameters["multiplier"] == "4"
        assert window.canvas.node_states[rife.id][0] == "stale"
    finally:
        close_window(window)


def test_group_state_uses_inner_dependency_signatures(app):
    window = MainWindow()
    try:
        graph = make_group_graph()
        window.canvas.set_graph(graph)
        expanded, _ = expand_workflow(graph)
        signatures = execution_signatures(expanded, window.registry)
        records = {
            node_id: NodeRecord(
                node_id,
                node_id,
                NodeState.SUCCEEDED,
                "done",
                execution_signature=signature,
            )
            for node_id, signature in signatures.items()
        }
        window.canvas.record_execution_snapshots(records)
        window.canvas.set_node_state("group", "succeeded", "done")
        assert window.canvas.enter_group("group")
        window.canvas.set_node_state("split", "succeeded", "done")
        split_item = window.canvas.node_items["split"]
        split_item._set_param("start", 1.0)
        assert window.canvas.node_states["split"][0] == "stale"
        assert window.canvas.exit_group()
        assert window.canvas.node_states["group"][0] == "stale"

        assert window.canvas.enter_group("group")
        window.canvas.node_items["split"]._set_param("start", 0.0)
        assert window.canvas.exit_group()
        assert window.canvas.node_states["group"][0] == "succeeded"
    finally:
        close_window(window)


def test_stale_state_tracks_dependency_signatures_and_reverts(app):
    window = MainWindow()
    try:
        graph = window.canvas.graph
        signatures = execution_signatures(graph, window.registry)
        records = {
            node_id: NodeRecord(
                node_id,
                node.label if hasattr(node, "label") else node_id,
                NodeState.SUCCEEDED,
                "done",
                execution_signature=signatures[node_id],
            )
            for node_id, node in graph.nodes.items()
        }
        window.canvas.record_execution_snapshots(records)
        for node_id in graph.nodes:
            window.canvas.set_node_state(node_id, "succeeded", "done")

        rife = next(node for node in graph.nodes.values() if node.type == "rife")
        split = next(node for node in graph.nodes.values() if node.type == "frame_extract")
        realcugan = next(node for node in graph.nodes.values() if node.type == "realcugan")
        encode = next(node for node in graph.nodes.values() if node.type == "encode_video")
        rife_item = window.canvas.node_items[rife.id]

        rife_item._set_param("multiplier", "4")
        assert window.canvas.node_states[rife.id][0] == "stale"
        assert window.canvas.node_states[realcugan.id][0] == "stale"
        assert window.canvas.node_states[encode.id][0] == "stale"
        assert window.canvas.node_states[split.id][0] == "succeeded"

        rife_item._set_param("multiplier", "2")
        assert window.canvas.node_states[rife.id][0] == "succeeded"
        assert window.canvas.node_states[realcugan.id][0] == "succeeded"
        assert window.canvas.node_states[encode.id][0] == "succeeded"

        rife_item._set_param("jobs", "1:2:2")
        assert window.canvas.node_states[rife.id][0] == "succeeded"
    finally:
        close_window(window)


def test_load_replaces_canvas(app, tmp_path):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        graph.add_node("video_source", position=(10, 20))
        path = graph.save(tmp_path / "one.json")
        window.canvas.set_graph(WorkflowGraph.load(path))
        assert len(window.canvas.node_items) == 1
        assert len(window.canvas.edge_items) == 0
    finally:
        close_window(window)


def make_frame_sequence(directory, count=1):
    directory.mkdir(parents=True, exist_ok=True)
    pixmap = QPixmap(32, 18)
    pixmap.fill(QColor("#336699"))
    for number in range(1, count + 1):
        assert pixmap.save(str(directory / f"frame_{number:08d}.png"))
    return FrameSequence(
        directory=directory,
        fps=12.0,
        width=32,
        height=18,
        frame_count=count,
        pattern="frame_%08d.png",
        first_number=1,
        contiguous=True,
    )


def test_preview_panel_shows_the_first_frame(app, tmp_path):
    frames = make_frame_sequence(tmp_path / "frames")
    panel = PreviewPanel()
    try:
        panel.resize(320, 320)
        panel.show()
        app.processEvents()
        panel.show_frames("RIFE", frames)
        assert wait_until(app, lambda: not panel.image.pixmap().isNull())
        pixmap = panel.image.pixmap()
        assert pixmap is not None and not pixmap.isNull()
        assert "1 帧" in panel.detail.text()
        assert "32x18" in panel.detail.text()

        panel.show_message("没有输出")
        assert panel.image.pixmap().isNull()
        assert "没有输出" in panel.image.text()
    finally:
        panel.close()


def test_preview_panel_shows_image_sets(app, tmp_path):
    paths = []
    for name, color in (("first.png", "#336699"), ("second.png", "#996633")):
        path = tmp_path / name
        pixmap = QPixmap(24, 16)
        pixmap.fill(QColor(color))
        assert pixmap.save(str(path))
        paths.append(path)
    images = ImageSet(
        items=tuple(ImageItem(path, 24, 16, path.name) for path in paths)
    )
    panel = PreviewPanel()
    try:
        panel.resize(320, 320)
        panel.show()
        app.processEvents()
        panel.show_images("图片输入", images)
        assert wait_until(app, lambda: not panel.image.pixmap().isNull())
        assert panel.image.pixmap() is not None
        assert not panel.image.pixmap().isNull()
        assert "2 张图片" in panel.detail.text()
        assert "24x16" in panel.detail.text()
    finally:
        panel.close()


def test_image_nodes_support_realcugan_and_export_chain(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        graph.add_node("image_input", node_id="source")
        upscale = graph.add_node("realcugan", node_id="upscale")
        upscale.variant = "images"
        graph.add_node("image_export", node_id="export")
        window.canvas.set_graph(graph)

        assert window.canvas.connect_ports(
            "source", "images", "upscale", "images"
        ) is None
        assert window.canvas.connect_ports(
            "upscale", "images", "export", "images"
        ) is None
        assert len(window.canvas.edge_items) == 2
    finally:
        close_window(window)


def test_image_input_node_shows_variant_controls_and_editors(app):
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        node_id = window.canvas.add_node("image_input")
        app.processEvents()
        item = window.canvas.node_items[node_id]

        assert item._variant_combo is not None
        assert "path" in item._param_editors

        window.canvas.set_node_variant(node_id, "queue")
        app.processEvents()
        item = window.canvas.node_items[node_id]
        assert isinstance(item._param_editors["paths"], PathListEditor)

        window.canvas.set_node_variant(node_id, "folder")
        app.processEvents()
        item = window.canvas.node_items[node_id]
        assert "directory" in item._param_editors
        assert "recursive" in item._param_editors
    finally:
        close_window(window)


def test_extra_ncnn_nodes_expose_their_parameter_editors(app):
    window = MainWindow()
    try:
        expected = {
            "anime4kcpp": {
                "model",
                "scale",
                "image_format",
                "processor",
                "device",
                "threads",
            },
            "realesrgan": {"model", "scale", "gpu"},
            "realsr": {"model", "scale", "gpu"},
            "srmd": {"model", "scale", "noise", "gpu"},
            "waifu2x": {"model", "scale", "noise", "gpu"},
            "cain": {"model", "gpu"},
            "dain": {"model", "tile", "gpu"},
            "ifrnet": {"model", "multiplier", "tta", "uhd", "gpu"},
        }
        for node_type, params in expected.items():
            node_id = window.canvas.add_node(node_type)
            app.processEvents()
            item = window.canvas.node_items[node_id]
            assert params <= set(item._param_editors)
            if node_type in {"anime4kcpp", "realesrgan", "realsr", "srmd", "waifu2x"}:
                assert item._variant_combo is not None
    finally:
        close_window(window)


def test_node_parameter_help_is_applied_to_controls(app, monkeypatch):
    monkeypatch.setattr(vulkan, "list_vulkan_devices", lambda: ())
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        graph.add_node("frame_extract", node_id="split")
        graph.add_node("rife", node_id="rife")
        graph.add_node("encode_video", node_id="encode")
        images = graph.add_node("image_input", node_id="images")
        images.variant = "queue"
        graph.add_node("image_export", node_id="export")
        window.canvas.set_graph(graph)
        app.processEvents()

        split = window.canvas.node_items["split"]
        vfr_help = node_text.translate(
            "转为 CFR 会增删帧以保持音画同步；保留平均帧率不增删帧，"
            "但可能导致音画不同步；拒绝则直接报错。"
        )
        vfr_combo = split.param_editor("vfr_policy")
        assert split._param_labels["vfr_policy"].toolTip() == vfr_help
        assert vfr_combo.toolTip() == f"{vfr_help}\n{vfr_combo.currentText()}"
        vfr_combo.setCurrentIndex(vfr_combo.findData("reject"))
        app.processEvents()
        assert vfr_combo.toolTip() == f"{vfr_help}\n{vfr_combo.currentText()}"

        rife = window.canvas.node_items["rife"]
        assert rife.param_editor("tta").toolTip() == node_text.translate(
            "翻转、转置画面并多次推理取平均，可能改善细节，但会明显变慢。"
        )
        gpu_help = node_text.translate("自动使用默认 Vulkan 设备。")
        selector = rife.param_editor("gpu")
        assert selector.toolTip() == gpu_help
        assert selector._combo.toolTip() == (
            f"{gpu_help}\n{selector._combo.currentText()}"
        )

        encode = window.canvas.node_items["encode"]
        crf_help = node_text.translate("数值越低，目标画质越高，文件通常越大。")
        assert encode.param_editor("crf").toolTip() == crf_help
        assert encode._param_labels["crf"].toolTip() == crf_help
        assert encode.param_editor("extra_args").toolTip() == node_text.translate(
            "追加到 FFmpeg 输出参数。不支持管道、重定向等 shell 语法。"
        )
        codec_combo = encode.param_editor("codec")
        assert codec_combo.toolTip() == codec_combo.currentText()

        images_item = window.canvas.node_items["images"]
        list_help = node_text.translate(
            "列表顺序即处理与导出顺序；新内容追加到末尾，可拖放、右键移动或排序。"
        )
        paths_editor = images_item.param_editor("paths")
        assert paths_editor.toolTip() == list_help
        assert paths_editor.list_widget.toolTip() == list_help

        export = window.canvas.node_items["export"]
        assert export.param_editor("include_index").toolTip() == node_text.translate(
            "序号作为前缀。重名时自动追加后缀。"
        )
    finally:
        close_window(window)


def test_canvas_tooltips_use_global_style_at_cursor(app, monkeypatch):
    monkeypatch.setattr(vulkan, "list_vulkan_devices", lambda: ())
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        graph.add_node("frame_extract", node_id="split")
        window.canvas.set_graph(graph)
        window.show()
        app.processEvents()

        item = window.canvas.node_items["split"]
        widgets = (item._param_labels["format"], item.param_editor("format"))
        cursor_pos = QPoint(300, 300)
        styles = []
        origins = []
        for widget in widgets:
            event = QHelpEvent(QEvent.Type.ToolTip, QPoint(5, 5), cursor_pos)
            QApplication.sendEvent(widget, event)
            app.processEvents()
            tip = next(
                (
                    top
                    for top in QApplication.topLevelWidgets()
                    if top.isVisible()
                    and isinstance(top, QLabel)
                    and (top.windowFlags() & Qt.WindowType.WindowType_Mask)
                    == Qt.WindowType.ToolTip
                ),
                None,
            )
            assert tip is not None
            styles.append(
                (
                    tip.font().pixelSize(),
                    tip.font().pointSizeF(),
                    tip.palette().base().color().rgba(),
                    tip.palette().text().color().rgba(),
                )
            )
            origins.append(tip.mapToGlobal(QPoint(0, 0)))
            QToolTip.hideText()
            app.processEvents()

        assert styles[0] == styles[1]
        assert styles[0][2] == QColor(theme.TOOLTIP_BG).rgba()
        assert all(
            abs(origin.x() - cursor_pos.x()) <= 40
            and 0 <= origin.y() - cursor_pos.y() <= 40
            for origin in origins
        )
    finally:
        close_window(window)


def test_canvas_tooltips_anchor_to_viewport_and_keep_item_text(
    app, monkeypatch, tmp_path
):
    monkeypatch.setattr(vulkan, "list_vulkan_devices", lambda: ())
    window = MainWindow()
    calls = []

    def record_show_text(pos, text, widget=None, *_args, **_kwargs):
        calls.append((pos, text, widget))

    monkeypatch.setattr(QToolTip, "showText", record_show_text)
    try:
        graph = WorkflowGraph()
        graph.add_node("frame_extract", node_id="split")
        images = graph.add_node("image_input", node_id="images")
        images.variant = "queue"
        window.canvas.set_graph(graph)
        window.show()
        app.processEvents()

        viewport = window.canvas.viewport()
        cursor_pos = QPoint(321, 234)
        split = window.canvas.node_items["split"]
        label = split._param_labels["vfr_policy"]
        combo = split.param_editor("vfr_policy")
        calls.clear()
        QApplication.sendEvent(
            label,
            QHelpEvent(QEvent.Type.ToolTip, QPoint(5, 5), cursor_pos),
        )
        QApplication.sendEvent(
            combo,
            QHelpEvent(QEvent.Type.ToolTip, QPoint(5, 5), cursor_pos),
        )
        assert calls == [
            (cursor_pos, label.toolTip(), viewport),
            (cursor_pos, combo.toolTip(), viewport),
        ]

        image = tmp_path / "image.png"
        image.write_bytes(b"image")
        editor = window.canvas.node_items["images"].param_editor("paths")
        editor.set_paths([str(image)])
        app.processEvents()
        list_widget = editor.list_widget
        item_rect = list_widget.visualItemRect(list_widget.item(0))
        blank = QPoint(item_rect.center().x(), list_widget.viewport().height() - 2)
        assert not list_widget.indexAt(blank).isValid()

        calls.clear()
        QApplication.sendEvent(
            list_widget.viewport(),
            QHelpEvent(QEvent.Type.ToolTip, item_rect.center(), cursor_pos),
        )
        QApplication.sendEvent(
            list_widget.viewport(),
            QHelpEvent(QEvent.Type.ToolTip, blank, cursor_pos),
        )
        assert calls == [
            (cursor_pos, str(image.resolve()), viewport),
            (cursor_pos, list_widget.toolTip(), viewport),
        ]
    finally:
        close_window(window)


def test_anime4kcpp_backend_selector_shows_detected_devices(app, monkeypatch):
    capabilities = anime4kcpp.Anime4KCPPCapabilities(
        version="v3.2.0",
        video_module="disabled",
        license="MIT",
        processors=("auto", "cpu", "opencl", "cuda"),
        devices=(
            anime4kcpp.Anime4KCPPDevice("opencl", 0, "Intel Iris Xe"),
            anime4kcpp.Anime4KCPPDevice("cuda", 0, "RTX 5080"),
            anime4kcpp.Anime4KCPPDevice("cuda", 1, "RTX 5080"),
        ),
        models=("acnet-f8b8-hdn",),
    )
    monkeypatch.setattr(anime4kcpp, "current_capabilities", lambda: capabilities)
    window = MainWindow()
    try:
        node_id = window.canvas.add_node("anime4kcpp")
        app.processEvents()
        item = window.canvas.node_items[node_id]
        device = item.param_editor("device")

        assert device.isHidden()
        processor = item.param_editor("processor")
        assert [processor.itemData(index) for index in range(processor.count())] == [
            "auto",
            "cpu",
            "opencl",
            "cuda",
        ]

        processor.setCurrentIndex(processor.findData("cuda"))
        app.processEvents()

        assert not device.isHidden()
        assert [device.itemData(index) for index in range(device.count())] == [
            "-1",
            "0",
            "1",
        ]
        assert "RTX 5080" in device.itemText(1)
        device.setCurrentIndex(device.findData("1"))
        app.processEvents()
        assert window.canvas.graph.nodes[node_id].parameters["processor"] == "cuda"
        assert window.canvas.graph.nodes[node_id].parameters["device"] == "1"
    finally:
        close_window(window)


def test_deleting_node_with_open_combo_popup_is_safe(app):
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        node_id = window.canvas.add_node("frame_extract")
        app.processEvents()
        item = window.canvas.node_items[node_id]
        combo = item.param_editor("vfr_policy")
        assert combo is not None
        assert combo.count() > 0
        combo.showPopup()
        app.processEvents()

        item.setSelected(True)
        window.canvas.delete_selected()
        app.processEvents()

        assert node_id not in window.canvas.node_items
        assert window.canvas._active_popup is None
    finally:
        close_window(window)


def test_closing_window_with_open_combo_popup_is_safe(app):
    window = MainWindow()
    window.show()
    app.processEvents()
    node_id = window.canvas.add_node("frame_extract")
    app.processEvents()
    combo = window.canvas.node_items[node_id].param_editor("vfr_policy")
    assert combo is not None
    assert combo.count() > 0
    combo.showPopup()
    app.processEvents()

    close_window(window)


def test_unconfigured_input_nodes_stay_idle_until_run(app):
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        source_ids = [
            window.canvas.add_node("image_input"),
            window.canvas.add_node("frame_sequence_source"),
        ]
        app.processEvents()

        window.canvas.rebuild()
        app.processEvents()
        for node_id in source_ids:
            item = window.canvas.node_items[node_id]
            assert item._status == "idle"
            assert item._message == ""

        rife = next(
            node
            for node in window.canvas.graph.nodes.values()
            if node.type == "rife"
        )
        window.canvas.node_items[rife.id]._set_param("multiplier", "4")
        app.processEvents()
        for node_id in source_ids:
            item = window.canvas.node_items[node_id]
            assert item._status == "idle"
            assert item._message == ""
    finally:
        close_window(window)


def test_path_list_editor_emits_reordered_paths(app, tmp_path):
    first = tmp_path / "one.png"
    second = tmp_path / "two.png"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    editor = PathListEditor((str(first), str(second)))
    emitted = []
    editor.value_changed.connect(emitted.append)
    try:
        item = editor.list_widget.takeItem(1)
        editor.list_widget.insertItem(0, item)
        editor._on_files_dropped([])

        assert editor.paths() == (str(second.resolve()), str(first.resolve()))
        assert emitted[-1] == editor.paths()
    finally:
        editor.close()
        editor.deleteLater()
        app.processEvents()


def test_path_list_editor_keeps_missing_and_relative_entries(app, tmp_path):
    workspace = tmp_path / "workspace"
    relative = workspace / "images" / "relative.png"
    relative.parent.mkdir(parents=True)
    relative.write_bytes(b"image")
    missing = tmp_path / "gone.jpg"
    editor = PathListEditor(
        ("images/relative.png", str(missing)), workspace=workspace
    )
    try:
        assert editor.paths() == ("images/relative.png", str(missing))
        assert "2 张图片" in editor.summary_label.text()
        assert "1 项不可用" in editor.summary_label.text()
        assert editor.list_widget.item(0).icon().isNull() is False
        assert editor.list_widget.item(1).icon().isNull() is False
        assert "不是文件" not in editor.list_widget.item(1).text()
        assert "文件不存在" in editor.list_widget.item(1).text()

        relative.unlink()
        editor.refresh_statuses()
        assert "2 项不可用" in editor.summary_label.text()
    finally:
        editor.close()
        editor.deleteLater()
        app.processEvents()


def test_path_list_editor_appends_sorted_files_and_reports_rejections(
    app, tmp_path
):
    existing = tmp_path / "existing.png"
    photo10 = tmp_path / "photo10.png"
    photo2 = tmp_path / "photo2.png"
    unsupported = tmp_path / "archive.bmp"
    directory = tmp_path / "folder"
    for path in (existing, photo10, photo2, unsupported):
        path.write_bytes(b"image")
    directory.mkdir()
    editor = PathListEditor((str(existing),))
    emitted = []
    editor.value_changed.connect(emitted.append)
    try:
        editor._add_paths((str(photo10), str(unsupported), str(directory), str(photo2)))

        assert editor.paths() == tuple(
            map(str, (existing.resolve(), photo2.resolve(), photo10.resolve()))
        )
        assert len(emitted) == 1
        assert "2 项未添加" in editor.notice_label.text()
        assert "不受支持" in editor.notice_label.toolTip()
        assert "不是文件" in editor.notice_label.toolTip()
        assert editor.summary_label.text() == "3 张图片"

        editor._add_paths((str(photo2),))
        assert editor.paths().count(str(photo2.resolve())) == 2
        assert len(emitted) == 2
    finally:
        editor.close()
        editor.deleteLater()
        app.processEvents()


def test_path_list_editor_sorts_and_moves_selection_as_single_edits(
    app, tmp_path
):
    first = tmp_path / "image2.png"
    second = tmp_path / "image10.png"
    third = tmp_path / "alpha.png"
    for path in (first, second, third):
        path.write_bytes(b"image")
    editor = PathListEditor((str(second), str(first), str(third)))
    emitted = []
    editor.value_changed.connect(emitted.append)
    try:
        editor._sort_entries("name")
        assert editor.paths() == tuple(
            map(str, (third.resolve(), first.resolve(), second.resolve()))
        )

        editor.list_widget.item(0).setSelected(True)
        editor.list_widget.item(2).setSelected(True)
        editor._move_selected("top")
        assert editor.paths() == tuple(
            map(str, (third.resolve(), second.resolve(), first.resolve()))
        )
        assert editor._selected_rows() == [0, 1]
        assert len(emitted) == 2
    finally:
        editor.close()
        editor.deleteLater()
        app.processEvents()


def test_path_list_editor_appends_folder_snapshot_in_background(app, tmp_path):
    existing = tmp_path / "existing.png"
    folder = tmp_path / "batch"
    image10 = folder / "image10.png"
    image2 = folder / "image2.png"
    for path in (existing, image10, image2):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"image")
    editor = PathListEditor((str(existing),))
    emitted = []
    editor.value_changed.connect(emitted.append)
    try:
        editor._start_folder_scan(folder, recursive=False)
        assert not editor.add_button.isEnabled()
        assert wait_until(
            app,
            lambda: len(editor.paths()) == 3 and editor.add_button.isEnabled(),
        )
        assert editor.paths() == tuple(
            map(str, (existing.resolve(), image2.resolve(), image10.resolve()))
        )
        assert len(emitted) == 1
    finally:
        editor.close()
        editor.deleteLater()
        app.processEvents()


def test_selection_updates_preview(app, tmp_path):
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        frames = make_frame_sequence(tmp_path / "frames")
        rife = next(
            n for n in window.canvas.graph.nodes.values() if n.type == "rife"
        )
        window.canvas.node_outputs = {rife.id: {"frames": frames}}
        window.canvas.node_items[rife.id].setSelected(True)
        app.processEvents()
        assert "1 帧" in window.preview_panel.detail.text()

        window.canvas.scene().clearSelection()
        source = next(
            n for n in window.canvas.graph.nodes.values() if n.type == "video_source"
        )
        window.canvas.node_items[source.id].setSelected(True)
        app.processEvents()
        assert window.preview_panel.detail.text() == ""
        assert "预览" in window.preview_panel.image.text()
    finally:
        close_window(window)


def make_editable_chain() -> WorkflowGraph:
    graph = WorkflowGraph()
    graph.add_node("video_source", node_id="src")
    graph.add_node("frame_extract", node_id="split")
    graph.add_node("rife", node_id="rife")
    graph.add_node("encode_video", node_id="sink")
    graph.edges.extend(
        [
            Edge("src", "video", "split", "video"),
            Edge("split", "frames", "rife", "frames"),
            Edge("rife", "frames", "sink", "frames"),
        ]
    )
    return graph


def test_create_group_from_selection_and_undo(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        canvas.set_graph(make_editable_chain())
        canvas.node_items["split"].setSelected(True)
        canvas.node_items["rife"].setSelected(True)
        group_node = canvas.create_group("中间处理")
        group_id = canvas.graph.nodes[group_node].type

        assert group_id in canvas.graph.groups
        assert group_node in canvas.graph.nodes
        assert "split" not in canvas.graph.nodes
        assert "rife" not in canvas.graph.nodes
        group = canvas.graph.groups[group_id]
        assert [port.id for port in group.inputs] == ["in0"]
        assert [port.id for port in group.outputs] == ["out0"]
        assert len(group.nodes) == 2
        assert len(group.edges) == 3
        assert group.input_targets("in0") == [("split", "video")]
        assert group.output_source("out0") == ("rife", "frames")
        pairs = {
            (edge.source_node, edge.source_port, edge.target_node, edge.target_port)
            for edge in canvas.graph.edges
        }
        assert pairs == {
            ("src", "video", group_node, "in0"),
            (group_node, "out0", "sink", "frames"),
        }

        canvas.undo_stack.undo()
        assert "split" in canvas.graph.nodes
        assert group_node not in canvas.graph.nodes
        assert group_id not in canvas.graph.groups
    finally:
        close_window(window)


def test_ungroup_restores_inner_nodes_and_edges(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        canvas.set_graph(make_editable_chain())
        canvas.node_items["split"].setSelected(True)
        canvas.node_items["rife"].setSelected(True)
        group_node = canvas.create_group("中间处理")
        group_id = canvas.graph.nodes[group_node].type

        assert canvas.ungroup([group_node]) == 1
        graph = canvas.graph
        assert group_node not in graph.nodes
        assert group_id in graph.groups
        assert len(graph.nodes) == 4
        assert {node.type for node in graph.nodes.values()} == {
            "video_source",
            "frame_extract",
            "rife",
            "encode_video",
        }
        assert len(graph.edges) == 3
        sink_edge = next(edge for edge in graph.edges if edge.target_node == "sink")
        assert graph.nodes[sink_edge.source_node].type == "rife"
        split_edge = next(
            edge for edge in graph.edges if graph.nodes[edge.source_node].type == "video_source"
        )
        assert graph.nodes[split_edge.target_node].type == "frame_extract"

        canvas.undo_stack.undo()
        assert group_node in canvas.graph.nodes
        assert len(canvas.graph.nodes) == 3
    finally:
        close_window(window)


def test_group_editor_uses_selected_instance_for_expanded_ids(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        graph.groups["g1"] = GroupDefinition(
            id="g1",
            label="复用组",
            inputs=(GroupEndpoint("video", "视频"),),
            outputs=(GroupEndpoint("frames", "帧序列"),),
            nodes=(NodeInstance("split", "frame_extract"),),
            edges=(
                Edge(GROUP_INPUT_NODE, "video", "split", "video"),
                Edge("split", "frames", GROUP_OUTPUT_NODE, "frames"),
            ),
        )
        graph.add_node("g1", node_id="first")
        graph.add_node("g1", node_id="second")
        canvas = window.canvas
        canvas.set_graph(graph)

        assert canvas.enter_group("second")
        assert canvas.path == ("g1",)
        assert canvas.expanded_node_id("split") == "second::split"
    finally:
        close_window(window)


def test_ungroup_preserves_node_envelope(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        graph.groups["g1"] = GroupDefinition(
            id="g1",
            label="封装",
            nodes=(
                NodeInstance(
                    "inside",
                    "rife",
                    variant="frames",
                    variant_parameters={"frames": {"multiplier": "4"}},
                    metadata={"note": "keep"},
                    extensions={"vendor.example": {"flag": True}},
                ),
            ),
        )
        graph.add_node("g1", node_id="group")
        canvas = window.canvas
        canvas.set_graph(graph)

        assert canvas.ungroup(["group"]) == 1
        node = next(node for node in canvas.graph.nodes.values() if node.type == "rife")
        assert node.variant == "frames"
        assert node.variant_parameters["frames"]["multiplier"] == "4"
        assert node.metadata == {"note": "keep"}
        assert node.extensions == {"vendor.example": {"flag": True}}
    finally:
        close_window(window)


def test_enter_group_shows_boundaries_and_returns(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        canvas.set_graph(make_group_graph())
        assert canvas.enter_group("group")
        assert canvas.path == ("g1",)
        assert GROUP_INPUT_NODE in canvas.graph.nodes
        assert GROUP_OUTPUT_NODE in canvas.graph.nodes
        assert "split" in canvas.graph.nodes
        assert "group" not in canvas.graph.nodes

        input_item = canvas.node_items[GROUP_INPUT_NODE]
        output_item = canvas.node_items[GROUP_OUTPUT_NODE]
        assert [port.id for port in input_item.definition.outputs] == ["video"]
        assert [port.id for port in output_item.definition.inputs] == ["frames"]
        assert window.canvas.breadcrumb_label.plain_text() == "根 / 拆分组"
        assert window.action_back.isEnabled()

        canvas.delete_selected()  # no selection: no-op, boundaries stay
        canvas.delete_nodes([GROUP_INPUT_NODE, GROUP_OUTPUT_NODE])
        assert GROUP_INPUT_NODE in canvas.graph.nodes
        assert GROUP_OUTPUT_NODE in canvas.graph.nodes

        assert canvas.exit_group()
        assert canvas.path == ()
        assert "group" in canvas.graph.nodes
        assert window.action_back.isEnabled() is False
    finally:
        close_window(window)


def test_editing_inside_group_rewires_boundary_output(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        canvas.set_graph(make_group_graph())
        assert canvas.enter_group("group")

        rife = canvas.add_node("rife")
        assert canvas.connect_ports("split", "frames", rife, "frames") is None
        assert canvas.connect_ports(rife, "frames", GROUP_OUTPUT_NODE, "frames") is None

        assert canvas.exit_group()
        group = canvas.root_graph.groups["g1"]
        assert group.output_source("frames") == (rife, "frames")
        definition = canvas.definition_for("g1")
        assert [port.id for port in definition.outputs] == ["frames"]

        canvas.undo_stack.undo()
        canvas.undo_stack.undo()
        canvas.undo_stack.undo()
        assert canvas.root_graph.groups["g1"].output_source("frames") == (
            "split",
            "frames",
        )
    finally:
        close_window(window)


def test_endpoint_stays_hidden_until_connected(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        canvas.set_graph(make_group_graph())
        assert canvas.enter_group("group")

        endpoint_id = canvas.add_endpoint(GROUP_INPUT_NODE)
        assert endpoint_id is not None
        io_item = canvas.node_items[GROUP_INPUT_NODE]
        added = next(port for port in io_item.definition.outputs if port.id == endpoint_id)
        assert added.type == "any"
        assert [port.id for port in canvas.definition_for("g1").inputs] == ["video"]

        rife = canvas.add_node("rife")
        assert canvas.connect_ports(endpoint_id, "x", rife, "frames") is not None
        assert canvas.connect_ports(GROUP_INPUT_NODE, endpoint_id, rife, "frames") is None
        definition = canvas.definition_for("g1")
        typed = next(port for port in definition.inputs if port.id == endpoint_id)
        assert typed.type == "frame_sequence"

        assert canvas.exit_group()
        group_item = canvas.node_items["group"]
        assert endpoint_id in [port.id for port in group_item.definition.inputs]
    finally:
        close_window(window)


def test_rename_endpoint_updates_external_port(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        canvas.set_graph(make_group_graph())
        assert canvas.enter_group("group")
        assert canvas.rename_endpoint(GROUP_INPUT_NODE, "video", "片源")
        assert canvas.exit_group()
        port = canvas.definition_for("g1").inputs[0]
        assert port.label == "片源"
        assert canvas.undo_stack.canUndo()
    finally:
        close_window(window)


def test_delete_endpoint_drops_outer_connections(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        canvas.set_graph(make_editable_chain())
        canvas.node_items["split"].setSelected(True)
        canvas.node_items["rife"].setSelected(True)
        group_node = canvas.create_group("中间处理")
        group_id = canvas.graph.nodes[group_node].type
        assert any(edge.source_node == group_node for edge in canvas.graph.edges)

        assert canvas.enter_group(group_node)
        assert canvas.delete_endpoint(GROUP_OUTPUT_NODE, "out0")
        assert canvas.exit_group()
        assert canvas.root_graph.groups[group_id].outputs == ()
        retained = [
            edge for edge in canvas.root_graph.edges if edge.source_node == group_node
        ]
        assert len(retained) == 1
        assert not retained[0].enabled
        assert all(
            item.edge.id != retained[0].id for item in canvas.edge_items
        )

        canvas.undo_stack.undo()
        assert canvas.root_graph.groups[group_id].outputs[0].id == "out0"
        assert any(
            edge.source_node == group_node and edge.enabled
            for edge in canvas.root_graph.edges
        )
        assert canvas.exit_group()
        restored_item = next(
            item
            for item in canvas.edge_items
            if item.edge.source_node == group_node and item.edge.enabled
        )
        assert restored_item.state == "active"
    finally:
        close_window(window)


def test_typed_input_endpoint_keeps_incompatible_connection_as_error(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        canvas.set_graph(make_group_graph())
        assert canvas.enter_group("group")
        rife = canvas.add_node("rife")
        error = canvas.connect_ports(GROUP_INPUT_NODE, "video", rife, "frames")
        assert error is None
        edge = next(
            edge
            for edge in canvas.graph.edges
            if edge.source_node == GROUP_INPUT_NODE
            and edge.target_node == rife
            and edge.target_port == "frames"
        )
        assert not edge.enabled
        item = next(item for item in canvas.edge_items if item.edge.id == edge.id)
        assert item.state == "invalid"
        assert item.summary == "端口类型不匹配"
    finally:
        close_window(window)


def test_group_editing_keeps_undo_in_context(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        canvas.set_graph(make_editable_chain())
        canvas.node_items["split"].setSelected(True)
        canvas.node_items["rife"].setSelected(True)
        group_node = canvas.create_group("中间处理")
        group_id = canvas.graph.nodes[group_node].type

        assert canvas.enter_group(group_node)
        inner_id = next(
            node.id for node in canvas.graph.nodes.values() if node.type == "rife"
        )
        item = canvas.node_items[inner_id]
        original = item.node.parameters.get("multiplier")
        item._set_param("multiplier", "4")

        saved = next(
            node for node in canvas.root_graph.groups[group_id].nodes if node.id == inner_id
        )
        assert saved.parameters["multiplier"] == "4"

        canvas.undo_stack.undo()
        assert canvas.path == (group_id,)
        assert canvas.graph.nodes[inner_id].parameters.get("multiplier") == original
    finally:
        close_window(window)


def test_document_groups_are_not_offered_for_adding(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        graph = make_group_graph()
        graph.groups["g2"] = GroupDefinition(id="g2", label="另一个")
        canvas.set_graph(graph)
        window._populate_add_menu()
        assert "节点组" not in [action.text() for action in window.add_menu.actions()]
        submenu = next(
            action.menu()
            for action in window.add_menu.actions()
            if action.text() == "节点组预设"
        )
        labels = [action.text() for action in submenu.actions()]
        assert "拆分组" not in labels
        assert "另一个" not in labels
    finally:
        close_window(window)


def test_group_node_renders_ports(app):
    window = MainWindow()
    try:
        window.canvas.set_graph(make_group_graph())
        item = window.canvas.node_items["group"]
        assert [port.id for port in item.definition.inputs] == ["video"]
        assert [port.id for port in item.definition.outputs] == ["frames"]
    finally:
        close_window(window)


def test_preview_inside_group_editor(app, tmp_path):
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        frames = make_frame_sequence(tmp_path / "frames")
        canvas = window.canvas
        canvas.set_graph(make_group_graph())
        assert canvas.enter_group("group")
        canvas.node_outputs = {"group::split": {"frames": frames}}
        canvas.node_items["split"].setSelected(True)
        app.processEvents()
        assert canvas.expanded_node_id("split") == "group::split"
        assert "1 帧" in window.preview_panel.detail.text()
    finally:
        close_window(window)


def test_nested_group_editor_maps_expanded_ids(app, tmp_path):
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        inner = GroupDefinition(
            id="gInner",
            label="内层",
            nodes=(NodeInstance("n1", "frame_extract"),),
        )
        outer = GroupDefinition(
            id="gOuter",
            label="外层",
            nodes=(NodeInstance("b_inst", "gInner"),),
        )
        graph = WorkflowGraph()
        graph.groups = {"gInner": inner, "gOuter": outer}
        graph.add_node("gOuter", node_id="a_inst")
        canvas = window.canvas
        canvas.set_graph(graph)
        assert canvas.enter_group("a_inst")
        assert canvas.enter_group("b_inst")
        assert canvas.path == ("gOuter", "gInner")
        assert canvas.expanded_node_id("n1") == "a_inst::b_inst::n1"

        frames = make_frame_sequence(tmp_path / "frames")
        canvas.node_outputs = {"a_inst::b_inst::n1": {"frames": frames}}
        canvas.node_items["n1"].setSelected(True)
        app.processEvents()
        assert "1 帧" in window.preview_panel.detail.text()
    finally:
        close_window(window)


def test_export_nested_group_preset_from_menu(app, tmp_path, monkeypatch):
    window = MainWindow()
    try:
        inner = GroupDefinition(id="gInner", label="内层")
        outer = GroupDefinition(
            id="gOuter",
            label="外层",
            nodes=(NodeInstance("b_inst", "gInner"),),
        )
        graph = WorkflowGraph()
        graph.groups = {"gInner": inner, "gOuter": outer}
        graph.add_node("gOuter", node_id="outer")
        window.canvas.set_graph(graph)
        window.canvas.node_items["outer"].setSelected(True)

        target = tmp_path / "nested.json"
        monkeypatch.setattr(
            "frame2x.gui.main_window.QFileDialog.getSaveFileName",
            lambda *args, **kwargs: (str(target), ""),
        )
        window.export_group_preset()
        preset = load_group_preset(target)
        assert {group.id for group in preset.groups} == {"gInner", "gOuter"}
        assert preset.root == "gOuter"
    finally:
        close_window(window)


def test_breadcrumb_jumps_to_an_ancestor(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        graph.groups["gOuter"] = GroupDefinition(
            id="gOuter",
            label="外层",
            nodes=(NodeInstance("b_inst", "gInner"),),
        )
        graph.groups["gInner"] = GroupDefinition(id="gInner", label="内层")
        graph.add_node("gOuter", node_id="a_inst")
        canvas = window.canvas
        canvas.set_graph(graph)
        assert canvas.breadcrumb_label.textFormat() == Qt.TextFormat.PlainText
        assert canvas.enter_group("a_inst")
        assert canvas.enter_group("b_inst")
        assert window.canvas.breadcrumb_label.plain_text() == "根 / 外层 / 内层"
        assert canvas.breadcrumb_label.textFormat() == Qt.TextFormat.RichText

        window.canvas.breadcrumb_label.linkActivated.emit("1")
        assert canvas.path == ("gOuter",)
        assert window.canvas.breadcrumb_label.plain_text() == "根 / 外层"
        assert canvas.breadcrumb_label.textFormat() == Qt.TextFormat.RichText

        window.canvas.breadcrumb_label.linkActivated.emit("0")
        assert canvas.path == ()
        assert window.canvas.breadcrumb_label.plain_text() == "根"
        assert canvas.breadcrumb_label.textFormat() == Qt.TextFormat.PlainText
    finally:
        close_window(window)


def test_group_endpoints_can_be_reordered(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        graph.groups["g1"] = GroupDefinition(
            id="g1",
            label="两个输入",
            inputs=(GroupEndpoint("e1", "一"), GroupEndpoint("e2", "二")),
            nodes=(
                NodeInstance("n1", "frame_extract"),
                NodeInstance("n2", "frame_extract"),
            ),
            edges=(
                Edge(GROUP_INPUT_NODE, "e1", "n1", "video"),
                Edge(GROUP_INPUT_NODE, "e2", "n2", "video"),
            ),
        )
        graph.add_node("g1", node_id="group")
        canvas = window.canvas
        canvas.set_graph(graph)
        assert canvas.enter_group("group")
        assert [port.id for port in canvas.definition_for("g1").inputs] == ["e1", "e2"]

        assert canvas.move_endpoint(GROUP_INPUT_NODE, "e2", -1) is True
        assert [endpoint.id for endpoint in canvas.root_graph.groups["g1"].inputs] == [
            "e2",
            "e1",
        ]
        assert [
            port.id for port in canvas.node_items[GROUP_INPUT_NODE].definition.outputs
        ] == ["e2", "e1"]
        assert canvas.move_endpoint(GROUP_INPUT_NODE, "e2", -1) is False

        canvas.undo_stack.undo()
        assert [endpoint.id for endpoint in canvas.root_graph.groups["g1"].inputs] == [
            "e1",
            "e2",
        ]
    finally:
        close_window(window)


def test_group_node_context_menu_enters_the_group(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        canvas.set_graph(make_group_graph())
        item = next(
            item
            for item in canvas.scene().items()
            if getattr(getattr(item, "node", None), "id", None) == "group"
        )

        menu = item._build_node_menu()
        actions = {action.text(): action for action in menu.actions()}
        assert "进入节点组" in actions

        actions["进入节点组"].trigger()
        assert "g1" in canvas.path
    finally:
        close_window(window)


def test_blank_context_menu_offers_back_inside_group(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        canvas.set_graph(make_group_graph())
        assert canvas.enter_group("group")
        assert "退出节点组" in [a.text() for a in canvas._build_blank_menu().actions()]

        assert canvas.exit_group()
        assert "退出节点组" not in [a.text() for a in canvas._build_blank_menu().actions()]
    finally:
        close_window(window)


def test_group_preview_uses_the_inner_frame_output(app, tmp_path):
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        frames = make_frame_sequence(tmp_path / "frames")
        window.canvas.set_graph(make_group_graph())
        window.canvas.node_outputs = {"group::split": {"frames": frames}}
        window.canvas.node_items["group"].setSelected(True)
        app.processEvents()
        assert "1 帧" in window.preview_panel.detail.text()
    finally:
        close_window(window)


def test_group_state_aggregation(app):
    from types import SimpleNamespace

    window = MainWindow()
    try:
        window.canvas.set_graph(make_group_graph())
        records = {
            "group::source": NodeRecord(
                "group::source", "视频输入", state=NodeState.SUCCEEDED, message="ok"
            ),
            "group::split": NodeRecord(
                "group::split", "视频拆分", state=NodeState.SUCCEEDED, message="ok"
            ),
        }
        window._apply_group_states(SimpleNamespace(records=records))
        assert window.canvas.node_states["group"][0] == "succeeded"

        records["group::split"].state = NodeState.FAILED
        records["group::split"].message = "boom"
        window._apply_group_states(SimpleNamespace(records=records))
        assert window.canvas.node_states["group"] == ("failed", "boom")
    finally:
        close_window(window)


def test_instantiated_presets_are_independent_copies(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        canvas.set_graph(WorkflowGraph())
        preset = GroupPreset(
            root="g1", groups=(GroupDefinition(id="g1", label="预设"),)
        )
        first = canvas.instantiate_preset(preset)
        second = canvas.instantiate_preset(preset)
        first_type = canvas.root_graph.nodes[first].type
        second_type = canvas.root_graph.nodes[second].type
        assert first_type != second_type
        assert first_type != "g1" and second_type != "g1"

        canvas.root_graph.groups[first_type] = replace(
            canvas.root_graph.groups[first_type], label="改过"
        )
        assert canvas.root_graph.groups[second_type].label == "预设"
        assert preset.groups[0].label == "预设"
    finally:
        close_window(window)


def test_workspace_preset_appears_in_menu_and_instantiates(app, tmp_path):
    window = MainWindow()
    try:
        workspace = tmp_path / "ws"
        workspace.mkdir()
        window.workspace = workspace
        window.canvas.workspace = workspace
        graph = WorkflowGraph()
        graph.groups["gLocal"] = GroupDefinition(id="gLocal", label="本地预设")
        save_group_preset(graph, "gLocal", workspace / "groups" / "local.json")

        window._populate_add_menu()
        submenu = next(
            action.menu()
            for action in window.add_menu.actions()
            if action.text() == "节点组预设"
        )
        action = next(item for item in submenu.actions() if item.text() == "本地预设")
        action.trigger()

        labels = [
            group.label
            for group in window.canvas.root_graph.groups.values()
        ]
        assert "本地预设" in labels
    finally:
        close_window(window)


def test_undo_redo_add_node(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        count = len(canvas.graph.nodes)
        node_id = canvas.add_node("rife")
        assert len(canvas.graph.nodes) == count + 1
        assert canvas.undo_stack.canUndo()
        assert window.action_undo.isEnabled()

        canvas.undo_stack.undo()
        assert node_id not in canvas.graph.nodes
        assert len(canvas.graph.nodes) == count

        canvas.undo_stack.redo()
        assert node_id in canvas.graph.nodes
        assert canvas.undo_stack.canRedo() is False
    finally:
        close_window(window)


def test_undo_restores_connections(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        canvas.set_graph(WorkflowGraph())
        source = canvas.add_node("video_source")
        split = canvas.add_node("frame_extract")
        assert canvas.connect_ports(source, "video", split, "video") is None
        assert len(canvas.graph.edges) == 1

        canvas.undo_stack.undo()
        assert canvas.graph.edges == []
        canvas.undo_stack.redo()
        assert len(canvas.graph.edges) == 1
    finally:
        close_window(window)


def test_parameter_edit_merges_into_one_undo(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        rife = next(n for n in canvas.graph.nodes.values() if n.type == "rife")
        item = canvas.node_items[rife.id]
        original = rife.parameters["multiplier"]
        item._set_param("multiplier", "4")
        item._set_param("multiplier", "2")
        item._set_param("multiplier", "4")
        assert rife.parameters["multiplier"] == "4"
        assert canvas.undo_stack.count() == 1

        canvas.undo_stack.undo()
        assert canvas.graph.nodes[rife.id].parameters["multiplier"] == original
    finally:
        close_window(window)


def test_layout_align_distribute_and_undo(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        graph = WorkflowGraph()
        graph.add_node("rife", node_id="a", position=(0, 0))
        graph.add_node("rife", node_id="b", position=(180, 80))
        graph.add_node("rife", node_id="c", position=(420, 160))
        canvas.set_graph(graph)

        for item in canvas.node_items.values():
            item.setSelected(True)
        assert canvas.align_selected("left")
        aligned_left = sorted(
            item.sceneBoundingRect().left()
            for item in canvas.node_items.values()
        )
        assert aligned_left[0] == pytest.approx(aligned_left[1])
        assert aligned_left[1] == pytest.approx(aligned_left[2])

        canvas.undo_stack.undo()
        assert canvas.graph.nodes["a"].position == (0.0, 0.0)
        assert canvas.graph.nodes["b"].position == (180.0, 80.0)
        assert canvas.graph.nodes["c"].position == (420.0, 160.0)

        for item in canvas.node_items.values():
            item.setSelected(True)
        assert canvas.distribute_selected("horizontal")
        rects = sorted(
            (item.sceneBoundingRect() for item in canvas.node_items.values()),
            key=lambda rect: rect.left(),
        )
        gaps = [
            rects[index + 1].left() - rects[index].right()
            for index in range(len(rects) - 1)
        ]
        assert gaps[0] == pytest.approx(gaps[1])
        canvas.undo_stack.undo()
        assert canvas.graph.nodes["b"].position == (180.0, 80.0)
    finally:
        close_window(window)


def test_layout_snap_geometry_and_alt_inversion(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        graph = WorkflowGraph()
        graph.add_node("rife", node_id="moving", position=(0, 0))
        graph.add_node("rife", node_id="target", position=(400, 100))
        canvas.set_graph(graph)
        moving = canvas.node_items["moving"]
        target = canvas.node_items["target"]
        proposed = {moving: QPointF(395.0, 104.0)}
        snapped = canvas.snap_node_positions(proposed)
        assert snapped[moving] == QPointF(400.0, 100.0)
        assert canvas._snap_x_target is target
        assert canvas._snap_y_target is target

        latched = canvas.snap_node_positions({moving: QPointF(391.0, 106.0)})
        assert latched[moving] == QPointF(400.0, 100.0)

        released = canvas.snap_node_positions({moving: QPointF(380.0, 120.0)})
        assert released[moving] == QPointF(380.0, 120.0)
        assert canvas._snap_x is None
        assert canvas._snap_y is None

        inverted = canvas.snap_node_positions(proposed, invert_enabled=True)
        assert inverted[moving] == QPointF(395.0, 104.0)
        assert canvas._snap_x is None
        assert canvas._snap_y is None

        assert window.action_snap_to_nodes.isCheckable()
        assert window.action_snap_to_nodes.isChecked()
        assert window.action_snap_to_nodes.text() == "节点吸附"
        window.action_snap_to_nodes.setChecked(False)
        assert not canvas.snap_enabled
        assert not SettingsStore().load().ui.snap_to_nodes
        disabled = canvas.snap_node_positions(proposed)
        assert disabled[moving] == QPointF(395.0, 104.0)
        inverted = canvas.snap_node_positions(proposed, invert_enabled=True)
        assert inverted[moving] == QPointF(400.0, 100.0)
        assert canvas._snap_x_target is target
        assert canvas._snap_y_target is target
        window.action_snap_to_nodes.setChecked(True)
        assert canvas.snap_enabled
        assert SettingsStore().load().ui.snap_to_nodes
    finally:
        close_window(window)


def test_rebuild_clears_snap_guides_before_deleting_targets(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        graph = WorkflowGraph()
        graph.add_node("rife", node_id="moving", position=(0, 0))
        graph.add_node("rife", node_id="target", position=(400, 100))
        canvas.set_graph(graph)
        moving = canvas.node_items["moving"]
        target = canvas.node_items["target"]
        canvas.snap_node_positions({moving: QPointF(395.0, 104.0)})
        assert canvas._snap_x_target is target
        assert canvas._snap_y_target is target

        canvas.rebuild()
        assert canvas._snap_x_target is None
        assert canvas._snap_y_target is None
        canvas.viewport().repaint()
        app.processEvents()
    finally:
        close_window(window)


def test_canvas_arrow_keys_do_not_scroll(app):
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        canvas = window.canvas
        horizontal = canvas.horizontalScrollBar()
        vertical = canvas.verticalScrollBar()
        horizontal.setValue(800)
        vertical.setValue(600)
        before = (horizontal.value(), vertical.value())
        canvas.setFocus()
        app.processEvents()

        for key, modifiers in (
            (Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier),
            (Qt.Key.Key_Right, Qt.KeyboardModifier.AltModifier),
            (Qt.Key.Key_Down, Qt.KeyboardModifier.AltModifier),
            (Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier),
        ):
            QTest.keyClick(canvas, key, modifiers)
            assert (horizontal.value(), vertical.value()) == before
    finally:
        close_window(window)


def test_settings_save_resets_and_reprobes_tool_capabilities(app, monkeypatch):
    import frame2x.gui.main_window as main_window_module

    class FakeSettingsDialog:
        def __init__(self, _store, settings, *_args):
            self.settings = settings
            self.saved = True
            self.probed_kinds = set()

        def exec(self):
            return 1

    monkeypatch.setattr(main_window_module, "SettingsDialog", FakeSettingsDialog)
    window = MainWindow()
    started: list[ProbeKind] = []
    cleared: list[ProbeKind] = []
    monkeypatch.setattr(
        probe_api,
        "clear_memory",
        lambda kind: cleared.append(kind),
    )
    monkeypatch.setattr(
        window,
        "_start_probe",
        lambda kind, *, force=False: started.append(kind),
    )
    monkeypatch.setattr(window, "_refresh_environment", lambda: None)
    monkeypatch.setattr(window, "_show_hint", lambda *_args: None)
    try:
        window.open_settings()
        assert cleared == [ProbeKind.ANIME4KCPP]
        assert started == [ProbeKind.FFMPEG, ProbeKind.ANIME4KCPP]
    finally:
        close_window(window)


def test_vulkan_reprobe_from_settings_refreshes_node_choices(app, monkeypatch):
    import frame2x.gui.main_window as main_window_module

    class FakeSettingsDialog:
        def __init__(self, *_args):
            self.saved = False
            self.probed_kinds = {ProbeKind.VULKAN}

        def exec(self):
            return 0

    monkeypatch.setattr(main_window_module, "SettingsDialog", FakeSettingsDialog)
    window = MainWindow()
    calls: list[tuple] = []
    monkeypatch.setattr(
        window.canvas,
        "refresh_runtime_choices",
        lambda *args: calls.append(args),
    )
    try:
        window.open_settings()
        assert calls == [
            (affected_node_types(ProbeKind.VULKAN),)
        ]
    finally:
        close_window(window)


def test_main_window_restores_disabled_snapping(app, tmp_path):
    settings_path = tmp_path / "settings.json"
    SettingsStore(settings_path).save(
        Settings(ui=UiSettings(snap_to_nodes=False))
    )

    window = MainWindow()
    try:
        assert not window.action_snap_to_nodes.isChecked()
        assert not window.canvas.snap_enabled
    finally:
        close_window(window)


def test_node_drag_moves_selected_group(app):
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        canvas = window.canvas
        graph = WorkflowGraph()
        graph.add_node("rife", node_id="a", position=(0, 0))
        graph.add_node("rife", node_id="b", position=(240, 0))
        canvas.set_graph(graph)
        app.processEvents()
        first = canvas.node_items["a"]
        second = canvas.node_items["b"]
        first.setSelected(True)
        second.setSelected(True)
        start_a = first.pos()
        start_b = second.pos()
        header = first.mapToScene(QPointF(30, 10))
        start = canvas.mapFromScene(header)
        end = start + QPoint(70, 45)
        QTest.mousePress(
            canvas.viewport(), Qt.MouseButton.LeftButton, pos=start
        )
        QTest.mouseMove(canvas.viewport(), end, delay=10)
        QTest.mouseRelease(
            canvas.viewport(), Qt.MouseButton.LeftButton, pos=end
        )
        app.processEvents()
        assert first.pos() != start_a
        assert second.pos() != start_b
        assert first.pos().x() - start_a.x() == pytest.approx(
            second.pos().x() - start_b.x()
        )
        assert first.pos().y() - start_a.y() == pytest.approx(
            second.pos().y() - start_b.y()
        )
    finally:
        close_window(window)


def test_selected_node_stays_on_top_while_dragging(app):
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        canvas = window.canvas
        graph = WorkflowGraph()
        graph.add_node("rife", node_id="selected", position=(0, 0))
        graph.add_node("rife", node_id="other", position=(400, 0))
        canvas.set_graph(graph)
        app.processEvents()
        selected = canvas.node_items["selected"]
        other = canvas.node_items["other"]

        selected.setSelected(True)
        assert selected.zValue() > other.zValue()
        header = canvas.mapFromScene(selected.mapToScene(QPointF(30, 10)))
        QTest.mousePress(
            canvas.viewport(), Qt.MouseButton.LeftButton, pos=header
        )
        assert selected.zValue() > other.zValue()
        moved = header + QPoint(40, 30)
        QTest.mouseMove(canvas.viewport(), moved, delay=10)
        assert selected.zValue() > other.zValue()
        QTest.mouseRelease(
            canvas.viewport(), Qt.MouseButton.LeftButton, pos=moved
        )
        assert selected.zValue() > other.zValue()

        selected.setSelected(False)
        assert selected.zValue() > other.zValue()
    finally:
        close_window(window)


def test_selected_node_raise_persists_across_deselection_and_rebuild(app):
    from frame2x.gui.node_item import NodeItem

    window = MainWindow()
    try:
        canvas = window.canvas
        graph = WorkflowGraph()
        graph.add_node("rife", node_id="a", position=(0, 0))
        graph.add_node("rife", node_id="b", position=(0, 0))
        graph.add_node("rife", node_id="c", position=(400, 0))
        canvas.set_graph(graph)
        window.resize(1200, 800)
        window.show()
        app.processEvents()

        a_before = canvas.node_items["a"]
        b_before = canvas.node_items["b"]
        c_before = canvas.node_items["c"]
        assert a_before.zValue() < b_before.zValue() < c_before.zValue()
        before_graph = json.dumps(canvas.graph.to_dict(), sort_keys=True)
        undo_count = canvas.undo_stack.count()

        a_before.setSelected(True)
        a_before.setSelected(False)
        assert a_before.zValue() > c_before.zValue() > b_before.zValue()
        point = a_before.mapToScene(QPointF(50, 10))
        top = next(
            item
            for item in canvas.scene().items(point)
            if isinstance(item, NodeItem)
        )
        assert top is a_before

        b_before.setSelected(True)
        canvas.centerOn(2000, 2000)
        app.processEvents()
        QTest.mouseClick(
            canvas.viewport(),
            Qt.MouseButton.LeftButton,
            pos=canvas.viewport().rect().center(),
        )
        app.processEvents()
        assert not b_before.isSelected()
        assert b_before.zValue() > a_before.zValue() > c_before.zValue()

        canvas.rebuild()
        a = canvas.node_items["a"]
        b = canvas.node_items["b"]
        c = canvas.node_items["c"]
        assert b.zValue() > a.zValue() > c.zValue()
        assert canvas.undo_stack.count() == undo_count
        assert json.dumps(canvas.graph.to_dict(), sort_keys=True) == before_graph
    finally:
        close_window(window)


def test_clicking_nodes_keeps_raise_history_after_blank_click(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        graph = WorkflowGraph()
        graph.add_node("rife", node_id="a", position=(0, 0))
        graph.add_node("rife", node_id="b", position=(400, 0))
        graph.add_node("rife", node_id="c", position=(800, 0))
        window.resize(1200, 800)
        window.show()
        canvas.set_graph(graph)
        app.processEvents()

        def click_node(node_id: str) -> None:
            item = canvas.node_items[node_id]
            point = canvas.mapFromScene(item.mapToScene(QPointF(50, 10)))
            QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=point)
            app.processEvents()

        click_node("a")
        a, b, c = (canvas.node_items[node_id] for node_id in ("a", "b", "c"))
        assert a.zValue() > c.zValue() > b.zValue()

        canvas.centerOn(2000, 2000)
        app.processEvents()
        QTest.mouseClick(
            canvas.viewport(),
            Qt.MouseButton.LeftButton,
            pos=canvas.viewport().rect().center(),
        )
        app.processEvents()
        assert a.zValue() > c.zValue() > b.zValue()

        canvas.fit_view()
        app.processEvents()
        click_node("b")
        assert b.zValue() > a.zValue() > c.zValue()
        canvas.scene().clearSelection()
        app.processEvents()
        assert b.zValue() > a.zValue() > c.zValue()
    finally:
        close_window(window)


def test_multi_selection_raises_as_a_persistent_block(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        graph = WorkflowGraph()
        for node_id in ("a", "b", "c", "d"):
            graph.add_node("rife", node_id=node_id)
        canvas.set_graph(graph)
        app.processEvents()

        b = canvas.node_items["b"]
        d = canvas.node_items["d"]
        b.setSelected(True)
        d.setSelected(True)
        selected = {b, d}
        unselected = {
            canvas.node_items[node_id] for node_id in ("a", "c")
        }
        assert min(item.zValue() for item in selected) > max(
            item.zValue() for item in unselected
        )
        z_values = {node_id: item.zValue() for node_id, item in canvas.node_items.items()}

        canvas.scene().clearSelection()
        app.processEvents()
        assert {
            node_id: item.zValue()
            for node_id, item in canvas.node_items.items()
        } == z_values
    finally:
        close_window(window)


def test_group_view_keeps_its_own_node_stack_order(app):
    window = MainWindow()
    try:
        group = GroupDefinition(
            id="g",
            label="组",
            nodes=(
                NodeInstance("a", "rife"),
                NodeInstance("b", "rife"),
            ),
        )
        graph = WorkflowGraph(groups={"g": group})
        graph.add_node("g", node_id="group")
        canvas = window.canvas
        canvas.set_graph(graph)
        app.processEvents()

        assert canvas.enter_group("group")
        first_a = canvas.node_items["a"]
        first_b = canvas.node_items["b"]
        first_a.setSelected(True)
        first_a.setSelected(False)
        assert first_a.zValue() > first_b.zValue()

        assert canvas.exit_group()
        assert canvas.enter_group("group")
        assert canvas.node_items["a"].zValue() > canvas.node_items["b"].zValue()
    finally:
        close_window(window)


def test_selected_edge_keeps_hue_and_has_no_native_selection_frame(
    app, monkeypatch
):
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QGraphicsPathItem, QStyleOptionGraphicsItem

    from frame2x.gui.edge_item import EdgeItem

    window = MainWindow()
    try:
        canvas = window.canvas
        graph = WorkflowGraph()
        graph.add_node("video_source", node_id="source", position=(0, 0))
        graph.add_node("frame_extract", node_id="split", position=(500, 0))
        graph.connect("source", "video", "split", "video", REGISTRY)
        canvas.set_graph(graph)
        app.processEvents()

        edge = canvas.edge_items[0]
        base = QColor(edge.pen().color())
        assert base == QColor(theme.PORT_COLORS["video"])
        assert edge.pen().widthF() == EdgeItem.ACTIVE_LINE_WIDTH
        edge.setSelected(True)
        selected = QColor(edge.pen().color())
        assert edge.pen().style() == Qt.PenStyle.SolidLine
        assert edge.pen().widthF() == EdgeItem.ACTIVE_LINE_WIDTH_SELECTED
        assert abs(selected.hslHue() - base.hslHue()) <= 2
        assert selected.lightness() > base.lightness()
        assert selected.rgb() != QColor(theme.NODE_SELECTED).rgb()
        halo = edge._selection_halo_pen()
        assert halo.widthF() > edge.pen().widthF()
        assert halo.color().alpha() > 0
        assert abs(halo.color().hslHue() - base.hslHue()) <= 2

        def reject_native_paint(*args, **kwargs):
            raise AssertionError("selected edges must not paint a native frame")

        monkeypatch.setattr(QGraphicsPathItem, "paint", reject_native_paint)
        image = QImage(320, 200, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        try:
            edge.paint(painter, QStyleOptionGraphicsItem())
        finally:
            painter.end()

        theme.apply(app, "light")
        canvas.refresh_theme()
        app.processEvents()
        light_edge = canvas.edge_items[0]
        light_base = QColor(light_edge.pen().color())
        light_edge.setSelected(True)
        light_selected = QColor(light_edge.pen().color())
        assert light_edge.pen().widthF() == EdgeItem.ACTIVE_LINE_WIDTH_SELECTED
        assert abs(light_selected.hslHue() - light_base.hslHue()) <= 2
        assert light_selected.lightness() < light_base.lightness()
        assert light_selected.rgb() != QColor(theme.NODE_SELECTED).rgb()
    finally:
        close_window(window)


def test_undo_node_move(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        node_id = next(iter(canvas.node_items))
        item = canvas.node_items[node_id]
        start = item.pos()
        canvas.begin_move()
        item.setPos(start.x() + 40.0, start.y() + 25.0)
        canvas.finish_move()

        moved = canvas.graph.nodes[node_id].position
        assert moved != (start.x(), start.y())
        canvas.undo_stack.undo()
        assert canvas.graph.nodes[node_id].position == (start.x(), start.y())
    finally:
        close_window(window)


def test_loading_workflow_clears_undo_history(app, tmp_path):
    window = MainWindow()
    try:
        canvas = window.canvas
        canvas.add_node("rife")
        assert canvas.undo_stack.canUndo()
        path = canvas.graph.save(tmp_path / "flow.json")
        canvas.set_graph(WorkflowGraph.load(path))
        assert not canvas.undo_stack.canUndo()
        assert not canvas.undo_stack.canRedo()
    finally:
        close_window(window)


def test_rerun_selected_forces_the_node(app, monkeypatch):
    window = MainWindow()
    try:
        node_id = next(iter(window.canvas.node_items))
        window.canvas.node_items[node_id].setSelected(True)
        calls = []
        monkeypatch.setattr(
            window,
            "_start_run",
            lambda targets, force=None: calls.append((targets, force)),
        )
        window.rerun_selected()
        assert calls == [([node_id], [node_id])]

        calls.clear()
        window.canvas.request_rerun_node(node_id)
        assert calls == [([node_id], [node_id])]
    finally:
        close_window(window)


def test_status_and_progress_rendering(app):
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        node_id = next(iter(window.canvas.node_items))
        window.canvas.set_node_state(node_id, "running", "执行中")
        window.canvas.set_node_progress(node_id, 0.4)
        window.canvas.set_node_state(node_id, "succeeded", "6 帧 · 128x96 · 8 fps")
        window.canvas.set_node_state(node_id, "cached", "缓存命中")
        app.processEvents()
        assert window.canvas.node_states[node_id][0] == "cached"
        assert theme.STATUS_COLORS["cached"] != theme.STATUS_COLORS["succeeded"]
    finally:
        close_window(window)


def test_encode_variant_switch_preserves_inactive_connection(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        source = graph.add_node("video_source", node_id="source")
        encode = graph.add_node("encode_video", node_id="encode")
        encode.variant = "video"
        graph.connect(source.id, "video", encode.id, "video", REGISTRY)
        window.canvas.set_graph(graph)
        app.processEvents()

        item = window.canvas.node_items[encode.id]
        assert item._variant_combo is not None
        assert len(window.canvas.graph.active_edges()) == 1
        notices: list[tuple[str, str]] = []
        window.canvas.status_message.connect(
            lambda text, level: notices.append((text, level))
        )

        window.canvas.set_node_variant(encode.id, "frames")
        app.processEvents()
        assert window.canvas.graph.active_edges() == ()
        assert len(window.canvas.graph.edges) == 1
        assert not window.canvas.graph.edges[0].enabled
        assert window.canvas.graph.edges[0].variant == "video"
        assert window.canvas.edge_items == []
        assert window.canvas._badge_overlay is None
        assert window.canvas.node_items[encode.id]._message == ""
        assert notices == []

        window.canvas.set_node_variant(encode.id, "video")
        app.processEvents()
        active = window.canvas.graph.active_edges()
        assert len(active) == 1
        assert active[0].source_node == source.id
        assert len(window.canvas.edge_items) == 1
        assert window.canvas.edge_items[0].state == "active"
        assert window.canvas.edge_items[0].toolTip() == ""
    finally:
        close_window(window)


def test_variant_parameters_are_kept_independently(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        encode = graph.add_node("encode_video", node_id="encode-params")
        window.canvas.set_graph(graph)
        app.processEvents()

        frames_item = window.canvas.node_items[encode.id]
        frames_item._set_param("crf", 14)
        window.canvas.set_node_variant(encode.id, "video")
        app.processEvents()

        video_item = window.canvas.node_items[encode.id]
        video_item._set_param("crf", 28)
        window.canvas.set_node_variant(encode.id, "frames")
        app.processEvents()

        frames_item = window.canvas.node_items[encode.id]
        assert frames_item.param_editor("crf").value() == 14
        window.canvas.set_node_variant(encode.id, "video")
        app.processEvents()
        video_item = window.canvas.node_items[encode.id]
        assert video_item.param_editor("crf").value() == 28
    finally:
        close_window(window)


def test_default_variant_connection_restores_after_round_trip(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        source = graph.add_node("frame_extract", node_id="frames-source")
        encode = graph.add_node("encode_video", node_id="encode-default")
        graph.connect(source.id, "frames", encode.id, "frames", REGISTRY)
        window.canvas.set_graph(graph)
        app.processEvents()

        window.canvas.set_node_variant(encode.id, "video")
        assert window.canvas.graph.active_edges() == ()
        assert window.canvas.graph.edges[0].variant == "frames"
        assert window.canvas.edge_items == []

        window.canvas.set_node_variant(encode.id, "frames")
        active = window.canvas.graph.active_edges()
        assert len(active) == 1
        assert active[0].source_node == source.id
        assert len(window.canvas.edge_items) == 1
        assert window.canvas.edge_items[0].state == "active"
    finally:
        close_window(window)


def test_copy_paste_across_workflows_uses_private_mime(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        source = graph.add_node("video_source", node_id="source", position=(0, 0))
        split = graph.add_node("frame_extract", node_id="split", position=(120, 30))
        graph.connect(source.id, "video", split.id, "video", REGISTRY)
        window.canvas.set_graph(graph)
        window.canvas.node_items[source.id].setSelected(True)
        window.canvas.node_items[split.id].setSelected(True)
        assert window.action_copy.isEnabled()
        assert window.canvas.copy_selection()
        assert window.action_paste.isEnabled()

        mime = QApplication.clipboard().mimeData()
        assert mime.hasFormat("application/x-frame2x-nodes+json")
        assert not mime.hasText()

        target = WorkflowGraph()
        window.canvas.set_graph(target)
        assert window.canvas.paste_clipboard(anchor=(300, 200))
        assert len(window.canvas.graph.nodes) == 2
        assert len(window.canvas.graph.edges) == 1
        first_ids = set(window.canvas.graph.nodes)
        positions = sorted(node.position for node in window.canvas.graph.nodes.values())
        assert positions[0][0] < positions[1][0]

        assert window.canvas.paste_clipboard(anchor=(300, 200))
        second_ids = set(window.canvas.graph.nodes) - first_ids
        assert len(second_ids) == 2
        second_positions = sorted(
            window.canvas.graph.nodes[node_id].position for node_id in second_ids
        )
        assert second_positions[0][0] == positions[0][0] + 24.0
        assert second_positions[0][1] == positions[0][1] + 24.0
        window.canvas.undo_stack.undo()
        assert len(window.canvas.graph.nodes) == 2
        window.canvas.undo_stack.redo()
        assert len(window.canvas.graph.nodes) == 4
    finally:
        QApplication.clipboard().clear()
        close_window(window)


def test_copy_shortcut_does_not_steal_text_editor_selection(app):
    window = MainWindow()
    try:
        rife = next(
            node for node in window.canvas.graph.nodes.values() if node.type == "rife"
        )
        editor = window.canvas.node_items[rife.id].param_editor("jobs")
        assert editor is not None
        editor.setText("1:2:2")
        editor.selectAll()
        editor.setFocus()
        app.processEvents()
        QTest.keyClick(editor, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        app.processEvents()
        mime = QApplication.clipboard().mimeData()
        assert mime is not None
        assert mime.text() == "1:2:2"
        assert not mime.hasFormat("application/x-frame2x-nodes+json")
    finally:
        QApplication.clipboard().clear()
        close_window(window)


def test_unknown_node_is_rendered_as_missing_placeholder(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        encode = graph.add_node("encode_video", node_id="known")
        graph.add_node("missing.plugin.node", node_id="missing")
        graph.edges.append(Edge("missing", "out", encode.id, "video"))
        window.canvas.set_graph(graph)
        app.processEvents()

        item = window.canvas.node_items["missing"]
        assert item.definition.missing
        assert window.canvas.node_states.get("missing", ("", ""))[0] == ""
        assert item._status == "missing"
        assert any("未知的节点类型" in error for error in graph.validate(REGISTRY))
        assert window.canvas.edge_items == []
        assert window.canvas._badge_overlay is None
    finally:
        close_window(window)


def test_right_click_selects_unselected_node(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        source = graph.add_node("video_source", node_id="source", position=(40, 40))
        split = graph.add_node("frame_extract", node_id="split", position=(360, 40))
        window.canvas.set_graph(graph)
        source_item = window.canvas.node_items[source.id]
        split_item = window.canvas.node_items[split.id]
        source_item.setSelected(True)

        right_press_node(split_item)

        assert {item.node.id for item in window.canvas.scene().selectedItems()} == {
            split.id
        }
    finally:
        close_window(window)


def test_multi_node_context_menu_only_has_selection_actions(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        source = graph.add_node("video_source", node_id="source", position=(40, 40))
        split = graph.add_node("frame_extract", node_id="split", position=(360, 40))
        window.canvas.set_graph(graph)
        source_item = window.canvas.node_items[source.id]
        split_item = window.canvas.node_items[split.id]
        source_item.setSelected(True)
        split_item.setSelected(True)

        right_press_node(source_item)

        assert {item.node.id for item in window.canvas.scene().selectedItems()} == {
            source.id,
            split.id,
        }
        menu = source_item._build_node_menu()
        texts = [action.text() for action in menu.actions()]
        assert texts == ["复制选中节点", "删除选中节点"]
        assert "运行到此节点" not in texts
        assert "重跑此节点（忽略缓存）" not in texts
        assert "打开输出" not in texts
    finally:
        close_window(window)


def test_context_menu_on_node_proxy_uses_owner_node(app, monkeypatch):
    from frame2x.gui.node_item import NodeItem

    menus: list[tuple[str, list[str]]] = []

    def capture_menu(item, _global_pos):
        item.prepare_context_selection()
        menu = item._build_node_menu()
        menus.append((item.node.id, [action.text() for action in menu.actions()]))

    monkeypatch.setattr(NodeItem, "show_context_menu", capture_menu)
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        source = graph.add_node("video_source", node_id="source", position=(40, 40))
        window.canvas.set_graph(graph)
        window.show()
        app.processEvents()
        item = window.canvas.node_items[source.id]
        proxy = item._param_proxies[0]

        send_context_menu(window.canvas, proxy.mapToScene(QPointF(2.0, 2.0)))

        assert item.isSelected()
        assert len(menus) == 1
        assert menus[0][0] == source.id
        assert "复制节点" in menus[0][1]
        assert "运行到此节点" in menus[0][1]
        assert "粘贴节点" not in menus[0][1]
    finally:
        close_window(window)


def test_context_menu_on_text_input_uses_widget_menu(app, monkeypatch):
    from frame2x.gui.node_item import NodeItem

    node_menus: list[str] = []
    forwarded: list[object] = []

    def capture_node_menu(item, _global_pos):
        node_menus.append(item.node.id)

    monkeypatch.setattr(NodeItem, "show_context_menu", capture_node_menu)
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        source = graph.add_node("video_source", node_id="source", position=(40, 40))
        window.canvas.set_graph(graph)
        window.show()
        app.processEvents()
        item = window.canvas.node_items[source.id]
        proxy = item._param_proxies[0]
        container = proxy.widget()
        line_edit = container.findChild(QLineEdit)
        assert line_edit is not None
        monkeypatch.setattr(
            window.canvas,
            "_forward_context_menu",
            lambda widget, _event: forwarded.append(widget),
        )
        local = line_edit.mapTo(container, line_edit.rect().center())
        scene_pos = proxy.mapToScene(QPointF(local))

        send_context_menu(window.canvas, scene_pos)

        assert forwarded == [line_edit]
        assert node_menus == []
        source_menu = window.canvas._standard_input_context_menu(line_edit)
        assert source_menu is not None
        menu = window.canvas._top_level_input_menu(source_menu)
        assert menu.actions()
        menu.deleteLater()
        source_menu.deleteLater()
    finally:
        close_window(window)


def test_text_input_context_menu_is_top_level(app):
    window = MainWindow()
    try:
        editor = QLineEdit("text")
        editor.resize(160, 24)
        source_menu = editor.createStandardContextMenu()
        menu = window.canvas._top_level_input_menu(source_menu)

        assert menu.parentWidget() is window
        assert menu.isWindow()
        assert menu.windowFlags() & Qt.WindowType.Popup
        assert [action.text() for action in menu.actions()] == [
            action.text() for action in source_menu.actions()
        ]
        menu.deleteLater()
        source_menu.deleteLater()
    finally:
        close_window(window)


def test_context_menu_on_command_template_uses_text_editor(app, monkeypatch):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        split = graph.add_node("frame_extract", node_id="split", position=(40, 40))
        window.canvas.set_graph(graph)
        window.show()
        app.processEvents()
        item = window.canvas.node_items[split.id]
        editor = item.param_editor("template")
        assert isinstance(editor, QPlainTextEdit)
        item.param_editor("template_mode").setChecked(True)
        app.processEvents()
        proxy = next(
            proxy
            for proxy in item._param_proxies
            if proxy.widget() is editor
            or (proxy.widget() is not None and proxy.widget().isAncestorOf(editor))
        )
        container = proxy.widget()
        assert container is not None
        forwarded: list[object] = []
        monkeypatch.setattr(
            window.canvas,
            "_forward_context_menu",
            lambda widget, _event: forwarded.append(widget),
        )
        local = editor.mapTo(container, editor.rect().center())

        send_context_menu(window.canvas, proxy.mapToScene(QPointF(local)))

        assert forwarded == [editor]
        source_menu = window.canvas._standard_input_context_menu(editor)
        assert source_menu is not None
        menu = window.canvas._top_level_input_menu(source_menu)
        assert menu.actions()
        menu.deleteLater()
        source_menu.deleteLater()
    finally:
        close_window(window)


def test_context_menu_does_not_move_command_template_cursor(app, monkeypatch):
    class FakeMenu:
        def __init__(self, widget):
            self.widget = widget
            self.context_active = False

        def exec(self, _position):
            self.context_active = bool(
                self.widget.property("contextMenuActive")
            )

        def deleteLater(self):
            pass

    window = MainWindow()
    try:
        editor = QPlainTextEdit("alpha beta gamma")
        cursor = editor.textCursor()
        cursor.setPosition(5)
        editor.setTextCursor(cursor)
        source_menu = editor.createStandardContextMenu()
        monkeypatch.setattr(
            window.canvas,
            "_standard_input_context_menu",
            lambda _widget: source_menu,
        )
        menu = FakeMenu(editor)
        monkeypatch.setattr(
            window.canvas,
            "_top_level_input_menu",
            lambda _source: menu,
        )
        point = QPoint(10, 10)
        event = QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse,
            point,
            window.mapToGlobal(QPoint(10, 200)),
        )

        window.canvas._forward_context_menu(editor, event)

        assert editor.textCursor().position() == 5
        assert menu.context_active
        assert not editor.property("contextMenuActive")
    finally:
        close_window(window)


def test_numeric_context_menu_keeps_outer_control_highlight(app, monkeypatch):
    class FakeMenu:
        def __init__(self, spin, line_edit):
            self.spin = spin
            self.line_edit = line_edit
            self.spin_active = False
            self.line_edit_active = False

        def exec(self, _position):
            self.spin_active = bool(self.spin.property("contextMenuActive"))
            self.line_edit_active = bool(
                self.line_edit.property("contextMenuActive")
            )

        def deleteLater(self):
            pass

    window = MainWindow()
    try:
        graph = WorkflowGraph()
        split = graph.add_node("frame_extract", node_id="split", position=(40, 40))
        window.canvas.set_graph(graph)
        item = window.canvas.node_items[split.id]
        spin = item.param_editor("start")
        line_edit = spin.lineEdit()
        assert line_edit is not None
        source_menu = line_edit.createStandardContextMenu()
        menu = FakeMenu(spin, line_edit)
        monkeypatch.setattr(
            window.canvas,
            "_standard_input_context_menu",
            lambda _widget: source_menu,
        )
        monkeypatch.setattr(
            window.canvas,
            "_top_level_input_menu",
            lambda _source: menu,
        )
        point = QPoint(10, 10)
        event = QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse,
            point,
            window.mapToGlobal(QPoint(10, 200)),
        )

        window.canvas._forward_context_menu(line_edit, event)

        assert menu.spin_active
        assert menu.line_edit_active
        assert not spin.property("contextMenuActive")
        assert not line_edit.property("contextMenuActive")
    finally:
        close_window(window)


def test_command_template_clears_disabled_control_focus(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        split = graph.add_node("frame_extract", node_id="split", position=(40, 40))
        window.canvas.set_graph(graph)
        window.show()
        app.processEvents()
        item = window.canvas.node_items[split.id]
        combo = item.param_editor("vfr_policy")
        combo.setFocus()
        app.processEvents()
        assert combo.hasFocus()

        item.param_editor("template_mode").setChecked(True)
        app.processEvents()

        assert not combo.isEnabled()
        assert not combo.hasFocus()
    finally:
        close_window(window)


def test_context_menu_on_combo_popup_uses_owner_node(app, monkeypatch):
    from frame2x.gui.node_item import NodeItem

    menus: list[tuple[str, list[str]]] = []

    def capture_menu(item, _global_pos):
        item.prepare_context_selection()
        menu = item._build_node_menu()
        menus.append((item.node.id, [action.text() for action in menu.actions()]))

    monkeypatch.setattr(NodeItem, "show_context_menu", capture_menu)
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        split = graph.add_node("frame_extract", node_id="split", position=(40, 40))
        window.canvas.set_graph(graph)
        window.show()
        app.processEvents()
        item = window.canvas.node_items[split.id]
        combo = item.param_editor("vfr_policy")
        assert isinstance(combo, QComboBox)
        combo.showPopup()
        app.processEvents()
        popup = combo._popup_proxy
        assert popup is not None

        send_context_menu(window.canvas, popup.sceneBoundingRect().center())

        assert item.isSelected()
        assert window.canvas._active_popup is None
        assert len(menus) == 1
        assert menus[0][0] == split.id
        assert "复制节点" in menus[0][1]
        assert "运行到此节点" in menus[0][1]
        assert "粘贴节点" not in menus[0][1]
    finally:
        close_window(window)


def test_choice_popup_stays_above_sibling_proxies(app):
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        split = next(
            node for node in window.canvas.graph.nodes.values() if node.type == "frame_extract"
        )
        item = window.canvas.node_items[split.id]
        combo = item.param_editor("vfr_policy")
        assert combo is not None

        proxy = item._section_layout["main"]["proxy"]
        item.setSelected(True)
        selected_z = item.zValue()
        combo.showPopup()
        popup = combo._popup_proxy
        assert popup is not None
        assert item.zValue() == selected_z
        assert proxy.zValue() == 0.0
        assert popup.parentItem() is None
        assert popup.zValue() > max(
            (
                other.zValue()
                for other in window.canvas.scene().items()
                if other is not popup
            ),
            default=0.0,
        )
        popup_point = popup.sceneBoundingRect().center().toPoint()
        assert window.canvas.scene().items(popup_point)[0] is popup
        combo.hidePopup()
        assert item.zValue() == selected_z
        assert proxy.zValue() == 0.0
        assert not popup.isVisible()

        combo.showPopup()
        assert popup.parentItem() is None
        assert item.zValue() == selected_z
        combo.hidePopup()
        assert popup.parentItem() is proxy
    finally:
        close_window(window)


def test_toast_notices_coalesce_and_limit(app):
    window = MainWindow()
    try:
        stack = window.notices
        first = stack.notify("已保存", "success")
        assert stack.count() == 1
        assert stack.notify("已保存", "success") is first
        assert stack.count() == 1

        stack.notify("警告一", "warning")
        stack.notify("错误一", "error")
        stack.notify("信息一", "info")
        assert stack.count() == 3
        assert [toast.level for toast in stack.toasts()] == ["warning", "error", "info"]
        assert all(toast.text != "已保存" for toast in stack.toasts())
    finally:
        close_window(window)


def test_persistent_hint_survives_transient_messages(app):
    window = MainWindow()
    try:
        hint = window.hint_label.text()
        assert hint
        assert "[Alt] 反转节点吸附" in hint
        window._show_hint("已保存", "success")
        assert window.hint_label.text() == hint
        assert window.status_label.text() == "就绪"
        assert window.notices.count() == 1

        window.canvas.set_graph(make_group_graph())
        assert window.canvas.enter_group("group")
        inside = window.hint_label.text()
        assert inside != hint
        assert window.canvas.exit_group()
        assert window.hint_label.text() == hint
    finally:
        close_window(window)


def test_error_toast_is_sticky_and_opens_log(app):
    window = MainWindow()
    try:
        error = window._show_hint("运行失败：演示", "error")
        assert error.is_sticky()
        assert error.log_button is not None
        opened = []
        window.notices.log_requested.connect(lambda: opened.append(True))
        error.log_button.click()
        assert opened == [True]

        info = window.notices.notify("临时提示", "info", timeout=10)
        QTest.qWait(50)
        assert info not in window.notices.toasts()
        assert error in window.notices.toasts()
    finally:
        close_window(window)


def test_run_failure_raises_a_sticky_error_notice(app):
    window = MainWindow()
    try:
        window._on_run_finished({"report": None, "state": "failed", "error": "boom"})
        toast = window.notices.toasts()[-1]
        assert toast.level == "error"
        assert toast.is_sticky()
        assert toast.text == "运行失败：boom"
        assert window.status_label.property("state") == "error"
        assert window.status_label.text().startswith("运行失败")
    finally:
        close_window(window)


def test_toast_cards_keep_a_readable_width(app):
    window = MainWindow()
    try:
        window.resize(1200, 800)
        window.show()
        app.processEvents()
        toast = window._show_hint("已保存", "success")
        app.processEvents()
        assert MIN_CARD_WIDTH <= toast.width() <= window.canvas.width() - 24

        window.resize(1700, 900)
        app.processEvents()
        app.processEvents()
        assert toast.width() > MIN_CARD_WIDTH
        assert toast.width() <= MAX_CARD_WIDTH
    finally:
        close_window(window)


def test_window_minimum_size_respects_the_screen(app):
    window = MainWindow()
    try:
        available = app.primaryScreen().availableGeometry()
        expected = (
            min(MIN_WINDOW_SIZE[0], available.width()),
            min(MIN_WINDOW_SIZE[1], available.height()),
        )
        assert (window.minimumWidth(), window.minimumHeight()) == expected
        assert window.width() <= available.width()
        assert window.height() <= available.height()

        window.show()
        app.processEvents()
        handle = window.windowHandle()
        assert handle is not None
        assert handle.minimumSize().toTuple() == expected
    finally:
        close_window(window)


def test_template_mode_prefills_and_disables_structured_params(app):
    window = MainWindow()
    try:
        encode = next(
            n for n in window.canvas.graph.nodes.values() if n.type == "encode_video"
        )
        item = window.canvas.node_items[encode.id]
        template_editor = item.param_editor("template")
        hidden_height = item._height
        assert template_editor is not None
        assert template_editor.isHidden()
        assert not template_editor.isEnabled()

        item.param_editor("template_mode").setChecked(True)
        app.processEvents()
        assert not template_editor.isHidden()
        assert template_editor.isEnabled()
        assert item._height > hidden_height
        assert "{frames}" in template_editor.toPlainText()
        assert not item.param_editor("codec").isEnabled()
        assert item.param_editor("output").isEnabled()

        item.param_editor("template_mode").setChecked(False)
        app.processEvents()
        assert template_editor.isHidden()
        assert item.param_editor("codec").isEnabled()
        assert not template_editor.isEnabled()
        assert template_editor.toPlainText()
        assert item._height == hidden_height
    finally:
        close_window(window)


def test_backspace_does_not_delete_nodes(app):
    window = MainWindow()
    try:
        encode = next(
            n for n in window.canvas.graph.nodes.values() if n.type == "encode_video"
        )
        window.canvas.node_items[encode.id].setSelected(True)
        window.canvas.setFocus()
        app.processEvents()

        QTest.keyClick(window.canvas, Qt.Key.Key_Backspace)
        app.processEvents()
        assert encode.id in window.canvas.graph.nodes

        QTest.keyClick(window.canvas, Qt.Key.Key_Delete)
        app.processEvents()
        assert encode.id not in window.canvas.graph.nodes
    finally:
        close_window(window)


def test_wheel_over_a_focused_template_scrolls_it(app):
    window = MainWindow()
    try:
        window.resize(1400, 900)
        window.show()
        window.canvas.fit_view()
        app.processEvents()

        encode = next(
            n for n in window.canvas.graph.nodes.values() if n.type == "encode_video"
        )
        item = window.canvas.node_items[encode.id]
        item.param_editor("template_mode").setChecked(True)
        app.processEvents()

        editor = item.param_editor("template")
        proxy = item._section_layout["command"]["proxy"]
        window.canvas.scene().setFocusItem(proxy)
        editor.verticalScrollBar().setValue(0)

        scene_pos = proxy.mapToScene(QPointF(editor.geometry().center()))
        view_pos = window.canvas.mapFromScene(scene_pos)
        event = QWheelEvent(
            QPointF(view_pos),
            QPointF(window.canvas.viewport().mapToGlobal(view_pos)),
            QPoint(),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )
        scale = window.canvas.transform().m11()
        QApplication.sendEvent(window.canvas.viewport(), event)
        app.processEvents()

        assert window.canvas.transform().m11() == pytest.approx(scale)
        assert editor.verticalScrollBar().value() > 0
    finally:
        close_window(window)


def test_wheel_over_the_multi_gpu_list_scrolls_instead_of_zooming(app, monkeypatch):
    devices = tuple(
        vulkan.VulkanDevice(
            index=index, name=f"GPU {index} Long Device Name", kind=2, memory_mb=8192
        )
        for index in range(8)
    )
    monkeypatch.setattr(vulkan, "list_vulkan_devices", lambda: devices)

    window = MainWindow()
    try:
        window.resize(1400, 900)
        window.show()
        window.canvas.fit_view()
        app.processEvents()

        item = next(
            item
            for item in window.canvas.node_items.values()
            if item.node.type == "rife"
        )
        item._param_editors["multi_gpu"].setChecked(True)
        app.processEvents()

        selector = item._param_editors["gpu"]
        scroll = selector._scroll
        bar = scroll.verticalScrollBar()
        assert bar.maximum() > 0
        bar.setValue(0)

        proxy = item._section_layout[item._sections[0]]["proxy"]
        point = scroll.viewport().mapTo(
            proxy.widget(), scroll.viewport().rect().center()
        )
        center = window.canvas.viewport().mapToGlobal(
            window.canvas.mapFromScene(proxy.mapToScene(QPointF(point)))
        )
        view_pos = window.canvas.viewport().mapFromGlobal(center)
        event = QWheelEvent(
            QPointF(view_pos),
            QPointF(center),
            QPoint(),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )
        scale = window.canvas.transform().m11()
        QApplication.sendEvent(window.canvas.viewport(), event)
        app.processEvents()

        assert window.canvas.transform().m11() == pytest.approx(scale)
        assert bar.value() > 0
    finally:
        close_window(window)


def test_focused_node_input_blocks_zoom_until_focus_clears(app):
    window = MainWindow()
    try:
        window.resize(1400, 900)
        window.show()
        window.canvas.fit_view()
        app.processEvents()

        encode = next(
            node
            for node in window.canvas.graph.nodes.values()
            if node.type == "encode_video"
        )
        item = window.canvas.node_items[encode.id]
        editor = item.param_editor("extra_args")
        assert editor is not None
        proxy = next(
            proxy
            for proxy in item._param_proxies
            if proxy.widget() is not None
            and (
                proxy.widget() is editor
                or proxy.widget().isAncestorOf(editor)
            )
        )
        window.canvas.scene().setFocusItem(proxy)
        editor.setFocus()
        app.processEvents()

        position = QPoint(5, 5)
        scale = window.canvas.transform().m11()
        send_wheel(window.canvas, position)
        assert window.canvas.transform().m11() == pytest.approx(scale)

        window.canvas.scene().setFocusItem(None)
        window.canvas.setFocus()
        app.processEvents()
        send_wheel(window.canvas, position)
        assert window.canvas.transform().m11() != pytest.approx(scale)
    finally:
        close_window(window)


def test_open_node_popup_blocks_zoom_but_still_receives_wheel(app):
    window = MainWindow()
    try:
        window.resize(1400, 900)
        window.show()
        window.canvas.fit_view()
        app.processEvents()

        split = next(
            node
            for node in window.canvas.graph.nodes.values()
            if node.type == "frame_extract"
        )
        combo = window.canvas.node_items[split.id].param_editor("vfr_policy")
        assert combo is not None
        combo.showPopup()
        app.processEvents()
        assert window.canvas._active_popup is combo

        scale = window.canvas.transform().m11()
        send_wheel(window.canvas, QPoint(5, 5))
        assert window.canvas.transform().m11() == pytest.approx(scale)

        popup = combo._popup_proxy
        assert popup is not None
        popup_point = window.canvas.mapFromScene(
            popup.sceneBoundingRect().center()
        )
        send_wheel(window.canvas, popup_point)
        assert window.canvas.transform().m11() == pytest.approx(scale)

        combo.hidePopup()
        app.processEvents()
        assert window.canvas._active_popup is None
        send_wheel(window.canvas, QPoint(5, 5))
        assert window.canvas.transform().m11() != pytest.approx(scale)
    finally:
        close_window(window)


def test_history_dialog_lists_runs_and_artifacts(app, tmp_path):
    from frame2x.core.history import (
        ArtifactRecord,
        ExecutionRecord,
        HistoryStore,
        RunHistory,
    )

    artifact_path = tmp_path / "outputs" / "encoded.mp4"
    artifact_path.parent.mkdir(parents=True)
    artifact_path.write_bytes(b"video")
    stat = artifact_path.stat()
    artifact = ArtifactRecord(
        id="r1:encode:video",
        node_id="encode",
        port="video",
        type="video",
        path=artifact_path,
        lifetime="persistent",
        size=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
    )
    run = RunHistory(
        run_id="r1",
        state="succeeded",
        started_at=100.0,
        ended_at=101.0,
        records=[
            ExecutionRecord(
                node_id="encode",
                node_type="encode_video",
                label="视频编码",
                state="succeeded",
                message="完成",
                parameters={"codec": "libx264"},
                inputs={"frames": {"node_id": "split", "label": "视频拆分"}},
                artifacts=[artifact],
            )
        ],
    )
    HistoryStore(tmp_path).save(run)

    dialog = HistoryDialog(tmp_path)
    try:
        assert dialog.run_list.count() == 1
        assert dialog.tree.topLevelItemCount() == 1
        node_item = dialog.tree.topLevelItem(0)
        assert node_item.childCount() == 1
        assert not dialog.open_button.isEnabled()
        assert not dialog.restore_button.isEnabled()
        assert not dialog.action_export_artifact.isEnabled()
        assert not dialog.action_delete_artifact.isEnabled()

        dialog.tree.setCurrentItem(node_item.child(0))
        assert dialog.open_button.isEnabled()
        assert dialog.reveal_button.isEnabled()
        assert dialog.action_export_artifact.isEnabled()
        assert dialog.action_delete_artifact.isEnabled()

        dialog.search_edit.setText("encoded.mp4")
        assert dialog.run_list.count() == 1
        dialog.search_edit.setText("libx264")
        assert dialog.run_list.count() == 1
        dialog.search_edit.setText("does-not-exist")
        assert dialog.run_list.count() == 0
        assert "没有匹配" in dialog.summary.text()
    finally:
        dialog.close()


def test_history_dialog_filters_statuses_and_node_types(app, tmp_path):
    from frame2x.core.history import ExecutionRecord, HistoryStore, RunHistory

    store = HistoryStore(tmp_path)
    store.save(
        RunHistory(
            run_id="rife-run",
            state="succeeded",
            started_at=300.0,
            ended_at=301.0,
            records=[
                ExecutionRecord(
                    node_id="rife-a",
                    node_type="rife",
                    label="RIFE",
                    state="succeeded",
                    parameters={"multiplier": 2},
                ),
                ExecutionRecord(
                    node_id="rife-b",
                    node_type="rife",
                    label="RIFE",
                    state="succeeded",
                    parameters={"multiplier": 4},
                ),
            ],
        )
    )
    store.save(
        RunHistory(
            run_id="encode-run",
            state="failed",
            started_at=200.0,
            ended_at=201.0,
            records=[
                ExecutionRecord(
                    node_id="encode",
                    node_type="encode_video",
                    label="视频编码",
                    state="failed",
                    parameters={"codec": "libx264"},
                )
            ],
        )
    )
    store.save(
        RunHistory(
            run_id="cancel-run",
            state="cancelled",
            started_at=100.0,
            ended_at=101.0,
            records=[
                ExecutionRecord(
                    node_id="upscale",
                    node_type="realcugan",
                    label="Real-CUGAN",
                    state="cancelled",
                )
            ],
        )
    )

    dialog = HistoryDialog(tmp_path)
    try:
        assert dialog.run_list.count() == 3
        assert dialog.node_filter.selected_values() == ()

        dialog.status_filter.set_checked_values(("failed",))
        assert dialog.run_list.count() == 1
        assert "encode-run" in dialog.run_list.item(0).text()

        dialog.status_filter.set_checked_values(("failed", "cancelled"))
        assert dialog.run_list.count() == 2
        dialog.status_filter.set_checked_values(())
        assert dialog.run_list.count() == 3

        dialog.node_filter.set_checked_values(("rife",))
        assert dialog.run_list.count() == 1
        assert "rife-run" in dialog.run_list.item(0).text()
        assert dialog.tree.topLevelItemCount() == 2
        assert "RIFE" in dialog.node_filter.text()

        dialog.search_edit.setText("libx264")
        assert dialog.run_list.count() == 0
        dialog.node_filter.set_checked_values(())
        assert dialog.run_list.count() == 1
    finally:
        dialog.close()


def test_history_replay_restores_workflow_as_new_copy(app, tmp_path, monkeypatch):
    from frame2x.core.history import HistoryStore, RunHistory

    window = MainWindow()
    try:
        graph = WorkflowGraph()
        graph.revision = 7
        graph.add_node("video_source", node_id="source")
        graph.add_node("frame_extract", node_id="split")
        graph.connect("source", "video", "split", "video", REGISTRY)
        original_workflow_id = graph.workflow_id
        run = RunHistory(
            run_id="restore-run",
            state="succeeded",
            started_at=100.0,
            ended_at=101.0,
            workflow_id=original_workflow_id,
            workflow_revision=7,
            graph_digest=graph.digest(),
            workflow_snapshot=graph.to_dict(),
        )
        HistoryStore(tmp_path).save(run)
        dialog = HistoryDialog(tmp_path, window)
        try:
            dialog.run_list.setCurrentRow(0)
            assert dialog.restore_button.isEnabled()
            dialog._restore_run()
            assert dialog.restored_run is not None
            assert dialog.restored_run.run_id == "restore-run"
        finally:
            dialog.close()

        monkeypatch.setattr(window, "_maybe_save", lambda: True)
        window.restore_from_history(run)
        assert window.canvas.root_graph.workflow_id != original_workflow_id
        assert window.canvas.root_graph.revision == 0
        assert window._current_path is None
        assert window._dirty
        assert set(window.canvas.root_graph.nodes) == {"source", "split"}
        assert window.canvas.root_graph.metadata["restored_from"]["run_id"] == "restore-run"
    finally:
        close_window(window)


def test_pseudo_rife_output_connects_to_realcugan(app, tmp_path, monkeypatch):
    from frame2x.core.cache import serialize_data_value
    from frame2x.core.history import ExecutionRecord, RunHistory
    from frame2x.core.pseudo import PseudoSnapshot
    from frame2x.gui import main_window as main_window_module

    monkeypatch.setattr(main_window_module, "default_workspace", lambda: tmp_path)
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    assert QPixmap(4, 4).save(str(frames_dir / "00000001.png"))
    frames = FrameSequence(
        directory=frames_dir,
        fps=24.0,
        width=4,
        height=4,
        frame_count=1,
        pattern="%08d.png",
        first_number=1,
    )
    graph = WorkflowGraph()
    graph.add_node("rife", node_id="source")
    run = RunHistory(
        run_id="pseudo-rife-run",
        state="succeeded",
        started_at=1.0,
        ended_at=2.0,
        workflow_id=graph.workflow_id,
        workflow_revision=1,
        graph_digest=graph.digest(),
        workflow_snapshot=graph.to_dict(),
        execution_snapshot=graph.to_dict(),
        records=[
            ExecutionRecord(
                node_id="source",
                node_type="rife",
                label="RIFE",
                state="succeeded",
                outputs={
                    "frames": {
                        "label": "帧序列",
                        "type": "frame_sequence",
                        "optional": False,
                        "value": serialize_data_value(frames),
                        "artifact_id": "pseudo-rife-run:source:frames",
                    }
                },
            )
        ],
    )
    snapshot = PseudoSnapshot.from_run(run, "source", workspace=tmp_path)
    window = MainWindow()
    try:
        pseudo_id = window.canvas.add_pseudo_node(snapshot)
        assert pseudo_id is not None
        sink_id = window.canvas.add_node("realcugan")
        assert sink_id is not None
        error = window.canvas.connect_ports(
            pseudo_id, "frames", sink_id, "frames"
        )
        assert error is None
        assert any(
            edge.source_node == pseudo_id and edge.target_node == sink_id
            for edge in window.canvas.graph.edges
        )
    finally:
        close_window(window)


def test_pseudo_provenance_canvas_shows_labels_and_edges(app):
    from PySide6.QtWidgets import QGraphicsPathItem

    from frame2x.core.pseudo import PseudoSnapshot
    from frame2x.gui.node_item import NodeItem
    from frame2x.gui.pseudo import PseudoProvenanceDialog

    graph = WorkflowGraph()
    graph.add_node(
        "frame_extract",
        node_id="split",
        position=(0.0, 0.0),
        parameters={"start": 0},
    )
    graph.add_node(
        "rife",
        node_id="rife",
        position=(500.0, 0.0),
        parameters={"multiplier": "2"},
    )
    graph.edges.append(Edge("split", "frames", "rife", "frames"))
    snapshot = PseudoSnapshot(
        source_run_id="provenance-run",
        source_workflow_id=graph.workflow_id,
        source_revision=1,
        source_graph_digest=graph.digest(),
        source_node_id="rife",
        source_node_type="rife",
        source_label="RIFE",
        source_state="succeeded",
        source_workspace="/tmp",
        created_at=1.0,
        pin_id="pin",
        cache_key="",
        outputs=(),
        lineage_graph=graph.to_dict(),
        lineage_records=(
            {
                "node_id": "split",
                "label": "视频拆分",
                "state": "succeeded",
                "parameters": {"start": 0},
                "inputs": {},
                "artifacts": [],
            },
            {
                "node_id": "rife",
                "label": "RIFE",
                "state": "succeeded",
                "parameters": {"multiplier": "2"},
                "inputs": {
                    "frames": {
                        "node_id": "split",
                        "label": "视频拆分",
                        "port": "frames",
                    }
                },
                "artifacts": [],
            },
        ),
    )
    dialog = PseudoProvenanceDialog(snapshot)
    try:
        assert isinstance(dialog.node_items["split"], NodeItem)
        assert dialog.node_items["split"].display_title == "视频拆分"
        assert dialog.node_items["rife"].display_title == "RIFE"
        assert dialog.node_items["split"].param_editor("start") is not None
        assert any(
            isinstance(item, QGraphicsPathItem) for item in dialog.scene.items()
        )
        assert "参数:" in dialog.details.toPlainText()
        assert "输入来源:" in dialog.details.toPlainText()
        assert "split" in dialog.details.toPlainText()

        dialog.show()
        app.processEvents()
        app.processEvents()
        dialog._zoom(2.0)
        dialog._zoom(2.0)
        app.processEvents()
        horizontal = dialog.view.horizontalScrollBar()
        vertical = dialog.view.verticalScrollBar()
        start_h = horizontal.value()
        start_v = vertical.value()
        center = dialog.view.viewport().rect().center()
        QTest.mousePress(
            dialog.view.viewport(), Qt.MouseButton.MiddleButton, pos=center
        )
        QTest.mouseMove(
            dialog.view.viewport(), center + QPoint(-80, -50), delay=10
        )
        QTest.mouseRelease(
            dialog.view.viewport(), Qt.MouseButton.MiddleButton, pos=center
        )
        assert (horizontal.value(), vertical.value()) != (start_h, start_v)
        assert (
            dialog.view.viewport().cursor().shape() == Qt.CursorShape.ArrowCursor
        )
    finally:
        dialog.close()


def test_history_can_instantiate_video_split_without_audio(app, tmp_path):
    from frame2x.core.cache import serialize_data_value
    from frame2x.core.history import ExecutionRecord, HistoryStore, RunHistory
    from frame2x.gui.history import HistoryDialog

    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    (frames_dir / "frame_00000001.png").write_bytes(b"frame")
    frames = FrameSequence(
        directory=frames_dir,
        fps=25.0,
        width=320,
        height=240,
        frame_count=1,
        pattern="frame_%08d.png",
        first_number=1,
    )
    split_definition = REGISTRY.require("frame_extract")
    graph = WorkflowGraph()
    graph.add_node("frame_extract", node_id="split")
    run = RunHistory(
        run_id="split-without-audio",
        state="succeeded",
        started_at=1.0,
        ended_at=2.0,
        workflow_id=graph.workflow_id,
        workflow_revision=1,
        graph_digest=graph.digest(),
        workflow_snapshot=graph.to_dict(),
        execution_snapshot=graph.to_dict(),
        records=[
            ExecutionRecord(
                node_id="split",
                node_type="frame_extract",
                label="视频拆分",
                state="succeeded",
                cache_key="split-cache",
                outputs={
                    "frames": {
                        "label": "帧序列",
                        "type": "frame_sequence",
                        "optional": split_definition.output_port("frames").optional,
                        "value": serialize_data_value(frames),
                        "artifact_id": "split-without-audio:split:frames",
                    },
                    "audio": {
                        "label": "音频",
                        "type": "audio",
                        "optional": False,
                        "value": None,
                        "artifact_id": "",
                    },
                },
            )
        ],
    )
    HistoryStore(tmp_path).save(run)
    dialog = HistoryDialog(
        tmp_path,
        workflow_id=run.workflow_id,
    )
    try:
        dialog.run_list.setCurrentRow(0)
        dialog.tree.setCurrentItem(dialog.tree.topLevelItem(0))
        assert dialog.action_instantiate_pseudo.isEnabled()
        dialog._instantiate_pseudo()
        assert dialog.pseudo_snapshot is not None
        assert [output.port for output in dialog.pseudo_snapshot.outputs] == [
            "frames"
        ]
    finally:
        dialog.close()


def test_pseudo_node_instantiation_and_pin_lifecycle(app, tmp_path, monkeypatch):
    from frame2x.core.cache import serialize_data_value
    from frame2x.core.data import VideoData
    from frame2x.core.history import ExecutionRecord, HistoryStore, RunHistory
    from frame2x.core.pseudo import PseudoSnapshot
    from frame2x.gui import main_window as main_window_module

    monkeypatch.setattr(main_window_module, "default_workspace", lambda: tmp_path)
    source_path = tmp_path / "cached.bin"
    source_path.write_bytes(b"cached-video")
    graph = WorkflowGraph()
    graph.add_node("rife", node_id="source")
    run = RunHistory(
        run_id="pseudo-run",
        state="succeeded",
        started_at=100.0,
        ended_at=101.0,
        workflow_id=graph.workflow_id,
        workflow_revision=2,
        graph_digest=graph.digest(),
        workflow_snapshot=graph.to_dict(),
        execution_snapshot=graph.to_dict(),
        records=[
            ExecutionRecord(
                node_id="source",
                node_type="rife",
                label="RIFE",
                state="succeeded",
                cache_key="pseudo-cache",
                outputs={
                    "video": {
                        "label": "视频",
                        "type": "video",
                        "optional": False,
                        "value": serialize_data_value(VideoData(path=source_path)),
                        "artifact_id": "pseudo-run:source:video",
                    }
                },
            )
        ],
    )
    HistoryStore(tmp_path).save(run)
    snapshot = PseudoSnapshot.from_run(run, "source", workspace=tmp_path)
    window = MainWindow()
    try:
        dialog = HistoryDialog(
            tmp_path,
            window,
            workflow_id=run.workflow_id,
        )
        try:
            dialog.run_list.setCurrentRow(0)
            dialog.tree.setCurrentItem(dialog.tree.topLevelItem(0))
            assert dialog.action_instantiate_pseudo.isEnabled()
        finally:
            dialog.close()

        node_id = window.canvas.add_pseudo_node(snapshot)
        assert node_id is not None
        item = window.canvas.node_items[node_id]
        assert item._pseudo
        assert "HIST" not in item.toolTip()
        owners = list(window.pin_store.load().values())
        assert owners
        assert owners[0]["owner_kind"] == "session"
        assert owners[0]["session_id"] == window.session.session_id

        workflow_path = tmp_path / "pseudo-workflow.json"
        window._current_path = workflow_path
        assert window.save_workflow()
        owners = list(window.pin_store.load().values())
        assert owners[0]["owner_kind"] == "saved"
        assert owners[0]["workflow_path"] == str(workflow_path.resolve())
        from frame2x.gui.pseudo import PseudoProvenanceDialog

        provenance = PseudoProvenanceDialog(snapshot, window)
        try:
            assert provenance.scene.items()
        finally:
            provenance.close()

        window.canvas.delete_nodes([node_id])
        assert window.pin_store.load() == {}
        window.canvas.undo_stack.undo()
        assert node_id in window.canvas.graph.nodes
        assert window.pin_store.load()
    finally:
        close_window(window)


def test_history_dialog_views_structured_run_log(app, tmp_path):
    from frame2x.core.history import HistoryStore, RunHistory
    from frame2x.core.run_log import RunLogWriter
    from frame2x.gui.history import RunLogDialog

    store = HistoryStore(tmp_path)
    store.save(
        RunHistory(
            run_id="log-run",
            state="succeeded",
            started_at=1.0,
            ended_at=2.0,
        )
    )
    writer = RunLogWriter(store.log_path("log-run"), "log-run", 1.0)
    writer.write("node", "节点", "alpha")
    writer.write("node", "节点", "beta")
    writer.finish("succeeded")

    dialog = HistoryDialog(tmp_path)
    try:
        dialog.run_list.setCurrentRow(0)
        assert dialog.log_button.isEnabled()
        log_dialog = RunLogDialog(store, "log-run", dialog)
        try:
            assert "alpha" in log_dialog.text.toPlainText()
            log_dialog.search.setText("beta")
            assert "alpha" not in log_dialog.text.toPlainText()
            assert "beta" in log_dialog.text.toPlainText()
        finally:
            log_dialog.close()
    finally:
        dialog.close()


def test_pseudo_pin_manager_lists_and_clears_orphan_owners(app, tmp_path, monkeypatch):
    from frame2x.core.pseudo import PseudoPinStore
    from frame2x.gui.pseudo import PseudoPinManagerDialog

    artifact = tmp_path / "outputs" / "kept.bin"
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b"kept")
    store = PseudoPinStore(tmp_path)
    store.path.write_text(
        json.dumps(
            {
                "format": "frame2x.pseudo-pins",
                "version": 1,
                "owners": {
                    "orphan": {
                        "workflow_id": "missing-workflow",
                        "scope": "root",
                        "node_id": "history",
                        "node_label": "RIFE",
                        "pin_id": "pin",
                        "source_run_id": "missing-run",
                        "paths": [str(artifact)],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    dialog = PseudoPinManagerDialog(store)
    try:
        assert dialog.tree.topLevelItemCount() == 1
        assert dialog.tree.topLevelItem(0).text(0) == "孤立"
        dialog.tree.setCurrentItem(dialog.tree.topLevelItem(0))
        assert dialog.clear_button.isEnabled()
        monkeypatch.setattr(
            QMessageBox,
            "warning",
            lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
        )
        dialog.clear_button.click()

        assert store.load() == {}
        assert artifact.exists()
        assert dialog.tree.topLevelItemCount() == 0
    finally:
        dialog.close()


def test_history_dialog_deletes_an_artifact(app, tmp_path, monkeypatch):
    from frame2x.core.history import (
        ArtifactRecord,
        ExecutionRecord,
        HistoryStore,
        RunHistory,
    )

    path = tmp_path / "outputs" / "delete-me.bin"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"artifact")
    stat = path.stat()
    artifact = ArtifactRecord(
        id="r1:node:out",
        node_id="node",
        port="out",
        type="video",
        path=path,
        lifetime="temporary",
        size=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
    )
    HistoryStore(tmp_path).save(
        RunHistory(
            run_id="r1",
            state="succeeded",
            started_at=100.0,
            ended_at=101.0,
            records=[
                ExecutionRecord(
                    node_id="node",
                    node_type="demo",
                    label="Demo",
                    state="succeeded",
                    artifacts=[artifact],
                )
            ],
        )
    )
    dialog = HistoryDialog(tmp_path)
    try:
        dialog.tree.setCurrentItem(dialog.tree.topLevelItem(0).child(0))
        monkeypatch.setattr(
            QMessageBox,
            "warning",
            lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
        )
        dialog.action_delete_artifact.trigger()
        assert not path.exists()
        loaded = HistoryStore(tmp_path).load("r1")
        assert loaded is not None
        assert loaded.records[0].artifacts[0].status == "deleted"
    finally:
        dialog.close()


def test_history_dialog_deletes_selected_record_without_artifact(
    app, tmp_path, monkeypatch
):
    from frame2x.core.history import (
        ArtifactRecord,
        ExecutionRecord,
        HistoryStore,
        RunHistory,
    )

    store = HistoryStore(tmp_path)
    path = tmp_path / "outputs" / "keep.bin"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"keep")
    stat = path.stat()
    store.save(
        RunHistory(
            run_id="delete-record",
            state="succeeded",
            started_at=1.0,
            ended_at=2.0,
            records=[
                ExecutionRecord(
                    node_id="node",
                    node_type="demo",
                    label="Demo",
                    state="succeeded",
                    artifacts=[
                        ArtifactRecord(
                            id="delete-record:node:out",
                            node_id="node",
                            port="out",
                            type="video",
                            path=path,
                            size=stat.st_size,
                            mtime_ns=stat.st_mtime_ns,
                        )
                    ],
                )
            ],
        )
    )
    dialog = HistoryDialog(tmp_path)
    try:
        monkeypatch.setattr(
            QMessageBox,
            "warning",
            lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
        )
        monkeypatch.setattr(
            QMessageBox,
            "information",
            lambda *args, **kwargs: QMessageBox.StandardButton.Ok,
        )

        dialog._delete_selected_history()

        assert store.load("delete-record") is None
        assert path.exists()
        assert dialog.run_list.count() == 0
    finally:
        dialog.close()


def test_history_dialog_clear_keeps_pinned_runs(app, tmp_path, monkeypatch):
    from frame2x.core.history import HistoryStore, RunHistory
    from frame2x.core.pseudo import PseudoPinStore

    store = HistoryStore(tmp_path)
    store.save(
        RunHistory(
            run_id="pinned-run",
            state="succeeded",
            started_at=1.0,
            ended_at=2.0,
            workflow_id="workflow",
        )
    )
    store.save(
        RunHistory(
            run_id="clear-run",
            state="failed",
            started_at=2.0,
            ended_at=3.0,
            workflow_id="workflow",
        )
    )
    PseudoPinStore(tmp_path, session_id="test-session").sync_workflow(
        "workflow",
        [
            {
                "scope": "root",
                "node_id": "history-node",
                "pin_id": "pin",
                "source_run_id": "pinned-run",
                "paths": [],
            }
        ],
        session_id="test-session",
    )

    dialog = HistoryDialog(
        tmp_path,
        workflow_id="workflow",
        session_id="test-session",
    )
    try:
        pinned_index = next(
            index
            for index, run in enumerate(dialog._filtered_runs)
            if run.run_id == "pinned-run"
        )
        dialog.run_list.setCurrentRow(pinned_index)
        assert not dialog.action_delete_run.isEnabled()
        assert "历史节点" in dialog.action_delete_run.toolTip()
        assert dialog.action_clear_history.isEnabled()

        messages: list[str] = []
        monkeypatch.setattr(
            QMessageBox,
            "warning",
            lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
        )
        monkeypatch.setattr(
            QMessageBox,
            "information",
            lambda _parent, _title, text, *args, **kwargs: (
                messages.append(text) or QMessageBox.StandardButton.Ok
            ),
        )

        dialog._clear_history()

        assert store.load("clear-run") is None
        assert store.load("pinned-run") is not None
        assert dialog.run_list.count() == 1
        assert any("保留 1 条固定记录" in text for text in messages)
    finally:
        dialog.close()


def test_run_skipping_selected_passes_skip_ids(app, monkeypatch):
    window = MainWindow()
    try:
        selected = window.canvas.selected_node_ids()
        if not selected:
            node = next(iter(window.canvas.node_items.values()))
            node.setSelected(True)
            selected = window.canvas.selected_node_ids()
        captured = []
        monkeypatch.setattr(
            window,
            "_start_run",
            lambda targets, force=None, skip=None: captured.append(
                (targets, force, skip)
            ),
        )
        window.run_skipping_selected()
        assert captured == [(None, None, selected)]
    finally:
        close_window(window)


def test_retry_failed_branch_can_include_upstream(app, monkeypatch):
    window = MainWindow()
    try:
        by_type = {node.type: node.id for node in window.canvas.root_graph.nodes.values()}
        split = by_type["frame_extract"]
        window._last_report = RunReport(
            run_id="r1",
            state="failed",
            records={split: NodeRecord(split, "视频拆分", NodeState.FAILED, "boom")},
            outputs={},
            run_dir=Path("/tmp"),
        )
        captured = []
        monkeypatch.setattr(
            window,
            "_start_run",
            lambda targets, force=None, skip=None: captured.append(
                (list(targets), list(force or []), skip)
            ),
        )
        window.retry_failed_branch(include_upstream=True)
        assert captured
        assert split in captured[0][1]
        assert by_type["video_source"] in captured[0][1]
    finally:
        close_window(window)


def test_cleanup_runs_keeps_the_newest_run(app, tmp_path, monkeypatch):
    window = MainWindow()
    try:
        window.workspace = tmp_path
        runs = tmp_path / "runs"
        for run_id in ("20260101-000000-aaaa", "20260102-000000-bbbb"):
            node_dir = runs / run_id / "node"
            node_dir.mkdir(parents=True)
            (node_dir / "out.bin").write_bytes(b"x" * 8)
        monkeypatch.setattr(
            "frame2x.gui.main_window.QMessageBox.question",
            lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
        )
        window.cleanup_runs()
        assert [path.name for path in runs.iterdir()] == ["20260102-000000-bbbb"]
    finally:
        close_window(window)


def test_retry_failed_branch_runs_only_the_downstream_branch(app, monkeypatch):
    window = MainWindow()
    try:
        by_type = {node.type: node.id for node in window.canvas.root_graph.nodes.values()}
        split = by_type["frame_extract"]
        encode = by_type["encode_video"]
        report = RunReport(
            run_id="r1",
            state="failed",
            records={
                split: NodeRecord(split, "视频拆分", NodeState.FAILED, "boom"),
                encode: NodeRecord(encode, "视频编码", NodeState.BLOCKED, "上游失败"),
            },
            outputs={},
            run_dir=Path("/tmp"),
        )
        window._last_report = report
        window._update_failure_actions()
        assert window.action_retry_failed.isEnabled()
        assert window.action_reset_failed.isEnabled()

        captured = []
        monkeypatch.setattr(
            window,
            "_start_run",
            lambda targets, force=None: captured.append((list(targets), list(force or []))),
        )
        window.retry_failed_branch()
        assert captured == [([encode], [split])]
    finally:
        close_window(window)


def test_retry_from_a_group_uses_the_group_as_target(app, monkeypatch):
    window = MainWindow()
    try:
        graph = make_group_graph()
        window.canvas.set_graph(graph)
        inner = "group::split"
        report = RunReport(
            run_id="r1",
            state="failed",
            records={inner: NodeRecord(inner, "视频拆分", NodeState.FAILED, "boom")},
            outputs={},
            run_dir=Path("/tmp"),
        )
        window._last_report = report
        captured = []
        monkeypatch.setattr(
            window,
            "_start_run",
            lambda targets, force=None: captured.append((list(targets), list(force or []))),
        )
        window.retry_failed_branch()
        assert captured == [(["group"], [inner])]
    finally:
        close_window(window)


def test_reset_failure_state_dismisses_the_branch(app, monkeypatch):
    window = MainWindow()
    try:
        by_type = {node.type: node.id for node in window.canvas.root_graph.nodes.values()}
        split = by_type["frame_extract"]
        encode = by_type["encode_video"]
        report = RunReport(
            run_id="r1",
            state="failed",
            records={
                split: NodeRecord(split, "视频拆分", NodeState.FAILED, "boom"),
                encode: NodeRecord(encode, "视频编码", NodeState.BLOCKED, "上游失败"),
            },
            outputs={},
            run_dir=Path("/tmp"),
        )
        window._last_report = report
        window.canvas.set_node_state(split, "failed", "boom")
        window.canvas.set_node_state(encode, "blocked", "上游失败")

        window.reset_failure_state()
        assert split in window._dismissed_failures
        assert encode in window._dismissed_failures
        assert window.canvas.node_states[split][0] == "idle"
        assert not window.action_retry_failed.isEnabled()

        captured = []
        monkeypatch.setattr(
            window,
            "_start_run",
            lambda targets, force=None: captured.append((list(targets), list(force or []))),
        )
        window.retry_failed_branch()
        assert captured == []
    finally:
        close_window(window)


def test_reset_failure_state_clears_persisted_markers(app, tmp_path):
    window = MainWindow()
    try:
        window.workspace = tmp_path
        marker = tmp_path / "cache" / "key" / "manifest.json"
        marker.parent.mkdir(parents=True)
        marker.write_text("{}", encoding="utf-8")
        OutputCache(tmp_path).mark_failed("key", "node", "Node", "boom")
        window._last_report = None
        window._update_failure_actions()
        assert window.action_reset_failed.isEnabled()
        assert not window.action_retry_failed.isEnabled()

        window.reset_failure_state()
        assert OutputCache(tmp_path).failed_count() == 0
        assert not window.action_reset_failed.isEnabled()
    finally:
        close_window(window)

def test_reset_failure_state_clears_only_the_branch_cache_keys(app, tmp_path):
    window = MainWindow()
    try:
        window.workspace = tmp_path
        for key in ("branch-key", "other-key"):
            marker = tmp_path / "cache" / key / "manifest.json"
            marker.parent.mkdir(parents=True)
            marker.write_text("{}", encoding="utf-8")
            OutputCache(tmp_path).mark_failed(key, key, key, "boom")
        by_type = {node.type: node.id for node in window.canvas.root_graph.nodes.values()}
        split = by_type["frame_extract"]
        encode = by_type["encode_video"]
        window._last_report = RunReport(
            run_id="r1",
            state="failed",
            records={
                split: NodeRecord(split, "视频拆分", NodeState.FAILED, "boom", cache_key="branch-key"),
                encode: NodeRecord(encode, "视频编码", NodeState.FAILED, "boom", cache_key="other-key"),
            },
            outputs={},
            run_dir=Path("/tmp"),
        )

        window.reset_failure_state(split)

        remaining = OutputCache(tmp_path).failed_entries()
        assert set(remaining) == {"other-key"}
    finally:
        close_window(window)


def test_gpu_selector_switches_between_combo_and_multi_list(app, monkeypatch):
    devices = (
        vulkan.VulkanDevice(index=0, name="GPU A", kind=2, memory_mb=8192),
        vulkan.VulkanDevice(index=1, name="GPU B", kind=2, memory_mb=8192),
    )
    monkeypatch.setattr(vulkan, "list_vulkan_devices", lambda: devices)

    window = MainWindow()
    try:
        item = next(
            item
            for item in window.canvas.node_items.values()
            if item.node.type == "rife"
        )
        multi = item._param_editors["multi_gpu"]
        selector = item._param_editors["gpu"]
        assert not multi.isChecked()
        assert selector.device_count() == 2
        assert not selector.is_multi()
        assert selector._scroll.isHidden()

        combo = selector._combo
        combo.setCurrentIndex(combo.findData("1"))
        assert item.node.parameters["gpu"] == "1"

        multi.setChecked(True)
        assert item.node.parameters["multi_gpu"] is True
        assert item.node.parameters["gpu"] == "0,1"
        assert selector.is_multi()
        assert not selector._scroll.isHidden()
        assert [box.isChecked() for _stored, box in selector._rows] == [True, True]

        selector._rows[1][1].setChecked(False)
        assert item.node.parameters["gpu"] == "0"

        multi.setChecked(False)
        assert item.node.parameters["gpu"] == "0"
        assert not selector.is_multi()
        assert selector._scroll.isHidden()
        assert combo.currentData() == "0"

        combo.setCurrentIndex(combo.findData("cpu"))
        assert item.node.parameters["gpu"] == "cpu"
        assert not multi.isEnabled()
    finally:
        close_window(window)


def test_gpu_selector_hides_multi_option_with_one_device(app, monkeypatch):
    monkeypatch.setattr(
        vulkan,
        "list_vulkan_devices",
        lambda: (
            vulkan.VulkanDevice(index=0, name="Only GPU", kind=2, memory_mb=8192),
        ),
    )

    window = MainWindow()
    try:
        item = next(
            item
            for item in window.canvas.node_items.values()
            if item.node.type == "rife"
        )
        multi = item._param_editors["multi_gpu"]
        selector = item._param_editors["gpu"]
        assert selector.device_count() == 1
        assert multi.isHidden()
        assert not selector.is_multi()
    finally:
        close_window(window)

def test_gpu_selector_keeps_an_existing_multi_value(app):
    from frame2x.gui.gpu_selector import GpuSelector

    selector = GpuSelector(
        (
            ("自动", "auto"),
            ("CPU", "cpu"),
            ("0: GPU A", "0"),
            ("1: GPU B", "1"),
        ),
        ("auto", "cpu"),
        "0,1",
        True,
    )
    assert selector.is_multi()
    assert [box.isChecked() for _stored, box in selector._rows] == [True, True]
    assert selector._combo.isHidden()

def test_gpu_selector_matches_field_width_and_aligns_rows(app):
    from frame2x.gui.gpu_selector import GpuSelector

    def selector_for(count: int) -> GpuSelector:
        choices = [("自动", "auto"), ("CPU", "cpu")] + [
            (f"{index}:  Intel(R) Arc(tm) B580 Graphics (BMG G21)", str(index))
            for index in range(count)
        ]
        selector = GpuSelector(choices, ("auto", "cpu"), "auto", False)
        selector.resize(244, 100)
        selector.show()
        app.processEvents()
        selector.set_multi(True, seed_all=True)
        app.processEvents()
        return selector

    two = selector_for(2)
    try:
        assert two.width() == 244
        assert two._combo.width() == 244
        assert two._scroll.width() == 244
        assert two._scroll.widget().width() == two._scroll.viewport().width()
        box = two._rows[0][1]
        label = box.parentWidget().findChild(QLabel)
        assert label is not None
        assert box.geometry().top() == label.geometry().top()
    finally:
        two.close()

    many = selector_for(8)
    try:
        assert many._scroll.verticalScrollBar().isVisible()
        assert many._scroll.width() == 244
        assert many._scroll.widget().width() == many._scroll.viewport().width()
    finally:
        many.close()


def test_inactive_valid_edge_can_be_enabled_from_context_menu(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        source = graph.add_node("video_source", node_id="source")
        encode = graph.add_node("encode_video", node_id="encode")
        encode.variant = "video"
        edge = graph.connect(source.id, "video", encode.id, "video", REGISTRY)
        graph.edges[0] = replace(edge, enabled=False, variant="video")
        window.canvas.set_graph(graph)
        app.processEvents()

        item = window.canvas.edge_items[0]
        assert item.state == "inactive"
        assert item.summary == "连接当前未启用"
        actions = {
            action.text(): action
            for action in window.canvas._build_edge_menu(item).actions()
        }
        assert list(actions) == ["启用连接", "删除连线"]
        actions["启用连接"].trigger()
        assert len(window.canvas.graph.active_edges()) == 1
        assert window.canvas.edge_items[0].state == "active"
    finally:
        close_window(window)


def test_warning_badge_stays_above_nodes_but_below_node_popup(app):
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        canvas = window.canvas
        graph = WorkflowGraph()
        source = graph.add_node("video_source", node_id="source")
        encode = graph.add_node("encode_video", node_id="encode")
        graph.connect(source.id, "video", encode.id, "frames", REGISTRY)
        canvas.set_graph(graph)
        app.processEvents()

        overlay = canvas._badge_overlay
        assert overlay is not None
        assert overlay.zValue() > max(
            item.zValue() for item in canvas.node_items.values()
        )
        encode_item = canvas.node_items[encode.id]
        combo = encode_item._variant_combo
        assert combo is not None
        combo.showPopup()
        popup = combo._popup_proxy
        assert popup is not None
        assert popup.zValue() > overlay.zValue()
        combo.hidePopup()
    finally:
        close_window(window)


def test_incompatible_error_edge_can_be_deleted_from_canvas(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        source = graph.add_node("video_source", node_id="source")
        encode = graph.add_node("encode_video", node_id="encode")
        edge = graph.connect(source.id, "video", encode.id, "frames", REGISTRY)
        window.canvas.set_graph(graph)
        app.processEvents()

        item = window.canvas.edge_items[0]
        assert item.state == "invalid"
        assert [action.text() for action in window.canvas._build_edge_menu(item).actions()] == [
            "删除连线"
        ]
        assert window.canvas.delete_connection(edge.id)
        assert window.canvas.graph.edges == []
        assert window.canvas.edge_items == []
    finally:
        close_window(window)


def test_incompatible_edge_disconnects_by_dragging_from_input(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        graph = WorkflowGraph()
        source = graph.add_node("video_source", node_id="source")
        encode = graph.add_node("encode_video", node_id="encode")
        graph.connect(source.id, "video", encode.id, "frames", REGISTRY)
        canvas.set_graph(graph)
        app.processEvents()

        encode_item = canvas.node_items[encode.id]
        canvas.begin_link(encode_item, "frames", True)
        assert canvas.link_active
        assert canvas._link["item"].node.id == source.id
        assert canvas._link["port"] == "video"
        assert not canvas._link["is_input"]
        assert canvas.graph.edges == []

        canvas.finish_link(QPointF(-5000.0, -5000.0))
        assert canvas.graph.edges == []
        assert canvas.undo_stack.canUndo()
        canvas.undo_stack.undo()
        assert len(canvas.graph.edges) == 1
        assert not canvas.graph.edges[0].enabled
    finally:
        close_window(window)


def test_invalid_edge_with_missing_source_port_disconnects_on_input_drag(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        graph = WorkflowGraph()
        upscale = graph.add_node("realcugan", node_id="upscale")
        upscale.variant = "frames"
        encode = graph.add_node("encode_video", node_id="encode")
        encode.variant = "frames"
        graph.connect(upscale.id, "frames", encode.id, "frames", REGISTRY)
        canvas.set_graph(graph)
        canvas.set_node_variant(upscale.id, "images")
        app.processEvents()

        assert len(canvas.graph.inactive_edges()) == 1
        assert canvas.edge_items == []
        encode_item = canvas.node_items[encode.id]
        canvas.begin_link(encode_item, "frames", True)
        assert not canvas.link_active
        assert canvas.graph.edges == []
        assert canvas.undo_stack.canUndo()
        canvas.undo_stack.undo()
        assert len(canvas.graph.edges) == 1
        assert not canvas.graph.edges[0].enabled
    finally:
        close_window(window)


def test_missing_output_port_hides_edge_until_compatible(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        upscale = graph.add_node("realcugan", node_id="upscale")
        upscale.variant = "frames"
        encode = graph.add_node("encode_video", node_id="encode")
        encode.variant = "frames"
        graph.connect(upscale.id, "frames", encode.id, "frames", REGISTRY)
        window.canvas.set_graph(graph)
        assert len(window.canvas.edge_items) == 1

        window.canvas.set_node_variant(upscale.id, "images")
        app.processEvents()
        assert len(window.canvas.graph.inactive_edges()) == 1
        assert window.canvas.edge_items == []
        assert window.canvas._badge_overlay is None

        window.canvas.set_node_variant(upscale.id, "frames")
        app.processEvents()
        assert len(window.canvas.edge_items) == 1
        assert window.canvas.edge_items[0].state == "active"
    finally:
        close_window(window)


def test_drag_guide_previews_and_keeps_incompatible_connection(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        graph = WorkflowGraph()
        source = graph.add_node("video_source", node_id="source", position=(0, 0))
        encode = graph.add_node("encode_video", node_id="encode", position=(400, 0))
        canvas.set_graph(graph)
        app.processEvents()
        notices: list[tuple[str, str]] = []
        canvas.status_message.connect(
            lambda text, level: notices.append((text, level))
        )

        source_item = canvas.node_items[source.id]
        encode_item = canvas.node_items[encode.id]
        canvas.begin_link(source_item, "video", False)
        target = encode_item.mapToScene(encode_item.port_center("frames", True))
        canvas.update_link(target)
        assert canvas._link_item is not None
        assert canvas._link_item.pen().color() == QColor(theme.ERROR)
        assert canvas._link_item.path().pointAtPercent(1.0) == target
        canvas.finish_link(target)

        edge = next(
            edge
            for edge in graph.edges
            if edge.source_node == source.id and edge.target_node == encode.id
        )
        assert not edge.enabled
        assert canvas.edge_items[0].state == "invalid"
        assert canvas.edge_items[0].summary == "端口类型不匹配"
        assert notices == []
    finally:
        close_window(window)


def test_encode_dynamic_crf_range_and_av1_preset(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        encode = graph.add_node("encode_video", node_id="encode")
        encode.parameters = REGISTRY.default_parameters(REGISTRY.require("encode_video"))
        window.canvas.set_graph(graph)
        app.processEvents()
        item = window.canvas.node_items["encode"]
        codec = item.param_editor("codec")
        preset = item.param_editor("preset")
        crf = item.param_editor("crf")
        assert isinstance(codec, QComboBox)
        assert isinstance(preset, QComboBox)
        assert isinstance(crf, QSpinBox)

        codec.setCurrentIndex(codec.findData("libsvtav1"))
        app.processEvents()
        assert item._param_labels["crf"].text() == "CRF (0–63)"
        assert crf.maximum() == 63
        assert [preset.itemData(index) for index in range(preset.count())] == [
            str(index) for index in range(14)
        ]
        assert preset.currentData() == "8"

        crf.setValue(60)
        codec.setCurrentIndex(codec.findData("libx264"))
        app.processEvents()
        assert item._param_labels["crf"].text() == "CRF (0–51)"
        assert crf.maximum() == 51
        assert crf.value() == 51
        assert encode.parameters["crf"] == 51
    finally:
        close_window(window)


def test_encode_rate_mode_switches_quality_vbr_cbr_and_two_pass_editors(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        encode = graph.add_node("encode_video", node_id="encode")
        encode.parameters = REGISTRY.default_parameters(REGISTRY.require("encode_video"))
        window.canvas.set_graph(graph)
        app.processEvents()
        item = window.canvas.node_items["encode"]
        mode = item.param_editor("rate_mode")
        assert isinstance(mode, QComboBox)
        assert [mode.itemData(index) for index in range(mode.count())] == [
            "quality",
            "bitrate",
            "cbr",
            "two_pass",
        ]
        crf = item.param_editor("crf")
        bitrate = item.param_editor("bitrate_kbps")
        maximum = item.param_editor("max_bitrate_kbps")
        buffer_size = item.param_editor("buffer_kbps")
        assert not crf.isHidden()
        assert bitrate.isHidden()

        mode.setCurrentIndex(mode.findData("bitrate"))
        app.processEvents()
        assert crf.isHidden()
        assert not bitrate.isHidden()
        assert not maximum.isHidden()
        assert not buffer_size.isHidden()
        assert item._param_labels["bitrate_kbps"].text() == "平均码率 (kbps)"

        mode.setCurrentIndex(mode.findData("cbr"))
        app.processEvents()
        assert maximum.isHidden()
        assert not buffer_size.isHidden()
        assert item._param_labels["bitrate_kbps"].text() == "目标码率 (kbps)"

        mode.setCurrentIndex(mode.findData("two_pass"))
        app.processEvents()
        assert not maximum.isHidden()
        assert not buffer_size.isHidden()
    finally:
        close_window(window)


def test_encode_refreshes_hardware_codec_after_probe(app, monkeypatch):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        encode = graph.add_node("encode_video", node_id="encode")
        encode.parameters = REGISTRY.default_parameters(REGISTRY.require("encode_video"))
        window.canvas.set_graph(graph)
        app.processEvents()
        monkeypatch.setattr(
            tools,
            "hardware_capabilities",
            lambda: tools.HardwareCapabilities(
                encoders={"h264_nvenc": frozenset({"yuv420p", "p010le", "p210le"})}
            ),
        )
        item = window.canvas.node_items["encode"]
        assert item.refresh_dynamic_ui() is False
        codec = item.param_editor("codec")
        assert isinstance(codec, QComboBox)
        assert codec.findData("h264_nvenc") >= 0
        codec.setCurrentIndex(codec.findData("h264_nvenc"))
        app.processEvents()
        assert not item.param_editor("nvenc_cq").isHidden()
        assert item.param_editor("crf").isHidden()
        pixel_format = item.param_editor("pixel_format")
        assert isinstance(pixel_format, QComboBox)
        assert [
            pixel_format.itemData(index) for index in range(pixel_format.count())
        ] == ["yuv420p", "p010le", "p210le"]
        rate_mode = item.param_editor("rate_mode")
        assert isinstance(rate_mode, QComboBox)
        assert rate_mode.findData("two_pass") < 0
    finally:
        close_window(window)


def test_encode_refreshes_software_and_audio_encoder_choices(app, monkeypatch):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        encode = graph.add_node("encode_video", node_id="encode")
        encode.parameters = REGISTRY.default_parameters(
            REGISTRY.require("encode_video")
        )
        window.canvas.set_graph(graph)
        app.processEvents()
        item = window.canvas.node_items["encode"]
        monkeypatch.setattr(
            tools,
            "hardware_capabilities",
            lambda: tools.HardwareCapabilities(
                encoders={},
                software_video_encoders=frozenset({"libx265"}),
                audio_encoders=frozenset({"aac"}),
            ),
        )

        item.refresh_dynamic_ui()
        codec = item.param_editor("codec")
        audio = item.param_editor("audio_mode")
        assert isinstance(codec, QComboBox)
        assert isinstance(audio, QComboBox)
        assert [
            codec.itemData(index) for index in range(codec.count())
        ] == ["libx265", "libx264"]
        assert "当前不可用" in codec.itemText(codec.findData("libx264"))
        assert [
            audio.itemData(index) for index in range(audio.count())
        ] == ["copy", "aac", "none"]
    finally:
        close_window(window)


def test_encode_tune_menu_follows_encoder_support(app, monkeypatch):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        encode = graph.add_node("encode_video", node_id="encode")
        encode.parameters = REGISTRY.default_parameters(REGISTRY.require("encode_video"))
        window.canvas.set_graph(graph)
        app.processEvents()
        item = window.canvas.node_items["encode"]
        codec = item.param_editor("codec")
        tune = item.param_editor("tune")
        extra = item.param_editor("extra_args")
        assert isinstance(codec, QComboBox)
        assert isinstance(tune, QComboBox)
        assert not tune.isHidden()
        assert tune.findData("animation") >= 0
        assert extra.placeholderText() == "例如 -g 120"

        codec.setCurrentIndex(codec.findData("libsvtav1"))
        app.processEvents()
        assert tune.isHidden()

        monkeypatch.setattr(
            tools,
            "hardware_capabilities",
            lambda: tools.HardwareCapabilities(
                encoders={"h264_nvenc": frozenset({"yuv420p"})}
            ),
        )
        item.refresh_dynamic_ui()
        codec.setCurrentIndex(codec.findData("h264_nvenc"))
        app.processEvents()
        assert not tune.isHidden()
        assert tune.findData("hq") >= 0
        assert tune.findData("uhq") < 0
    finally:
        close_window(window)


def test_format_diagnostic_refreshes_when_output_format_changes(app):
    window = MainWindow()
    try:
        canvas = window.canvas
        graph = WorkflowGraph()
        graph.add_node("frame_extract", node_id="extract", position=(0, 0))
        graph.add_node("anime4kcpp", node_id="anime", position=(360, 0))
        canvas.set_graph(graph)

        assert canvas.connect_ports("extract", "frames", "anime", "frames") is None
        item = canvas.edge_items[0]
        edge = item.edge
        assert item.state == "active"
        assert canvas._badge_overlay is None

        canvas.node_items["extract"]._set_param("format", "webp")

        assert canvas.edge_items[0] is item
        assert item.state == "invalid"
        assert item.summary == "Anime4KCPP 不支持 WebP 输入"
        assert item.toolTip() == item.summary
        assert canvas._badge_overlay is not None
        assert edge.enabled

        item.setSelected(True)
        assert canvas._badge_overlay.boundingRect().contains(item._label_rect())

        long_summary = "Anime4KCPP 不支持 WebP / PNG / JPEG / 其他图片格式 输入"
        item.set_diagnostic("invalid", long_summary)
        assert item._label_rect().width() > 220
        assert canvas._badge_overlay.boundingRect().contains(item._label_rect())

        canvas.node_items["extract"]._set_param("format", "jpg")

        assert item.state == "active"
        assert item.summary == ""
        assert item.toolTip() == ""
        assert canvas._badge_overlay is None
        assert edge.enabled
    finally:
        close_window(window)



def test_long_combo_popup_scrolls_and_flips_without_splitting(app):
    window = MainWindow()
    try:
        graph = WorkflowGraph()
        definition = REGISTRY.require("encode_video")
        graph.add_node(
            "encode_video",
            node_id="encode",
            parameters=REGISTRY.default_parameters(definition),
            position=(0.0, 0.0),
        )
        window.resize(1200, 800)
        window.show()
        canvas = window.canvas
        canvas.set_graph(graph)
        canvas.resetTransform()
        canvas.setSceneRect(QRectF(-1000.0, -1000.0, 2000.0, 2000.0))
        app.processEvents()

        item = canvas.node_items["encode"]
        combo = item.param_editor("codec")
        assert combo is not None
        combo.clear()
        for index in range(100):
            combo.addItem(f"Codec item {index:03d}", f"codec-{index}")
        combo.setCurrentIndex(0)
        app.processEvents()

        def center_anchor(fraction: float) -> None:
            anchor = combo._scene_anchor_rect()
            visible = canvas.visible_scene_rect()
            canvas.centerOn(
                anchor.center().x(),
                anchor.center().y()
                - (fraction - 0.5) * visible.height(),
            )
            app.processEvents()

        center_anchor(0.20)
        anchor = combo._scene_anchor_rect()
        visible = canvas.visible_scene_rect()
        combo.showPopup()
        app.processEvents()

        popup = combo._popup_proxy
        view = combo.view()
        scrollbar = view.verticalScrollBar()
        popup_rect = popup.sceneBoundingRect()

        assert popup_rect.top() >= anchor.bottom()
        assert visible.contains(popup_rect)
        assert scrollbar.isVisible()
        assert scrollbar.maximum() > 0
        rows = combo.maxVisibleItems()
        row_height = view.sizeHintForRow(0)
        assert view.viewport().height() <= rows * row_height + 1

        scale = canvas.transform().m11()
        previous = scrollbar.value()
        send_wheel(canvas, canvas.mapFromScene(popup_rect.center()))
        assert scrollbar.value() > previous
        assert canvas.transform().m11() == pytest.approx(scale)

        window.resize(1100, 740)
        app.processEvents()
        app.processEvents()
        assert canvas.visible_scene_rect().contains(
            combo._popup_proxy.sceneBoundingRect()
        )

        combo.hidePopup()
        combo.setCurrentIndex(80)
        combo.showPopup()
        app.processEvents()
        selected_rect = view.visualRect(combo.model().index(80, 0))
        assert view.viewport().rect().intersects(selected_rect)
        assert scrollbar.value() > 0

        combo.hidePopup()
        center_anchor(0.88)
        anchor = combo._scene_anchor_rect()
        visible = canvas.visible_scene_rect()
        combo.showPopup()
        app.processEvents()
        popup_rect = combo._popup_proxy.sceneBoundingRect()
        assert popup_rect.bottom() <= anchor.top()
        assert visible.contains(popup_rect)

        combo.hidePopup()
        combo.clear()
        combo.addItems(("A", "B", "C"))
        combo.showPopup()
        app.processEvents()
        assert not scrollbar.isVisible()
        assert scrollbar.maximum() == 0
        combo.hidePopup()
    finally:
        close_window(window)
