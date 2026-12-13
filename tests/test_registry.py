"""Node definition presentation metadata."""

from __future__ import annotations

import pytest

from frame2x import nodes  # noqa: F401
from frame2x.core.registry import (
    CATEGORY_COLORS,
    DEFAULT_NODE_COLOR,
    REGISTRY,
    NodeDefinition,
)


def test_node_color_defaults_to_its_category():
    definition = NodeDefinition(type="test", label="Test", category="插帧")

    assert definition.color == CATEGORY_COLORS["插帧"]


@pytest.mark.parametrize("color", [None, "", "red", "#12345", "#GGGGGG", 123])
def test_invalid_node_color_falls_back_to_category(color):
    definition = NodeDefinition(
        type="test",
        label="Test",
        category="超分",
        color=color,
    )

    assert definition.color == CATEGORY_COLORS["超分"]


def test_unknown_category_uses_generic_color():
    definition = NodeDefinition(type="test", label="Test", category="自定义")

    assert definition.color == DEFAULT_NODE_COLOR


def test_valid_explicit_color_is_preserved():
    definition = NodeDefinition(
        type="test",
        label="Test",
        category="插帧",
        color=" #aBcD12 ",
    )

    assert definition.color == "#aBcD12"


@pytest.mark.parametrize("category", ["输入 / 输出", "帧序列", "插帧", "超分"])
def test_builtin_nodes_use_their_category_color(category):
    definitions = REGISTRY.by_category()[category]

    assert definitions
    assert {definition.color for definition in definitions} == {
        CATEGORY_COLORS[category]
    }
