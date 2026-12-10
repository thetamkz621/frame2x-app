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


def test_reversed_edge_is_straight_when_ports_share_a_row():
    path = edge_path(QPointF(120, 10), QPointF(0, 10))

    xs = [point.x() for point in sample(path)]
    assert all(point.y() == pytest.approx(10) for point in sample(path))
    assert xs == sorted(xs, reverse=True)


def test_reversed_edge_bend_fades_as_ports_align():
    aligned = edge_path(QPointF(120, 0), QPointF(0, 5))
    offset = edge_path(QPointF(120, 0), QPointF(0, 80))

    aligned_overshoot = max(point.x() for point in sample(aligned)) - 120
    offset_overshoot = max(point.x() for point in sample(offset)) - 120

    assert aligned_overshoot < 5
    assert offset_overshoot > aligned_overshoot + 20
    assert edge_reach(1, -120, 80) > 100


def test_reversed_reach_adds_damped_distance_compensation():
    near = edge_reach(1, -160, 160)
    far = edge_reach(1, -640, 640)
    farther = edge_reach(1, -1280, 1280)

    assert far > near
    assert farther > far
    assert far < near * 4.0


def test_reversed_bend_peaks_on_a_45_degree_diagonal():
    level = edge_reach(1, -200, 0)
    diagonal = edge_reach(1, -200, 200)
    steep = edge_reach(1, -200, 1000)

    assert level == 0
    assert diagonal > steep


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
