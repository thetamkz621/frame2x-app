#!/usr/bin/env python3
"""Refresh and verify the translation resources.

Usage:

    python scripts/update_translations.py            # update .ts, compile, verify
    python scripts/update_translations.py --check    # verify only, never writes
    python scripts/update_translations.py --no-compile

The script keeps three things in sync:

* src/frame2x/gui/i18n/frame2x_en.ts (Qt strings and the NodeText catalog)
* src/frame2x/core/i18n_en.py (messages produced by the Qt-free core)
* the compiled .qm resource in the user data directory

It exits with a non-zero status when a message is untranslated, when a
tr()/self.tr() literal has no entry, or when a tool is missing.
"""

from __future__ import annotations

import argparse
import ast
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from importlib.util import find_spec
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
GUI_DIR = SRC / "frame2x" / "gui"
TS_PATH = GUI_DIR / "i18n" / "frame2x_en.ts"
LANGUAGE = "en"

sys.path.insert(0, str(SRC))


def tool_command(tool: str) -> list[str] | None:
    """Locate pyside6-<tool>, falling back to the PySide6 module entry point."""
    names = (f"pyside6-{tool}", f"pyside6-{tool}.exe")
    for name in names:
        found = shutil.which(name)
        if found:
            return [found]
    for base in (Path(sys.executable).parent, Path(sys.executable).resolve().parent):
        for name in names:
            candidate = base / name
            if candidate.is_file():
                return [str(candidate)]
    try:
        if find_spec("PySide6.scripts.pyside_tool") is None:
            return None
    except (ImportError, ValueError):
        return None
    return [
        sys.executable,
        "-c",
        f"from PySide6.scripts.pyside_tool import {tool}; {tool}()",
    ]


def gui_sources() -> list[Path]:
    return sorted(GUI_DIR.rglob("*.py"))


def run_update() -> bool:
    command = tool_command("lupdate")
    if command is None:
        print("未找到 pyside6-lupdate", file=sys.stderr)
        return False
    result = subprocess.run(
        [*command, *(str(path) for path in gui_sources()), "-ts", str(TS_PATH)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print(result.stdout + result.stderr, file=sys.stderr)
        return False
    drop_empty_contexts()
    print(result.stdout.strip())
    return True


def drop_empty_contexts() -> None:
    """lupdate also extracts module-level tr() calls into an unnamed context."""
    tree = ET.parse(TS_PATH)
    root = tree.getroot()
    removed = 0
    for context in list(root.findall("context")):
        if not (context.findtext("name") or "").strip():
            root.remove(context)
            removed += 1
    if removed:
        ET.indent(tree, space="    ")
        tree.write(TS_PATH, encoding="utf-8", xml_declaration=True)
        print(f"removed {removed} unnamed context(s)")


def compile_resource() -> Path | None:
    command = tool_command("lrelease")
    if command is None:
        print("未找到 pyside6-lrelease", file=sys.stderr)
        return None
    from frame2x.paths import i18n_cache_dir

    target = i18n_cache_dir() / f"frame2x_{LANGUAGE}.qm"
    result = subprocess.run(
        [*command, str(TS_PATH), "-qm", str(target)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0 or not target.is_file():
        print(result.stdout + result.stderr, file=sys.stderr)
        return None
    print(result.stdout.strip())
    return target


def load_translations() -> tuple[dict[tuple[str, str], str], list[str]]:
    """Return finished (context, source) translations plus problem messages."""
    root = ET.parse(TS_PATH).getroot()
    translations: dict[tuple[str, str], str] = {}
    problems: list[str] = []
    for context in root.findall("context"):
        name = (context.findtext("name") or "").strip()
        if not name:
            problems.append("未命名 context（应使用 core_tr() 等别名，避免 lupdate 误提取）")
            continue
        for message in context.findall("message"):
            source = message.findtext("source") or ""
            element = message.find("translation")
            text = (element.text or "").strip() if element is not None else ""
            if element is None or element.get("type") == "unfinished" or not text:
                problems.append(f"未翻译: [{name}] {source!r}")
                continue
            translations[(name, source)] = text
    return translations, problems


def _literal(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ""


class _GuiVisitor(ast.NodeVisitor):
    """Collect Qt translation calls together with their context."""

    def __init__(self) -> None:
        self.contexts: list[str] = []
        self.found: list[tuple[str, str]] = []

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.contexts.append(node.name)
        self.generic_visit(node)
        self.contexts.pop()

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        context = ""
        source_node: ast.AST | None = None
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "tr"
            and isinstance(func.value, ast.Name)
            and func.value.id == "self"
        ):
            context = self.contexts[-1] if self.contexts else ""
            source_node = node.args[0] if node.args else None
        elif len(node.args) >= 2 and (
            (isinstance(func, ast.Attribute) and func.attr == "translate")
            or (isinstance(func, ast.Name) and func.id == "QT_TRANSLATE_NOOP")
        ):
            context = _literal(node.args[0])
            source_node = node.args[1]
        if source_node is not None:
            source = _literal(source_node)
            if source:
                self.found.append((context, source))
        self.generic_visit(node)


def gui_messages() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for path in gui_sources():
        visitor = _GuiVisitor()
        visitor.visit(ast.parse(path.read_text(encoding="utf-8")))
        found.extend(visitor.found)
    return found


def core_messages() -> list[str]:
    keys: list[str] = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "tr"
                and node.args
            ):
                source = _literal(node.args[0])
                if source:
                    keys.append(source)
    return keys


def verify() -> list[str]:
    translations, problems = load_translations()
    for context, source in gui_messages():
        if (context, source) not in translations:
            problems.append(f"缺少 Qt 翻译: [{context}] {source!r}")

    from frame2x.core.i18n_en import ENGLISH

    for source in core_messages():
        if source not in ENGLISH:
            problems.append(f"缺少核心翻译: {source!r}")
        elif not ENGLISH[source].strip():
            problems.append(f"核心翻译为空: {source!r}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify only")
    parser.add_argument("--no-compile", action="store_true", help="skip lrelease")
    args = parser.parse_args(argv)

    if not args.check and not run_update():
        return 1
    if not args.check and not args.no_compile and compile_resource() is None:
        return 1

    problems = verify()
    if problems:
        print(f"{len(problems)} 个问题:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    print("翻译资源检查通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
