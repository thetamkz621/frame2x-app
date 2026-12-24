"""Core message catalog coverage and language switching."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from frame2x.core import i18n
from frame2x.core.graph import GraphError, WorkflowGraph
from frame2x.i18n import core_catalog

ROOT = Path(__file__).resolve().parents[1]
ENGLISH = core_catalog("en_US")


@pytest.fixture(autouse=True)
def reset_language():
    i18n.set_language("zh_CN")
    yield
    i18n.set_language("zh_CN")


def tr_keys() -> set[str]:
    keys: set[str] = set()
    for path in (ROOT / "src" / "frame2x").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "tr"
                and node.args
            ):
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    keys.add(first.value)
    return keys


@pytest.mark.parametrize("source", sorted(tr_keys()))
def test_core_message_has_english_translation(source: str):
    assert source in ENGLISH, f"missing core translation: {source!r}"
    assert ENGLISH[source], f"empty core translation: {source!r}"
    assert ENGLISH[source] != source, f"untranslated core message: {source!r}"


def test_language_switching_and_formatting():
    i18n.set_language("en_US")
    assert i18n.tr("等待执行") == "Queued"
    assert i18n.tr("节点组「{}」", "组") == 'Node group "组"'
    assert i18n.tr("命令模板引用了未连接或未知的变量: {{{}}}", "path") == (
        "Command template references a missing or unknown variable: {path}"
    )

    i18n.set_language("zh_CN")
    assert i18n.tr("等待执行") == "等待执行"


def test_legacy_language_code_is_not_an_alias():
    i18n.set_language("en")
    assert i18n.current_language() == "zh_CN"
    assert i18n.tr("等待执行") == "等待执行"


def test_graph_errors_follow_language():
    i18n.set_language("en_US")
    with pytest.raises(GraphError, match="Duplicate node ID"):
        graph = WorkflowGraph()
        graph.add_node("demo", node_id="same")
        graph.add_node("demo", node_id="same")
