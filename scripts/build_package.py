#!/usr/bin/env python3
"""Build and validate a redistributable onedir bundle for frame2x-app."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import zipfile
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
SPEC_PATH = ROOT / "packaging" / "frame2x.spec"
I18N_BUILD_DIR = ROOT / "build" / "i18n"
RELEASE_PYTHON = (3, 12)

sys.path.insert(0, str(SRC))
sys.path.insert(0, str(ROOT / "scripts"))

import package_guard

from frame2x import __version__
from frame2x.gui.translations import _lrelease_command
from frame2x.i18n import RESOURCE_DIR as I18N_DIR
from frame2x.i18n.locales import MANIFEST_NAME, load_manifest


def distribution_version(distribution: str) -> str:
    """Return an installed distribution version or a diagnostic placeholder."""
    try:
        return version(distribution)
    except PackageNotFoundError:
        return "not-installed"


def archive_platform_tag() -> str:
    return "win64" if os.name == "nt" else f"{sys.platform}-x86_64"


def archive_suffix() -> str:
    return ".zip" if os.name == "nt" else ".tar.gz"


def archive_path(dist_dir: Path, app_version: str | None = None) -> Path:
    version_text = app_version or __version__
    return dist_dir / (
        f"frame2x-app-{version_text}-{archive_platform_tag()}{archive_suffix()}"
    )


def clean_previous_archives(dist_dir: Path) -> list[Path]:
    """Remove archives and checksums for the current platform before rebuilding."""
    if not dist_dir.is_dir():
        return []
    platform_tag = archive_platform_tag()
    suffix = archive_suffix()
    removed: list[Path] = []
    for archive in sorted(dist_dir.glob(f"frame2x-app-*-{platform_tag}{suffix}")):
        for path in (archive, archive.with_name(archive.name + ".sha256")):
            if path.is_file():
                path.unlink()
                removed.append(path)
    return removed


def release_python_error(version_info=None) -> str | None:
    """Return a release-build error when Python does not match the CI version."""
    current = tuple((version_info or sys.version_info)[:2])
    expected = RELEASE_PYTHON
    if current == expected:
        return None
    current_text = ".".join(str(part) for part in current)
    expected_text = ".".join(str(part) for part in expected)
    return (
        f"发布构建要求 Python {expected_text}，当前为 {current_text}；"
        "本地开发可省略 --strict-python"
    )


def _git_output(*args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def create_build_info() -> dict[str, object]:
    """Collect the release toolchain and source revision for auditing."""
    source_dirty = _git_output("status", "--porcelain", "--untracked-files=no")
    return {
        "app": "frame2x-app",
        "version": __version__,
        "platform": platform.platform(),
        "platform_tag": archive_platform_tag(),
        "python": platform.python_version(),
        "release_python": ".".join(str(part) for part in RELEASE_PYTHON),
        "pyinstaller": distribution_version("PyInstaller"),
        "pyside6": distribution_version("PySide6"),
        "source_commit": _git_output("rev-parse", "HEAD"),
        "source_dirty": bool(source_dirty and source_dirty != "unknown"),
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def write_build_info(bundle_dir: Path) -> Path:
    path = bundle_dir / "build-info.json"
    path.write_text(
        json.dumps(create_build_info(), ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    return path


def compile_translations(
    i18n_dir: Path = I18N_DIR,
    output_dir: Path = I18N_BUILD_DIR,
) -> list[Path]:
    """Compile registered locale Qt sources into a separate staging directory."""
    try:
        manifest = load_manifest(i18n_dir / MANIFEST_NAME)
    except ValueError as exc:
        raise RuntimeError(f"语言清单无效: {exc}") from exc
    sources = [i18n_dir / code / "gui.ts" for code in manifest.translated_codes]
    missing = [source for source in sources if not source.is_file()]
    if missing:
        raise RuntimeError(f"未找到翻译源文件: {missing[0]}")
    command = _lrelease_command()
    if command is None:
        raise RuntimeError("未找到 pyside6-lrelease，无法预编译 .qm 翻译文件")
    compiled: list[Path] = []
    for source in sources:
        target = output_dir / source.relative_to(i18n_dir).with_suffix(".qm")
        target.parent.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            [*command, str(source), "-qm", str(target)],
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode != 0 or not target.is_file():
            detail = (result.stderr or result.stdout).strip()
            raise RuntimeError(f"编译 {source.name} 失败: {detail}")
        compiled.append(target)
    return compiled


def verify_translations() -> None:
    """Run the repository translation consistency check before packaging."""
    script = ROOT / "scripts" / "update_translations.py"
    result = subprocess.run(
        [sys.executable, str(script), "--check", "--no-compile"],
        check=False,
        cwd=str(ROOT),
    )
    if result.returncode != 0:
        raise RuntimeError("翻译资源校验未通过，中止打包")


def copy_distribution_docs(bundle_dir: Path) -> None:
    """Place root docs, the docs/license trees, and desktop template in the bundle."""
    files = [
        (ROOT / "LICENSE", bundle_dir / "LICENSE"),
        (ROOT / "README.md", bundle_dir / "README.md"),
        (
            ROOT / "THIRD_PARTY_LICENSES.md",
            bundle_dir / "THIRD_PARTY_LICENSES.md",
        ),
    ]
    if sys.platform.startswith("linux"):
        files.append(
            (
                ROOT / "packaging" / "frame2x-app.desktop",
                bundle_dir / "frame2x-app.desktop",
            )
        )
    for src, dst in files:
        if not src.is_file():
            raise FileNotFoundError(f"缺少分发文件: {src}")
        shutil.copy2(src, dst)

    for source, target, label in (
        (ROOT / "docs", bundle_dir / "docs", "分发文档目录"),
        (ROOT / "licenses", bundle_dir / "licenses", "许可证目录"),
    ):
        if not source.is_dir():
            raise FileNotFoundError(f"缺少{label}: {source}")
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source, target)


def create_archive(bundle_dir: Path, dist_dir: Path) -> Path:
    """Archive *bundle_dir* as ZIP on Windows or tar.gz on POSIX."""
    dist_dir.mkdir(parents=True, exist_ok=True)
    archive = archive_path(dist_dir)
    if os.name == "nt":
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(bundle_dir.rglob("*")):
                arcname = Path("frame2x-app") / item.relative_to(bundle_dir)
                zf.write(item, arcname=str(arcname))
    else:
        with tarfile.open(archive, "w:gz") as tf:
            tf.add(bundle_dir, arcname="frame2x-app")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_name(archive.name + ".sha256").write_text(
        f"{digest}  {archive.name}\n", encoding="utf-8"
    )
    return archive


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build frame2x-app onedir bundle")
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=ROOT / "dist",
        help="output root for the built bundle (default: dist)",
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=ROOT / "build" / "pyinstaller",
        help="PyInstaller temporary work directory",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="remove previous build and bundle output before building",
    )
    parser.add_argument(
        "--skip-translations-check",
        action="store_true",
        help="skip update_translations.py --check before compiling .qm",
    )
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        help="only verify and compile .qm translations, do not invoke PyInstaller",
    )
    parser.add_argument(
        "--no-guard",
        action="store_true",
        help="skip package_guard verification after building",
    )
    parser.add_argument(
        "--archive",
        action="store_true",
        help="create a .zip / .tar.gz archive and .sha256 checksum",
    )
    parser.add_argument(
        "--strict-python",
        action="store_true",
        help="require the release Python version (3.12)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.strict_python:
        error = release_python_error()
        if error is not None:
            print(error, file=sys.stderr)
            return 2

    dist_dir = args.dist_dir.resolve()
    work_dir = args.work_dir.resolve()
    bundle_dir = dist_dir / "frame2x-app"
    if args.clean and not args.prepare_only:
        for path in clean_previous_archives(dist_dir):
            print(f"已清理旧归档: {path}")
        shutil.rmtree(bundle_dir, ignore_errors=True)
        shutil.rmtree(work_dir, ignore_errors=True)

    if not args.skip_translations_check:
        verify_translations()
    i18n_build_dir = I18N_BUILD_DIR
    shutil.rmtree(i18n_build_dir, ignore_errors=True)
    compiled = compile_translations(output_dir=i18n_build_dir)
    print(
        "已编译翻译: "
        + ", ".join(str(path.relative_to(i18n_build_dir)) for path in compiled)
    )
    if args.prepare_only:
        return 0

    if find_spec("PyInstaller") is None:
        print(
            "未安装 PyInstaller。请先执行: .venv/bin/python -m pip install -e \".[package]\"",
            file=sys.stderr,
        )
        return 2

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir),
    ]
    if args.clean:
        cmd.append("--clean")
    cmd.append(str(SPEC_PATH))

    env = os.environ.copy()
    env["FRAME2X_I18N_BUILD_DIR"] = str(i18n_build_dir)
    result = subprocess.run(cmd, check=False, cwd=str(ROOT), env=env)
    if result.returncode != 0:
        return result.returncode

    copy_distribution_docs(bundle_dir)
    build_info = write_build_info(bundle_dir)
    print(f"已写入构建信息: {build_info}")
    if not args.no_guard:
        problems = package_guard.verify_bundle(bundle_dir)
        if problems:
            for problem in problems:
                print(f"[GUARD FAIL] {problem}", file=sys.stderr)
            return 1
        print(f"产物守卫检查通过: {bundle_dir}")

    if args.archive:
        archive = create_archive(bundle_dir, dist_dir)
        print(f"已生成归档: {archive}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
