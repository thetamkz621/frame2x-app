from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from frame2x import nodes  # noqa: F401
from frame2x.core.data import (
    FrameSequence,
    ImageItem,
    ImageSet,
    VideoData,
    scan_frames,
)
from frame2x.core.executor import PreviewStream
from frame2x.core.graph import (
    Edge,
    GroupDefinition,
    GroupEndpoint,
    NodeInstance,
    WorkflowGraph,
)
from frame2x.core.groups import resolve_group_output
from frame2x.core.registry import REGISTRY
from frame2x.gui.canvas import NodeCanvas
from frame2x.gui.main_window import MainWindow
from frame2x.gui.preview import DecodedImage, PreviewPanel
from frame2x.gui.preview_controller import PreviewController
from frame2x.gui.preview_video import (
    NativeVideoBackend,
    UnavailableVideoBackend,
    VideoBackend,
)


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance()
    return instance if instance is not None else QApplication([])


def wait_until(app, predicate, timeout: float = 2.5) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def make_png(path: Path, color: str, size: tuple[int, int] = (32, 24)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pixmap = QPixmap(*size)
    pixmap.fill(QColor(color))
    assert pixmap.save(str(path))
    return path


def make_frames(directory: Path, count: int, fps: float = 20.0) -> FrameSequence:
    colors = ["#336699", "#996633", "#669933", "#993366", "#336633"]
    for index in range(1, count + 1):
        make_png(
            directory / f"frame_{index:08d}.png",
            colors[(index - 1) % len(colors)],
            (32 + index, 20),
        )
    return scan_frames(directory, fps)


def center_color(panel: PreviewPanel) -> QColor:
    image = panel.image.pixmap().toImage()
    return image.pixelColor(image.width() // 2, image.height() // 2)


def close_window(window: MainWindow) -> None:
    window._dirty = False
    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
    QCoreApplication.processEvents()


class FakeMediaPlayer(QObject):
    positionChanged = Signal("qlonglong")
    durationChanged = Signal("qlonglong")
    playbackStateChanged = Signal(object)
    mediaStatusChanged = Signal(object)
    errorOccurred = Signal(object, str)

    class PlaybackState:
        PlayingState = 1

    class MediaStatus:
        EndOfMedia = 2

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.calls: list[tuple] = []

    def setVideoOutput(self, widget) -> None:
        self.calls.append(("video", widget))

    def setAudioOutput(self, audio) -> None:
        self.calls.append(("audio", audio))

    def setSource(self, source) -> None:
        self.calls.append(("source", source))

    def setPosition(self, position: int) -> None:
        self.calls.append(("position", position))

    def play(self) -> None:
        self.calls.append(("play",))

    def pause(self) -> None:
        self.calls.append(("pause",))

    def stop(self) -> None:
        self.calls.append(("stop",))


class FakeAudioOutput(QObject):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.muted = False
        self.volume = 1.0

    def setMuted(self, muted: bool) -> None:
        self.muted = bool(muted)

    def setVolume(self, volume: float) -> None:
        self.volume = float(volume)


class FakeVideoBackend(VideoBackend):
    available = True

    def __init__(self) -> None:
        super().__init__()
        self._widget = QWidget()
        self.loaded: list[Path] = []
        self.play_calls = 0
        self.pause_calls = 0
        self.stop_calls = 0
        self.release_calls = 0
        self.positions: list[int] = []
        self.muted: list[bool] = []
        self.volumes: list[int] = []
        self.playing = False

    def widget(self) -> QWidget:
        return self._widget

    def load(self, path: Path) -> None:
        self.loaded.append(Path(path))
        self.duration_changed.emit(10_000)
        self.position_changed.emit(0)
        self.playing = False
        self.playing_changed.emit(False)

    def play(self) -> None:
        self.play_calls += 1
        self.playing = True
        self.playing_changed.emit(True)

    def pause(self) -> None:
        self.pause_calls += 1
        self.playing = False
        self.playing_changed.emit(False)

    def stop(self) -> None:
        self.stop_calls += 1
        self.playing = False
        self.playing_changed.emit(False)

    def release(self) -> None:
        self.release_calls += 1
        self.playing = False
        self.playing_changed.emit(False)

    def set_position(self, milliseconds: int) -> None:
        self.positions.append(int(milliseconds))

    def set_muted(self, muted: bool) -> None:
        self.muted.append(bool(muted))

    def set_volume(self, percent: int) -> None:
        self.volumes.append(int(percent))


def test_native_video_backend_relays_qlonglong_player_signals(app):
    backend = NativeVideoBackend(
        (FakeAudioOutput, FakeMediaPlayer, QWidget)
    )
    positions: list[int] = []
    durations: list[int] = []
    playing: list[bool] = []
    backend.position_changed.connect(positions.append)
    backend.duration_changed.connect(durations.append)
    backend.playing_changed.connect(playing.append)

    backend._player.positionChanged.emit(86_400_123)
    backend._player.durationChanged.emit(86_500_000)
    backend._player.playbackStateChanged.emit(
        FakeMediaPlayer.PlaybackState.PlayingState
    )
    backend._player.mediaStatusChanged.emit(FakeMediaPlayer.MediaStatus.EndOfMedia)

    assert positions == [86_400_123]
    assert durations == [86_500_000]
    assert playing == [True, False]


def test_preview_panel_navigates_images_and_loads_thumbnails_lazily(app, tmp_path):
    paths = [
        make_png(tmp_path / name, color)
        for name, color in (
            ("first.png", "#336699"),
            ("second.png", "#996633"),
            ("third.png", "#669933"),
        )
    ]
    images = ImageSet(
        tuple(ImageItem(path, 32, 24, path.name) for path in paths),
        root=tmp_path,
    )
    panel = PreviewPanel()
    try:
        panel.resize(320, 420)
        panel.show()
        panel.show_images("图片输入", images, status="即时预览", status_kind="live")
        assert panel.status.text() == "即时预览"
        assert panel.index_label.text() == "1 / 3"
        assert wait_until(app, lambda: not panel.image.pixmap().isNull())
        assert center_color(panel) == QColor("#336699")
        assert panel.thumbnails.isVisible()
        assert wait_until(
            app,
            lambda: (panel._generation, 0) in panel._thumb_cache,
        )

        panel.next_button.click()
        assert panel.index_label.text() == "2 / 3"
        assert wait_until(app, lambda: center_color(panel) == QColor("#996633"))
        panel.step(-1)
        assert wait_until(app, lambda: center_color(panel) == QColor("#336699"))

        panel.thumbnails.setCurrentIndex(panel._thumb_model.index(2, 0))
        assert wait_until(app, lambda: center_color(panel) == QColor("#669933"))
        assert "3 张图片" in panel.detail.text()
    finally:
        panel.close()


def test_preview_panel_appends_processing_frames_without_resetting_gallery(
    app, tmp_path
):
    frames = make_frames(tmp_path / "rife", 6, fps=20.0)
    paths = frames.frame_paths()
    panel = PreviewPanel()
    try:
        panel.resize(320, 420)
        panel.show()
        panel.show_processing(
            "RIFE", "frames", paths[:2], expected=6, fps=20.0
        )
        assert wait_until(app, lambda: panel.image.has_image())
        generation = panel._generation
        assert panel._thumb_model.rowCount() == 2
        assert panel.index_label.text() == "2 / 2"
        assert (generation, 1) in panel._thumb_cache

        panel.show_processing(
            "RIFE", "frames", paths[:4], expected=6, fps=20.0
        )
        assert panel._generation == generation
        assert panel._thumb_model.rowCount() == 4
        assert panel.index_label.text() == "4 / 4"
        assert (generation, 1) in panel._thumb_cache
        assert wait_until(app, lambda: center_color(panel) == QColor("#993366"))

        panel.step(-1)
        assert panel._current_index == 2
        panel.show_processing(
            "RIFE", "frames", paths, expected=6, fps=20.0
        )
        assert panel._generation == generation
        assert panel._thumb_model.rowCount() == 6
        assert panel._current_index == 2
        assert panel.index_label.text() == "3 / 6"
    finally:
        panel.close()


def test_viewer_decode_serves_current_thumbnail_and_uses_display_size(
    app, tmp_path, monkeypatch
):
    path = make_png(tmp_path / "still.png", "#336699")
    panel = PreviewPanel()
    submitted: list[tuple[int, Path, object, object]] = []

    def fake_submit(image_path, maximum, pool):
        decode_id = 1000 + len(submitted)
        submitted.append((decode_id, image_path, maximum, pool))
        return decode_id

    monkeypatch.setattr(panel, "_submit_decode", fake_submit)
    try:
        panel.resize(320, 420)
        panel.show()
        panel.show_image_paths("图片输入", [path], "1 张图片")
        assert len(submitted) == 1
        maximum = submitted[0][2]
        assert 480 <= maximum.width() <= 800
        assert 360 <= maximum.height() <= 600

        image = QImage(64, 48, QImage.Format.Format_RGB32)
        image.fill(QColor("#336699"))
        panel._on_decoded(
            submitted[0][0], DecodedImage(image=image, width=64, height=48)
        )
        assert panel.image.has_image()
        assert (panel._generation, 0) in panel._thumb_cache
        assert len(submitted) == 1
    finally:
        panel.close()


def test_viewer_coalesces_requests_and_displays_playback_frames(
    app, tmp_path, monkeypatch
):
    paths = [
        make_png(tmp_path / f"{index:04d}.png", "#336699") for index in range(8)
    ]
    panel = PreviewPanel()
    submitted: list[int] = []

    def fake_submit(image_path, maximum, pool):
        decode_id = 2000 + len(submitted)
        submitted.append(decode_id)
        return decode_id

    monkeypatch.setattr(panel, "_submit_decode", fake_submit)
    monkeypatch.setattr(panel, "_ensure_thumbnail", lambda _index: None)
    try:
        panel.resize(320, 420)
        panel.show()
        panel.show_image_paths("帧序列", paths, "8 帧", fps=60.0)
        assert submitted == [2000]

        panel._play_timer.start(1000)
        for index in range(1, 6):
            panel._select_index(index, opportunistic=True)
        panel._play_timer.stop()
        assert submitted == [2000]

        red = QImage(64, 48, QImage.Format.Format_RGB32)
        red.fill(QColor("#ff0000"))
        panel._on_decoded(2000, DecodedImage(image=red, width=64, height=48))
        assert center_color(panel) == QColor("#ff0000")
        assert len(submitted) == 2

        # A manual jump raises the cutoff, so the already-running frame must
        # not flash before the newly requested frame arrives.
        panel.step(-1)
        green = QImage(64, 48, QImage.Format.Format_RGB32)
        green.fill(QColor("#00ff00"))
        panel._on_decoded(submitted[1], DecodedImage(image=green, width=64, height=48))
        assert center_color(panel) == QColor("#ff0000")
        assert len(submitted) == 3

        blue = QImage(64, 48, QImage.Format.Format_RGB32)
        blue.fill(QColor("#0000ff"))
        panel._on_decoded(submitted[2], DecodedImage(image=blue, width=64, height=48))
        assert center_color(panel) == QColor("#0000ff")
    finally:
        panel.close()


def test_preview_panel_keeps_large_image_sets_virtual_and_recovers_from_bad_file(
    app, tmp_path
):
    paths = []
    for index in range(30):
        paths.append(make_png(tmp_path / f"{index:03d}.png", "#336699", (16, 12)))
    bad = tmp_path / "031.png"
    bad.write_bytes(b"not a png")
    paths.append(bad)
    panel = PreviewPanel()
    try:
        panel.resize(320, 420)
        panel.show()
        panel.show_image_paths("图片输入", paths, "31 张图片", status="即时预览")
        assert wait_until(app, lambda: not panel.image.pixmap().isNull())
        assert panel._thumb_model.rowCount() == 31
        assert len(panel._thumb_cache) < len(paths)
        assert wait_until(
            app, lambda: (panel._generation, 0) in panel._thumb_cache
        )

        panel.step(30)
        assert wait_until(app, lambda: panel.image.text() == "图片文件无法读取")
        assert panel.detail.text() == "31 张图片"
        panel.step(-1)
        assert wait_until(app, lambda: not panel.image.pixmap().isNull())
    finally:
        panel.close()


def test_preview_panel_steps_and_plays_a_frame_sequence(app, tmp_path):
    frames = make_frames(tmp_path / "sequence", 3, fps=20.0)
    panel = PreviewPanel()
    try:
        panel.resize(320, 420)
        panel.show()
        panel.show_frames("RIFE", frames, status="本次结果")
        assert wait_until(app, lambda: not panel.image.pixmap().isNull())
        assert "3 帧" in panel.detail.text()
        assert "40x20" not in panel.detail.text()  # metadata comes from FrameSequence
        assert panel.frame_slider.isVisible()
        assert panel.frame_slider.maximum() == 2
        assert panel.play_button.text() == ""
        assert not panel.play_button.icon().isNull()
        assert panel.play_button.property("playing") is False

        panel.frame_slider.setValue(1)
        assert panel.index_label.text() == "2 / 3"
        assert wait_until(app, lambda: center_color(panel) == QColor("#996633"))

        panel.play_button.click()
        assert panel.play_button.text() == ""
        assert panel.play_button.property("playing") is True
        assert panel.play_button.toolTip() == "暂停"
        assert wait_until(app, lambda: panel._current_index == 2, timeout=1.5)
        assert wait_until(
            app, lambda: panel.play_button.property("playing") is False
        )
        assert panel.play_button.toolTip() == "播放"
        assert panel.index_label.text() == "3 / 3"
    finally:
        panel.close()


def test_preview_panel_does_not_load_multimedia_until_play(
    app, tmp_path, monkeypatch
):
    from frame2x.gui import preview as preview_module

    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    created: list[object] = []
    backend = FakeVideoBackend()

    def factory(parent=None):
        created.append(parent)
        return backend

    monkeypatch.setattr(preview_module, "create_video_backend", factory)
    panel = PreviewPanel()
    try:
        panel.resize(320, 420)
        panel.show()
        panel.show_video_path("视频输入", video, video.name, status="即时预览")
        assert created == []
        assert panel.video_backend is None
        assert "视频预览" in panel.video_fallback.text()
        assert panel.video_fallback.icon.isEnabled()
        assert panel.video_fallback.icon.toolTip() == "播放"
        assert (
            panel.video_fallback.icon.cursor().shape()
            == Qt.CursorShape.PointingHandCursor
        )
        assert panel.video_play_button.isEnabled()
        assert not panel.video_slider.isEnabled()

        panel.video_play_button.click()
        assert len(created) == 1
        assert backend.loaded == [video.resolve()]
        assert backend.play_calls == 1
        assert panel.video_backend is backend
        assert panel.video_slider.isEnabled()
    finally:
        panel.close()


def test_ready_video_icon_click_starts_playback(app, tmp_path, monkeypatch):
    from frame2x.gui import preview as preview_module

    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    backend = FakeVideoBackend()
    monkeypatch.setattr(
        preview_module, "create_video_backend", lambda parent=None: backend
    )
    panel = PreviewPanel()
    try:
        panel.resize(320, 420)
        panel.show()
        panel.show_video_path("视频输入", video, video.name, status="即时预览")
        assert panel.video_fallback.icon.isEnabled()
        assert panel.video_fallback.icon.toolTip() == "播放"
        assert (
            panel.video_fallback.icon.cursor().shape()
            == Qt.CursorShape.PointingHandCursor
        )

        panel.video_fallback.icon.click()

        assert backend.loaded == [video.resolve()]
        assert backend.play_calls == 1
        assert panel.video_backend is backend
        assert panel.video_stack.currentWidget() is backend.widget()
    finally:
        panel.close()


def test_preview_module_does_not_import_qt_multimedia_at_startup():
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    pythonpath = str(root / "src")
    if env.get("PYTHONPATH"):
        pythonpath = f"{pythonpath}{os.pathsep}{env['PYTHONPATH']}"
    env["PYTHONPATH"] = pythonpath
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import frame2x.gui.preview; "
                "raise SystemExit(1 if 'PySide6.QtMultimedia' in sys.modules else 0)"
            ),
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_pulse_audio_availability_probes_configured_unix_socket(monkeypatch):
    from frame2x.gui import preview_video

    monkeypatch.setenv("PULSE_SERVER", "unix:/tmp/frame2x-test-pulse")
    monkeypatch.setattr(
        preview_video,
        "_pulse_socket_connectable",
        lambda path: path == "/tmp/frame2x-test-pulse",
    )
    assert preview_video._pulse_audio_available()

    monkeypatch.setattr(
        preview_video, "_pulse_socket_connectable", lambda _path: False
    )
    assert not preview_video._pulse_audio_available()


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="PulseAudio selection is Linux-specific",
)
def test_linux_video_environment_prefers_pulseaudio_over_pipewire(monkeypatch):
    from frame2x.gui import preview_video

    monkeypatch.delenv("QT_AUDIO_BACKEND", raising=False)
    monkeypatch.setattr(preview_video, "_pipewire_socket_present", lambda: True)
    monkeypatch.setattr(preview_video, "_pulse_audio_available", lambda: True)

    preview_video._configure_qt_multimedia_environment()

    assert os.environ["QT_AUDIO_BACKEND"] == "pulseaudio"


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="PulseAudio selection is Linux-specific",
)
def test_linux_video_environment_respects_override_and_single_backends(monkeypatch):
    from frame2x.gui import preview_video

    monkeypatch.setenv("QT_AUDIO_BACKEND", "pipewire")
    monkeypatch.setattr(preview_video, "_pipewire_socket_present", lambda: True)
    monkeypatch.setattr(preview_video, "_pulse_audio_available", lambda: True)
    preview_video._configure_qt_multimedia_environment()
    assert os.environ["QT_AUDIO_BACKEND"] == "pipewire"

    monkeypatch.delenv("QT_AUDIO_BACKEND")
    monkeypatch.setattr(preview_video, "_pulse_audio_available", lambda: False)
    preview_video._configure_qt_multimedia_environment()
    assert "QT_AUDIO_BACKEND" not in os.environ

    monkeypatch.setattr(preview_video, "_pipewire_socket_present", lambda: False)
    monkeypatch.setattr(preview_video, "_pulse_audio_available", lambda: True)
    preview_video._configure_qt_multimedia_environment()
    assert "QT_AUDIO_BACKEND" not in os.environ


def test_preview_panel_video_controls_do_not_autoplay_and_release_on_switch(
    app, tmp_path
):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    backend = FakeVideoBackend()
    panel = PreviewPanel(video_backend=backend)
    try:
        panel.resize(320, 420)
        panel.show()
        assert panel.video_stack.currentWidget() is panel.video_fallback
        assert backend.widget().isHidden()
        panel.show_video_path("视频输入", video, video.name, status="即时预览")
        assert panel.video_stack.currentWidget() is backend.widget()
        assert not backend.widget().isHidden()
        assert backend.loaded == [video.resolve()]
        assert backend.play_calls == 0
        assert panel.video_play_button.text() == ""
        assert panel.video_play_button.property("playing") is False
        assert panel.video_play_button.toolTip() == "播放"
        assert not panel.video_play_button.icon().isNull()
        assert panel.video_play_button.isEnabled()
        assert panel.video_time.text() == "00:00 / 00:10"

        panel.video_play_button.click()
        assert backend.play_calls == 1
        assert panel.video_play_button.property("playing") is True
        assert panel.video_play_button.toolTip() == "暂停"
        panel.video_play_button.click()
        assert backend.pause_calls == 1
        assert panel.video_play_button.property("playing") is False

        backend.position_changed.emit(3200)
        assert panel.video_slider.value() == 3200
        assert panel.video_time.text() == "00:03 / 00:10"
        panel.video_slider.setValue(7000)
        panel._finish_video_seek()
        assert backend.positions[-1] == 7000

        volume_geometry = panel.volume_slider.geometry()
        panel.mute_button.click()
        app.processEvents()
        assert backend.muted[-1] is True
        assert panel.mute_button.text() == ""
        assert panel.mute_button.property("muted") is True
        assert panel.mute_button.toolTip() == "取消静音"
        assert not panel.mute_button.icon().isNull()
        assert panel.volume_slider.geometry() == volume_geometry
        panel.volume_slider.setValue(35)
        assert backend.volumes[-1] == 35
        backend.error_changed.emit("codec unsupported")
        assert panel.video_stack.currentWidget() is panel.video_fallback
        assert backend.widget().isHidden()
        assert not panel.video_play_button.isEnabled()
        assert "无法播放此视频" in panel.video_fallback.text()
        assert "codec unsupported" in panel.video_fallback.text()
        assert not panel.video_fallback.detail_label.isHidden()
        assert panel.detail.text() == video.name

        panel.show_message("done")
        assert backend.release_calls >= 1
        assert panel.video_stack.currentWidget() is panel.video_fallback
        assert backend.widget().isHidden()
    finally:
        panel.close()


def test_video_to_video_switch_keeps_the_native_surface_stable(app, tmp_path):
    from PySide6.QtWidgets import QWidget

    class RecordingSurface(QWidget):
        def __init__(self) -> None:
            super().__init__()
            self.shows = 0
            self.hides = 0

        def showEvent(self, event) -> None:
            self.shows += 1
            super().showEvent(event)

        def hideEvent(self, event) -> None:
            self.hides += 1
            super().hideEvent(event)

    first = tmp_path / "first.mp4"
    second = tmp_path / "second.mp4"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    backend = FakeVideoBackend()
    surface = RecordingSurface()
    backend._widget = surface
    panel = PreviewPanel(video_backend=backend)
    try:
        panel.resize(320, 420)
        panel.show()
        app.processEvents()
        panel.show_video_path("first", first, first.name)
        app.processEvents()
        shows = surface.shows
        hides = surface.hides

        panel.show_video_path("second", second, second.name)
        app.processEvents()

        assert panel.video_stack.currentWidget() is surface
        assert surface.isVisible()
        assert surface.shows == shows
        assert surface.hides == hides
    finally:
        panel.close()


def test_selection_changes_hide_video_surface_without_focus_cycle(
    app, tmp_path
):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    image = make_png(tmp_path / "preview.png", "#336699")
    window = MainWindow()
    try:
        window.show()
        app.processEvents()
        backend = FakeVideoBackend()
        panel = window.preview_panel
        panel._install_video_backend(backend)

        graph = WorkflowGraph()
        video_node = graph.add_node("video_source", node_id="video")
        video_node.parameters = {"path": str(video)}
        image_node = graph.add_node("image_input", node_id="image")
        image_node.parameters = {"path": str(image)}
        window.canvas.set_graph(graph)

        window.canvas.node_items["video"].setSelected(True)
        window.preview_controller.refresh()
        assert wait_until(
            app,
            lambda: panel._kind == "video" and panel._video_loaded,
        )
        panel.video_play_button.click()
        assert wait_until(app, lambda: panel._video_playing)

        # Clearing selection used to switch only the outer stack.  The native
        # QVideoWidget page stayed current inside video_stack and could remain
        # as a black surface until a focus transition unmapped it.
        window.canvas.scene().clearSelection()
        app.processEvents()
        assert panel.stack.currentWidget() is panel.image_page
        assert panel.video_stack.currentWidget() is panel.video_fallback
        assert backend.widget().isHidden()
        assert not backend.widget().isVisible()
        assert panel.image.text() == "选择要预览的节点"

        window.canvas.node_items["image"].setSelected(True)
        assert wait_until(app, lambda: panel._kind == "images")
        assert panel.video_stack.currentWidget() is panel.video_fallback
        assert backend.widget().isHidden()

        window.canvas.node_items["image"].setSelected(False)
        window.canvas.node_items["video"].setSelected(True)
        assert wait_until(
            app,
            lambda: panel._kind == "video" and panel._video_loaded,
        )
        assert panel.video_stack.currentWidget() is backend.widget()
        assert not backend.widget().isHidden()
    finally:
        close_window(window)


def test_preview_panel_deactivation_releases_media_and_reloads(app, tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    backend = FakeVideoBackend()
    panel = PreviewPanel(video_backend=backend)
    try:
        panel.resize(320, 420)
        panel.show()
        panel.show_video_path(
            "视频输入", video, video.name, status="即时预览", status_kind="live"
        )
        panel.video_play_button.click()
        assert panel._video_playing is True

        panel.set_active(False)
        assert backend.release_calls == 1
        assert panel._video_playing is False
        assert not panel.video_play_button.isEnabled()
        assert panel.video_stack.currentWidget() is panel.video_fallback
        assert panel.video_fallback.text().startswith("预览已暂停")

        panel.set_active(True)
        panel.show_video_path(
            "视频输入", video, video.name, status="即时预览", status_kind="live"
        )
        assert backend.loaded[-1] == video.resolve()
        assert panel.video_play_button.isEnabled()
        assert panel._video_playing is False
    finally:
        panel.close()


def test_preview_panel_reports_unavailable_video_backend(app, tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    panel = PreviewPanel(
        video_backend=UnavailableVideoBackend("Qt Multimedia unavailable")
    )
    try:
        panel.show()
        panel.show_video_path("视频输入", video, video.name)
        assert not panel.video_play_button.isEnabled()
        assert not panel.video_fallback.icon.isEnabled()
        assert panel.video_stack.currentWidget() is panel.video_fallback
        assert panel.video_backend.widget().parent() is None
        assert not panel.video_backend.widget().isVisible()
        assert "无法播放视频" in panel.video_fallback.text()
        assert "缺少可用的视频播放组件" in panel.video_fallback.text()
        assert panel.video_fallback.detail_label.text() == "Qt Multimedia unavailable"
        assert not panel.video_fallback.title_label.isHidden()
        assert panel.detail.text() == video.name
    finally:
        panel.close()


def test_controller_shows_immediate_image_and_frame_sources_without_running(
    app, tmp_path
):
    first = make_png(tmp_path / "first.png", "#336699")
    second = make_png(tmp_path / "second.png", "#996633")
    graph = WorkflowGraph()
    node = graph.add_node("image_input", node_id="image")
    node.parameters = {"path": str(first)}
    canvas = NodeCanvas(graph, REGISTRY, workspace=tmp_path)
    panel = PreviewPanel()
    controller = PreviewController(canvas, panel)
    try:
        panel.resize(320, 420)
        panel.show()
        canvas.node_items["image"].setSelected(True)
        controller.refresh()
        assert wait_until(app, lambda: panel._kind == "images")
        assert "1 张图片" in panel.detail.text()
        assert panel.status.text() == "即时预览"
        assert wait_until(app, lambda: center_color(panel) == QColor("#336699"))
        assert not canvas.node_outputs

        node.parameters = {"path": str(second)}
        controller.refresh(delay_source=True)
        assert wait_until(app, lambda: center_color(panel) == QColor("#996633"))
        assert "second.png" in panel.detail.text()

        folder_graph = WorkflowGraph()
        folder = folder_graph.add_node("image_input", node_id="folder")
        folder.variant = "folder"
        folder.parameters = {"directory": str(tmp_path / "missing-folder")}
        canvas.set_graph(folder_graph)
        canvas.node_items["folder"].setSelected(True)
        controller.refresh()
        assert wait_until(app, lambda: panel.image.text() == "图片目录不存在")
        assert panel.status.property("kind") == "error"

        empty_folder = tmp_path / "empty"
        empty_folder.mkdir()
        folder.parameters = {"directory": str(empty_folder)}
        controller.refresh()
        assert wait_until(app, lambda: panel.image.text() == "目录中没有图片")

        frame_graph = WorkflowGraph()
        source = frame_graph.add_node("frame_sequence_source", node_id="frames")
        source.parameters = {"directory": str(tmp_path / "missing"), "fps": "12"}
        canvas.set_graph(frame_graph)
        canvas.node_items["frames"].setSelected(True)
        controller.refresh()
        assert wait_until(app, lambda: panel.status.text() == "即时预览")
        assert wait_until(app, lambda: "帧序列目录不存在" in panel.image.text())
        assert panel.status.property("kind") == "error"

        sequence_dir = tmp_path / "sequence"
        make_frames(sequence_dir, 2, fps=12.0)
        source.parameters = {"directory": str(sequence_dir), "fps": "12"}
        controller.refresh()
        assert wait_until(app, lambda: panel._kind == "frames")
        assert "2 帧 · 12 fps" in panel.detail.text()
        assert panel.index_label.text() == "1 / 2"
    finally:
        controller.shutdown()
        panel.close()


def test_controller_uses_fake_video_backend_for_video_source_and_output(app, tmp_path):
    first = tmp_path / "first.mp4"
    first.write_bytes(b"first")
    second = tmp_path / "second.mp4"
    second.write_bytes(b"second")
    graph = WorkflowGraph()
    node = graph.add_node("video_source", node_id="video")
    node.parameters = {"path": str(first)}
    canvas = NodeCanvas(graph, REGISTRY, workspace=tmp_path)
    backend = FakeVideoBackend()
    panel = PreviewPanel(video_backend=backend)
    controller = PreviewController(canvas, panel)
    try:
        panel.resize(320, 420)
        panel.show()
        canvas.node_items["video"].setSelected(True)
        controller.refresh()
        assert wait_until(app, lambda: backend.loaded == [first.resolve()])
        assert panel.status.text() == "即时预览"
        assert panel.detail.text() == "first.mp4"
        assert backend.play_calls == 0

        node.parameters = {"path": str(second)}
        controller.refresh()
        assert wait_until(app, lambda: backend.loaded[-1] == second.resolve())
        assert panel.detail.text() == "second.mp4"
        assert backend.play_calls == 0

        # A completed video output uses the same controls and status badges.
        output_graph = WorkflowGraph()
        output_graph.add_node("encode_video", node_id="encode")
        canvas.set_graph(output_graph)
        output_video = VideoData(
            path=first.resolve(), width=32, height=24, fps=24.0, frame_count=24
        )
        outputs = {"encode": {"video": output_video}}
        canvas.set_outputs(outputs)
        canvas.node_items["encode"].setSelected(True)
        controller.on_run_finished(outputs)
        assert wait_until(app, lambda: panel._kind == "video")
        assert panel.status.text() == "本次结果"
        assert backend.loaded[-1] == first.resolve()
        assert panel.detail.text().startswith("first.mp4")
    finally:
        controller.shutdown()
        panel.close()


def test_controller_marks_previous_output_stale_and_maps_group_outputs(app, tmp_path):
    graph = WorkflowGraph()
    graph.add_node("rife", node_id="rife")
    canvas = NodeCanvas(graph, REGISTRY, workspace=tmp_path)
    panel = PreviewPanel()
    controller = PreviewController(canvas, panel)
    try:
        panel.resize(320, 420)
        panel.show()
        canvas.node_items["rife"].setSelected(True)
        controller.refresh()
        assert panel.image.text() == "运行该节点以显示预览"

        frames = make_frames(tmp_path / "frames", 2)
        outputs = {"rife": {"frames": frames}}
        canvas.set_outputs(outputs)
        canvas.set_node_state("rife", "succeeded", "done")
        controller.on_run_finished(outputs)
        assert wait_until(app, lambda: panel._kind == "frames")
        assert panel.status.text() == "本次结果"

        canvas.set_node_state("rife", "stale", "参数已修改")
        controller.refresh()
        assert panel.status.text() == "上次结果"
        assert panel.status.property("kind") == "stale"

        group_graph = WorkflowGraph()
        group_graph.groups["g1"] = GroupDefinition(
            id="g1",
            label="拆分组",
            inputs=(GroupEndpoint("video", "视频"),),
            outputs=(GroupEndpoint("frames", "帧序列"),),
            nodes=(NodeInstance("split", "frame_extract"),),
            edges=(
                Edge("__group_input__", "video", "split", "video"),
                Edge("split", "frames", "__group_output__", "frames"),
            ),
        )
        group_graph.add_node("g1", node_id="group")
        canvas.set_graph(group_graph)
        group = group_graph.groups["g1"]
        target = resolve_group_output(group_graph, "group", group, "frames")
        assert target is not None
        group_frames = make_frames(tmp_path / "group-frames", 1)
        canvas.set_outputs({target[0]: {target[1]: group_frames}})
        canvas.node_items["group"].setSelected(True)
        controller.on_run_finished({target[0]: {target[1]: group_frames}})
        assert wait_until(app, lambda: panel._kind == "frames")
        assert panel.status.text() == "本次结果"
    finally:
        controller.shutdown()
        panel.close()


def test_controller_shows_processing_stream_then_final_output_and_clears_on_failure(
    app, tmp_path
):
    graph = WorkflowGraph()
    graph.add_node("rife", node_id="rife")
    canvas = NodeCanvas(graph, REGISTRY, workspace=tmp_path)
    panel = PreviewPanel()
    controller = PreviewController(canvas, panel)
    output_dir = tmp_path / "work" / "pass1"
    output_dir.mkdir(parents=True)
    try:
        panel.resize(320, 420)
        panel.show()
        canvas.node_items["rife"].setSelected(True)
        controller.on_run_started()
        stream = PreviewStream(
            node_id="rife",
            operation_id="attempt-1",
            kind="frames",
            directory=output_dir,
            expected_count=3,
            stage="第 1/2 遍",
            fps=24.0,
            revision=1,
        )
        controller.on_preview_stream(stream)
        assert panel.status.text() == "处理中"
        assert panel.image.text() == "等待首个结果…"

        make_png(output_dir / "00000001.png", "#336699")
        assert wait_until(app, lambda: panel._kind == "frames", timeout=2.5)
        assert wait_until(app, lambda: not panel.image.pixmap().isNull())
        assert "已生成 1 / 3 帧" in panel.detail.text()
        assert "第 1/2 遍" in panel.detail.text()
        assert panel.status.text() == "处理中"

        final_frames = scan_frames(output_dir, 24.0)
        final_outputs = {"rife": {"frames": final_frames}}
        controller.on_node_output("rife", final_outputs["rife"])
        controller.on_node_state("rife", "succeeded")
        assert wait_until(app, lambda: panel.status.text() == "本次结果")
        assert panel._kind == "frames"
        assert panel._detail_base == final_frames.summary()

        controller.on_run_started()
        second = tmp_path / "work" / "pass2"
        second.mkdir()
        stream2 = PreviewStream(
            node_id="rife",
            operation_id="attempt-2",
            kind="frames",
            directory=second,
            expected_count=2,
            stage="第 2/2 遍",
            fps=24.0,
            revision=1,
        )
        controller.on_preview_stream(stream2)
        make_png(second / "00000001.png", "#996633")
        assert wait_until(app, lambda: panel.status.text() == "处理中")
        assert wait_until(app, lambda: panel._kind == "frames")
        controller.on_node_state("rife", "failed")
        assert wait_until(app, lambda: panel.image.text() == "运行该节点以显示预览")
        assert panel.status.text() == ""
    finally:
        controller.shutdown()
        panel.close()


def test_controller_prompts_for_a_single_node_when_multiple_are_selected(app, tmp_path):
    graph = WorkflowGraph()
    graph.add_node("image_input", node_id="one")
    graph.add_node("image_input", node_id="two")
    canvas = NodeCanvas(graph, REGISTRY, workspace=tmp_path)
    panel = PreviewPanel()
    controller = PreviewController(canvas, panel)
    try:
        canvas.node_items["one"].setSelected(True)
        canvas.node_items["two"].setSelected(True)
        controller.refresh()
        assert panel.image.text() == "请选择一个节点以预览"
        canvas.scene().clearSelection()
        controller.refresh()
        assert panel.image.text() == "选择要预览的节点"
    finally:
        controller.shutdown()
        panel.close()


def test_main_window_connects_selection_and_immediate_preview(app, tmp_path):
    image = make_png(tmp_path / "image.png", "#336699")
    window = MainWindow()
    try:
        window.show()
        graph = WorkflowGraph()
        node = graph.add_node("image_input", node_id="image")
        node.parameters = {"path": str(image)}
        window.canvas.set_graph(graph)
        window.canvas.node_items["image"].setSelected(True)
        assert wait_until(
            app,
            lambda: window.preview_panel.status.text() == "即时预览"
            and "image.png" in window.preview_panel.detail.text(),
        )
        assert window.canvas.node_outputs == {}
    finally:
        close_window(window)


def test_image_queue_preview_skips_unavailable_entries_and_warns(app, tmp_path):
    available = make_png(tmp_path / "available.png", "#336699")
    missing = tmp_path / "missing.png"
    window = MainWindow()
    try:
        window.show()
        graph = WorkflowGraph()
        node = graph.add_node("image_input", node_id="queue")
        node.variant = "queue"
        node.parameters = {"paths": [str(missing), str(available)]}
        window.canvas.set_graph(graph)
        window.canvas.node_items["queue"].setSelected(True)

        assert wait_until(
            app,
            lambda: window.preview_panel.status.text()
            == "即时预览 · 跳过 1 项",
        )
        assert "1 张可用图片 · 已跳过 1 项" in window.preview_panel.detail.text()
        assert window.preview_panel.status.property("kind") == "warning"
        assert window.canvas.node_outputs == {}
    finally:
        close_window(window)


def test_image_queue_preview_explains_when_no_entry_is_usable(app, tmp_path):
    missing = tmp_path / "missing.png"
    unsupported = tmp_path / "archive.bmp"
    unsupported.write_bytes(b"not an image")
    window = MainWindow()
    try:
        window.show()
        graph = WorkflowGraph()
        node = graph.add_node("image_input", node_id="queue")
        node.variant = "queue"
        node.parameters = {"paths": [str(missing), str(unsupported)]}
        window.canvas.set_graph(graph)
        window.canvas.node_items["queue"].setSelected(True)

        assert wait_until(
            app,
            lambda: window.preview_panel.image.text()
            == "图片队列中没有可用的图片",
        )
        detail = window.preview_panel.detail.text()
        assert "文件不存在 × 1" in detail
        assert "不支持的格式 × 1" in detail
    finally:
        close_window(window)


def test_main_window_hide_preview_and_delete_node_release_media(app, tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"video")
    window = MainWindow()
    try:
        window.show()
        backend = FakeVideoBackend()
        window.preview_panel._install_video_backend(backend)
        graph = WorkflowGraph()
        node = graph.add_node("video_source", node_id="video")
        node.parameters = {"path": str(video)}
        window.canvas.set_graph(graph)
        window.canvas.node_items["video"].setSelected(True)
        window.preview_controller.refresh()
        assert wait_until(
            app,
            lambda: window.preview_panel._kind == "video"
            and bool(backend.loaded),
        )

        panel = window.preview_panel
        panel.video_play_button.click()
        assert wait_until(app, lambda: panel._video_playing)

        window.preview_dock.hide()
        assert wait_until(
            app,
            lambda: not panel._video_playing and backend.release_calls >= 1,
        )
        assert not panel.video_play_button.isEnabled()

        window.preview_dock.show()
        assert wait_until(
            app,
            lambda: len(backend.loaded) >= 2 and panel._video_loaded,
        )
        panel.video_play_button.click()
        assert wait_until(app, lambda: panel._video_playing)

        releases_before_delete = backend.release_calls
        window.canvas.delete_selected()
        assert wait_until(
            app,
            lambda: backend.release_calls > releases_before_delete
            and not panel._video_playing,
        )
        assert "video" not in window.canvas.node_items
    finally:
        close_window(window)


def test_stream_scan_reports_only_stable_files_and_coalesces(tmp_path):
    # The scanner itself is deterministic and does not require Qt.
    from frame2x.gui.preview_controller import _StableFileScanner

    first = make_png(tmp_path / "0001.png", "#336699")
    scanner = _StableFileScanner(hold_seconds=0.1)
    assert scanner.scan(tmp_path, now=0.0) == ()
    assert scanner.scan(tmp_path, now=0.05) == ()
    assert scanner.scan(tmp_path, now=0.2) == (first.resolve(),)

    second = make_png(tmp_path / "0002.png", "#996633")
    assert scanner.scan(tmp_path, now=0.25) == (first.resolve(),)
    assert scanner.scan(tmp_path, now=0.4) == (first.resolve(), second.resolve())


def test_stream_scanner_does_not_restat_stable_files(tmp_path, monkeypatch):
    from frame2x.gui.preview_controller import _StableFileScanner

    first = make_png(tmp_path / "0001.png", "#336699")
    second = make_png(tmp_path / "0002.png", "#996633")
    scanner = _StableFileScanner(hold_seconds=0.1)
    scanner.scan(tmp_path, now=0.0)
    ready = scanner.scan(tmp_path, now=0.2)
    assert ready == (first.resolve(), second.resolve())
    assert scanner.scan(tmp_path, now=0.4) == ready

    original_stat = Path.stat
    stat_calls: list[Path] = []

    def counted_stat(self, *args, **kwargs):
        stat_calls.append(Path(self))
        return original_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", counted_stat)
    assert scanner.scan(tmp_path, now=0.8) is ready
    assert stat_calls == []

    third = make_png(tmp_path / "0003.png", "#669933")
    stat_calls.clear()
    assert scanner.scan(tmp_path, now=0.9) == ready
    assert [path.resolve() for path in stat_calls] == [third.resolve()]
    stat_calls.clear()
    assert scanner.scan(tmp_path, now=1.1) == (
        first.resolve(),
        second.resolve(),
        third.resolve(),
    )
    assert [path.resolve() for path in stat_calls] == [third.resolve()]
