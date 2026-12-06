"""Geometry of the connection curves."""

from __future__ import annotations

import itertools

import pytest
from PySide6.QtCore import QPointF

from frame2x.gui.edge_item import edge_path, edge_reach


def sample(path, count: int = 20):
    return [path.pointAtPercent(index / count) for index in range(count + 1)]


def test_edge_path_is_straight_when_ports_share_a_row():
    path = edge_path(QPointF(0, 10), QPointF(40, 10))

    assert all(point.y() == pytest.approx(10) for point in sample(path))


def test_short_edge_does_not_fold_back():
    path = edge_path(QPointF(0, 0), QPointF(40, 30))

    xs = [point.x() for point in sample(path)]
    assert xs == sorted(xs)


def test_reversed_edge_loops_outside_the_ports():
    path = edge_path(QPointF(120, 0), QPointF(0, 60))

    xs = [point.x() for point in sample(path)]
    assert max(xs) > 120
    assert min(xs) < 0


def test_reach_is_continuous_when_the_ports_swap_sides():
    reaches = [edge_reach(1, gap) for gap in range(-200, 201)]

    steps = [abs(after - before) for before, after in itertools.pairwise(reaches)]
    assert max(steps) <= 1.0


def test_midpoint_does_not_jump_at_the_swap():
    before = edge_path(QPointF(0, 0), QPointF(2, 40)).pointAtPercent(0.5)
    after = edge_path(QPointF(0, 0), QPointF(-2, 40)).pointAtPercent(0.5)

    assert abs(before.x() - after.x()) < 5


def test_preview_from_an_input_port_leaves_leftwards():
    start = QPointF(100, 0)
    path = edge_path(start, QPointF(0, 60), start_dir=-1, end_dir=1)

    assert path.pointAtPercent(0.05).x() < start.x()
