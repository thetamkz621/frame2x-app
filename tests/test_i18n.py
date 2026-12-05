"""Translation loading and fallback behavior."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from frame2x.core import i18n as core_i18n
from frame2x.gui.translations import (
    install_translator,
    resolve_language,
    translation_path,
)


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance()
    if instance is None:
        instance = QApplication([])
    return instance


def test_english_resources_translate_settings_dialog(app):
    assert translation_path("en") is not None
    assert install_translator(app, "en") == "en"

    assert QCoreApplication.translate("SettingsDialog", "设置") == "Settings"
    assert (
        QCoreApplication.translate("SettingsDialog", "设置文件：{}")
        == "Settings file: {}"
    )
    assert QCoreApplication.translate("MainWindow", "新建") == "New"
    assert QCoreApplication.translate("MainWindow", "运行") == "Run"
    assert QCoreApplication.translate("MainWindow", "运行中 {}/{}") == "Running {}/{}"
    assert QCoreApplication.translate("NodeCanvas", "返回上级组") == "Go to parent group"
    assert QCoreApplication.translate("HistoryDialog", "已中断") == "Interrupted"
    assert QCoreApplication.translate("Toast", "警告：") == "Warning: "
    assert QCoreApplication.translate("NodeText", "视频输入") == "Video input"
    assert QCoreApplication.translate("NodeText", "帧序列") == "Frame sequence"
    assert QCoreApplication.translate("NodeText", "插帧倍率") == "Interpolation multiplier"
    assert core_i18n.current_language() == "en"
    assert core_i18n.tr("等待执行") == "Queued"

    install_translator(app, "zh_CN")
    assert QCoreApplication.translate("SettingsDialog", "设置") == "设置"
    assert QCoreApplication.translate("MainWindow", "新建") == "新建"
    assert core_i18n.current_language() == "zh_CN"


def test_explicit_language_resolution():
    assert resolve_language("en") == "en"
    assert resolve_language("zh_CN") == "zh_CN"


def test_unknown_language_has_no_resource():
    assert translation_path("xx") is None
