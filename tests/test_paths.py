"""Application and resource root resolution across source and frozen runs."""

from __future__ import annotations

import sys
from pathlib import Path

from frame2x import paths


def test_source_checkout_roots():
    assert not paths.is_frozen()
    repo_root = Path(__file__).resolve().parents[1]
    assert paths.app_root() == repo_root
    assert paths.resource_root() == repo_root


def test_frozen_onedir_roots_separate_exe_and_meipass(tmp_path, monkeypatch):
    dist_dir = tmp_path / "dist"
    internal_dir = dist_dir / "_internal"
    dist_dir.mkdir()
    internal_dir.mkdir()
    fake_exe = dist_dir / "frame2x-app"
    fake_exe.write_text("", encoding="utf-8")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal_dir), raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))

    assert paths.is_frozen()
    assert paths.app_root() == dist_dir.resolve()
    assert paths.resource_root() == internal_dir.resolve()


def test_frozen_without_meipass_falls_back_to_app_root(tmp_path, monkeypatch):
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    fake_exe = dist_dir / "frame2x-app"
    fake_exe.write_text("", encoding="utf-8")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))

    assert paths.app_root() == dist_dir.resolve()
    assert paths.resource_root() == dist_dir.resolve()
