"""Undo/redo commands for canvas graph edits.

Commands store whole graph snapshots instead of diffs: workflow graphs are
small, and a snapshot keeps add/delete/connect/move undoable without a bespoke
command class per operation. Parameter edits carry a merge key so a burst of
keystrokes in one field becomes a single undo step.
"""

from __future__ import annotations

from PySide6.QtGui import QUndoCommand

MERGE_ID = 0x4658  # "FX"; only commands with a merge key share it


class GraphSnapshotCommand(QUndoCommand):
    """Restores the canvas to a recorded graph snapshot."""

    def __init__(self, canvas, before: dict, after: dict, text: str, merge_key: str = "") -> None:
        super().__init__(text)
        self._canvas = canvas
        self._before = before
        self._after = after
        self._merge_key = merge_key
        self._applied = True  # the edit that created the command is on screen

    def id(self) -> int:
        return MERGE_ID if self._merge_key else -1

    def mergeWith(self, other: QUndoCommand) -> bool:
        if not isinstance(other, GraphSnapshotCommand):
            return False
        if not self._merge_key or other._merge_key != self._merge_key:
            return False
        self._after = other._after
        return True

    def redo(self) -> None:
        if self._applied:
            self._applied = False
            return
        self._canvas.apply_history(self._after)
        self._canvas.record_history_transition(
            "redo", self.text(), self._before, self._after
        )

    def undo(self) -> None:
        self._canvas.apply_history(self._before)
        self._canvas.record_history_transition(
            "undo", self.text(), self._before, self._after
        )
