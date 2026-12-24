"""Core message catalog coverage and language switching."""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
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


@pytest.mark.parametrize(
    ("host_locale", "expected"),
    [
        ("zh_CN", "zh_CN"),
        ("zh_TW", "zh_CN"),
        ("en_GB", "en_US"),
        ("fr_FR", "en_US"),
        ("", "en_US"),
    ],
)
def test_system_language_resolution(monkeypatch, host_locale, expected):
    monkeypatch.setattr(i18n, "system_locale_name", lambda: host_locale)
    i18n.set_language("system")
    assert i18n.current_language() == expected


def test_invalid_language_uses_english_fallback():
    i18n.set_language("xx")
    assert i18n.current_language() == "en_US"
    assert i18n.tr("等待执行") == "Queued"


def test_each_message_uses_one_language_snapshot(monkeypatch):
    i18n.set_language("en_US")
    original = i18n.core_catalog
    switched = False

    def delayed_lookup(language: str) -> dict[str, str]:
        nonlocal switched
        if not switched:
            switched = True
            assert language == "en_US"
            i18n.set_language("zh_CN")
        return original(language)

    monkeypatch.setattr(i18n, "core_catalog", delayed_lookup)

    assert i18n.tr("等待执行") == "Queued"
    assert i18n.current_language() == "zh_CN"
    assert i18n.tr("等待执行") == "等待执行"


def test_language_switch_is_safe_for_concurrent_messages():
    def worker() -> set[str]:
        values: set[str] = set()
        for _ in range(500):
            values.add(i18n.tr("等待执行"))
        return values

    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(worker) for _ in range(4)]
        for index in range(100):
            i18n.set_language("en_US" if index % 2 else "zh_CN")
        seen: set[str] = set()
        for future in futures:
            seen.update(future.result())

    assert seen <= {"等待执行", "Queued"}


def test_graph_errors_follow_language():
    i18n.set_language("en_US")
    with pytest.raises(GraphError, match="Duplicate node ID"):
        graph = WorkflowGraph()
        graph.add_node("demo", node_id="same")
        graph.add_node("demo", node_id="same")
