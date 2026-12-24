"""Shared probe lifecycle and cache helpers."""

from __future__ import annotations

import threading
import time

import pytest

from frame2x.core.probe_runtime import (
    ProbeIncompleteError,
    ProbeState,
    read_probe_cache,
    write_probe_cache,
)


def test_probe_state_coalesces_concurrent_callers():
    state: ProbeState[int] = ProbeState()
    started = threading.Event()
    release = threading.Event()
    calls = 0
    barrier = threading.Barrier(2)

    def operation() -> int:
        nonlocal calls
        calls += 1
        started.set()
        assert release.wait(timeout=2.0)
        return 7

    def call() -> int:
        barrier.wait(timeout=2.0)
        return state.run(operation, identity="tool", wait_timeout=2.0)

    results: list[int] = []

    def store_result() -> None:
        results.append(call())

    threads = [threading.Thread(target=store_result) for _ in range(2)]
    for thread in threads:
        thread.start()
    assert started.wait(timeout=2.0)
    assert state.running()
    time.sleep(0.02)
    release.set()
    for thread in threads:
        thread.join(timeout=2.0)

    assert sorted(results) == [7, 7]
    assert calls == 1
    assert state.complete(identity="tool")
    assert state.snapshot(identity="other") is None


def test_probe_state_force_refresh_and_cached_loader():
    state: ProbeState[int] = ProbeState()
    calls = 0
    cached_calls = 0

    cache_value: list[int | None] = [None]

    def cached() -> int | None:
        nonlocal cached_calls
        cached_calls += 1
        return cache_value[0]

    def operation() -> int:
        nonlocal calls
        calls += 1
        return 4 + calls

    assert state.run(operation, identity="tool", cached=cached) == 5
    assert state.run(operation, identity="tool", cached=cached) == 5
    assert calls == 1
    assert cached_calls == 1

    assert state.run(operation, identity="tool", force=True, cached=cached) == 6
    assert calls == 2

    cache_value[0] = 3
    state.clear()
    assert state.run(operation, identity="tool", cached=cached) == 3
    assert cached_calls == 2


def test_failed_force_probe_does_not_publish_a_snapshot():
    state: ProbeState[int] = ProbeState()
    assert state.run(lambda: 1, identity="tool") == 1

    def fail() -> int:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        state.run(fail, identity="tool", force=True)
    assert state.snapshot() is None
    assert not state.complete()


def test_probe_state_waiter_times_out():
    state: ProbeState[int] = ProbeState()
    started = threading.Event()
    release = threading.Event()

    def operation() -> int:
        started.set()
        assert release.wait(timeout=2.0)
        return 1

    worker = threading.Thread(target=lambda: state.run(operation, wait_timeout=2.0))
    worker.start()
    assert started.wait(timeout=2.0)
    try:
        with pytest.raises(ProbeIncompleteError):
            state.run(lambda: 2, wait_timeout=0.01)
    finally:
        release.set()
        worker.join(timeout=2.0)


def test_probe_cache_round_trip_and_version_check(tmp_path):
    path = tmp_path / "probe.json"
    write_probe_cache(
        path,
        format_name="test.format",
        cache_version=2,
        probe_version=3,
        fields={"value": 9},
    )
    assert read_probe_cache(
        path,
        format_name="test.format",
        cache_version=2,
        probe_version=3,
    ) == {"value": 9, "format": "test.format", "version": 2, "probe_version": 3}
    assert (
        read_probe_cache(
            path,
            format_name="test.format",
            cache_version=1,
            probe_version=3,
        )
        is None
    )
    path.write_text("{broken", encoding="utf-8")
    assert (
        read_probe_cache(
            path,
            format_name="test.format",
            cache_version=2,
            probe_version=3,
        )
        is None
    )
