from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QRectF

from frame2x.gui.node_combo import place_popup


def test_place_popup_prefers_below_and_clamps_horizontally():
    viewport = QRectF(0.0, 0.0, 500.0, 400.0)
    anchor = QRectF(430.0, 40.0, 120.0, 26.0)

    placement = place_popup(anchor, viewport, 230.0, 31.0)

    assert not placement.above
    assert placement.rect.top() == anchor.bottom() + 2.0
    assert placement.rect.height() == 230.0
    assert placement.rect.right() <= viewport.right() - 2.0
    assert viewport.contains(placement.rect)


def test_place_popup_flips_above_as_one_block():
    viewport = QRectF(0.0, 0.0, 500.0, 400.0)
    anchor = QRectF(100.0, 330.0, 120.0, 26.0)

    placement = place_popup(anchor, viewport, 230.0, 31.0)

    assert placement.above
    assert placement.rect.bottom() == anchor.top() - 2.0
    assert placement.rect.height() == 230.0
    assert viewport.contains(placement.rect)


def test_place_popup_shrinks_larger_side_without_splitting():
    viewport = QRectF(0.0, 0.0, 500.0, 240.0)
    anchor = QRectF(100.0, 100.0, 120.0, 26.0)

    placement = place_popup(anchor, viewport, 230.0, 31.0)

    assert not placement.above
    assert placement.rect.top() == anchor.bottom() + 2.0
    assert placement.rect.bottom() <= viewport.bottom() - 2.0
    assert placement.rect.height() < 230.0
    assert placement.rect.height() >= 31.0


def test_place_popup_stays_inside_when_neither_side_fits_one_row():
    viewport = QRectF(0.0, 0.0, 500.0, 60.0)
    anchor = QRectF(100.0, 20.0, 120.0, 26.0)

    placement = place_popup(anchor, viewport, 230.0, 31.0)

    assert viewport.contains(placement.rect)
    assert placement.rect.intersects(anchor)
