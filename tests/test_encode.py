"""Video encoder selection, quality controls, and container compatibility."""

from __future__ import annotations

from pathlib import Path

import pytest

from frame2x import nodes, tools  # noqa: F401
from frame2x.core.executor import ExecutionError
from frame2x.core.registry import REGISTRY
from frame2x.nodes.encode import (
    _container_spec,
    _encoder_args,
    _quality_value,
    _validate_audio_compatibility,
    audio_mode_choices,
    codec_choices,
    default_template,
    pixel_format_choices,
    preset_choices,
    rate_mode_choices,
    tune_choices,
)


def defaults(**overrides):
    values = REGISTRY.default_parameters(REGISTRY.require("encode_video"))
    values.update(overrides)
    return values


def arg_after(args, option):
    return args[args.index(option) + 1]


def test_default_encoder_is_libx264():
    assert defaults()["codec"] == "libx264"


def test_av1_presets_are_real_svt_values():
    values = defaults(codec="libsvtav1")
    assert [value for _label, value in preset_choices(values)] == [
        str(index) for index in range(14)
    ]


def test_av1_quality_uses_crf_and_zero_target_bitrate():
    from frame2x.nodes.encode import _codec_spec

    params = defaults(codec="libsvtav1", preset="8", crf=31)
    args = _encoder_args(params, _codec_spec("libsvtav1"))
    assert args == [
        "-c:v",
        "libsvtav1",
        "-preset",
        "8",
        "-crf",
        "31",
        "-b:v",
        "0",
        "-pix_fmt",
        "yuv420p",
    ]


def test_nvenc_quality_uses_cq_not_crf():
    params = defaults(
        codec="h264_nvenc",
        preset="p5",
        rate_mode="quality",
        nvenc_cq=27,
        pixel_format="yuv420p",
    )
    from frame2x.nodes.encode import _codec_spec

    args = _encoder_args(params, _codec_spec("h264_nvenc"))
    assert "-cq" in args and "27" in args
    assert "-crf" not in args
    assert args == [
        "-c:v",
        "h264_nvenc",
        "-preset",
        "p5",
        "-tune",
        "hq",
        "-rc",
        "vbr",
        "-cq",
        "27",
        "-b:v",
        "0",
        "-pix_fmt",
        "yuv420p",
    ]


def test_single_pass_vbr_omits_buffer_when_encoder_default_requested():
    params = defaults(
        codec="libx264",
        rate_mode="bitrate",
        bitrate_kbps=2400,
        max_bitrate_kbps=0,
        buffer_kbps=0,
        pixel_format="yuv420p",
    )
    from frame2x.nodes.encode import _codec_spec

    args = _encoder_args(params, _codec_spec("libx264"))
    assert args == [
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-b:v",
        "2400k",
        "-pix_fmt",
        "yuv420p",
    ]


def test_single_pass_vbr_uses_max_bitrate_and_manual_buffer():
    params = defaults(
        codec="libx264",
        rate_mode="bitrate",
        bitrate_kbps=2400,
        max_bitrate_kbps=3600,
        buffer_kbps=7200,
        pixel_format="yuv420p",
    )
    from frame2x.nodes.encode import _codec_spec

    args = _encoder_args(params, _codec_spec("libx264"))
    assert arg_after(args, "-b:v") == "2400k"
    assert arg_after(args, "-maxrate") == "3600k"
    assert arg_after(args, "-bufsize") == "7200k"


def test_two_pass_vbr_is_only_offered_for_software_codecs():
    software = [value for _label, value in rate_mode_choices(defaults(codec="libx264"))]
    hardware = [value for _label, value in rate_mode_choices(defaults(codec="h264_nvenc"))]
    assert "two_pass" in software
    assert "two_pass" not in hardware


def test_svt_vbr_ignores_unsupported_max_bitrate():
    from frame2x.nodes.encode import _codec_spec

    params = defaults(
        codec="libsvtav1",
        preset="8",
        rate_mode="bitrate",
        bitrate_kbps=2400,
        max_bitrate_kbps=3600,
        buffer_kbps=4800,
        pixel_format="yuv420p",
    )
    args = _encoder_args(params, _codec_spec("libsvtav1"))
    assert arg_after(args, "-b:v") == "2400k"
    assert "-maxrate" not in args
    assert "-bufsize" not in args


def test_cbr_uses_codec_specific_constant_bitrate_controls():
    from frame2x.nodes.encode import _codec_spec

    x264 = defaults(
        codec="libx264",
        rate_mode="cbr",
        bitrate_kbps=2000,
        buffer_kbps=4000,
        pixel_format="yuv420p",
    )
    x264_args = _encoder_args(x264, _codec_spec("libx264"))
    assert arg_after(x264_args, "-minrate") == "2000k"
    assert arg_after(x264_args, "-maxrate") == "2000k"
    assert "nal-hrd=cbr:force-cfr=1" in x264_args

    x265 = defaults(
        codec="libx265",
        rate_mode="cbr",
        bitrate_kbps=2000,
        buffer_kbps=4000,
        pixel_format="yuv420p",
    )
    x265_args = _encoder_args(x265, _codec_spec("libx265"))
    assert "strict-cbr=1:hrd=1" in x265_args

    svt = defaults(
        codec="libsvtav1",
        rate_mode="cbr",
        bitrate_kbps=2000,
        buffer_kbps=4000,
        pixel_format="yuv420p",
    )
    svt_args = _encoder_args(svt, _codec_spec("libsvtav1"))
    assert "pred-struct=1" in svt_args
    assert "-minrate" not in svt_args


def test_hardware_cbr_modes_use_native_rate_control():
    from frame2x.nodes.encode import _codec_spec

    nvenc = defaults(codec="h264_nvenc", rate_mode="cbr", bitrate_kbps=3000)
    nvenc_args = _encoder_args(nvenc, _codec_spec("h264_nvenc"))
    assert arg_after(nvenc_args, "-rc") == "cbr"

    qsv = defaults(codec="hevc_qsv", rate_mode="cbr", bitrate_kbps=3000)
    qsv_args = _encoder_args(qsv, _codec_spec("hevc_qsv"))
    assert arg_after(qsv_args, "-maxrate") == "3000k"

    amf = defaults(codec="hevc_amf", rate_mode="cbr", bitrate_kbps=3000)
    amf_args = _encoder_args(amf, _codec_spec("hevc_amf"))
    assert arg_after(amf_args, "-rc") == "cbr"


def test_crf_is_hard_clamped_per_software_codec():
    from frame2x.nodes.encode import _codec_spec

    assert _quality_value(defaults(codec="libx264", crf=99), _codec_spec("libx264")) == 51
    assert _quality_value(defaults(codec="libsvtav1", crf=99), _codec_spec("libsvtav1")) == 63


def test_pixel_formats_follow_codec_capabilities():
    expected_software = [
        "yuv420p",
        "yuv420p10le",
        "yuv422p",
        "yuv422p10le",
    ]
    assert [
        value for _label, value in pixel_format_choices(defaults(codec="libx264"))
    ] == expected_software
    assert [
        value for _label, value in pixel_format_choices(defaults(codec="libx265"))
    ] == expected_software
    assert [
        value for _label, value in pixel_format_choices(defaults(codec="libsvtav1"))
    ] == ["yuv420p", "yuv420p10le"]


def test_audio_copy_is_rejected_for_incompatible_container():
    container = _container_spec(Path("out.mp4"))
    with pytest.raises(ExecutionError, match="不能直接复制"):
        _validate_audio_compatibility(container, "copy", "flac")
    _validate_audio_compatibility(container, "aac", "flac")


def test_webm_requires_av1_and_opus():
    container = _container_spec(Path("out.webm"))
    with pytest.raises(ExecutionError):
        _validate_audio_compatibility(container, "aac", "aac")
    _validate_audio_compatibility(container, "opus", "aac")


def test_direct_video_template_uses_video_and_output_variables():
    text = default_template(defaults(), {"video", "audio"})
    assert "{video}" in text
    assert "{output}" in text
    assert "{frames}" not in text


def test_hardware_codec_choices_include_only_probed_items(monkeypatch):
    monkeypatch.setattr(
        tools,
        "hardware_capabilities",
        lambda: tools.HardwareCapabilities(
            encoders={"av1_nvenc": frozenset({"yuv420p"})}
        ),
    )
    values = [value for _label, value in codec_choices(defaults())]
    assert "av1_nvenc" in values
    assert "h264_nvenc" not in values


def test_software_codec_choices_follow_detected_encoders(monkeypatch):
    monkeypatch.setattr(
        tools,
        "hardware_capabilities",
        lambda: tools.HardwareCapabilities(
            encoders={},
            software_video_encoders=frozenset({"libx265"}),
        ),
    )
    choices = codec_choices({})
    assert [value for _label, value in choices] == ["libx265"]

    retained = codec_choices(defaults(codec="libx264"))
    assert retained[-1][1] == "libx264"
    assert "当前不可用" in retained[-1][0]


def test_unknown_software_detection_keeps_known_codecs(monkeypatch):
    monkeypatch.setattr(
        tools,
        "hardware_capabilities",
        lambda: tools.HardwareCapabilities(encoders={}),
    )
    values = [value for _label, value in codec_choices(defaults())]
    assert values == ["libx264", "libx265", "libsvtav1"]


def test_audio_mode_choices_follow_detected_encoders(monkeypatch):
    monkeypatch.setattr(
        tools,
        "hardware_capabilities",
        lambda: tools.HardwareCapabilities(
            encoders={},
            audio_encoders=frozenset({"aac"}),
        ),
    )
    assert [value for _label, value in audio_mode_choices(defaults())] == [
        "copy",
        "aac",
        "none",
    ]

    retained = audio_mode_choices(defaults(audio_mode="opus"))
    assert retained[-1][1] == "opus"
    assert "当前不可用" in retained[-1][0]

    unknown = tools.HardwareCapabilities(encoders={}, audio_encoders=None)
    monkeypatch.setattr(tools, "hardware_capabilities", lambda: unknown)
    assert [value for _label, value in audio_mode_choices(defaults())] == [
        "copy",
        "aac",
        "opus",
        "flac",
        "none",
    ]


def test_saved_unavailable_hardware_codec_is_retained(monkeypatch):
    monkeypatch.setattr(
        tools,
        "hardware_capabilities",
        lambda: tools.HardwareCapabilities(encoders={}),
    )
    choices = codec_choices(defaults(codec="h264_nvenc"))
    assert choices[-1][1] == "h264_nvenc"
    assert "当前不可用" in choices[-1][0]


def test_qsv_quality_uses_icq_global_quality():
    from frame2x.nodes.encode import _codec_spec

    params = defaults(codec="hevc_qsv", preset="fast", qsv_icq=26, pixel_format="p010le")
    args = _encoder_args(params, _codec_spec("hevc_qsv"))
    assert args[:4] == ["-c:v", "hevc_qsv", "-preset", "fast"]
    assert "-crf" not in args
    assert ["-pix_fmt", "p010le"] == args[-2:]
    assert ["-global_quality", "26"] == args[-4:-2]


def test_amf_quality_uses_qvbr_level():
    from frame2x.nodes.encode import _codec_spec

    params = defaults(codec="av1_amf", preset="quality", amf_qvbr=22, pixel_format="yuv420p")
    args = _encoder_args(params, _codec_spec("av1_amf"))
    assert args[:6] == ["-c:v", "av1_amf", "-quality", "quality", "-rc", "qvbr"]
    assert ["-qvbr_quality_level", "22"] == args[6:8]
    assert args[-2:] == ["-pix_fmt", "yuv420p"]


def test_vbr_max_bitrate_is_clamped_up_to_average():
    from frame2x.nodes.encode import _codec_spec

    params = defaults(
        codec="libx264",
        rate_mode="bitrate",
        bitrate_kbps=2400,
        max_bitrate_kbps=1000,
        buffer_kbps=0,
        pixel_format="yuv420p",
    )
    args = _encoder_args(params, _codec_spec("libx264"))
    assert arg_after(args, "-maxrate") == "2400k"


def test_x265_cbr_without_buffer_defers_to_encoder_defaults():
    from frame2x.nodes.encode import _codec_spec

    params = defaults(
        codec="libx265",
        rate_mode="cbr",
        bitrate_kbps=2000,
        buffer_kbps=0,
        pixel_format="yuv420p",
    )
    args = _encoder_args(params, _codec_spec("libx265"))
    assert "-bufsize" not in args
    assert "-x265-params" not in args


def test_tune_choices_follow_encoder_support():
    assert [value for _label, value in tune_choices(defaults(codec="libx264"))] == [
        "",
        "film",
        "animation",
        "grain",
        "stillimage",
        "psnr",
        "ssim",
        "fastdecode",
        "zerolatency",
        "touhou",
    ]
    hevc_nvenc = [value for _label, value in tune_choices(defaults(codec="hevc_nvenc"))]
    h264_nvenc = [value for _label, value in tune_choices(defaults(codec="h264_nvenc"))]
    av1_nvenc = [value for _label, value in tune_choices(defaults(codec="av1_nvenc"))]
    assert "uhq" in hevc_nvenc
    assert "uhq" not in h264_nvenc
    assert "lossless" in h264_nvenc
    assert "lossless" in hevc_nvenc
    assert av1_nvenc == ["hq", "uhq", "ll", "ull"]
    assert "lossless" not in av1_nvenc
    assert tune_choices(defaults(codec="libsvtav1")) == ()
    assert tune_choices(defaults(codec="hevc_qsv")) == ()
    assert tune_choices(defaults(codec="hevc_amf")) == ()


def test_tune_is_emitted_only_for_supported_encoders():
    from frame2x.nodes.encode import _codec_spec

    x264 = defaults(codec="libx264", tune="animation")
    assert ["-tune", "animation"] == _encoder_args(x264, _codec_spec("libx264"))[4:6]

    nvenc = defaults(codec="hevc_nvenc", tune="uhq")
    assert arg_after(_encoder_args(nvenc, _codec_spec("hevc_nvenc")), "-tune") == "uhq"

    qsv = defaults(codec="hevc_qsv", tune="hq")
    assert "-tune" not in _encoder_args(qsv, _codec_spec("hevc_qsv"))


def test_svt_buffer_is_only_exposed_for_cbr():
    from frame2x.nodes.encode import _buffer_visible

    assert not _buffer_visible(
        defaults(codec="libsvtav1", rate_mode="bitrate")
    )
    assert not _buffer_visible(
        defaults(codec="libsvtav1", rate_mode="two_pass")
    )
    assert _buffer_visible(defaults(codec="libsvtav1", rate_mode="cbr"))
    assert _buffer_visible(defaults(codec="libx264", rate_mode="bitrate"))
