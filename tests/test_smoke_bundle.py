"""Tests for clean-environment bundle smoke checks."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import smoke_bundle


def _write_stub_executables(bundle_dir: Path, *, gui_body: str, cli_body: str) -> None:
    bundle_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        pytest.skip("POSIX shell stubs are used on Linux/macOS")
    gui = bundle_dir / "frame2x-app"
    cli = bundle_dir / "frame2x-run"
    gui.write_text(f"#!/usr/bin/env python3\n{gui_body}\n", encoding="utf-8")
    cli.write_text(f"#!/usr/bin/env python3\n{cli_body}\n", encoding="utf-8")
    gui.chmod(0o755)
    cli.chmod(0o755)


def test_smoke_bundle_runs_cli_and_gui_in_isolated_env(tmp_path):
    bundle_dir = tmp_path / "dist" / "frame2x-app"
    cli_body = """
import os, sys
from pathlib import Path

assert "PYTHONPATH" not in os.environ
assert Path.cwd().name == "cwd"
args = sys.argv[1:]
if args == ["--version"]:
    print("frame2x-run 0.0.1")
    sys.exit(0)
if args == []:
    sys.exit(2)
if args == ["--check-env"]:
    for label in ("FFmpeg", "FFprobe", "RIFE", "Real-CUGAN"):
        print(f"[MISSING] {label}: - [missing]")
    sys.exit(1)
if args == ["--internal-probe-vulkan"]:
    print("FRAME2X_VULKAN=[]")
    sys.exit(0)
sys.exit(99)
"""
    gui_body = """
import os, signal, sys, time
from pathlib import Path

if "--internal-probe-vulkan" in sys.argv[1:]:
    print("FRAME2X_VULKAN=[]")
    sys.exit(0)

log_dir = Path(os.environ["FRAME2X_LOG_DIR"])
log_dir.mkdir(parents=True, exist_ok=True)
(log_dir / "frame2x.log").write_text(
    "2026-12-09 INFO [frame2x] frame2x-app 0.0.1 starting; frozen=True\\n",
    encoding="utf-8",
)
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
while True:
    time.sleep(0.1)
"""
    _write_stub_executables(bundle_dir, gui_body=gui_body, cli_body=cli_body)

    smoke_bundle.run_smoke(bundle_dir, gui_smoke=True, gui_timeout=5.0)
    assert smoke_bundle.main([str(bundle_dir), "--gui-smoke"]) == 0


@pytest.mark.parametrize(
    "crash_filename",
    ["crash-2026.log", "native-crash-2026-1.log"],
)
def test_smoke_bundle_fails_when_crash_log_appears(tmp_path, crash_filename):
    bundle_dir = tmp_path / "dist" / "frame2x-app"
    cli_body = """
import sys
args = sys.argv[1:]
if args == ["--version"]:
    print("frame2x-run 0.0.1")
    sys.exit(0)
if args == []:
    sys.exit(2)
if args == ["--check-env"]:
    for label in ("FFmpeg", "FFprobe", "RIFE", "Real-CUGAN"):
        print(f"[MISSING] {label}: - [missing]")
    sys.exit(1)
if args == ["--internal-probe-vulkan"]:
    print("FRAME2X_VULKAN=[]")
    sys.exit(0)
sys.exit(99)
"""
    gui_body = """
import os, signal, sys, time
from pathlib import Path

if "--internal-probe-vulkan" in sys.argv[1:]:
    print("FRAME2X_VULKAN=[]")
    sys.exit(0)

log_dir = Path(os.environ["FRAME2X_LOG_DIR"])
log_dir.mkdir(parents=True, exist_ok=True)
(log_dir / "frame2x.log").write_text("starting; frozen=True\\n", encoding="utf-8")
(log_dir / "CRASH_FILENAME").write_text("traceback\\n", encoding="utf-8")
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
while True:
    time.sleep(0.1)
"""
    gui_body = gui_body.replace("CRASH_FILENAME", crash_filename)
    _write_stub_executables(bundle_dir, gui_body=gui_body, cli_body=cli_body)

    with pytest.raises(RuntimeError, match="崩溃日志"):
        smoke_bundle.run_smoke(bundle_dir, gui_smoke=True, gui_timeout=5.0)
