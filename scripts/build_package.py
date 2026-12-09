#!/usr/bin/env python3
"""Build and validate a redistributable onedir bundle for frame2x-app."""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from importlib.util import find_spec
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
SPEC_PATH = ROOT / "packaging" / "frame2x.spec"
I18N_DIR = SRC / "frame2x" / "gui" / "i18n"

sys.path.insert(0, str(SRC))
sys.path.insert(0, str(ROOT / "scripts"))

import package_guard

from frame2x import __version__
from frame2x.gui.translations import _lrelease_command


def compile_translations(i18n_dir: Path = I18N_DIR) -> list[Path]:
    """Compile every .ts source file beside itself so PyInstaller bundles .qm."""
    sources = sorted(i18n_dir.glob("*.ts"))
    if not sources:
        raise RuntimeError(f"未找到翻译源文件: {i18n_dir}")
    command = _lrelease_command()
    if command is None:
        raise RuntimeError("未找到 pyside6-lrelease，无法预编译 .qm 翻译文件")
    compiled: list[Path] = []
    for source in sources:
        target = source.with_suffix(".qm")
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
    """Place license, tool guide, and desktop template at the bundle root."""
    docs = [
        (ROOT / "LICENSE", bundle_dir / "LICENSE"),
        (ROOT / "README.md", bundle_dir / "README.md"),
        (
            ROOT / "packaging" / "THIRD_PARTY_LICENSES.txt",
            bundle_dir / "THIRD_PARTY_LICENSES.txt",
        ),
        (ROOT / "packaging" / "TOOLS_README.txt", bundle_dir / "TOOLS_README.txt"),
    ]
    if sys.platform.startswith("linux"):
        docs.append(
            (
                ROOT / "packaging" / "frame2x-app.desktop",
                bundle_dir / "frame2x-app.desktop",
            )
        )
    for src, dst in docs:
        if not src.is_file():
            raise FileNotFoundError(f"缺少分发文件: {src}")
        shutil.copy2(src, dst)


def create_archive(bundle_dir: Path, dist_dir: Path) -> Path:
    """Archive *bundle_dir* as .zip on Windows or .tar.gz on POSIX."""
    platform_tag = "win64" if os.name == "nt" else f"{sys.platform}-x86_64"
    base_name = f"frame2x-app-{__version__}-{platform_tag}"
    if os.name == "nt":
        archive = dist_dir / f"{base_name}.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(bundle_dir.rglob("*")):
                arcname = Path("frame2x-app") / item.relative_to(bundle_dir)
                zf.write(item, arcname=str(arcname))
    else:
        archive = dist_dir / f"{base_name}.tar.gz"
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
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.skip_translations_check:
        verify_translations()
    compiled = compile_translations()
    print(f"已编译翻译: {', '.join(path.name for path in compiled)}")
    if args.prepare_only:
        return 0

    if find_spec("PyInstaller") is None:
        print(
            "未安装 PyInstaller。请先执行: .venv/bin/python -m pip install -e \".[package]\"",
            file=sys.stderr,
        )
        return 2

    dist_dir = args.dist_dir.resolve()
    work_dir = args.work_dir.resolve()
    bundle_dir = dist_dir / "frame2x-app"
    if args.clean:
        shutil.rmtree(bundle_dir, ignore_errors=True)
        shutil.rmtree(work_dir, ignore_errors=True)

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

    result = subprocess.run(cmd, check=False, cwd=str(ROOT))
    if result.returncode != 0:
        return result.returncode

    copy_distribution_docs(bundle_dir)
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
