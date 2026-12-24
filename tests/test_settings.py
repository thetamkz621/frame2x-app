"""User settings storage, defaults and validation."""

from __future__ import annotations

import json
import os

import pytest

from frame2x.core.settings import (
    DEFAULT_CACHE_LIMIT_BYTES,
    DEFAULT_CPU_WORKERS,
    DEFAULT_KEEP_RUNS,
    DEFAULT_LANGUAGE,
    DEFAULT_MAX_RUNS,
    DEFAULT_SNAP_TO_NODES,
    DEFAULT_THEME,
    SETTINGS_FORMAT,
    SETTINGS_VERSION,
    ModelSettings,
    PerformanceSettings,
    RuntimeSettings,
    Settings,
    SettingsError,
    SettingsStore,
    ToolSettings,
    UiSettings,
    workspace_path,
)
from frame2x.paths import settings_path


def test_runtime_defaults_are_shared():
    from frame2x.core import artifacts, cache, history

    assert cache.DEFAULT_CACHE_LIMIT_BYTES == DEFAULT_CACHE_LIMIT_BYTES
    assert history.DEFAULT_MAX_RUNS == DEFAULT_MAX_RUNS
    assert artifacts.DEFAULT_KEEP_RUNS == DEFAULT_KEEP_RUNS


def test_workspace_path_resolution(tmp_path):
    assert workspace_path(Settings()) is None
    assert workspace_path(Settings(workspace=str(tmp_path / "ws"))) == (tmp_path / "ws").resolve()
    assert workspace_path(Settings(workspace="ws"), tmp_path) == (tmp_path / "ws").resolve()


def test_runtime_limits_read_settings(tmp_path, monkeypatch):
    store = SettingsStore(tmp_path / "settings.json")
    store.save(
        Settings(
            runtime=RuntimeSettings(
                cache_max_bytes=12345,
                history_max_runs=7,
                keep_runs=2,
            )
        )
    )
    monkeypatch.setenv("FRAME2X_SETTINGS", str(store.path))
    for key in (
        "FRAME2X_CACHE_MAX_BYTES",
        "FRAME2X_HISTORY_MAX_RUNS",
        "FRAME2X_KEEP_RUNS",
    ):
        monkeypatch.delenv(key, raising=False)

    from frame2x.core import artifacts, cache, history

    assert cache.cache_limit_bytes() == 12345
    assert history.history_max_runs() == 7
    assert artifacts.keep_runs() == 2


def test_missing_file_returns_defaults(tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    settings = store.load()

    assert settings == Settings()
    assert settings.workspace is None
    assert settings.tool_root == ""
    assert settings.tools == ToolSettings()
    assert settings.runtime.cpu_workers == DEFAULT_CPU_WORKERS
    assert settings.runtime.cache_max_bytes == DEFAULT_CACHE_LIMIT_BYTES
    assert settings.runtime.history_max_runs == DEFAULT_MAX_RUNS
    assert settings.ui.language == DEFAULT_LANGUAGE == "system"
    assert settings.ui.theme == DEFAULT_THEME
    assert settings.ui.snap_to_nodes is DEFAULT_SNAP_TO_NODES


def test_round_trip_and_atomic_save(tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    settings = Settings(
        workspace="~/media",
        tool_root="/opt/frame2x-tools",
        tools=ToolSettings(
            ffmpeg="/usr/bin/ffmpeg",
            ffprobe="/usr/bin/ffprobe",
            rife="/opt/rife/rife-ncnn-vulkan",
            realcugan="/opt/cugan/realcugan-ncnn-vulkan",
            anime4kcpp="/opt/anime4kcpp/ac_cli",
            realesrgan="/opt/esrgan/realesrgan-ncnn-vulkan",
            realsr="/opt/realsr/realsr-ncnn-vulkan",
            srmd="/opt/srmd/srmd-ncnn-vulkan",
            waifu2x="/opt/waifu2x/waifu2x-ncnn-vulkan",
            cain="/opt/cain/cain-ncnn-vulkan",
            dain="/opt/dain/dain-ncnn-vulkan",
            ifrnet="/opt/ifrnet/ifrnet-ncnn-vulkan",
        ),
        models=ModelSettings(
            rife="/opt/rife/rife-v4.6",
            realcugan="/opt/cugan/models-se",
            realesrgan="/opt/esrgan/models",
            realsr="/opt/realsr/models-DF2K",
            srmd="/opt/srmd/models-srmd",
            waifu2x="/opt/waifu2x/models-cunet",
            cain="/opt/cain/cain",
            dain="/opt/dain/best",
            ifrnet="/opt/ifrnet/IFRNet_Vimeo90K",
        ),
        runtime=RuntimeSettings(
            cpu_workers=6,
            cache_max_bytes=12345,
            history_max_runs=7,
            keep_runs=2,
        ),
        ui=UiSettings(language="en_US", theme="light", snap_to_nodes=False),
        performance=PerformanceSettings(realcugan_tile=128),
    )

    path = store.save(settings)
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["format"] == SETTINGS_FORMAT
    assert payload["version"] == SETTINGS_VERSION
    assert payload["tools"]["rife"] == "/opt/rife/rife-ncnn-vulkan"
    assert payload["tools"]["anime4kcpp"] == "/opt/anime4kcpp/ac_cli"
    assert payload["tools"]["realesrgan"] == "/opt/esrgan/realesrgan-ncnn-vulkan"
    assert payload["tools"]["ifrnet"] == "/opt/ifrnet/ifrnet-ncnn-vulkan"
    assert payload["models"]["realesrgan"] == "/opt/esrgan/models"
    assert payload["models"]["ifrnet"] == "/opt/ifrnet/IFRNet_Vimeo90K"
    assert payload["ui"]["snap_to_nodes"] is False
    assert store.load() == settings
    assert [item.name for item in tmp_path.iterdir()] == ["settings.json"]


def test_partial_payload_fills_defaults(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "format": SETTINGS_FORMAT,
                "version": SETTINGS_VERSION,
                "runtime": {"cpu_workers": 8},
                "tools": {"rife": "/opt/rife"},
                "models": {"rife": "/opt/rife/model"},
                "ui": {"theme": "blue", "snap_to_nodes": "false"},
                "unknown": {"keep": True},
            }
        ),
        encoding="utf-8",
    )

    settings = SettingsStore(path).load()

    assert settings.runtime.cpu_workers == 8
    assert settings.runtime.cache_max_bytes == DEFAULT_CACHE_LIMIT_BYTES
    assert settings.tools.rife == "/opt/rife"
    assert settings.models.rife == "/opt/rife/model"
    assert settings.ui.theme == DEFAULT_THEME
    assert settings.ui.snap_to_nodes is DEFAULT_SNAP_TO_NODES
    assert settings.workspace is None


def test_invalid_values_fall_back_to_defaults(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "format": SETTINGS_FORMAT,
                "version": SETTINGS_VERSION,
                "workspace": "   ",
                "runtime": {
                    "cpu_workers": 0,
                    "cache_max_bytes": -1,
                    "history_max_runs": -1,
                    "keep_runs": -1,
                },
                "ui": {"language": "  ", "theme": "blue"},
                "performance": {"realcugan_tile": -1},
            }
        ),
        encoding="utf-8",
    )

    settings = SettingsStore(path).load()

    assert settings.workspace is None
    assert settings.runtime.cpu_workers == DEFAULT_CPU_WORKERS
    assert settings.runtime.cache_max_bytes == DEFAULT_CACHE_LIMIT_BYTES
    assert settings.runtime.history_max_runs == DEFAULT_MAX_RUNS
    assert settings.runtime.keep_runs == 1
    assert settings.ui.language == "system"
    assert settings.ui.theme == DEFAULT_THEME
    assert settings.performance.realcugan_tile == 0


def test_invalid_json_raises(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{", encoding="utf-8")

    with pytest.raises(SettingsError, match="无法读取设置文件"):
        SettingsStore(path).load()


def test_invalid_format_raises(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"format": "other", "version": 1}), encoding="utf-8")

    with pytest.raises(SettingsError, match="格式标识"):
        SettingsStore(path).load()


@pytest.mark.parametrize("version", [0, 2, "new"])
def test_unsupported_version_raises(tmp_path, version):
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"format": SETTINGS_FORMAT, "version": version}), encoding="utf-8"
    )

    with pytest.raises(SettingsError, match="版本"):
        SettingsStore(path).load()


def test_missing_version_defaults_to_current(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"format": SETTINGS_FORMAT}), encoding="utf-8")

    assert SettingsStore(path).load() == Settings()


def test_settings_path_environment_override(tmp_path, monkeypatch):
    custom = tmp_path / "custom.json"
    monkeypatch.setenv("FRAME2X_SETTINGS", str(custom))

    assert settings_path() == custom
    assert SettingsStore().path == custom.resolve()


@pytest.mark.skipif(os.name == "nt", reason="XDG_DATA_HOME is POSIX-specific")
def test_settings_path_uses_data_root(tmp_path, monkeypatch):
    monkeypatch.delenv("FRAME2X_SETTINGS", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))

    assert settings_path() == tmp_path / "frame2x-app" / "settings.json"


def test_save_creates_parent_directory(tmp_path):
    path = tmp_path / "nested" / "settings.json"
    stored = SettingsStore(path).save(Settings())

    assert stored == path.resolve()
    assert path.is_file()
