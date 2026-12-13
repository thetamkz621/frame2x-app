"""Toast notification actions."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QWidget

from frame2x.gui.notices import NoticeStack


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance()
    if instance is None:
        instance = QApplication([])
    return instance


def test_notice_can_open_log_directory(app):
    parent = QWidget()
    stack = NoticeStack(parent)
    emitted: list[bool] = []
    stack.log_directory_requested.connect(lambda: emitted.append(True))

    toast = stack.notify(
        "上次未正常退出",
        "warning",
        timeout=0,
        show_log_directory=True,
    )

    assert toast.is_sticky()
    assert toast.log_directory_button is not None
    assert toast.log_directory_button.text() == "打开日志目录"
    toast.log_directory_button.click()
    assert emitted == [True]

    parent.deleteLater()
