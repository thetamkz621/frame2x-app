#!/usr/bin/env python3
"""Refresh and verify the translation resources.

Usage:

    python scripts/update_translations.py            # update registered languages, compile, verify
    python scripts/update_translations.py --check    # verify only, never writes
    python scripts/update_translations.py --language en_US
    python scripts/update_translations.py --no-compile
    python scripts/update_translations.py --prune  # also drop vanished entries
    python scripts/update_translations.py --language en_US --export-linguist PATH
    python scripts/update_translations.py --language en_US --import-linguist PATH
    python scripts/update_translations.py --init-language fr_FR --label "Français"
    python scripts/update_translations.py --register-language fr_FR

The tracked .ts intentionally omits source locations so moving code does not
create line-number churn. Use --export-linguist to create an ignored working
copy with absolute (or --relative-locations) source references for Qt Linguist.

The script keeps these resources in sync for every registered translated locale:

* src/frame2x/i18n/<locale>/gui.ts (Qt strings and the NodeText catalog)
* src/frame2x/i18n/<locale>/core.py (messages produced by the Qt-free core)
* the compiled .qm resource in the user data directory

It exits with a non-zero status when a message is untranslated, when a
tr()/self.tr() literal has no entry, when a translation outlives its source
text, or when a tool is missing. Problems name the previous source text and
the existing translation whenever they are known, so a reworded source string
can be matched with the translation it replaces.
"""

from __future__ import annotations

import argparse
import ast
import copy
import difflib
import json
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass, replace
from html import unescape
from importlib.util import find_spec
from pathlib import Path
from string import Formatter

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
GUI_DIR = SRC / "frame2x" / "gui"
sys.path.insert(0, str(SRC))

from frame2x.i18n import (
    FALLBACK_LANGUAGE,
    RESOURCE_DIR,
    translation_source_path,
)
from frame2x.i18n.locales import (
    MANIFEST_NAME,
    LocaleLabel,
    LocaleManifest,
    LocaleRegistryError,
    add_translation,
    draft_metadata_path,
    load_draft_metadata,
    load_manifest,
    save_draft_metadata,
    save_manifest,
    validate_locale_code,
)

I18N_DIR = RESOURCE_DIR
DEFAULT_LANGUAGE = FALLBACK_LANGUAGE
TS_PATH = translation_source_path(DEFAULT_LANGUAGE)
PRESET_DIR = ROOT / "presets"
GROUP_PRESET_DIR = PRESET_DIR / "groups"
CATALOG_MODULE = "node_text.py"
CJK = re.compile(r"[\u3000-\u303f\u4e00-\u9fff\uff01-\uff60]")
# Short Chinese strings score low in difflib, so keep the cutoff modest; the
# candidate pools only hold entries the current sources no longer produce.
SIMILARITY = 0.5


def _resource_root(root: Path | None) -> Path:
    return I18N_DIR if root is None else root


def ts_path(language: str = DEFAULT_LANGUAGE, root: Path | None = None) -> Path:
    """Return the canonical Qt translation source for one locale."""
    return translation_source_path(language, _resource_root(root))


def manifest_path(root: Path | None = None) -> Path:
    return _resource_root(root) / MANIFEST_NAME


def current_manifest(root: Path | None = None) -> LocaleManifest:
    return load_manifest(manifest_path(root))


def registered_languages(root: Path | None = None) -> tuple[str, ...]:
    return current_manifest(root).translated_codes


def draft_languages(root: Path | None = None) -> tuple[str, ...]:
    root = _resource_root(root)
    registered = set(registered_languages(root))
    drafts: list[str] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name in registered:
            continue
        if not (
            draft_metadata_path(child).is_file()
            or (child / "gui.ts").is_file()
            or (child / "core.py").is_file()
        ):
            continue
        validate_locale_code(child.name)
        drafts.append(child.name)
    return tuple(drafts)


def available_languages(root: Path | None = None) -> tuple[str, ...]:
    root = _resource_root(root)
    return (*registered_languages(root), *draft_languages(root))


def core_catalog_path(language: str, root: Path | None = None) -> Path:
    return _resource_root(root) / language / "core.py"


def read_core_catalog(
    language: str,
    root: Path | None = None,
) -> dict[str, str]:
    """Read a core message table without importing a potentially edited draft."""
    path = core_catalog_path(language, root)
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        is_assignment = (
            isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "MESSAGES"
                for target in node.targets
            )
        ) or (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "MESSAGES"
        )
        if not is_assignment:
            continue
        value = node.value
        if value is None:
            continue
        catalog = ast.literal_eval(value)
        if not isinstance(catalog, dict) or not all(
            isinstance(key, str) and isinstance(item, str)
            for key, item in catalog.items()
        ):
            raise ValueError("MESSAGES 必须是字符串到字符串的字典")
        return catalog
    raise ValueError("未找到 MESSAGES 字典")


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


def run_lupdate(path: Path, locations: str) -> bool:
    """Update one .ts file with lupdate using the requested location mode."""
    command = tool_command("lupdate")
    if command is None:
        print("未找到 pyside6-lupdate", file=sys.stderr)
        return False
    result = subprocess.run(
        [
            *command,
            "-locations",
            locations,
            *(str(source) for source in gui_sources()),
            "-ts",
            str(path),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print(result.stdout + result.stderr, file=sys.stderr)
        return False
    print(result.stdout.strip())
    return True


def run_update(
    language: str = DEFAULT_LANGUAGE,
    root: Path | None = None,
) -> bool:
    path = ts_path(language, root)
    if not run_lupdate(path, "none"):
        return False
    drop_empty_contexts(path)
    return True


def export_linguist(
    path: Path,
    *,
    language: str = DEFAULT_LANGUAGE,
    relative_locations: bool = False,
    root: Path | None = None,
) -> bool:
    """Write a disposable Qt Linguist copy with source locations enabled."""
    canonical = ts_path(language, root)
    target = path.expanduser().resolve()
    if target == canonical.resolve():
        print(
            "不能覆盖规范翻译文件；请导出到 build/ 下的工作副本",
            file=sys.stderr,
        )
        return False
    if not canonical.is_file():
        print(f"未找到规范翻译文件: {canonical}", file=sys.stderr)
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(canonical, target)
    locations = "relative" if relative_locations else "absolute"
    return run_lupdate(target, locations)


def drop_empty_contexts(path: Path | None = None) -> None:
    """lupdate also extracts module-level tr() calls into an unnamed context."""
    path = TS_PATH if path is None else path
    tree = ET.parse(path)
    root = tree.getroot()
    removed = 0
    for context in list(root.findall("context")):
        if not (context.findtext("name") or "").strip():
            root.remove(context)
            removed += 1
    if removed:
        ET.indent(tree, space="    ")
        tree.write(path, encoding="utf-8", xml_declaration=True)
        print(f"removed {removed} unnamed context(s)")


def compile_resource(
    language: str = DEFAULT_LANGUAGE,
    root: Path | None = None,
) -> Path | None:
    command = tool_command("lrelease")
    if command is None:
        print("未找到 pyside6-lrelease", file=sys.stderr)
        return None
    from frame2x.paths import i18n_cache_dir

    source = ts_path(language, root)
    target = i18n_cache_dir() / language / "gui.qm"
    target.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [*command, str(source), "-qm", str(target)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0 or not target.is_file():
        print(result.stdout + result.stderr, file=sys.stderr)
        return None
    print(result.stdout.strip())
    return target


@dataclass(frozen=True)
class Message:
    """One <message> entry of a .ts file."""

    context: str
    source: str
    translation: str
    status: str  # finished | unfinished | vanished | empty
    old_source: str = ""
    location: str = ""


@dataclass(frozen=True)
class SourceMessage:
    """A translation call found in the GUI sources."""

    context: str
    source: str
    path: str
    line: int


def describe(message: Message, previous: Message | None = None) -> str:
    """Render a message with everything needed to match it with its source.

    *previous* stands in for a missing <oldsource>: lupdate only fills that in
    when its similar-text heuristic fires, which it does not always do.
    """
    parts = [f"[{message.context}] {message.source!r}"]
    if message.old_source:
        parts.append(f"旧原文 {message.old_source!r}")
    elif previous is not None:
        parts.append(f"旧原文可能是 {previous.source!r}")
    if message.translation:
        parts.append(f"现有译文 {message.translation!r}")
    elif previous is not None and previous.translation:
        parts.append(f"可参考译文 {previous.translation!r}")
    if message.location:
        parts.append(f"位置 {message.location}")
    return "，".join(parts)


def previous_wording(message: Message, vanished: list[Message]) -> Message | None:
    """The vanished entry a reworded message most likely replaces."""
    if message.old_source or not vanished:
        return None
    pool = [item for item in vanished if item.context == message.context] or vanished
    close = difflib.get_close_matches(
        message.source, [item.source for item in pool], n=1, cutoff=SIMILARITY
    )
    if not close:
        return None
    return next(item for item in pool if item.source == close[0])


def read_messages(path: Path | None = None) -> list[Message]:
    """Parse every message of a .ts file, keeping lupdate's own annotations."""
    path = TS_PATH if path is None else path
    root = ET.parse(path).getroot()
    messages: list[Message] = []
    for context in root.findall("context"):
        name = (context.findtext("name") or "").strip()
        for element in context.findall("message"):
            translation = element.find("translation")
            text = (translation.text or "").strip() if translation is not None else ""
            kind = (translation.get("type") or "") if translation is not None else ""
            if kind == "vanished":
                status = "vanished"
            elif kind == "unfinished":
                status = "unfinished"
            elif not text:
                status = "empty"
            else:
                status = "finished"
            location = element.find("location")
            where = ""
            if location is not None:
                where = f"{location.get('filename', '')}:{location.get('line', '')}"
            messages.append(
                Message(
                    context=name,
                    source=element.findtext("source") or "",
                    translation=text,
                    status=status,
                    old_source=element.findtext("oldsource") or "",
                    location=where,
                )
            )
    return messages


def load_translations(
    path: Path | None = None,
    sources: list[SourceMessage] | None = None,
) -> tuple[dict[tuple[str, str], str], list[str]]:
    """Return finished (context, source) translations plus problem messages."""
    path = TS_PATH if path is None else path
    messages = read_messages(path)
    vanished = [message for message in messages if message.status == "vanished"]
    locations = {
        (item.context, item.source): f"{item.path}:{item.line}"
        for item in (sources or [])
    }
    translations: dict[tuple[str, str], str] = {}
    problems: list[str] = []
    for message in messages:
        if not message.context:
            problems.append("未命名 context（应使用 core_tr() 等别名，避免 lupdate 误提取）")
        elif message.status == "finished":
            translations[(message.context, message.source)] = message.translation
        elif message.status != "vanished":
            if not message.location:
                fallback = locations.get((message.context, message.source))
                if fallback:
                    message = replace(message, location=fallback)
            previous = previous_wording(message, vanished)
            problems.append(f"未翻译: {describe(message, previous)}")
    return translations, problems


def location_problems(path: Path | None = None) -> list[str]:
    """Tracked .ts files must not store line-dependent source locations."""
    path = TS_PATH if path is None else path
    root = ET.parse(path).getroot()
    count = len(root.findall(".//location"))
    if not count:
        return []
    return [
        (
            f"规范 .ts 不应包含源码位置（发现 {count} 个 <location>）；"
            "请运行 scripts/update_translations.py 更新；Qt Linguist 工作副本请使用 "
            "--export-linguist"
        )
    ]


def _translation_has_text(translation: ET.Element) -> bool:
    if (translation.text or "").strip():
        return True
    return any(
        (child.text or "").strip()
        for child in translation
        if child.tag == "numerusform"
    )


def _finished_translations(root: ET.Element) -> dict[tuple[str, str], ET.Element]:
    """Collect finished translations from a Qt Linguist working copy."""
    found: dict[tuple[str, str], ET.Element] = {}
    for context in root.findall("context"):
        name = (context.findtext("name") or "").strip()
        for message in context.findall("message"):
            translation = message.find("translation")
            if translation is None:
                continue
            kind = translation.get("type", "")
            if kind in {"unfinished", "vanished", "obsolete"}:
                continue
            if not _translation_has_text(translation):
                continue
            source = message.findtext("source") or ""
            if name and source:
                found[(name, source)] = translation
    return found


def _translation_snapshot(translation: ET.Element) -> tuple[object, ...]:
    return (
        tuple(sorted(translation.attrib.items())),
        (translation.text or "").strip(),
        tuple(
            (
                child.tag,
                tuple(sorted(child.attrib.items())),
                (child.text or "").strip(),
            )
            for child in translation
        ),
    )


def merge_linguist_translations(source: Path, target: Path | None = None) -> int:
    """Merge finished translations from a Qt Linguist copy into the canonical .ts."""
    target = TS_PATH if target is None else target
    incoming = _finished_translations(ET.parse(source).getroot())
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    tree = ET.parse(target, parser=parser)
    root = tree.getroot()
    changed = 0
    for context in root.findall("context"):
        name = (context.findtext("name") or "").strip()
        for message in context.findall("message"):
            source_text = message.findtext("source") or ""
            translated = incoming.get((name, source_text))
            if translated is None:
                continue
            current = message.find("translation")
            if current is None:
                current = ET.SubElement(message, "translation")
            if _translation_snapshot(current) == _translation_snapshot(translated):
                continue
            current.attrib.clear()
            current.attrib.update(translated.attrib)
            current.text = translated.text
            for child in list(current):
                current.remove(child)
            for child in translated:
                current.append(copy.deepcopy(child))
            changed += 1
    if changed:
        ET.indent(tree, space="    ")
        tree.write(target, encoding="utf-8", xml_declaration=True)
    return changed


def _drop_ts_messages(text: str, wanted: set[tuple[str, str]]) -> str:
    """Remove matching <message> blocks, plus contexts left without one."""
    context_pattern = re.compile(r"[ \t]*<context>.*?</context>\r?\n", re.DOTALL)
    message_pattern = re.compile(r"[ \t]*<message>.*?</message>\r?\n", re.DOTALL)
    for context_match in reversed(list(context_pattern.finditer(text))):
        block = context_match.group(0)
        name_match = re.search(r"<name>(.*?)</name>", block, re.DOTALL)
        name = unescape(name_match.group(1)).strip() if name_match else ""
        for message_match in reversed(list(message_pattern.finditer(block))):
            source_match = re.search(
                r"<source>(.*?)</source>", message_match.group(0), re.DOTALL
            )
            source = unescape(source_match.group(1)) if source_match else ""
            if (name, source) in wanted:
                block = block[: message_match.start()] + block[message_match.end() :]
        if message_pattern.search(block):
            text = text[: context_match.start()] + block + text[context_match.end() :]
        else:
            text = text[: context_match.start()] + text[context_match.end() :]
    return text


def prune_obsolete(
    path: Path | None = None, sources: list[SourceMessage] | None = None
) -> list[Message]:
    """Delete messages whose source text is gone; return what was removed.

    lupdate keeps a vanished entry after its source disappears, and a stale
    entry survives hand edits. Both are dropped here when asked to.
    """
    path = TS_PATH if path is None else path
    messages = read_messages(path)
    known = {
        (item.context, item.source)
        for item in (gui_messages() if sources is None else sources)
    }
    doomed = [
        message
        for message in messages
        if message.context
        and (
            message.status == "vanished"
            or (message.context, message.source) not in known
        )
    ]
    if not doomed:
        return []
    wanted = {(message.context, message.source) for message in doomed}
    text = path.read_text(encoding="utf-8")
    path.write_text(_drop_ts_messages(text, wanted), encoding="utf-8", newline="")
    return doomed


def missing_gui_problems(
    messages: list[Message], sources: list[SourceMessage]
) -> list[str]:
    """Report translation calls that have no entry in the .ts file at all."""
    present = {(message.context, message.source) for message in messages}
    return [
        f"缺少 Qt 翻译: [{item.context}] {item.source!r}（位置 {item.path}:{item.line}）"
        for item in sources
        if (item.context, item.source) not in present
    ]


def obsolete_problems(messages: list[Message], sources: list[SourceMessage]) -> list[str]:
    """Report translations whose source text is gone from the code.

    lupdate marks a deleted string as vanished and keeps its translation; a
    stale entry is one that no translation call produces any more, for example
    because the .ts file was edited by hand.
    """
    known = {(item.context, item.source) for item in sources}
    problems: list[str] = []
    for message in messages:
        if not message.context:
            continue
        if message.status == "vanished":
            problems.append(f"已废弃（源码中已删除）: {describe(message)}")
        elif (message.context, message.source) not in known:
            problems.append(f"源码中已不存在: {describe(message)}")
    return problems


def _literal(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ""


class _GuiVisitor(ast.NodeVisitor):
    """Collect Qt translation calls together with their context."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.contexts: list[str] = []
        self.found: list[SourceMessage] = []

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
                self.found.append(SourceMessage(context, source, self.path, node.lineno))
        self.generic_visit(node)


def gui_messages() -> list[SourceMessage]:
    """Every translation call in the GUI sources, deduplicated."""
    found: dict[tuple[str, str], SourceMessage] = {}
    for path in gui_sources():
        visitor = _GuiVisitor(str(path.relative_to(ROOT)))
        visitor.visit(ast.parse(path.read_text(encoding="utf-8")))
        for item in visitor.found:
            found.setdefault((item.context, item.source), item)
    return list(found.values())


def core_tr_bindings(tree: ast.Module) -> tuple[set[str], set[str]]:
    """Names and module aliases that refer to the core translator in one module.

    Reading the imports keeps a new alias, such as "tr as _", from slipping
    past the checks.
    """
    names: set[str] = set()
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                if alias.name == "tr" and module.endswith("i18n"):
                    names.add(alias.asname or "tr")
                elif alias.name == "*" and module.endswith("i18n"):
                    names.add("tr")
                elif alias.name == "i18n":
                    modules.add(alias.asname or "i18n")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname and alias.name.endswith("i18n"):
                    modules.add(alias.asname)
    return names, modules


def core_messages(paths: Iterable[Path] | None = None) -> list[str]:
    """Source strings passed to the core translator, aliases included."""
    keys: list[str] = []
    for path in sorted(SRC.rglob("*.py")) if paths is None else paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names, modules = core_tr_bindings(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            if isinstance(func, ast.Name):
                bound = func.id in names
            elif isinstance(func, ast.Attribute):
                bound = (
                    func.attr == "tr"
                    and isinstance(func.value, ast.Name)
                    and func.value.id in modules
                )
            else:
                bound = False
            if not bound:
                continue
            source = _literal(node.args[0])
            if source:
                keys.append(source)
    return keys


def _format_fields(text: str) -> list[str] | None:
    """Field names of a str.format() template, or None on unbalanced braces."""
    fields: list[str] = []
    try:
        for _literal_text, name, _spec, _conversion in Formatter().parse(text):
            if name is not None:
                fields.append(name)
    except ValueError:
        return None
    return fields


def _format_problem(source: str, value: str) -> str:
    """tr() formats its result, so both sides need the same fields in order."""
    fields = _format_fields(value)
    if fields is None:
        return f"核心译文花括号不配对: {source!r} → {value!r}"
    expected = _format_fields(source)
    if expected is not None and expected != fields:
        return (
            f"核心译文占位符不一致: {source!r} → {value!r}"
            f"（原文 {expected}，译文 {fields}）"
        )
    return ""


def _string_literals(paths: Iterable[Path]) -> set[str]:
    """Every string literal in the given modules, implicit joins resolved."""
    literals: set[str] = set()
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                literals.add(node.value)
    return literals


def _preset_strings() -> set[str]:
    strings: set[str] = set()

    def walk(value: object) -> None:
        if isinstance(value, str):
            strings.add(value)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    for path in sorted(PRESET_DIR.rglob("*.json")):
        walk(json.loads(path.read_text(encoding="utf-8")))
    return strings


def core_sources() -> list[Path]:
    """Modules whose literals may reach tr()."""
    return [
        path
        for path in (
            *sorted((SRC / "frame2x" / "core").rglob("*.py")),
            *sorted((SRC / "frame2x" / "nodes").rglob("*.py")),
            SRC / "frame2x" / "tools.py",
        )
    ]


def core_mentions() -> set[str]:
    """Strings that may reach tr() dynamically, such as node or format labels."""
    return _string_literals(core_sources()) | _preset_strings()


def catalog_mentions() -> set[str]:
    """Strings anywhere in the sources that node_text.translate() may receive."""
    paths = [
        path
        for path in sorted(SRC.rglob("*.py"))
        if path.name != CATALOG_MODULE and I18N_DIR not in path.parents
    ]
    return _string_literals(paths) | _preset_strings()


def format_labels() -> set[str]:
    """Labels passed to register_format(); tr() receives them as variables."""
    labels: set[str] = set()
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "register_format"
            ):
                continue
            for keyword in node.keywords:
                if keyword.arg == "label":
                    source = _literal(keyword.value)
                    if source:
                        labels.add(source)
            if len(node.args) >= 4:
                source = _literal(node.args[3])
                if source:
                    labels.add(source)
    return labels


def core_dynamic_keys() -> set[str]:
    """Strings tr() receives as variables: node labels, ports, format names."""
    from frame2x import nodes  # noqa: F401  (registers the built-in nodes)
    from frame2x.core.registry import REGISTRY

    keys: set[str] = {"输入", "输出"}
    for definition in REGISTRY.all():
        keys.add(definition.label)
        keys.update(port.label for port in (*definition.inputs, *definition.outputs))
    keys |= format_labels()
    return {key for key in keys if key and CJK.search(key)}


def core_problems(
    literals: Iterable[str] | None = None,
    catalog: dict[str, str] | None = None,
    mentions: set[str] | None = None,
    dynamic: Iterable[str] | None = None,
) -> list[str]:
    """Check the core table and point at the previous wording of a changed string.

    A key that no tr() literal produces is only reported when its text is gone
    from the core sources as well, because labels reach tr() as variables.
    """
    used = set(core_messages() if literals is None else literals)
    if catalog is None:
        catalog = read_core_catalog(DEFAULT_LANGUAGE)
    if mentions is None:
        mentions = core_mentions()
    required = used | set(core_dynamic_keys() if dynamic is None else dynamic)

    unused = [key for key in catalog if key not in used and key not in mentions]

    problems: list[str] = []
    for source in sorted(required):
        if source not in catalog:
            close = difflib.get_close_matches(source, unused, n=2, cutoff=SIMILARITY)
            hint = ""
            if close:
                pairs = "、".join(f"{key!r} → {catalog[key]!r}" for key in close)
                hint = f"（旧原文可能是 {pairs}）"
            problems.append(f"缺少核心翻译: {source!r}{hint}")
            continue
        value = catalog[source]
        if not value.strip():
            problems.append(f"核心翻译为空: {source!r}")
        elif value.strip() == source.strip():
            problems.append(f"核心译文与原文相同（未翻译）: {source!r}")
        else:
            problem = _format_problem(source, value)
            if problem:
                problems.append(problem)
    problems.extend(
        f"核心翻译未使用（原文已改或已删）: {key!r} → {catalog[key]!r}"
        for key in unused
    )
    return problems


def node_text_catalog() -> list[str]:
    """Entries of the NodeText catalog, parsed without importing Qt."""
    tree = ast.parse((GUI_DIR / CATALOG_MODULE).read_text(encoding="utf-8"))
    entries: list[str] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "QT_TRANSLATE_NOOP"
            and len(node.args) >= 2
            and _literal(node.args[0]) == "NodeText"
        ):
            source = _literal(node.args[1])
            if source:
                entries.append(source)
    return entries


def gui_translate_literals() -> list[str]:
    """Literal arguments of node_text.translate() calls in the GUI modules."""
    literals: list[str] = []
    for path in gui_sources():
        if path.name == CATALOG_MODULE:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "translate"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "node_text"
            ):
                source = _literal(node.args[0]) if node.args else ""
                if source:
                    literals.append(source)
    return literals


def node_text_sources() -> list[str]:
    """The CATALOG entries the current sources require, in stable order.

    Existing entries keep their position and new ones are appended in sorted
    order, so a rewrite produces a minimal diff. The extra sources() |
    literals() union also keeps entries that only appear as literals in the
    GUI, such as the strings node_info.py formats itself.
    """
    existing = node_text_catalog()
    wanted = set(node_text_live()) | set(gui_translate_literals())
    mentions = catalog_mentions()
    wanted |= {source for source in existing if source in mentions}
    ordered = [source for source in existing if source in wanted]
    return ordered + sorted(wanted - set(ordered))


def _quote(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def render_catalog(entries: Iterable[str]) -> str:
    """Render the CATALOG block exactly as node_text.py writes it."""
    lines = ["CATALOG = ("]
    lines.extend(
        f'    QT_TRANSLATE_NOOP("NodeText", {_quote(source)}),' for source in entries
    )
    lines.append(")")
    return "\n".join(lines)


def sync_node_text(
    path: Path | None = None, entries: Iterable[str] | None = None
) -> bool:
    """Rewrite the CATALOG block of node_text.py; return whether it changed."""
    path = GUI_DIR / CATALOG_MODULE if path is None else path
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    target = next(
        (
            node
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "CATALOG"
                for target in node.targets
            )
        ),
        None,
    )
    if target is None:
        raise RuntimeError(f"{path} 中未找到 CATALOG 赋值")
    block = render_catalog(node_text_sources() if entries is None else entries)
    lines = text.split("\n")
    updated = "\n".join(
        [*lines[: target.lineno - 1], *block.split("\n"), *lines[target.end_lineno :]]
    )
    if updated == text:
        return False
    path.write_text(updated, encoding="utf-8", newline="")
    return True


def node_text_live() -> set[str]:
    """Strings the node registry and the built-in group presets display."""
    from frame2x import nodes  # noqa: F401  (registers the built-in nodes)
    from frame2x.core.groups import load_group_preset
    from frame2x.core.registry import REGISTRY

    strings: set[str] = set()
    for definition in REGISTRY.all():
        strings.update({definition.label, definition.category, definition.description})
        for port in (*definition.inputs, *definition.outputs):
            strings.add(port.label)
        for param in definition.params:
            strings.update({param.label, param.placeholder, param.file_filter, param.help})
            for label, _value in param.resolved_choices():
                strings.add(label)
        for interface in definition.interfaces:
            strings.add(interface.label)
            for port in (*interface.inputs, *interface.outputs):
                strings.add(port.label)
            for param in interface.params:
                strings.update(
                    {param.label, param.placeholder, param.file_filter, param.help}
                )
                for label, _value in param.resolved_choices():
                    strings.add(label)
    for path in sorted(GROUP_PRESET_DIR.glob("*.json")):
        preset = load_group_preset(path)
        for group in preset.groups:
            strings.update({group.label, group.description})
            strings.update(endpoint.label for endpoint in group.inputs)
            strings.update(endpoint.label for endpoint in group.outputs)
    return {text for text in strings if text and CJK.search(text)}


def node_text_problems(
    catalog: Iterable[str] | None = None,
    live: set[str] | None = None,
    mentions: set[str] | None = None,
    translations: dict[tuple[str, str], str] | None = None,
) -> list[str]:
    """Check the NodeText catalog in both directions.

    A missing entry leaves node metadata untranslated, and an orphan entry
    keeps the previous wording of a string that was reworded or dropped.
    """
    entries = list(node_text_catalog() if catalog is None else catalog)
    live = node_text_live() if live is None else live
    mentions = catalog_mentions() if mentions is None else mentions
    if translations is None:
        translations, _ = load_translations()

    problems = [
        f"NodeText 目录缺少条目: {source!r}（注册表或预设在用）"
        for source in sorted(live - set(entries))
    ]
    for source in entries:
        if source in live or source in mentions:
            continue
        english = translations.get(("NodeText", source), "")
        problems.append(f"NodeText 目录孤儿条目: {source!r} → {english!r}")
    return problems


def render_core_catalog(entries: Iterable[str]) -> str:
    """Render a complete empty table for a newly initialized language."""
    keys = sorted(set(entries))
    lines = [
        '"""Translation resources for one frame2x locale."""',
        "",
        "from __future__ import annotations",
        "",
        "MESSAGES: dict[str, str] = {",
    ]
    for key in keys:
        lines.append(f"    {json.dumps(key, ensure_ascii=False)}: '',")
    lines.extend(["}", ""])
    return "\n".join(lines)


def _empty_ts(language: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE TS>\n"
        f'<TS version="2.1" language="{language}">\n'
        "</TS>\n"
    )


def initialize_language(
    language: str,
    label: str,
    root: Path | None = None,
) -> tuple[bool, str]:
    """Scaffold an unregistered translation draft with empty messages."""
    root = _resource_root(root)
    created = False
    try:
        validate_locale_code(language)
        manifest = current_manifest(root)
        if language in manifest.supported_codes:
            return False, f"语言已在清单中: {language}"
        locale_dir = root / language
        if locale_dir.exists():
            return False, f"语言目录已存在: {locale_dir}"
        entries = set(core_messages()) | set(core_dynamic_keys())
        locale_dir.mkdir()
        created = True
        save_draft_metadata(locale_dir, LocaleLabel(language, label))
        (locale_dir / "__init__.py").write_text(
            '"""Translation resources for one frame2x locale."""\n\n'
            "from .core import MESSAGES\n\n"
            '__all__ = ["MESSAGES"]\n',
            encoding="utf-8",
        )
        (locale_dir / "core.py").write_text(
            render_core_catalog(entries),
            encoding="utf-8",
        )
        (locale_dir / "gui.ts").write_text(_empty_ts(language), encoding="utf-8")
        if not run_update(language, root):
            raise RuntimeError("无法生成 Qt 翻译条目")
    except (LocaleRegistryError, OSError, ValueError, RuntimeError) as exc:
        if created and locale_dir.exists():
            shutil.rmtree(locale_dir)
        return False, str(exc)
    return True, f"已初始化未注册语言草稿: {language}"


def register_language(
    language: str,
    root: Path | None = None,
) -> tuple[bool, str]:
    """Validate one initialized draft and add it to the shipped manifest."""
    root = _resource_root(root)
    try:
        validate_locale_code(language)
        manifest = current_manifest(root)
        if language in manifest.supported_codes:
            return False, f"语言已注册: {language}"
        locale_dir = root / language
        metadata = load_draft_metadata(locale_dir)
        if metadata.code != language:
            return False, (
                f"语言草稿元数据不匹配: 目录为 {language}，"
                f"元数据为 {metadata.code}"
            )
        problems = verify(language, root=root)
        if problems:
            details = "\n".join(f"  {problem}" for problem in problems)
            return False, f"语言草稿尚未通过校验:\n{details}"
        save_manifest(
            manifest_path(root),
            add_translation(manifest, metadata),
        )
        try:
            draft_metadata_path(locale_dir).unlink(missing_ok=True)
        except OSError:
            pass
    except (LocaleRegistryError, OSError, ValueError) as exc:
        return False, str(exc)
    return True, f"已注册语言: {language}"


def verify(
    language: str = DEFAULT_LANGUAGE,
    root: Path | None = None,
) -> list[str]:
    path = ts_path(language, root)
    problems: list[str] = []
    if not (path.parent / "__init__.py").is_file():
        problems.append(f"缺少语言包文件: {language}/__init__.py")
    if not path.is_file():
        problems.append(f"缺少翻译源文件: {language}/gui.ts")
        return problems
    try:
        ts_language = ET.parse(path).getroot().get("language", "")
    except (OSError, ET.ParseError) as exc:
        problems.append(f"无法解析 {language}/gui.ts: {exc}")
        return problems
    if ts_language != language:
        problems.append(
            f"翻译源语言不匹配: 期望 {language!r}，实际为 {ts_language!r}"
        )
    messages = read_messages(path)
    sources = gui_messages()
    translations, load_problems = load_translations(path, sources=sources)
    problems += load_problems
    problems += location_problems(path)
    problems += missing_gui_problems(messages, sources)
    problems += obsolete_problems(messages, sources)
    try:
        catalog = read_core_catalog(language, root)
    except (OSError, SyntaxError, ValueError) as exc:
        problems.append(f"无法读取 {language}/core.py: {exc}")
    else:
        problems += core_problems(catalog=catalog)
    problems += node_text_problems(translations=translations)
    return problems


def main(
    argv: list[str] | None = None,
    *,
    root: Path | None = None,
) -> int:
    resource_root = _resource_root(root)
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument(
        "--init-language",
        metavar="CODE",
        help="创建尚未注册的语言草稿；必须同时指定 --label",
    )
    actions.add_argument(
        "--register-language",
        metavar="CODE",
        help="校验语言草稿并将其加入语言清单",
    )
    parser.add_argument(
        "--label",
        metavar="NAME",
        help="新语言的自称显示名，例如 Français",
    )
    parser.add_argument(
        "--language",
        metavar="CODE",
        help="只处理指定语言；可以是已注册语言或已初始化草稿",
    )
    parser.add_argument("--check", action="store_true", help="verify only")
    parser.add_argument("--no-compile", action="store_true", help="skip lrelease")
    parser.add_argument(
        "--prune",
        action="store_true",
        help="删除 .ts 中源码已删除或已废弃的条目",
    )
    parser.add_argument(
        "--export-linguist",
        metavar="PATH",
        help="导出含行号的 Qt Linguist 工作副本",
    )
    parser.add_argument(
        "--import-linguist",
        metavar="PATH",
        help="合并 Qt Linguist 工作副本中的已完成译文",
    )
    parser.add_argument(
        "--relative-locations",
        action="store_true",
        help="导出 Qt Linguist 工作副本时使用相对行号（默认绝对行号）",
    )
    args = parser.parse_args(argv)

    if (
        bool(args.init_language) == bool(args.register_language)
        and (args.init_language is not None or args.register_language is not None)
    ):
        parser.error("--init-language 和 --register-language 不能同时使用")
    if args.label is not None and args.init_language is None:
        parser.error("--label 只能与 --init-language 一起使用")
    if args.init_language is not None and args.label is None:
        parser.error("--init-language 必须同时指定 --label")
    if args.init_language is not None or args.register_language is not None:
        conflicting = (
            args.language is not None
            or args.check
            or args.no_compile
            or args.prune
            or args.export_linguist is not None
            or args.import_linguist is not None
            or args.relative_locations
        )
        if conflicting:
            parser.error("初始化或注册语言不能与其他处理选项组合使用")
    if args.check and args.prune:
        parser.error("--prune 不能与 --check 一起使用")
    if args.export_linguist and args.import_linguist:
        parser.error("--export-linguist 和 --import-linguist 不能同时使用")
    if (args.export_linguist or args.import_linguist) and args.language is None:
        parser.error("--export-linguist 和 --import-linguist 必须同时指定 --language")
    if args.relative_locations and not args.export_linguist:
        parser.error("--relative-locations 只能与 --export-linguist 一起使用")
    if args.export_linguist and args.check:
        parser.error("--check 不能与 --export-linguist 一起使用")
    if args.export_linguist and args.prune:
        parser.error("--prune 不能与 --export-linguist 一起使用")
    if args.import_linguist and args.check:
        parser.error("--check 不能与 --import-linguist 一起使用")

    if args.init_language is not None:
        ok, message = initialize_language(
            args.init_language, args.label, resource_root
        )
        print(message, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if args.register_language is not None:
        ok, message = register_language(args.register_language, resource_root)
        print(message, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1

    try:
        languages_available = available_languages(resource_root)
        languages = registered_languages(resource_root)
    except LocaleRegistryError as exc:
        print(exc, file=sys.stderr)
        return 1
    if args.language is not None:
        if args.language not in languages_available:
            parser.error(f"未知或尚未初始化的语言: {args.language}")
        languages = (args.language,)

    if args.export_linguist:
        if not export_linguist(
            Path(args.export_linguist),
            language=args.language,
            relative_locations=args.relative_locations,
            root=resource_root,
        ):
            return 1
        print(f"已导出 Qt Linguist 工作副本: {args.export_linguist}")
        return 0
    if args.import_linguist:
        source = Path(args.import_linguist)
        if not source.is_file():
            print(f"未找到 Qt Linguist 工作副本: {source}", file=sys.stderr)
            return 1
        try:
            merged = merge_linguist_translations(
                source, ts_path(args.language, resource_root)
            )
        except ET.ParseError as exc:
            print(f"无法解析 Qt Linguist 工作副本: {exc}", file=sys.stderr)
            return 1
        print(f"已合并 {merged} 条已完成译文")

    if not args.check:
        if sync_node_text():
            print(f"已同步 {CATALOG_MODULE} 的 CATALOG")
        for language in languages:
            if not run_update(language, resource_root):
                return 1
    if not args.check and args.prune:
        for language in languages:
            removed = prune_obsolete(ts_path(language, resource_root))
            for message in removed:
                print(f"[{language}] 已删除废弃条目: {describe(message)}")
            if removed:
                print(f"[{language}] 共删除 {len(removed)} 条废弃条目")
    if not args.check and not args.no_compile:
        for language in languages:
            if compile_resource(language, resource_root) is None:
                return 1

    problems: list[str] = []
    for language in languages:
        problems.extend(
            f"[{language}] {problem}"
            for problem in verify(language, resource_root)
        )
    if args.language is None:
        for language in draft_languages(resource_root):
            problems.append(f"[{language}] 语言草稿尚未注册")
    if problems:
        print(f"{len(problems)} 个问题:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    print("翻译资源检查通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
