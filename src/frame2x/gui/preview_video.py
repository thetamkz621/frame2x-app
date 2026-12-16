"""Optional, lazily loaded Qt Multimedia adapter for the preview dock."""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtWidgets import QWidget

from ..core.logging import LOGGER

# Populated only when a video is actually previewed. Importing Qt Multimedia on
# the application startup path can block on remote audio systems or crash in a
# platform media plugin before the main window is ever shown.
_QT_MODULES: tuple[type, type, type] | None = None
_QT_IMPORT_ERROR = ""
_QT_LOADED = False


def _pulse_socket_connectable(path: str) -> bool:
    """Probe a Unix socket so stale/refused PulseAudio sockets are ignored."""
    if not path:
        return False
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(0.2)
    try:
        client.connect(path)
        return True
    except OSError:
        return False
    finally:
        client.close()


def _pulse_audio_available() -> bool:
    """Whether a PulseAudio-compatible server is actually reachable."""
    configured = os.environ.get("PULSE_SERVER", "").strip()
    if configured:
        for entry in configured.split():
            if entry.startswith("unix:"):
                if _pulse_socket_connectable(entry[len("unix:"):]):
                    return True
            elif entry.startswith("/"):
                if _pulse_socket_connectable(entry):
                    return True
            else:
                # Non-Unix explicit configurations (for example TCP/mDNS) are
                # trusted rather than parsed heuristically here.
                return True
        return False

    candidates: list[Path] = []
    runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if runtime:
        candidates.append(Path(runtime) / "pulse" / "native")
    getuid = getattr(os, "getuid", None)
    if callable(getuid):
        candidates.append(Path(f"/run/user/{getuid()}/pulse/native"))
    candidates.append(Path.home() / ".pulse" / "native")
    return any(_pulse_socket_connectable(str(path)) for path in candidates)


def _pipewire_socket_present() -> bool:
    """Whether Qt may select its native PipeWire audio backend by default."""
    candidates: list[Path] = []
    runtime = os.environ.get("PIPEWIRE_RUNTIME_DIR", "").strip()
    if runtime:
        candidates.append(Path(runtime) / "pipewire-0")
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg_runtime:
        candidates.append(Path(xdg_runtime) / "pipewire-0")
    getuid = getattr(os, "getuid", None)
    if callable(getuid):
        candidates.append(Path(f"/run/user/{getuid()}/pipewire-0"))
    return any(path.exists() for path in candidates)


def _configure_qt_multimedia_environment() -> None:
    """Prefer PulseAudio's compatibility backend over native PipeWire on Linux.

    Qt 6.12 selects its native PipeWire audio backend when a PipeWire socket
    exists. In remote/KDE sessions that initialization has deadlocked the whole
    GUI during QAudioOutput setup. pipewire-pulse exposes the same server through
    a PulseAudio socket, and Qt's PulseAudio backend does not hit that deadlock.
    Only override Qt's choice when both pipes are actually available; pure
    PulseAudio and pure PipeWire setups keep Qt's default. An explicit
    ``QT_AUDIO_BACKEND`` always wins.
    """
    if not sys.platform.startswith("linux"):
        return
    if "QT_AUDIO_BACKEND" in os.environ:
        return
    if _pipewire_socket_present() and _pulse_audio_available():
        os.environ["QT_AUDIO_BACKEND"] = "pulseaudio"
        LOGGER.info(
            "preview video: preferring PulseAudio backend over native PipeWire"
        )


def _load_qt_multimedia() -> tuple[tuple[type, type, type] | None, str]:
    """Import Qt Multimedia on first use and cache success or failure."""
    global _QT_MODULES, _QT_IMPORT_ERROR, _QT_LOADED
    if _QT_LOADED:
        return _QT_MODULES, _QT_IMPORT_ERROR
    _QT_LOADED = True
    _configure_qt_multimedia_environment()
    LOGGER.info(
        "preview video: loading Qt Multimedia (platform=%s audio_backend=%s)",
        sys.platform,
        os.environ.get("QT_AUDIO_BACKEND", "default"),
    )
    try:  # Qt Multimedia can be absent or fail to load a system audio library.
        from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
        from PySide6.QtMultimediaWidgets import QVideoWidget
    except (ImportError, OSError) as exc:  # pragma: no cover - host installation
        _QT_IMPORT_ERROR = str(exc) or type(exc).__name__
        LOGGER.warning("preview video: Qt Multimedia unavailable: %s", _QT_IMPORT_ERROR)
        return None, _QT_IMPORT_ERROR
    _QT_MODULES = (QAudioOutput, QMediaPlayer, QVideoWidget)
    LOGGER.info("preview video: Qt Multimedia ready")
    return _QT_MODULES, ""


class VideoBackend(QObject):
    """Small playback interface consumed by :class:`PreviewPanel`.

    Keeping the interface independent from Qt Multimedia makes the panel's
    controls testable in headless workers and lets the application fall back
    cleanly when the platform multimedia module is unavailable.
    """

    position_changed = Signal(int)
    duration_changed = Signal(int)
    playing_changed = Signal(bool)
    error_changed = Signal(str)

    available = False

    @property
    def unavailable_reason(self) -> str:
        return ""

    def widget(self) -> QWidget:
        raise NotImplementedError

    def load(self, path: Path) -> None:
        raise NotImplementedError

    def play(self) -> None:
        raise NotImplementedError

    def pause(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def release(self) -> None:
        raise NotImplementedError

    def set_position(self, milliseconds: int) -> None:
        raise NotImplementedError

    def set_muted(self, muted: bool) -> None:
        raise NotImplementedError

    def set_volume(self, percent: int) -> None:
        raise NotImplementedError


class NativeVideoBackend(VideoBackend):
    """Qt Multimedia playback with no automatic playback on load.

    The audio output is also created only when the user first starts playback;
    merely opening a video or launching the application never touches the
    platform audio server.
    """

    available = True

    def __init__(
        self,
        modules: tuple[type, type, type],
        parent=None,
    ) -> None:
        super().__init__(parent)
        audio_output_class, media_player_class, video_widget_class = modules
        self._audio_output_class = audio_output_class
        self._playing_state = media_player_class.PlaybackState.PlayingState
        self._end_of_media_status = media_player_class.MediaStatus.EndOfMedia
        LOGGER.info("preview video: constructing QVideoWidget")
        self._widget = video_widget_class()
        LOGGER.info("preview video: constructing QMediaPlayer")
        self._player = media_player_class(self)
        self._player.setVideoOutput(self._widget)
        self._audio = None
        self._muted = False
        self._volume = 0.8
        self._playing = False
        # QMediaPlayer reports 64-bit millisecond values. Adapt through Python
        # slots instead of connecting Qt signals directly to our int signals;
        # literal signal-to-signal connections fail on qlonglong -> int.
        self._player.positionChanged.connect(self._on_position)
        self._player.durationChanged.connect(self._on_duration)
        self._player.playbackStateChanged.connect(self._on_playback_state)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        self._player.errorOccurred.connect(self._on_error)
        LOGGER.info("preview video: QVideoWidget/QMediaPlayer ready")

    def widget(self) -> QWidget:
        return self._widget

    def load(self, path: Path) -> None:
        LOGGER.info("preview video: loading source %s", Path(path).name)
        self._player.stop()
        self._playing = False
        self.playing_changed.emit(False)
        self._player.setSource(QUrl.fromLocalFile(str(Path(path).resolve())))
        LOGGER.info("preview video: source assigned")

    def play(self) -> None:
        if self._audio is None:
            LOGGER.info("preview video: creating QAudioOutput")
            try:
                self._audio = self._audio_output_class(self)
                self._audio.setMuted(self._muted)
                self._audio.setVolume(self._volume)
                self._player.setAudioOutput(self._audio)
                LOGGER.info("preview video: QAudioOutput ready")
            except (OSError, RuntimeError) as exc:
                # Video remains useful even on hosts without a working audio
                # server; keep playback silent instead of failing the preview.
                LOGGER.warning("preview video: audio unavailable: %s", exc)
                self._audio = None
        LOGGER.info("preview video: calling QMediaPlayer.play()")
        self._player.play()
        LOGGER.info("preview video: play requested")

    def pause(self) -> None:
        self._player.pause()

    def stop(self) -> None:
        self._player.stop()

    def release(self) -> None:
        self._player.stop()
        self._player.setSource(QUrl())
        self._playing = False
        self.playing_changed.emit(False)

    def set_position(self, milliseconds: int) -> None:
        self._player.setPosition(max(0, int(milliseconds)))

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        if self._audio is not None:
            self._audio.setMuted(self._muted)

    def set_volume(self, percent: int) -> None:
        clamped = max(0, min(100, int(percent)))
        self._volume = clamped / 100.0
        if self._audio is not None:
            self._audio.setVolume(self._volume)

    def _on_position(self, position: int) -> None:
        self.position_changed.emit(int(position))

    def _on_duration(self, duration: int) -> None:
        self.duration_changed.emit(int(duration))

    def _on_playback_state(self, state) -> None:
        playing = state == self._playing_state
        if playing != self._playing:
            self._playing = playing
            self.playing_changed.emit(playing)

    def _on_media_status(self, status) -> None:
        if status == self._end_of_media_status:
            self._playing = False
            self.playing_changed.emit(False)

    def _on_error(self, _error, message: str = "") -> None:
        self.error_changed.emit(message)


class UnavailableVideoBackend(VideoBackend):
    """Placeholder used when the host cannot load PySide6 Qt Multimedia."""

    def __init__(self, reason: str = "", parent=None) -> None:
        super().__init__(parent)
        self._reason = reason
        # The panel never adds this placeholder to its video stack. Do not
        # parent it to the panel, or Qt will paint it as a stray child widget.
        self._widget = QWidget()

    @property
    def unavailable_reason(self) -> str:
        return self._reason

    def widget(self) -> QWidget:
        return self._widget

    def load(self, path: Path) -> None:
        self.error_changed.emit(self._reason)

    def play(self) -> None:
        return

    def pause(self) -> None:
        return

    def stop(self) -> None:
        return

    def release(self) -> None:
        return

    def set_position(self, milliseconds: int) -> None:
        return

    def set_muted(self, muted: bool) -> None:
        return

    def set_volume(self, percent: int) -> None:
        return


def create_video_backend(parent=None) -> VideoBackend:
    """Create a backend, importing Qt Multimedia only when first requested."""
    modules, reason = _load_qt_multimedia()
    if modules is None:
        return UnavailableVideoBackend(reason, parent)
    try:
        return NativeVideoBackend(modules, parent)
    except (ImportError, OSError, RuntimeError) as exc:  # pragma: no cover
        detail = str(exc) or type(exc).__name__
        return UnavailableVideoBackend(detail or reason, parent)
