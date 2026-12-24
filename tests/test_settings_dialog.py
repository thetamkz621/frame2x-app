"""Settings dialog and MainWindow settings integration."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from frame2x import anime4kcpp, tools, vulkan
from frame2x.capabilities import ProbeKind
from frame2x.core.settings import (
    DEFAULT_CACHE_LIMIT_BYTES,
    DEFAULT_CPU_WORKERS,
    DEFAULT_KEEP_RUNS,
    DEFAULT_MAX_RUNS,
    PerformanceSettings,
    Settings,
    SettingsStore,
    ToolSettings,
    UiSettings,
)
from frame2x.gui.settings_dialog import SettingsDialog
from frame2x.gui.translations import install_translator, language_controller
from frame2x.paths import app_root, user_data_root

ANIME4KCPP_PROBE_OUTPUT = """Anime4KCPP CLI:
  core version: v3.2.0 (generic cpu opencl cuda)
  video module: disabled
  license: MIT

Devices:
CPU:
  [0] Auto
OpenCL:
  [0] Intel(R) Iris(R) Xe Graphics (Intel OpenCL)
CUDA:
  [0] NVIDIA GeForce RTX 5080 (15933MB, CC 12)
Processors:
  auto              Auto-detect reasonable processor and device.
  cpu               General-purpose CPU processing with optional SIMD acceleration.
  opencl            Cross-platform acceleration requiring OpenCL 1.2+ compliant devices.
  cuda              NVIDIA GPU acceleration requiring Compute Capability 5.0+.
Models:
  acnet-f8b8-hdn:
    parameter count: 5116
    description: Lightweight VGG-style network, trained to mildly denoise.
  acnet-f8b8:
    parameter count: 5116
    description: Lightweight VGG-style network, trained to be neutral.
"""


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance()
    if instance is None:
        instance = QApplication([])
    return instance


@pytest.fixture(autouse=True)
def reset_language(app):
    install_translator(app, "zh_CN")
    yield
    install_translator(app, "zh_CN")


def test_dialog_saves_all_runtime_fields(app, tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("FRAME2X_SETTINGS", str(settings_path))
    store = SettingsStore()
    dialog = SettingsDialog(store, Settings(), tmp_path / "current")

    dialog.workspace_edit.setText(str(tmp_path / "workspace"))
    dialog.tool_root_edit.setText(str(tmp_path / "tools"))
    dialog.ffmpeg_edit.setText(str(tmp_path / "ffmpeg"))
    dialog.rife_models_edit.setText(str(tmp_path / "models"))
    dialog.cpu_spin.setValue(4)
    dialog.cache_spin.setValue(512)
    dialog.history_spin.setValue(12)
    dialog.keep_spin.setValue(2)

    dialog._save()

    assert dialog.saved
    loaded = store.load()
    assert loaded.workspace == str(tmp_path / "workspace")
    assert loaded.tool_root == str(tmp_path / "tools")
    assert loaded.tools.ffmpeg == str(tmp_path / "ffmpeg")
    assert loaded.models.rife == str(tmp_path / "models")
    assert loaded.runtime.cpu_workers == 4
    assert loaded.runtime.cache_max_bytes == 512 * 1024**2
    assert loaded.runtime.history_max_runs == 12
    assert loaded.runtime.keep_runs == 2


def test_workspace_placeholder_shows_the_platform_default(app, tmp_path, monkeypatch):
    default = tmp_path / "default-workspace"
    monkeypatch.setenv("FRAME2X_WORKSPACE", str(default))
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), Settings(), tmp_path / "custom"
    )

    assert dialog.workspace_edit.placeholderText() == str(default.resolve())
    assert dialog.workspace_edit.placeholderText() != str(tmp_path / "custom")


def test_tools_page_uses_concise_placeholders(app, tmp_path):
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), Settings(), tmp_path
    )

    assert dialog.tool_root_edit.placeholderText() == "自动搜索 tools/"
    tooltip = dialog.tool_root_edit.toolTip()
    assert "相对路径" not in tooltip
    assert str((app_root() / "tools").resolve()) in tooltip
    assert str((user_data_root() / "tools").resolve()) in tooltip
    for edit in dialog.tool_edits.values():
        assert edit.placeholderText() == "自动查找"
        assert edit.toolTip() == ""
    for edit in dialog.model_edits.values():
        assert edit.placeholderText() == "自动查找"
        assert edit.toolTip() == ""


def test_tool_status_reports_detection_and_invalid_paths(app, tmp_path):
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), Settings(), tmp_path
    )
    assert dialog.tool_items["ffmpeg"].text(1) in {"正常", "缺少"}

    dialog.ffmpeg_edit.setText(str(tmp_path / "missing-ffmpeg"))
    assert dialog.tool_items["ffmpeg"].text(1) == "需检查"
    assert "设置文件中指定的路径不存在" in dialog.status_label.text()

    dialog.ffmpeg_edit.clear()
    assert dialog.tool_items["ffmpeg"].text(1) in {"正常", "缺少"}


def test_tools_page_lists_tools_by_group_and_shows_detail(app, tmp_path):
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), Settings(), tmp_path
    )

    assert dialog.tool_stack.count() == len(dialog.tool_edits) == 12
    assert [
        dialog.tool_tree.topLevelItem(index).text(0)
        for index in range(dialog.tool_tree.topLevelItemCount())
    ] == ["基础", "超分", "插帧"]

    dialog._select_tool("realesrgan")

    assert dialog.tool_stack.currentWidget() is dialog.tool_pages["realesrgan"]
    assert dialog.model_edits["realesrgan"].placeholderText() == "自动查找"


def test_anime4kcpp_has_executable_path_but_no_model_directory(app, tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    dialog = SettingsDialog(store, Settings(), tmp_path)

    assert "anime4kcpp" in dialog.tool_edits
    assert "anime4kcpp" not in dialog.model_edits
    dialog.tool_edits["anime4kcpp"].setText("bin/ac_cli")

    assert dialog.collect().tools.anime4kcpp == "bin/ac_cli"
    dialog._save()
    assert store.load().tools.anime4kcpp == "bin/ac_cli"


def test_dialog_saves_model_dirs_for_each_ncnn_tool(app, tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    dialog = SettingsDialog(store, Settings(), tmp_path)
    for key, edit in dialog.model_edits.items():
        edit.setText(str(tmp_path / "models" / key))

    dialog._save()

    loaded = store.load()
    assert loaded.models.rife == str(tmp_path / "models" / "rife")
    assert loaded.models.realesrgan == str(tmp_path / "models" / "realesrgan")
    assert loaded.models.waifu2x == str(tmp_path / "models" / "waifu2x")
    assert loaded.models.ifrnet == str(tmp_path / "models" / "ifrnet")


def test_tool_filter_limits_visible_tools(app, tmp_path):
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), Settings(), tmp_path
    )

    dialog.tool_filter_edit.setText("waifu")

    assert not dialog.tool_items["waifu2x"].isHidden()
    assert dialog.tool_items["ffmpeg"].isHidden()
    assert dialog.tool_tree.currentItem() is dialog.tool_items["waifu2x"]


def test_tool_status_uses_in_memory_tool_root(app, tmp_path):
    root = tmp_path / "tools"
    bundle = root / "rife-ncnn-vulkan-test"
    bundle.mkdir(parents=True)
    (bundle / "rife-ncnn-vulkan").write_text("", encoding="utf-8")
    model = bundle / "rife-v4.6"
    model.mkdir()
    (model / "model.param").write_text("", encoding="utf-8")
    original = Settings(tool_root=str(root))

    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), original, tmp_path
    )
    dialog._select_tool("rife")

    assert dialog.tool_items["rife"].text(1) == "正常"
    status = dialog.tool_status_labels["rife"].text()
    assert str(bundle / "rife-ncnn-vulkan") in status
    assert "自动发现" in status
    assert "模型目录：1 个" in status
    assert "\n" in status
    assert dialog.tool_items["rife"].toolTip(1) == ""


def test_hardware_probe_panel_shows_cache_and_can_reprobe(app, tmp_path, monkeypatch):
    fake_ffmpeg = tmp_path / "ffmpeg"
    fake_ffmpeg.write_text("", encoding="utf-8")
    original = Settings(tools=ToolSettings(ffmpeg=str(fake_ffmpeg)))
    monkeypatch.setattr(
        tools, "_listed_codecs", lambda *_: {"h264_nvenc", "libx264", "aac"}
    )
    monkeypatch.setattr(
        tools,
        "_probe_encoder",
        lambda _ffmpeg, encoder, pixel_format, _args: (
            encoder == "h264_nvenc" and pixel_format == "yuv420p"
        ),
    )
    tools.probe_hardware_capabilities_for(original, tmp_path)

    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), original, tmp_path
    )
    dialog._select_tool("ffmpeg")

    status = dialog.hardware_status_label.text()
    assert "已缓存" in status
    assert "软件视频编码器：libx264" in status
    assert "音频编码器：aac" in status
    assert "h264_nvenc: yuv420p" in status
    assert dialog.hardware_probe_button.isEnabled()

    dialog.hardware_probe_button.click()
    deadline = time.monotonic() + 2.0
    while dialog._probe_runner.running(ProbeKind.FFMPEG) and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()

    assert not dialog._probe_runner.running(ProbeKind.FFMPEG)
    status = dialog.hardware_status_label.text()
    assert "已探测" in status
    assert "软件视频编码器：libx264" in status
    assert "音频编码器：aac" in status
    assert "h264_nvenc: yuv420p" in status


def test_hardware_probe_panel_reports_encoder_list_failure(
    app, tmp_path, monkeypatch
):
    fake_ffmpeg = tmp_path / "ffmpeg"
    fake_ffmpeg.write_text("", encoding="utf-8")
    original = Settings(tools=ToolSettings(ffmpeg=str(fake_ffmpeg)))
    monkeypatch.setattr(
        tools,
        "binary_path",
        lambda key: fake_ffmpeg if key == "ffmpeg" else None,
    )
    monkeypatch.setattr(tools, "_listed_codecs", lambda *_args: None)
    tools.probe_hardware_capabilities(force=True)

    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), original, tmp_path
    )
    dialog._select_tool("ffmpeg")
    status = dialog.hardware_status_label.text()
    assert "未能读取 FFmpeg 编码器列表" in status
    assert "保留已知软件编码器选项" in status


def test_anime4kcpp_probe_panel_shows_cache_and_can_reprobe(
    app, tmp_path, monkeypatch
):
    fake_binary = tmp_path / "ac_cli"
    fake_binary.write_bytes(b"binary")
    original = Settings(tools=ToolSettings(anime4kcpp=str(fake_binary)))
    calls = []

    def fake_run(command, **_kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout=ANIME4KCPP_PROBE_OUTPUT, stderr="")

    monkeypatch.setattr(anime4kcpp.subprocess, "run", fake_run)
    anime4kcpp.clear_capabilities_cache()
    anime4kcpp.probe_capabilities_for(original, tmp_path)
    assert len(calls) == 1

    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), original, tmp_path
    )
    dialog._select_tool("anime4kcpp")

    status = dialog.anime4kcpp_status_label.text()
    assert "已缓存" in status
    assert "版本：" in status
    assert "CPU, OpenCL, CUDA" in status
    assert "RTX 5080" in status
    assert "内置模型：2 个" in status
    assert dialog.anime4kcpp_probe_button.isEnabled()

    dialog.anime4kcpp_probe_button.click()
    deadline = time.monotonic() + 2.0
    while dialog._probe_runner.running(ProbeKind.ANIME4KCPP) and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()

    assert not dialog._probe_runner.running(ProbeKind.ANIME4KCPP)
    assert len(calls) == 2
    status = dialog.anime4kcpp_status_label.text()
    assert "已探测" in status
    assert "CPU, OpenCL, CUDA" in status


def test_vulkan_probe_panel_is_shared_across_ncnn_tools(
    app, tmp_path, monkeypatch
):
    capabilities = vulkan.VulkanCapabilities(
        devices=(
            vulkan.VulkanDevice(0, "GPU A", 2, 0x10DE, 1, 8192),
            vulkan.VulkanDevice(1, "llvmpipe", 4, 0, 2, 0),
        ),
        probed_at=1_700_000_000.0,
        from_cache=True,
    )
    monkeypatch.setattr(vulkan, "capabilities", lambda: capabilities)
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), Settings(), tmp_path
    )
    expected = {
        "realcugan",
        "realesrgan",
        "realsr",
        "srmd",
        "waifu2x",
        "rife",
        "cain",
        "dain",
        "ifrnet",
    }

    assert set(dialog.vulkan_status_labels) == expected
    assert set(dialog.vulkan_probe_buttons) == expected
    dialog._select_tool("rife")
    status = dialog.vulkan_status_labels["rife"].text()
    assert "已缓存" in status
    assert "0: GPU A (独显, 8192 MB)" in status
    assert "1: llvmpipe (软件渲染)" in status
    assert "软件渲染设备不会出现在节点的设备选项中。" in status
    assert all(
        label.text() == status for label in dialog.vulkan_status_labels.values()
    )


def test_vulkan_probe_panel_can_reprobe_from_any_ncnn_page(
    app, tmp_path, monkeypatch
):
    calls: list[bool] = []
    capabilities = vulkan.VulkanCapabilities(
        devices=(vulkan.VulkanDevice(0, "GPU A", 2, 0x10DE, 1, 8192),),
        probed_at=1_700_000_000.0,
    )
    monkeypatch.setattr(vulkan, "capabilities", lambda: None)
    monkeypatch.setattr(
        vulkan,
        "probe_capabilities",
        lambda *, force=False: calls.append(force) or capabilities,
    )
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), Settings(), tmp_path
    )
    dialog._select_tool("rife")
    assert "尚未探测" in dialog.vulkan_status_labels["rife"].text()

    dialog.vulkan_probe_buttons["rife"].click()
    deadline = time.monotonic() + 2.0
    while dialog._probe_runner.running(ProbeKind.VULKAN) and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()

    assert calls == [True]
    assert ProbeKind.VULKAN in dialog.probed_kinds
    assert not dialog._probe_runner.running(ProbeKind.VULKAN)
    status = dialog.vulkan_status_labels["rife"].text()
    assert "已探测" in status
    assert "0: GPU A (独显, 8192 MB)" in status
    assert all(
        label.text() == status for label in dialog.vulkan_status_labels.values()
    )


def test_vulkan_probe_panel_reports_disabled_and_failed_states(
    app, tmp_path, monkeypatch
):
    state = {"value": vulkan.VulkanCapabilities(disabled=True)}
    monkeypatch.setattr(vulkan, "capabilities", lambda: state["value"])
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), Settings(), tmp_path
    )
    dialog._select_tool("rife")
    assert dialog.vulkan_status_labels["rife"].text() == "Vulkan 探测已被禁用"
    assert all(
        not button.isEnabled() for button in dialog.vulkan_probe_buttons.values()
    )

    state["value"] = vulkan.VulkanCapabilities(
        probed_at=1_700_000_000.0,
        from_cache=True,
    )
    dialog._refresh_vulkan_status()
    status = dialog.vulkan_status_labels["rife"].text()
    assert "已缓存" in status
    assert "未检测到 Vulkan 设备" in status
    assert all(
        button.isEnabled() for button in dialog.vulkan_probe_buttons.values()
    )

    state["value"] = vulkan.VulkanCapabilities(error="probe timed out")
    dialog._refresh_vulkan_status()
    assert (
        dialog.vulkan_status_labels["rife"].text()
        == "探测失败：probe timed out"
    )
    assert all(
        button.isEnabled() for button in dialog.vulkan_probe_buttons.values()
    )


def test_runtime_defaults_show_as_placeholders(app, tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    dialog = SettingsDialog(store, Settings(), tmp_path)

    assert dialog.cpu_spin.value() == DEFAULT_CPU_WORKERS
    assert dialog.cpu_spin.lineEdit().text() == ""
    assert dialog.cpu_spin.lineEdit().placeholderText() == "默认 3"
    assert dialog.cache_spin.value() == DEFAULT_CACHE_LIMIT_BYTES // (1024**2)
    assert dialog.cache_spin.lineEdit().text() == ""
    assert dialog.cache_spin.lineEdit().placeholderText() == "默认 8192（0 不淘汰）"
    assert dialog.history_spin.value() == DEFAULT_MAX_RUNS
    assert dialog.history_spin.lineEdit().text() == ""
    assert (
        dialog.history_spin.lineEdit().placeholderText()
        == "默认 100（0 保留全部）"
    )
    assert dialog.keep_spin.value() == DEFAULT_KEEP_RUNS
    assert dialog.keep_spin.lineEdit().text() == ""
    assert dialog.keep_spin.lineEdit().placeholderText() == "默认 1（0 不保留）"

    dialog.cpu_spin.setValue(8)
    assert dialog.cpu_spin.lineEdit().text() == "8"
    dialog.cpu_spin.lineEdit().clear()
    assert dialog.cpu_spin.value() == DEFAULT_CPU_WORKERS
    assert dialog.cpu_spin.lineEdit().text() == ""

    dialog._save()
    loaded = store.load()
    assert loaded.runtime.cpu_workers == DEFAULT_CPU_WORKERS
    assert loaded.runtime.cache_max_bytes == DEFAULT_CACHE_LIMIT_BYTES

    dialog.cache_spin.setValue(0)
    assert dialog.cache_spin.lineEdit().text() == "0"
    assert dialog.cache_spin.value() == 0

    dialog.history_spin.setValue(0)
    assert dialog.history_spin.lineEdit().text() == "0"
    assert dialog.history_spin.value() == 0

    dialog.keep_spin.setValue(0)
    assert dialog.keep_spin.lineEdit().text() == "0"
    assert dialog.keep_spin.value() == 0


def test_general_note_only_appears_after_a_change(app, tmp_path, monkeypatch):
    monkeypatch.setenv("FRAME2X_WORKSPACE", str(tmp_path / "default"))
    original = Settings(
        workspace=str(tmp_path / "workspace"), ui=UiSettings(language="en_US")
    )
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), original, tmp_path
    )

    assert dialog.workspace_note.isHidden()

    dialog.workspace_edit.setText(str(tmp_path / "other"))
    assert not dialog.workspace_note.isHidden()
    assert dialog.workspace_note.text()

    dialog.workspace_edit.setText(str(tmp_path / "workspace"))
    assert dialog.workspace_note.isHidden()

    dialog.workspace_edit.clear()
    assert not dialog.workspace_note.isHidden()


def test_dialog_buttons_are_ok_cancel_apply(app, tmp_path):
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), Settings(), tmp_path
    )

    assert dialog.ok_button.text() == "确定"
    assert dialog.cancel_button.text() == "取消"
    assert dialog.apply_button.text() == "应用"


def test_dialog_preserves_extra_ncnn_tool_paths(app, tmp_path):
    original = Settings(
        tools=ToolSettings(
            realesrgan="bin/realesrgan",
            ifrnet="bin/ifrnet",
        )
    )
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), original, tmp_path
    )

    collected = dialog.collect()

    assert collected.tools.realesrgan == "bin/realesrgan"
    assert collected.tools.ifrnet == "bin/ifrnet"


def test_apply_saves_without_closing_and_updates_the_baseline(app, tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    original = Settings(
        workspace=str(tmp_path / "old"), ui=UiSettings(language="en_US")
    )
    dialog = SettingsDialog(store, original, tmp_path)

    dialog.workspace_edit.setText(str(tmp_path / "new"))
    assert not dialog.workspace_note.isHidden()

    dialog.apply_button.click()

    assert dialog.saved
    assert store.load().workspace == str(tmp_path / "new")
    assert dialog.settings.workspace == str(tmp_path / "new")
    # The running app still uses the old workspace, so the restart note stays.
    assert not dialog.workspace_note.isHidden()

    dialog.reject()
    assert dialog.saved
    assert store.load().workspace == str(tmp_path / "new")


def test_dialog_saves_language(app, tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("FRAME2X_SETTINGS", str(settings_path))
    store = SettingsStore(settings_path)
    dialog = SettingsDialog(store, Settings(), tmp_path)

    index = dialog.language_combo.findData("en_US")
    assert index >= 0
    dialog.language_combo.setCurrentIndex(index)
    dialog._save()

    assert store.load().ui.language == "en_US"
    assert language_controller(app).current_locale == "en_US"
    assert dialog.windowTitle() == "Settings"


def test_dialog_preserves_ui_and_performance(app, tmp_path):
    original = Settings(
        ui=UiSettings(language="en_US", theme="light", snap_to_nodes=False),
        performance=PerformanceSettings(realcugan_tile=128),
    )
    dialog = SettingsDialog(
        SettingsStore(tmp_path / "settings.json"), original, tmp_path
    )

    collected = dialog.collect()

    assert collected.ui == original.ui
    assert collected.performance == original.performance


def test_main_window_uses_settings_workspace(app, tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    workspace = tmp_path / "custom-workspace"
    monkeypatch.setenv("FRAME2X_SETTINGS", str(settings_path))
    SettingsStore(settings_path).save(Settings(workspace=str(workspace)))
    tools.clear_tool_cache()

    from frame2x.gui.main_window import MainWindow

    window = MainWindow()
    try:
        assert window.workspace == workspace.resolve()
        assert (workspace / "runs").is_dir()
        assert window.action_settings.text() == "设置…"
        assert window.action_settings.shortcut().toString().lower() == "ctrl+,"
    finally:
        window._dirty = False
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
        QCoreApplication.processEvents()
        tools.clear_tool_cache()
