"""External tool discovery from environment, settings and portable roots."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from frame2x import cli, tools
from frame2x.core.settings import ModelSettings, Settings, SettingsStore, ToolSettings


@pytest.fixture(autouse=True)
def isolated_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("FRAME2X_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.delenv("FRAME2X_TOOLS", raising=False)
    for key in tools._ENV_VARS:
        monkeypatch.delenv(tools._ENV_VARS[key], raising=False)
    app_root = tmp_path / "app"
    user_root = tmp_path / "user"
    app_root.mkdir()
    user_root.mkdir()
    monkeypatch.setattr(tools, "APP_ROOT", app_root)
    monkeypatch.setattr(tools, "user_data_root", lambda: user_root)
    monkeypatch.chdir(tmp_path)
    tools.clear_tool_cache()
    yield
    tools.clear_tool_cache()


def save_settings(tmp_path, **kwargs):
    SettingsStore(tmp_path / "settings.json").save(Settings(**kwargs))


def make_binary(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def make_model(root: Path, name: str) -> Path:
    model = root / name
    model.mkdir(parents=True, exist_ok=True)
    (model / "model.param").write_text("", encoding="utf-8")
    return model


def make_extra_ncnn_tools(root: Path) -> None:
    bundles = {
        "realesrgan": ("realesrgan-ncnn-vulkan", "models"),
        "realsr": ("realsr-ncnn-vulkan", "models-DF2K_JPEG"),
        "srmd": ("srmd-ncnn-vulkan", "models-srmd"),
        "waifu2x": ("waifu2x-ncnn-vulkan", "models-cunet"),
        "cain": ("cain-ncnn-vulkan", "cain"),
        "dain": ("dain-ncnn-vulkan", "best"),
        "ifrnet": ("ifrnet-ncnn-vulkan", "IFRNet_Vimeo90K"),
    }
    for key, (binary_name, model_name) in bundles.items():
        bundle = root / f"{key}-bundle"
        make_binary(bundle / binary_name)
        make_model(bundle, model_name)


def make_anime4kcpp_tool(root: Path) -> Path:
    bundle = root / "Anime4KCPP-CLI-v3.2.0-x64-MSVC"
    return make_binary(bundle / "ac_cli")


def test_env_path_wins_over_settings(tmp_path, monkeypatch):
    env_binary = make_binary(tmp_path / "env" / "ffmpeg")
    settings_binary = make_binary(tmp_path / "settings" / "ffmpeg")
    save_settings(tmp_path, tools=ToolSettings(ffmpeg=str(settings_binary)))
    monkeypatch.setenv("FRAME2X_FFMPEG", str(env_binary))

    assert tools.binary_path("ffmpeg") == env_binary.resolve()
    status = tools.check_environment(refresh=True).status("ffmpeg")
    assert status is not None
    assert status.ok
    assert status.source == "env"


def test_settings_path_wins_over_tool_root(tmp_path):
    root = tmp_path / "tools"
    make_binary(root / "ffmpeg-7" / "bin" / "ffmpeg")
    explicit = make_binary(tmp_path / "custom" / "ffmpeg")
    save_settings(
        tmp_path,
        tool_root=str(root),
        tools=ToolSettings(ffmpeg=str(explicit)),
    )

    assert tools.binary_path("ffmpeg") == explicit.resolve()


def test_tool_root_finds_bundle(tmp_path):
    root = tmp_path / "tools"
    ffmpeg = make_binary(root / "ffmpeg-7" / "bin" / "ffmpeg")
    rife = make_binary(root / "rife-ncnn-vulkan-20221029" / "rife-ncnn-vulkan")
    save_settings(tmp_path, tool_root=str(root))

    assert tools.binary_path("ffmpeg") == ffmpeg.resolve()
    assert tools.binary_path("rife") == rife.resolve()


def test_user_data_tools_root_is_searched(tmp_path):
    binary = make_binary(tmp_path / "user" / "tools" / "ffmpeg-7" / "bin" / "ffmpeg")

    assert tools.binary_path("ffmpeg") == binary.resolve()


def test_which_candidates_deduplicates_executable_names():
    assert tools._which_candidates(
        ("ac_cli.exe", "ac_cli", "anime4kcpp.exe", "anime4kcpp"),
        windows=True,
    ) == ("ac_cli", "anime4kcpp")
    assert tools._which_candidates(
        ("ac_cli", "ac_cli", "anime4kcpp", "anime4kcpp"),
        windows=False,
    ) == ("ac_cli", "anime4kcpp")


def test_path_lookup_cache_reuses_misses_and_clears(monkeypatch):
    calls: list[str] = []

    def fake_which(name):
        calls.append(name)

    monkeypatch.setattr(tools.shutil, "which", fake_which)

    assert tools._find_binary(("ffmpeg",), ("ffmpeg", "ffmpeg")) == (
        None,
        "missing",
    )
    assert calls == ["ffmpeg"]
    assert tools._find_binary(("ffmpeg",), ("ffmpeg",)) == (None, "missing")
    assert calls == ["ffmpeg"]

    tools.clear_tool_cache()
    assert tools._find_binary(("ffmpeg",), ("ffmpeg",)) == (None, "missing")
    assert calls == ["ffmpeg", "ffmpeg"]


def test_inspect_tool_resolves_model_binary_once(tmp_path, monkeypatch):
    rife = make_binary(tmp_path / "rife" / "rife-ncnn-vulkan")
    make_model(rife.parent, "rife-v4.6")
    settings = Settings(tools=ToolSettings(rife=str(rife)))
    calls: list[str] = []
    original = tools._resolve_binary

    def counted(key, settings=None, base=None):
        calls.append(key)
        return original(key, settings, base)

    monkeypatch.setattr(tools, "_resolve_binary", counted)

    status = tools.inspect_tool("rife", settings, tmp_path)

    assert status.ok
    assert calls.count("rife") == 1
    assert [path.name for path in status.models] == ["rife-v4.6"]


def test_model_dirs_reuses_global_binary_cache(monkeypatch):
    calls: list[str] = []

    def fake_find(prefixes, _names, settings=None, base=None):
        calls.append(prefixes[0])
        return None, "missing"

    monkeypatch.setattr(tools, "_find_binary", fake_find)
    monkeypatch.setattr(tools, "_search_roots", lambda *_args, **_kwargs: [])

    assert tools.rife_models() == []
    assert tools.rife_models() == []
    assert calls == ["rife"]


def test_explicit_missing_setting_blocks_fallback(tmp_path):
    root = tmp_path / "tools"
    make_binary(root / "ffmpeg-7" / "bin" / "ffmpeg")
    save_settings(
        tmp_path,
        tool_root=str(root),
        tools=ToolSettings(ffmpeg="missing/ffmpeg"),
    )

    assert tools.binary_path("ffmpeg") is None
    status = tools.check_environment(refresh=True).status("ffmpeg")
    assert status is not None
    assert not status.ok
    assert status.source == "settings"


def test_explicit_missing_env_blocks_fallback(tmp_path, monkeypatch):
    root = tmp_path / "tools"
    make_binary(root / "ffmpeg-7" / "bin" / "ffmpeg")
    save_settings(tmp_path, tool_root=str(root))
    monkeypatch.setenv("FRAME2X_FFMPEG", str(tmp_path / "missing" / "ffmpeg"))

    assert tools.binary_path("ffmpeg") is None
    status = tools.check_environment(refresh=True).status("ffmpeg")
    assert status is not None
    assert not status.ok
    assert status.source == "env"


def test_explicit_model_dir(tmp_path):
    model = make_model(tmp_path / "models", "rife-v4.6")
    save_settings(tmp_path, models=ModelSettings(rife=str(model)))

    models = tools.rife_models()
    assert [(label, path.name) for label, path in models] == [("rife-v4.6", "rife-v4.6")]
    assert tools.default_rife_model() == str(model)


def test_explicit_model_root_scans_children(tmp_path):
    root = tmp_path / "models"
    model = make_model(root, "rife-v4.6")
    save_settings(tmp_path, models=ModelSettings(rife=str(root)))

    assert [path for _label, path in tools.rife_models()] == [model]


def test_explicit_model_dir_is_scoped_to_each_tool(tmp_path):
    model = make_model(tmp_path / "realesrgan-models", "models")
    save_settings(tmp_path, models=ModelSettings(realesrgan=str(model)))

    assert [path for _label, path in tools.realesrgan_models()] == [model]
    assert tools.waifu2x_models() == []


def test_model_choices_follow_settings(tmp_path):
    from frame2x.core.registry import REGISTRY

    model = make_model(tmp_path / "models", "rife-v4.6")
    save_settings(tmp_path, models=ModelSettings(rife=str(model)))
    tools.clear_tool_cache()

    definition = REGISTRY.get("rife")
    assert definition is not None
    param = definition.param("model")
    assert param is not None
    assert [value for _label, value in param.resolved_choices()] == [str(model)]


def test_models_found_next_to_tool_bundle(tmp_path):
    root = tmp_path / "tools"
    bundle = root / "rife-ncnn-vulkan-20221029"
    make_binary(bundle / "rife-ncnn-vulkan")
    model = make_model(bundle, "rife-v4.6")
    save_settings(tmp_path, tool_root=str(root))

    assert tools.binary_path("rife") == (bundle / "rife-ncnn-vulkan").resolve()
    assert [path for _label, path in tools.rife_models()] == [model]


def test_settings_relative_paths_resolve_against_settings_file(tmp_path):
    binary = make_binary(tmp_path / "bin" / "ffmpeg")
    save_settings(tmp_path, tools=ToolSettings(ffmpeg="bin/ffmpeg"))

    assert tools.binary_path("ffmpeg") == binary.resolve()


def test_check_environment_reports_all_tools(tmp_path):
    root = tmp_path / "tools"
    ffmpeg = root / "ffmpeg-7" / "bin"
    make_binary(ffmpeg / "ffmpeg")
    make_binary(ffmpeg / "ffprobe")
    rife_bundle = root / "rife-ncnn-vulkan-20221029"
    make_binary(rife_bundle / "rife-ncnn-vulkan")
    make_model(rife_bundle, "rife-v4.6")
    cugan_bundle = root / "realcugan-ncnn-vulkan-20220728"
    make_binary(cugan_bundle / "realcugan-ncnn-vulkan")
    make_model(cugan_bundle, "models-se")
    make_extra_ncnn_tools(root)
    make_anime4kcpp_tool(root)
    save_settings(tmp_path, tool_root=str(root))

    report = tools.check_environment(refresh=True)

    assert report.ok
    assert not report.settings_error
    assert {status.key for status in report.tools} == {
        "ffmpeg",
        "ffprobe",
        "rife",
        "realcugan",
        "anime4kcpp",
        "realesrgan",
        "realsr",
        "srmd",
        "waifu2x",
        "cain",
        "dain",
        "ifrnet",
    }
    assert report.status("rife").models
    assert report.status("realcugan").models


def test_check_environment_reports_missing_models(tmp_path):
    rife = make_binary(tmp_path / "rife" / "rife-ncnn-vulkan")
    save_settings(
        tmp_path,
        tools=ToolSettings(rife=str(rife)),
        models=ModelSettings(rife=str(tmp_path / "missing-models")),
    )

    report = tools.check_environment(refresh=True)
    status = report.status("rife")

    assert status is not None
    assert not status.ok
    assert "模型" in status.error


def test_settings_error_is_reported(tmp_path):
    (tmp_path / "settings.json").write_text("{", encoding="utf-8")

    report = tools.check_environment(refresh=True)

    assert report.settings_error
    assert not report.ok


def test_clear_tool_cache_reloads_settings(tmp_path):
    first = make_binary(tmp_path / "first" / "ffmpeg")
    second = make_binary(tmp_path / "second" / "ffmpeg")
    save_settings(tmp_path, tools=ToolSettings(ffmpeg=str(first)))
    assert tools.binary_path("ffmpeg") == first.resolve()

    SettingsStore(tmp_path / "settings.json").save(
        Settings(tools=ToolSettings(ffmpeg=str(second)))
    )
    tools.clear_tool_cache()
    assert tools.binary_path("ffmpeg") == second.resolve()


def test_cli_check_env_ok(tmp_path):
    root = tmp_path / "tools"
    ffmpeg = root / "ffmpeg-7" / "bin"
    make_binary(ffmpeg / "ffmpeg")
    make_binary(ffmpeg / "ffprobe")
    rife_bundle = root / "rife-ncnn-vulkan-20221029"
    make_binary(rife_bundle / "rife-ncnn-vulkan")
    make_model(rife_bundle, "rife-v4.6")
    cugan_bundle = root / "realcugan-ncnn-vulkan-20220728"
    make_binary(cugan_bundle / "realcugan-ncnn-vulkan")
    make_model(cugan_bundle, "models-se")
    make_extra_ncnn_tools(root)
    make_anime4kcpp_tool(root)
    save_settings(tmp_path, tool_root=str(root))

    assert cli.main(["--check-env"]) == 0


def test_extra_ncnn_binaries_and_models_are_discovered(tmp_path):
    root = tmp_path / "tools"
    make_extra_ncnn_tools(root)
    explicit_ifrnet = make_binary(tmp_path / "bin" / "ifrnet-ncnn-vulkan")
    make_model(tmp_path / "bin", "IFRNet_Vimeo90K")
    save_settings(
        tmp_path,
        tool_root=str(root),
        tools=ToolSettings(ifrnet="bin/ifrnet-ncnn-vulkan"),
    )

    for key in (
        "realesrgan",
        "realsr",
        "srmd",
        "waifu2x",
        "cain",
        "dain",
        "ifrnet",
    ):
        assert tools.binary_path(key) is not None
        assert tools.model_choice_pairs(key)
    assert tools.binary_path("ifrnet") == explicit_ifrnet.resolve()


def test_anime4kcpp_binary_without_model_directory_is_discovered(tmp_path):
    root = tmp_path / "tools"
    binary = make_anime4kcpp_tool(root)
    save_settings(tmp_path, tool_root=str(root))

    report = tools.check_environment(refresh=True)
    status = report.status("anime4kcpp")

    assert tools.binary_path("anime4kcpp") == binary.resolve()
    assert status is not None
    assert status.ok
    assert status.models == ()


def test_anime4kcpp_direct_binary_in_tools_root_is_discovered(tmp_path):
    root = tmp_path / "tools"
    binary = make_binary(root / "ac_cli")
    save_settings(tmp_path, tool_root=str(root))

    assert tools.binary_path("anime4kcpp") == binary.resolve()


def test_realesrgan_model_names_are_derived_from_param_files(tmp_path):
    root = tmp_path / "tools"
    bundle = root / "realesrgan-bundle"
    make_binary(bundle / "realesrgan-ncnn-vulkan")
    models = bundle / "models"
    models.mkdir()
    for name in (
        "realesr-animevideov3-x2.param",
        "realesr-animevideov3-x3.param",
        "realesr-animevideov3-x4.param",
        "realesrgan-x4plus.param",
    ):
        (models / name).write_text("", encoding="utf-8")
    save_settings(tmp_path, tool_root=str(root))

    choices = tools.realesrgan_model_choices()
    parsed = {
        tools.parse_realesrgan_model_selection(value)[1]
        for _label, value in choices
    }

    assert tools.realesrgan_model_names(models) == [
        "realesr-animevideov3",
        "realesrgan-x4plus",
    ]
    assert parsed == {"realesr-animevideov3", "realesrgan-x4plus"}
    assert {label for label, _value in choices} == parsed


def test_cli_check_env_reports_missing(tmp_path):
    assert cli.main(["--check-env"]) == 1


def test_cli_requires_workflow_without_check_env():
    assert cli.main([]) == 2


def test_probe_video_detects_vfr_and_exposes_nominal_rate(tmp_path, monkeypatch):
    payload = {
        "streams": [
            {
                "codec_type": "video",
                "width": 160,
                "height": 90,
                "avg_frame_rate": "55000000/3066667",
                "r_frame_rate": "30/1",
                "duration": "3.0",
                "nb_frames": "55",
                "codec_name": "h264",
            },
            {"codec_type": "audio", "codec_name": "aac"},
        ],
        "format": {"duration": "3.0"},
    }
    monkeypatch.setattr(tools, "require_binary", lambda *args: tmp_path / "ffprobe")
    monkeypatch.setattr(
        tools, "_run_capture", lambda command: json.dumps(payload), raising=False
    )

    info = tools.probe_video(tmp_path / "vfr.mp4")

    assert info["fps"] == pytest.approx(55000000 / 3066667)
    assert info["avg_fps"] == pytest.approx(55000000 / 3066667)
    assert info["nominal_fps"] == 30.0
    assert info["is_vfr"] is True
    assert info["frame_count"] == 55
    assert info["duration"] == 3.0


def test_probe_video_does_not_flag_matching_cfr_rates(tmp_path, monkeypatch):
    payload = {
        "streams": [
            {
                "codec_type": "video",
                "width": 96,
                "height": 64,
                "avg_frame_rate": "30000/1001",
                "r_frame_rate": "30000/1001",
                "duration": "1.0",
                "nb_frames": "30",
            }
        ],
        "format": {"duration": "1.0"},
    }
    monkeypatch.setattr(tools, "require_binary", lambda *args: tmp_path / "ffprobe")
    monkeypatch.setattr(
        tools, "_run_capture", lambda command: json.dumps(payload), raising=False
    )

    info = tools.probe_video(tmp_path / "cfr.mp4")

    assert info["is_vfr"] is False
    assert info["nominal_fps"] == pytest.approx(30000 / 1001)


def test_hardware_capability_probe_filters_failed_encoders(tmp_path, monkeypatch):
    fake_ffmpeg = tmp_path / "ffmpeg"
    fake_ffmpeg.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        tools,
        "binary_path",
        lambda key: fake_ffmpeg if key == "ffmpeg" else None,
    )

    def listed(_ffmpeg, kind):
        if kind == "encoders":
            return {
                "h264_nvenc",
                "hevc_nvenc",
                "av1_nvenc",
                "h264_qsv",
                "h264_amf",
            }
        raise AssertionError("decoder probing should not run")

    def probe_encoder(_ffmpeg, encoder, pixel_format, _quality_args):
        return (
            encoder == "h264_nvenc"
            and pixel_format in {"yuv420p", "p010le", "p210le"}
        ) or (encoder == "av1_nvenc" and pixel_format == "yuv420p")

    monkeypatch.setattr(tools, "_listed_codecs", listed)
    monkeypatch.setattr(tools, "_probe_encoder", probe_encoder)

    capabilities = tools.probe_hardware_capabilities(force=True)

    assert capabilities.encoders == {
        "h264_nvenc": frozenset({"yuv420p", "p010le", "p210le"}),
        "av1_nvenc": frozenset({"yuv420p"}),
    }
    assert tools.hardware_probe_complete()
    assert tools.hardware_encoder_formats("h264_nvenc") == frozenset(
        {"yuv420p", "p010le", "p210le"}
    )


def test_hardware_probe_without_ffmpeg_is_empty(monkeypatch):
    monkeypatch.setattr(tools, "binary_path", lambda _key: None)
    capabilities = tools.probe_hardware_capabilities(force=True)
    assert capabilities.encoders == {}
    assert capabilities.software_video_encoders is None
    assert capabilities.audio_encoders is None


def test_hardware_probe_cache_is_reused_until_ffmpeg_changes(tmp_path, monkeypatch):
    fake_ffmpeg = make_binary(tmp_path / "ffmpeg")
    monkeypatch.setattr(
        tools,
        "binary_path",
        lambda key: fake_ffmpeg if key == "ffmpeg" else None,
    )
    calls: list[str] = []

    def listed(_ffmpeg, kind):
        calls.append(kind)
        return {"h264_nvenc", "libx264", "aac"} if kind == "encoders" else set()

    def probe_encoder(_ffmpeg, encoder, pixel_format, _quality_args):
        return encoder == "h264_nvenc" and pixel_format == "yuv420p"

    monkeypatch.setattr(tools, "_listed_codecs", listed)
    monkeypatch.setattr(tools, "_probe_encoder", probe_encoder)

    first = tools.probe_hardware_capabilities(force=True)
    assert first.encoders == {"h264_nvenc": frozenset({"yuv420p"})}
    assert first.software_video_encoders == frozenset({"libx264"})
    assert first.audio_encoders == frozenset({"aac"})
    assert not first.from_cache
    assert tools.hardware_probe_cache_path().is_file()
    assert calls == ["encoders"]

    tools.clear_tool_cache()
    second = tools.probe_hardware_capabilities()
    assert second.encoders == first.encoders
    assert second.software_video_encoders == frozenset({"libx264"})
    assert second.audio_encoders == frozenset({"aac"})
    assert second.ffmpeg_path == fake_ffmpeg.resolve()
    assert second.from_cache
    assert calls == ["encoders"]

    fake_ffmpeg.write_text("#!/bin/sh\nexit 0\n# changed\n", encoding="utf-8")
    tools.clear_tool_cache()
    third = tools.probe_hardware_capabilities()
    assert third.encoders == first.encoders
    assert not third.from_cache
    assert calls == ["encoders", "encoders"]


def test_hardware_probe_distinguishes_empty_software_encoders_from_failure(
    tmp_path, monkeypatch
):
    fake_ffmpeg = tmp_path / "ffmpeg"
    fake_ffmpeg.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        tools,
        "binary_path",
        lambda key: fake_ffmpeg if key == "ffmpeg" else None,
    )
    monkeypatch.setattr(tools, "_listed_codecs", lambda *_args: set())

    empty = tools.probe_hardware_capabilities(force=True)
    assert empty.software_video_encoders == frozenset()
    assert empty.audio_encoders == frozenset()
    assert tools.hardware_probe_cache_path().is_file()

    monkeypatch.setattr(tools, "_listed_codecs", lambda *_args: None)
    failed = tools.probe_hardware_capabilities(force=True)
    assert failed.software_video_encoders is None
    assert failed.audio_encoders is None

    tools.clear_tool_cache()
    cached = tools.probe_hardware_capabilities()
    assert cached.from_cache
    assert cached.software_video_encoders == frozenset()
    assert cached.audio_encoders == frozenset()


def test_software_encoder_availability_uses_current_snapshot(monkeypatch):
    fake_ffmpeg = Path("/tmp/ffmpeg")
    monkeypatch.setattr(tools, "binary_path", lambda _key: fake_ffmpeg)
    monkeypatch.setattr(
        tools,
        "hardware_capabilities",
        lambda: tools.HardwareCapabilities(
            encoders={},
            ffmpeg_path=fake_ffmpeg,
            software_video_encoders=frozenset({"libx264"}),
            audio_encoders=frozenset({"aac"}),
        ),
    )
    def unexpected(_ffmpeg, _kind):
        raise AssertionError("unexpected encoder listing")

    monkeypatch.setattr(tools, "_listed_codecs", unexpected)

    assert tools.software_encoder_available("libx264")
    assert not tools.software_encoder_available("libx265")
    assert tools.software_encoder_available("aac")
    assert not tools.software_encoder_available("libopus")


def test_hardware_probe_for_unsaved_settings_does_not_replace_runtime(
    tmp_path, monkeypatch
):
    fake_ffmpeg = make_binary(tmp_path / "ffmpeg")
    settings = Settings(tools=ToolSettings(ffmpeg=str(fake_ffmpeg)))
    monkeypatch.setattr(tools, "_listed_codecs", lambda *_: {"h264_nvenc"})
    monkeypatch.setattr(
        tools,
        "_probe_encoder",
        lambda _ffmpeg, encoder, pixel_format, _args: (
            encoder == "h264_nvenc" and pixel_format == "yuv420p"
        ),
    )

    result = tools.probe_hardware_capabilities_for(settings, tmp_path)

    assert result.encoders == {"h264_nvenc": frozenset({"yuv420p"})}
    assert not tools.hardware_probe_complete()
    cached = tools.load_hardware_capabilities_for(settings, tmp_path)
    assert cached is not None
    assert cached.from_cache
    assert cached.encoders == result.encoders


def test_qsv_probe_uses_direct_software_frames(monkeypatch):
    captured: list[list[str]] = []

    class Result:
        returncode = 0

    def run(command, **_kwargs):
        captured.append(command)
        return Result()

    monkeypatch.setattr(tools.subprocess, "run", run)
    assert tools._probe_encoder(
        Path("ffmpeg.exe"),
        "h264_qsv",
        "nv12",
        ["-global_quality", "25"],
    )
    command = captured[0]
    assert command[command.index("-init_hw_device") + 1] == "qsv=hw"
    assert command[command.index("-pix_fmt") + 1] == "nv12"
    assert "320x240" in command[command.index("-i") + 1]
    assert not any("hwupload" in item for item in command)
    assert "-filter_hw_device" not in command
