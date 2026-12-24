"""GUI-thread delivery for background capability probes."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot

from .. import capabilities
from ..core.settings import Settings


class ProbeTaskRunner(QObject):
    """Run capability probes away from the GUI and return results on it."""

    finished = Signal(object, object)
    failed = Signal(object, str)
    _worker_finished = Signal(object, object)
    _worker_failed = Signal(object, str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._running: set[capabilities.ProbeKind] = set()
        self._worker_finished.connect(self._deliver_finished)
        self._worker_failed.connect(self._deliver_failed)

    def running(self, kind: capabilities.ProbeKind | str) -> bool:
        probe = capabilities.ProbeKind(kind)
        return probe in self._running

    def start(
        self,
        kind: capabilities.ProbeKind | str,
        *,
        force: bool = False,
        settings: Settings | None = None,
        base: Path | None = None,
    ) -> bool:
        """Start one probe; return False when this kind is already running."""
        probe = capabilities.ProbeKind(kind)
        if probe in self._running:
            return False
        self._running.add(probe)

        def work() -> None:
            try:
                if settings is not None and base is not None:
                    result = capabilities.probe_candidate(probe, settings, base)
                else:
                    result = capabilities.probe_current(probe, force=force)
            except Exception as exc:  # noqa: BLE001 - deliver domain errors to UI
                try:
                    self._worker_failed.emit(
                        probe, str(exc) or type(exc).__name__
                    )
                except RuntimeError:
                    pass
                return
            try:
                self._worker_finished.emit(probe, result)
            except RuntimeError:
                pass

        threading.Thread(
            target=work,
            name=f"frame2x-probe-{probe.value}",
            daemon=True,
        ).start()
        return True

    @Slot(object, object)
    def _deliver_finished(
        self, kind: capabilities.ProbeKind, result: object
    ) -> None:
        self._running.discard(kind)
        self.finished.emit(kind, result)

    @Slot(object, str)
    def _deliver_failed(self, kind: capabilities.ProbeKind, message: str) -> None:
        self._running.discard(kind)
        self.failed.emit(kind, message)
