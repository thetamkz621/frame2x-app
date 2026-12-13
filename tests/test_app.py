"""GUI entry-point process integration helpers."""

from __future__ import annotations

from frame2x import app


def test_detach_gui_stdio_redirects_all_standard_descriptors(monkeypatch):
    monkeypatch.setattr(app.os, "open", lambda *_args: 77)
    redirected: list[tuple[int, int]] = []
    monkeypatch.setattr(
        app.os,
        "dup2",
        lambda source, target: redirected.append((source, target)),
    )
    closed: list[int] = []
    monkeypatch.setattr(app.os, "close", closed.append)

    app._detach_gui_stdio()

    assert redirected == [(77, 0), (77, 1), (77, 2)]
    assert closed == [77]


def test_detach_gui_stdio_keeps_invalid_descriptors_isolated(monkeypatch):
    monkeypatch.setattr(app.os, "open", lambda *_args: 77)
    redirected: list[tuple[int, int]] = []

    def dup2(source, target):
        if source == 77 and target == 1:
            raise OSError("closed descriptor")
        redirected.append((source, target))

    monkeypatch.setattr(app.os, "dup2", dup2)
    closed: list[int] = []
    monkeypatch.setattr(app.os, "close", closed.append)

    app._detach_gui_stdio()

    assert redirected == [(77, 0), (77, 2)]
    assert closed == [77]
