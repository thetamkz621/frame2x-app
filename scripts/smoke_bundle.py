#!/usr/bin/env python3
"""Clean-environment smoke checks for a built frame2x-app onedir bundle."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_CLEAN_ENV_VARS = (
    "PYTHONPATH",
    "PYTHONHOME",
    "FRAME2X_TOOLS",
    "FRAME2X_FFMPEG",
    "FRAME2X_FFPROBE",
    "FRAME2X_RIFE",
    "FRAME2X_REALCUGAN",
    "FRAME2X_GROUP_PRESETS",
    "FRAME2X_NO_VULKAN_PROBE",
)


def resolve_executable(bundle_dir: Path, name: str) -> Path:
    """Locate *name* or *name.exe* inside *bundle_dir*."""
    candidates = (bundle_dir / f"{name}.exe", bundle_dir / name)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"未找到可执行文件 {name}(.exe): {bundle_dir}")


def build_clean_env(temp_root: Path) -> dict[str, str]:
    """Build an isolated environment pointing all app state into *temp_root*."""
    env = dict(os.environ)
    for key in _CLEAN_ENV_VARS:
        env.pop(key, None)
    env["FRAME2X_WORKSPACE"] = str(temp_root / "workspace")
    env["FRAME2X_SETTINGS"] = str(temp_root / "settings.json")
    env["FRAME2X_LOG_DIR"] = str(temp_root / "logs")
    env["FRAME2X_I18N_DIR"] = str(temp_root / "i18n")
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    return env


def _run_step(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: float = 30.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def verify_cli_smoke(
    bundle_dir: Path,
    *,
    cwd: Path,
    env: dict[str, str],
    require_tools: bool = False,
) -> None:
    """Exercise frame2x-run --version, empty args, --check-env, and Vulkan probe."""
    cli_exe = resolve_executable(bundle_dir, "frame2x-run")
    gui_exe = resolve_executable(bundle_dir, "frame2x-app")

    version_res = _run_step([str(cli_exe), "--version"], cwd=cwd, env=env)
    if version_res.returncode != 0 or "frame2x-run" not in version_res.stdout:
        raise RuntimeError(
            f"CLI --version 失败 (code={version_res.returncode}): "
            f"{version_res.stdout}{version_res.stderr}"
        )

    empty_res = _run_step([str(cli_exe)], cwd=cwd, env=env)
    if empty_res.returncode != 2:
        raise RuntimeError(
            f"CLI 无参数预期返回 2，实际为 {empty_res.returncode}: "
            f"{empty_res.stdout}{empty_res.stderr}"
        )

    env_res = _run_step([str(cli_exe), "--check-env"], cwd=cwd, env=env)
    allowed_codes = (0,) if require_tools else (0, 1)
    if env_res.returncode not in allowed_codes:
        raise RuntimeError(
            f"CLI --check-env 异常退出 (code={env_res.returncode}): "
            f"{env_res.stdout}{env_res.stderr}"
        )
    for label in ("FFmpeg", "FFprobe", "RIFE", "Real-CUGAN"):
        if label not in env_res.stdout:
            raise RuntimeError(f"--check-env 输出缺少工具条目 {label}:\n{env_res.stdout}")

    for label, exe in (("GUI", gui_exe), ("CLI", cli_exe)):
        probe_res = _run_step([str(exe), "--internal-probe-vulkan"], cwd=cwd, env=env)
        if probe_res.returncode != 0 or "FRAME2X_VULKAN=[" not in probe_res.stdout:
            raise RuntimeError(
                f"{label} --internal-probe-vulkan 失败 (code={probe_res.returncode}): "
                f"{probe_res.stdout}{probe_res.stderr}"
            )


def verify_gui_smoke(
    bundle_dir: Path,
    *,
    cwd: Path,
    env: dict[str, str],
    startup_timeout: float = 10.0,
) -> None:
    """Launch the frozen GUI offscreen, verify startup log, and terminate cleanly."""
    gui_exe = resolve_executable(bundle_dir, "frame2x-app")
    log_dir = Path(env["FRAME2X_LOG_DIR"])
    log_file = log_dir / "frame2x.log"

    proc = subprocess.Popen(
        [str(gui_exe)],
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        deadline = time.monotonic() + startup_timeout
        started = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                stdout, stderr = proc.communicate(timeout=2)
                raise RuntimeError(
                    f"GUI 启动后提前退出 (code={proc.returncode}): {stdout}{stderr}"
                )
            if log_file.is_file():
                text = log_file.read_text(encoding="utf-8", errors="replace")
                if "starting;" in text:
                    started = True
                    break
            time.sleep(0.1)
        if not started:
            raise RuntimeError(f"GUI 在 {startup_timeout}s 内未写出启动日志: {log_file}")
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

    crash_logs = sorted(log_dir.glob("crash-*.log"))
    crash_logs.extend(
        path
        for path in sorted(log_dir.glob("native-crash-*.log"))
        if path.stat().st_size > 0
    )
    if crash_logs:
        raise RuntimeError(f"GUI 冒烟产生崩溃日志: {crash_logs[0]}")


def run_smoke(
    bundle_dir: Path,
    *,
    gui_smoke: bool = False,
    require_tools: bool = False,
    gui_timeout: float = 10.0,
) -> None:
    """Run all requested smoke checks against *bundle_dir* in an isolated temp root."""
    resolved = bundle_dir.resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(f"打包目录不存在: {resolved}")

    with tempfile.TemporaryDirectory(prefix="frame2x-smoke-") as tmp:
        temp_root = Path(tmp)
        work_cwd = temp_root / "cwd"
        work_cwd.mkdir(parents=True, exist_ok=True)
        env = build_clean_env(temp_root)
        verify_cli_smoke(resolved, cwd=work_cwd, env=env, require_tools=require_tools)
        if gui_smoke:
            verify_gui_smoke(
                resolved, cwd=work_cwd, env=env, startup_timeout=gui_timeout
            )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run clean-environment smoke checks on a built frame2x-app bundle"
    )
    parser.add_argument("bundle_dir", type=Path, help="path to onedir bundle directory")
    parser.add_argument(
        "--gui-smoke",
        action="store_true",
        help="also launch frame2x-app offscreen and verify startup logs",
    )
    parser.add_argument(
        "--require-tools",
        action="store_true",
        help="require frame2x-run --check-env to exit 0 (all external tools present)",
    )
    parser.add_argument(
        "--gui-timeout",
        type=float,
        default=10.0,
        help="seconds to wait for GUI startup log (default: 10)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        run_smoke(
            args.bundle_dir,
            gui_smoke=args.gui_smoke,
            require_tools=args.require_tools,
            gui_timeout=args.gui_timeout,
        )
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"[SMOKE FAIL] {exc}", file=sys.stderr)
        return 1
    print(f"Smoke checks passed: {args.bundle_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
