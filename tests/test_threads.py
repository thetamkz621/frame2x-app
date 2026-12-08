"""Thread allocation strings and their cache treatment."""

from __future__ import annotations

import pytest

from frame2x.core.cache import fingerprint
from frame2x.core.registry import NodeDefinition, ParamDef
from frame2x.core.threads import (
    JobCountError,
    auto_jobs,
    load_threads,
    parse_jobs,
    realcugan_load_threads,
    realcugan_process_threads,
    realcugan_save_threads,
    realcugan_tile_sizes,
    resolve_jobs,
    rife_auto_jobs,
    rife_process_threads,
    save_threads,
)


def test_auto_jobs_saturates_realcugan_process_threads():
    assert auto_jobs(False, 1) == "1:4:1"
    assert auto_jobs(False, 2) == "1:4:1"
    assert auto_jobs(False, 4) == "1:4:2"
    assert auto_jobs(False, 8) == "1:4:4"
    assert auto_jobs(False, 16) == "1:4:8"
    assert auto_jobs(True, 16) == "1:4:8"
    assert auto_jobs(False, 64) == "1:4:16"


def test_auto_jobs_uses_one_process_group_per_gpu_and_scales_global_pools():
    assert auto_jobs(False, 16, gpus=2) == "1:4,4:8"
    assert auto_jobs(False, 16, gpus=3) == "2:4,4,4:8"
    assert auto_jobs(False, 16, gpus=4) == "2:4,4,4,4:8"
    assert auto_jobs(False, 16, gpus=5) == "3:4,4,4,4,4:8"
    assert auto_jobs(False, 16, gpus=6) == "3:4,4,4,4,4,4:8"
    assert auto_jobs(False, 64, gpus=3) == "2:4,4,4:24"
    assert auto_jobs(False, 64, gpus=4) == "2:4,4,4,4:32"
    assert auto_jobs(False, 64, gpus=5) == "3:4,4,4,4,4:32"
    assert auto_jobs(False, 64, gpus=6) == "3:4,4,4,4,4,4:32"


def test_auto_jobs_uses_vram_for_process_and_known_devices():
    assert auto_jobs(False, 64, vram_mb=[16303, 16303]) == "1:8,8:16"
    assert auto_jobs(False, 64, vram_mb=16303) == "1:8:16"
    assert auto_jobs(False, 16, vram_mb=[8192, 8192]) == "1:8,8:8"
    assert auto_jobs(False, 8, vram_mb=[16303, 16303]) == "1:4,4:4"
    assert auto_jobs(False, 64, vram_mb=[4096, 4096], tile=400) == "1:2,2:16"


def test_rife_save_threads_scale_with_cores_and_leave_headroom():
    assert save_threads(2) == 1
    assert save_threads(3) == 2
    assert save_threads(4) == 3
    assert save_threads(8) == 6
    assert save_threads(16) == 10
    assert save_threads(32) == 16
    assert save_threads(64) == 24


def test_rife_load_threads_handle_slow_single_cores():
    assert load_threads(4) == 1
    assert load_threads(8) == 2
    assert load_threads(16) == 2
    assert load_threads(32) == 2
    assert load_threads(64) == 4


def test_rife_process_threads_fit_the_frame_in_vram():
    assert rife_process_threads(1920 * 1080, 12288) == 2
    assert rife_process_threads(3840 * 2160, 12288) == 2
    assert rife_process_threads(7680 * 4320, 12288) == 1
    assert rife_process_threads(3840 * 2160, 4096) == 1
    assert rife_process_threads(1920 * 1080, 4096) == 2
    assert rife_process_threads(None, 12288) == 1
    assert rife_process_threads(1920 * 1080, None) == 1


def test_rife_auto_jobs_combines_resolution_memory_and_cores():
    assert rife_auto_jobs(False, 16, pixels=1920 * 1080, vram_mb=12288) == "2:2:10"
    assert rife_auto_jobs(False, 8, pixels=1920 * 1080, vram_mb=12288) == "2:2:6"
    assert rife_auto_jobs(False, 16, pixels=7680 * 4320, vram_mb=12288) == "2:1:10"
    assert rife_auto_jobs(False, 16, pixels=1920 * 1080, vram_mb=None) == "2:1:10"
    assert rife_auto_jobs(True, 16, pixels=1920 * 1080, vram_mb=None) == "1:4:10"


def test_rife_auto_jobs_uses_one_process_group_per_gpu():
    assert (
        rife_auto_jobs(False, 16, pixels=3840 * 2160, vram_mb=[12288, 12288])
        == "2:2,2:10"
    )
    assert (
        rife_auto_jobs(False, 16, pixels=3840 * 2160, vram_mb=[12288, 4096])
        == "2:2,1:10"
    )
    assert (
        rife_auto_jobs(False, 16, pixels=1920 * 1080, vram_mb=[12288, None])
        == "2:2,1:10"
    )


def test_realcugan_load_threads_grow_one_per_two_gpus():
    assert [realcugan_load_threads(64, gpus) for gpus in range(1, 7)] == [
        1,
        1,
        2,
        2,
        3,
        3,
    ]


def test_realcugan_save_threads_scale_with_cores_and_gpus():
    assert realcugan_save_threads(1) == 1
    assert realcugan_save_threads(8) == 4
    assert realcugan_save_threads(15) == 8
    assert realcugan_save_threads(16) == 8
    assert realcugan_save_threads(32) == 16
    assert realcugan_save_threads(64) == 16
    assert realcugan_save_threads(64, gpus=2) == 16
    assert realcugan_save_threads(64, gpus=3) == 24
    assert realcugan_save_threads(64, gpus=4) == 32
    assert realcugan_save_threads(64, gpus=6) == 32
    assert realcugan_save_threads(16, gpus=4) == 8
    assert realcugan_save_threads(16, gpus=6) == 8
    assert realcugan_save_threads(8, gpus=4) == 4
    assert realcugan_save_threads(2, gpus=6) == 1


def test_realcugan_process_threads_follow_vram_and_tile():
    assert realcugan_process_threads(16303) == 8
    assert realcugan_process_threads(16303, tile=400) == 8
    assert realcugan_process_threads(8192) == 8
    assert realcugan_process_threads(4096) == 6
    assert realcugan_process_threads(2048) == 2
    assert realcugan_process_threads(1024) == 1
    assert realcugan_process_threads(16303, limit=4) == 4
    assert realcugan_process_threads(None) == 4


def test_realcugan_tile_shrinks_with_threads_and_memory():
    assert realcugan_tile_sizes("1:4:2", 12288) == [256]
    assert realcugan_tile_sizes("1:4:2", 6144) == [256]
    assert realcugan_tile_sizes("1:4:2", 4096) == [256]
    assert realcugan_tile_sizes("1:4:2", 2048) == [192]
    assert realcugan_tile_sizes("1:4:2", 1024) == [96]
    assert realcugan_tile_sizes("1:1:2", 4096) == [256]
    assert realcugan_tile_sizes("auto", 4096) == []
    assert realcugan_tile_sizes("1:4:2", None) == [0]


def test_realcugan_tile_uses_the_exact_ladder_for_syncgap_one():
    assert realcugan_tile_sizes("1:4:2", 12288, 1) == [400]
    assert realcugan_tile_sizes("1:4:2", 4096, 1) == [320]
    assert realcugan_tile_sizes("1:1:2", 4096, 1) == [400]


def test_realcugan_tile_uses_one_value_per_gpu():
    assert realcugan_tile_sizes("1:4,4:2", [12288, 4096]) == [256, 256]
    assert realcugan_tile_sizes("1:4,1:2", [4096, None]) == [256, 0]


def test_resolve_jobs_accepts_auto_and_explicit_values():
    assert resolve_jobs("", False) == auto_jobs(False)
    assert resolve_jobs("auto", True) == auto_jobs(True)
    assert resolve_jobs(" 2:4:2 ", False) == "2:4:2"
    assert resolve_jobs("1:2,2:10", False, vram_mb=[12288, 4096]) == "1:2,2:10"
    assert (
        resolve_jobs("", False, tool="rife", pixels=1920 * 1080, vram_mb=12288)
        == rife_auto_jobs(False, pixels=1920 * 1080, vram_mb=12288)
    )
    assert (
        resolve_jobs(
            "", False, tool="rife", pixels=3840 * 2160, vram_mb=[12288, 4096]
        )
        == "2:2,1:10"
    )
    assert parse_jobs("2:4:2") == (2, (4,), 2)
    assert parse_jobs("2:4,4:2") == (2, (4, 4), 2)
    assert parse_jobs("auto") is None


def test_manual_jobs_must_match_the_gpu_count():
    with pytest.raises(JobCountError) as error:
        resolve_jobs("1:2:10", False, vram_mb=[12288, 12288])

    assert error.value.groups == 1
    assert error.value.gpus == 2


@pytest.mark.parametrize(
    "value",
    [
        "1:2",
        "0:2:2",
        "2:0:2",
        "2:4:0",
        "a:b:c",
        "2:4:2:1",
        "-1:2:2",
        "1:2,,2:2",
        "1:2,2",
    ],
)
def test_invalid_jobs_are_rejected(value):
    with pytest.raises(ValueError):
        resolve_jobs(value)


def test_thread_allocation_does_not_change_the_cache_key(tmp_path):
    definition = NodeDefinition(
        type="probe",
        label="Probe",
        params=(
            ParamDef(id="jobs", label="Jobs", default="", affects_cache=False),
            ParamDef(
                id="mode",
                label="Mode",
                kind="choice",
                default="a",
                choices=(("A", "a"), ("B", "b")),
            ),
        ),
    )
    parameters = {"jobs": "1:2:2", "mode": "a"}

    assert fingerprint(definition, parameters, {}, tmp_path) == fingerprint(
        definition, {**parameters, "jobs": "2:4,4:4"}, {}, tmp_path
    )
    assert fingerprint(definition, parameters, {}, tmp_path) != fingerprint(
        definition, {**parameters, "mode": "b"}, {}, tmp_path
    )
