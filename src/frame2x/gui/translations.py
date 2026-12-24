"""Qt translation loading for the GUI.

The source language is Chinese. Shared translation data lives under
``frame2x.i18n``; this module resolves the locale, compiles Qt sources on
demand, and installs a translator for the active interface.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

from PySide6.QtCore import QLocale, QTranslator
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QApplication

from ..core.i18n import set_language
from ..i18n import (
    LANGUAGE_LABELS,
    RESOURCE_DIR,
    TRANSLATED_LANGUAGES,
    resolve_locale,
    translation_binary_path,
    translation_source_path,
)
from ..i18n_pseudo import PSEUDO_LANGUAGE, pseudo_text
from ..paths import i18n_cache_dir, is_frozen

LOGGER = logging.getLogger("frame2x")

LANGUAGES = {"system": "跟随系统", **LANGUAGE_LABELS}

_I18N_DIR = RESOURCE_DIR
_TRANSLATOR: QTranslator | None = None
_TOOL_NAMES = ("pyside6-lrelease", "pyside6-lrelease.exe", "lrelease", "lrelease-qt6")
_SUBPROCESS_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def language_label(code: str) -> str:
    return LANGUAGES.get(code, code)


def resolve_language(setting: str) -> str:
    """Resolve a persisted setting to a canonical locale code."""
    if setting == PSEUDO_LANGUAGE:
        return setting
    return resolve_locale(setting, QLocale.system().name())


def source_path(code: str) -> Path | None:
    """Translation source (.ts) shipped with the package."""
    if code not in TRANSLATED_LANGUAGES:
        return None
    path = translation_source_path(code, _I18N_DIR)
    return path if path.is_file() else None


def _lrelease_command() -> list[str] | None:
    for name in _TOOL_NAMES:
        found = shutil.which(name)
        if found:
            return [found]
    for base in (Path(sys.executable).parent, Path(sys.executable).resolve().parent):
        for name in _TOOL_NAMES:
            candidate = base / name
            if candidate.is_file():
                return [str(candidate)]
    if is_frozen():
        return None
    try:
        if find_spec("PySide6.scripts.pyside_tool") is None:
            return None
    except (ImportError, ValueError):
        return None
    return [
        sys.executable,
        "-c",
        "from PySide6.scripts.pyside_tool import lrelease; lrelease()",
    ]


def compile_translation(code: str) -> Path | None:
    """Compile one locale's Qt translation into the cache directory."""
    source = source_path(code)
    if source is None:
        return None
    command = _lrelease_command()
    if command is None:
        LOGGER.warning("未找到 lrelease，无法编译 %s 翻译", code)
        return None
    target = i18n_cache_dir() / code / "gui.qm"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            [*command, str(source), "-qm", str(target)],
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
            creationflags=_SUBPROCESS_FLAGS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        LOGGER.warning("编译 %s 翻译失败: %s", code, exc)
        return None
    if result.returncode != 0 or not target.is_file():
        LOGGER.warning("编译 %s 翻译失败: %s", code, result.stderr.strip())
        return None
    return target


def _is_current(compiled: Path, source: Path) -> bool:
    try:
        return compiled.is_file() and compiled.stat().st_mtime >= source.stat().st_mtime
    except OSError:
        return False


def translation_path(code: str) -> Path | None:
    """Return the current compiled resource, compiling stale sources on demand."""
    if code not in TRANSLATED_LANGUAGES:
        return None
    packaged = translation_binary_path(code, _I18N_DIR)
    if is_frozen() and packaged.is_file():
        return packaged

    source = source_path(code)
    cached = i18n_cache_dir() / code / "gui.qm"
    if source is not None:
        if _is_current(cached, source):
            return cached
        compiled = compile_translation(code)
        if compiled is not None:
            return compiled
    if packaged.is_file():
        return packaged
    if cached.is_file():
        return cached
    return compile_translation(code)


class PseudoTranslator(QTranslator):
    """Qt translator that stretches source strings for layout tests."""

    @staticmethod
    def _measure(text: str) -> int:
        app = QApplication.instance()
        if app is None:
            return len(text)
        return QFontMetrics(app.font()).horizontalAdvance(text)

    def translate(
        self,
        _context: str,
        source_text: str,
        _disambiguation: str | None = None,
        _n: int = -1,
    ) -> str:
        return pseudo_text(source_text, measure=self._measure)


def install_translator(app: QApplication, setting: str) -> str:
    """Install the requested translator and return the resolved language."""
    global _TRANSLATOR
    if _TRANSLATOR is not None:
        app.removeTranslator(_TRANSLATOR)
        _TRANSLATOR = None
    code = resolve_language(setting)
    set_language(code)
    if code == PSEUDO_LANGUAGE:
        translator = PseudoTranslator(app)
        app.installTranslator(translator)
        _TRANSLATOR = translator
        return code
    path = translation_path(code)
    if path is None:
        return code
    translator = QTranslator()
    if translator.load(str(path)):
        app.installTranslator(translator)
        _TRANSLATOR = translator
    return code
