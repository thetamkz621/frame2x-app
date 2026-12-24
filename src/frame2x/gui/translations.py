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
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path

from PySide6.QtCore import QLocale, QObject, QTranslator, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QApplication

from ..core.i18n import current_language, set_language
from ..i18n import (
    FALLBACK_LANGUAGE,
    LANGUAGE_LABELS,
    RESOURCE_DIR,
    SOURCE_LANGUAGE,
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


class TranslationResourceError(RuntimeError):
    """The requested locale has no loadable Qt translation resource."""

    def __init__(self, locale: str) -> None:
        super().__init__(f"cannot load Qt translation for {locale}")
        self.locale = locale


@dataclass(frozen=True)
class PreparedTranslation:
    """A fully loaded translation ready to be committed atomically."""

    locale: str
    translator: QTranslator | None


class LanguageController(QObject):
    """Own the active Qt and core languages and announce complete switches."""

    language_changed = Signal(str)

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self.setObjectName("frame2xLanguageController")
        self._app = app
        self._locale: str | None = None
        self._translator: QTranslator | None = None

    @property
    def current_locale(self) -> str:
        return self._locale or current_language()

    def prepare(self, setting: str) -> PreparedTranslation:
        """Resolve and load a target without changing the active language."""
        code = resolve_language(setting)
        if code == PSEUDO_LANGUAGE:
            return PreparedTranslation(code, PseudoTranslator(self._app))
        if code not in TRANSLATED_LANGUAGES:
            return PreparedTranslation(SOURCE_LANGUAGE, None)
        path = translation_path(code)
        if path is None:
            raise TranslationResourceError(code)
        translator = QTranslator()
        if not translator.load(str(path)):
            raise TranslationResourceError(code)
        return PreparedTranslation(code, translator)

    def commit(self, prepared: PreparedTranslation) -> str:
        """Activate a prepared translation after all preparation succeeded."""
        code = prepared.locale
        if code == self._locale and current_language() == code:
            return code
        old = self._translator
        set_language(code)
        if prepared.translator is not None:
            self._app.installTranslator(prepared.translator)
        if old is not None:
            self._app.removeTranslator(old)
        self._translator = prepared.translator
        self._locale = code
        self.language_changed.emit(code)
        return code

    def apply(self, setting: str) -> str:
        """Load and activate a language in one operation."""
        return self.commit(self.prepare(setting))


class LanguageSubscription:
    """A weak language listener owned by one transient or persistent widget."""

    def __init__(
        self,
        controller: LanguageController,
        listener: Callable[[str], None],
    ) -> None:
        self._controller = controller
        self._listener = listener
        self._connected = True

    def disconnect(self) -> None:
        if not self._connected:
            return
        self._connected = False
        try:
            self._controller.language_changed.disconnect(self._listener)
        except (RuntimeError, TypeError):
            pass


def _disconnect_subscription(subscription: LanguageSubscription) -> None:
    subscription.disconnect()


def subscribe_language_changes(
    controller: LanguageController,
    owner: QObject,
    method: str,
) -> LanguageSubscription:
    """Invoke an owner method without keeping the widget alive."""
    owner_ref = weakref.ref(owner)

    def listener(code: str) -> None:
        instance = owner_ref()
        if instance is not None:
            getattr(instance, method)(code)

    subscription = LanguageSubscription(controller, listener)
    controller.language_changed.connect(listener)
    weakref.finalize(owner, _disconnect_subscription, subscription)
    return subscription


def language_controller(app: QApplication | None = None) -> LanguageController:
    """Return the application-scoped localization controller."""
    application = app or QApplication.instance()
    if application is None:
        raise RuntimeError("QApplication is required for translation loading")
    controller = application.findChild(LanguageController)
    if controller is None:
        controller = LanguageController(application)
    return controller


def install_translator(app: QApplication, setting: str) -> str:
    """Startup compatibility wrapper with safe fallback to English."""
    controller = language_controller(app)
    try:
        return controller.apply(setting)
    except TranslationResourceError as exc:
        LOGGER.warning("无法加载 %s 翻译资源，使用回退语言", exc.locale)
        try:
            return controller.apply(FALLBACK_LANGUAGE)
        except TranslationResourceError as fallback_error:
            LOGGER.warning(
                "无法加载回退语言 %s，使用源语言",
                fallback_error.locale,
            )
            return controller.apply(SOURCE_LANGUAGE)
