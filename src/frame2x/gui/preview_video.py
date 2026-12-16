"""Optional Qt Multimedia adapter for the preview dock."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtWidgets import QWidget

try:  # Qt Multimedia can be absent or fail to load a system audio library.
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QVideoWidget

    _MULTIMEDIA_IMPORT_ERROR = ""
except (ImportError, OSError) as exc:  # pragma: no cover - host installation
    QAudioOutput = QMediaPlayer = QVideoWidget = None  # type: ignore[assignment]
    _MULTIMEDIA_IMPORT_ERROR = str(exc) or type(exc).__name__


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
    """Qt Multimedia playback with no automatic playback on load."""

    available = True

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._widget = QVideoWidget()
        if parent is not None:
            self._widget.setParent(parent)
        self._player = QMediaPlayer(self)
        self._audio = QAudioOutput(self)
        self._player.setVideoOutput(self._widget)
        self._player.setAudioOutput(self._audio)
        self._playing = False
        self._player.positionChanged.connect(self.position_changed)
        self._player.durationChanged.connect(self.duration_changed)
        self._player.playbackStateChanged.connect(self._on_playback_state)
        self._player.mediaStatusChanged.connect(self._on_media_status)
        self._player.errorOccurred.connect(self._on_error)

    def widget(self) -> QWidget:
        return self._widget

    def load(self, path: Path) -> None:
        self._player.stop()
        self._playing = False
        self.playing_changed.emit(False)
        self._player.setSource(QUrl.fromLocalFile(str(Path(path).resolve())))

    def play(self) -> None:
        self._player.play()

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
        self._audio.setMuted(bool(muted))

    def set_volume(self, percent: int) -> None:
        clamped = max(0, min(100, int(percent)))
        self._audio.setVolume(clamped / 100.0)

    def _on_playback_state(self, state) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        if playing != self._playing:
            self._playing = playing
            self.playing_changed.emit(playing)

    def _on_media_status(self, status) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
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
    """Create a usable backend, preferring Qt Multimedia when it imports."""
    if QMediaPlayer is not None:
        return NativeVideoBackend(parent)
    return UnavailableVideoBackend(_MULTIMEDIA_IMPORT_ERROR, parent)
