"""Temporary artefact references, retention and history status updates."""

from __future__ import annotations

from pathlib import Path

from frame2x.core.artifacts import (
    ArtifactRegistry,
    cleanup_old_runs,
    data_path,
    directory_size,
    run_cleanup_candidates,
)
from frame2x.core.cache import OutputCache
from frame2x.core.data import AudioData, FrameSequence, VideoData
from frame2x.core.history import (
    AVAILABLE,
    DELETED,
    RELEASED,
    ArtifactRecord,
    ExecutionRecord,
    HistoryStore,
    RunHistory,
)

RUN_IDS = (
    "20260101-000000-aaaa",
    "20260102-000000-bbbb",
    "20260103-000000-cccc",
)


def make_run(run_id: str, path: Path) -> RunHistory:
    stat = path.stat()
    artifact = ArtifactRecord(
        id=f"{run_id}:node:out",
        node_id="node",
        port="out",
        type="video",
        path=path,
        lifetime="temporary",
        size=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
    )
    return RunHistory(
        run_id=run_id,
        state="succeeded",
        started_at=100.0,
        ended_at=101.0,
        records=[
            ExecutionRecord(
                node_id="node",
                node_type="demo",
                label="Demo",
                state="succeeded",
                artifacts=[artifact],
            )
        ],
    )


def test_registry_tracks_references_and_lifetimes(tmp_path):
    registry = ArtifactRegistry()
    frame_dir = tmp_path / "frames"
    frame_dir.mkdir()
    output = tmp_path / "out.mp4"
    output.write_bytes(b"x")
    registry.register(frame_dir, "temporary")
    registry.register(output, "persistent")
    registry.acquire(frame_dir)
    assert registry.active() == {frame_dir.resolve(): 1}
    registry.release(frame_dir)
    registry.release(frame_dir)
    assert registry.active() == {}
    assert registry.temporary_unreferenced() == [frame_dir.resolve()]
    assert output.resolve() not in registry.temporary_unreferenced()


def test_data_path_understands_typed_outputs(tmp_path):
    assert data_path(VideoData(tmp_path / "v.mp4")) == tmp_path / "v.mp4"
    assert data_path(AudioData(tmp_path / "a.m4a")) == tmp_path / "a.m4a"
    assert data_path(
        FrameSequence(directory=tmp_path / "frames", fps=12.0, width=1, height=1, frame_count=0)
    ) == tmp_path / "frames"
    assert data_path("plain") is None


def test_cleanup_keeps_newest_run_and_marks_history(tmp_path):
    runs = tmp_path / "runs"
    paths = []
    for run_id in RUN_IDS:
        node_dir = runs / run_id / "node"
        node_dir.mkdir(parents=True)
        path = node_dir / "out.bin"
        path.write_bytes(b"0123456789")
        paths.append(path)
    history = HistoryStore(tmp_path)
    for run_id, path in zip(RUN_IDS, paths):
        history.save(make_run(run_id, path))

    candidates = run_cleanup_candidates(tmp_path, keep=1)
    assert len(candidates) == 2
    assert directory_size(paths[0].parent) == 10
    result = cleanup_old_runs(tmp_path, keep=1, history=history)
    assert len(result.removed) == 2
    assert result.freed_bytes == 20
    assert result.failures == 0
    assert [path.name for path in runs.iterdir()] == [RUN_IDS[2]]

    old = history.load(RUN_IDS[0])
    newest = history.load(RUN_IDS[2])
    assert old is not None and newest is not None
    assert old.records[0].artifacts[0].status == RELEASED
    assert old.records[0].artifacts[0].reason == "run-cleanup"
    assert newest.records[0].artifacts[0].status == AVAILABLE


def test_cleanup_failure_keeps_the_directory(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    for run_id in RUN_IDS[:2]:
        (runs / run_id).mkdir(parents=True)

    def fail(_path):
        raise OSError("busy")

    monkeypatch.setattr("frame2x.core.artifacts.shutil.rmtree", fail)
    result = cleanup_old_runs(tmp_path, keep=1)
    assert result.failures == 1
    assert result.removed == []
    assert (runs / RUN_IDS[0]).is_dir()


def test_cache_eviction_notifies_history_callback(tmp_path):
    calls = []
    cache = OutputCache(tmp_path, limit_bytes=1, on_release=lambda paths, reason: calls.append((paths, reason)))
    for key in ("a", "b"):
        entry = cache.root / key
        entry.mkdir(parents=True)
        (entry / "manifest.json").write_text("{}", encoding="utf-8")
        (entry / "products.bin").write_bytes(b"x" * 10)
    evicted = cache.enforce_limit(set())
    assert sorted(evicted) == ["a", "b"]
    assert len(calls) == 1
    paths, reason = calls[0]
    assert reason == "cache-evicted"
    assert sorted(path.name for path in paths) == ["a", "b"]


def test_release_under_marks_nested_cache_artifacts(tmp_path):
    history = HistoryStore(tmp_path)
    path = tmp_path / "cache" / "key" / "products" / "out.bin"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"x")
    history.save(make_run("r1", path))

    changed = history.release_under(
        [tmp_path / "cache"], status=DELETED, reason="cache-cleared"
    )
    assert changed == 1
    loaded = history.load("r1")
    assert loaded is not None
    assert loaded.records[0].artifacts[0].status == DELETED
    assert loaded.records[0].artifacts[0].reason == "cache-cleared"
