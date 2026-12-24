#!/usr/bin/env python3
"""Verify that a built distribution bundle contains required assets and no forbidden files."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

FORBIDDEN_TOOL_NAMES = frozenset(
    {
        "ffmpeg",
        "ffmpeg.exe",
        "ffprobe",
        "ffprobe.exe",
        "rife-ncnn-vulkan",
        "rife-ncnn-vulkan.exe",
        "realcugan-ncnn-vulkan",
        "realcugan-ncnn-vulkan.exe",
        "ac_cli",
        "ac_cli.exe",
        "anime4kcpp",
        "anime4kcpp.exe",
    }
)

FORBIDDEN_ROOT_DIRS = frozenset(
    {
        ".docs",
        ".git",
        ".pytest_cache",
        ".ruff_cache",
        ".tmp",
        ".tools",
        ".venv",
        "outputs",
        "tests",
        "tools",
        "workspaces",
    }
)

FORBIDDEN_ANY_DIRS = frozenset({".git", ".tools", ".venv", "tools"})

FORBIDDEN_QT_PREFIXES = (
    "qt6webengine",
    "qtwebengine",
    "libqt6webengine",
    "qt6pdf",
    "qtpdf",
    "libqt6pdf",
    "qpdf",
    "libqpdf",
    "qt6virtualkeyboard",
    "qtvirtualkeyboard",
    "libqt6virtualkeyboard",
    "libqtvirtualkeyboard",
)

FORBIDDEN_MODEL_SUFFIXES = (".param", ".bin")

REQUIRED_DOCS = (
    "LICENSE",
    "README.md",
    "THIRD_PARTY_LICENSES.md",
    "build-info.json",
)
REQUIRED_DOC_DIR_FILES = (
    "architecture.md",
    "development.md",
    "i18n.md",
    "plugins.md",
    "tools.md",
    "usage.md",
)
REQUIRED_LICENSE_FILES = (
    Path("Qt") / "LGPL-3.0-only.txt",
    Path("Qt") / "GPL-3.0-only.txt",
    Path("Python") / "LICENSE.txt",
    Path("PyInstaller") / "COPYING.txt",
    Path("libjpeg-turbo") / "LICENSE.txt",
    Path("libjpeg-turbo") / "IJG.txt",
    Path("libwebp") / "LICENSE.txt",
    Path("libtiff") / "LICENSE.txt",
    Path("OpenSSL") / "LICENSE.txt",
    Path("FFmpeg") / "ffmpeg-attribution.json",
    Path("FFmpeg") / "LICENSE.LGPL-2.1-or-later.txt",
    Path("FFmpeg") / "LICENSE.BSD-2-Clause.txt",
    Path("FFmpeg") / "LICENSE.BSD-3-Clause.txt",
    Path("FFmpeg") / "LICENSE.BSD-Source-Code.txt",
    Path("FFmpeg") / "LICENSE.BSL-1.0.txt",
    Path("FFmpeg") / "LICENSE.IJG.txt",
    Path("FFmpeg") / "LICENSE.ISC.txt",
    Path("FFmpeg") / "LICENSE.MIT.txt",
    Path("FFmpeg") / "LICENSE.MPL-2.0.txt",
    Path("FFmpeg") / "LICENSE.Zlib.txt",
)
REQUIRED_LINUX_DOCS = ("frame2x-app.desktop",)
REQUIRED_EXECUTABLES = ("frame2x-app", "frame2x-run")
REQUIRED_BUILD_INFO_KEYS = frozenset(
    {
        "app",
        "version",
        "platform",
        "platform_tag",
        "python",
        "release_python",
        "pyinstaller",
        "pyside6",
        "source_commit",
        "source_dirty",
        "built_at",
    }
)
SOURCE_ICON_PATH = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "frame2x"
    / "gui"
    / "assets"
    / "frame2x.png"
)
REQUIRED_INTERNAL_FILES = (
    Path("presets") / "groups" / "extract-and-encode.json",
    Path("presets") / "groups" / "interpolate-upscale.json",
)


def _has_executable(bundle_dir: Path, name: str) -> bool:
    return any((bundle_dir / candidate).is_file() for candidate in (name, f"{name}.exe"))


def _has_bundled_file(bundle_dir: Path, relative: Path) -> bool:
    candidates = (bundle_dir / "_internal" / relative, bundle_dir / relative)
    return any(path.is_file() for path in candidates)


def _bundled_file(bundle_dir: Path, relative: Path) -> Path | None:
    for candidate in (bundle_dir / "_internal" / relative, bundle_dir / relative):
        if candidate.is_file():
            return candidate
    return None


def _verify_i18n_resources(bundle_dir: Path) -> list[str]:
    """Verify the manifest and every registered Qt translation resource."""
    manifest_path = _bundled_file(
        bundle_dir, Path("frame2x") / "i18n" / "locales.json"
    )
    if manifest_path is None:
        return ["缺少内置资源: frame2x/i18n/locales.json"]
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return [f"语言清单不可读取: {exc}"]
    translations = payload.get("translations") if isinstance(payload, dict) else None
    if not isinstance(translations, list) or not translations:
        return ["语言清单缺少已注册语言"]
    codes: list[str] = []
    problems: list[str] = []
    for index, item in enumerate(translations, start=1):
        code = item.get("code") if isinstance(item, dict) else None
        if not isinstance(code, str) or not code:
            problems.append(f"语言清单第 {index} 项缺少有效代码")
            continue
        codes.append(code)
        for filename in ("gui.ts", "gui.qm"):
            relative = Path("frame2x") / "i18n" / code / filename
            if _bundled_file(bundle_dir, relative) is None:
                problems.append(f"缺少内置资源: {relative.as_posix()}")
    if len(codes) != len(set(codes)):
        problems.append("语言清单包含重复的语言代码")
    i18n_dir = manifest_path.parent
    registered = set(codes)
    for child in sorted(i18n_dir.iterdir()):
        if not child.is_dir() or child.name in registered:
            continue
        if any(
            (child / name).is_file()
            for name in ("gui.ts", "gui.qm", "core.py", "locale.json")
        ):
            problems.append(f"包含未注册语言的翻译资源: {child.name}")
    return problems


def _is_windows_bundle(bundle_dir: Path) -> bool:
    return any(
        (bundle_dir / f"{name}.exe").is_file() for name in REQUIRED_EXECUTABLES
    )


def _verify_build_info(bundle_dir: Path) -> list[str]:
    path = bundle_dir / "build-info.json"
    if not path.is_file():
        return ["缺少构建信息: build-info.json"]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return [f"构建信息不可读取: build-info.json ({exc})"]
    if not isinstance(payload, dict):
        return ["构建信息格式无效: build-info.json 必须是对象"]
    missing = sorted(REQUIRED_BUILD_INFO_KEYS - payload.keys())
    if missing:
        return [f"构建信息缺少字段: {', '.join(missing)}"]
    return []


def verify_bundle(bundle_dir: str | Path) -> list[str]:
    """Return a list of packaging policy violations for *bundle_dir*."""
    root = Path(bundle_dir)
    if not root.is_dir():
        return [f"打包输出目录不存在: {root}"]

    problems: list[str] = []

    for exe_name in REQUIRED_EXECUTABLES:
        if not _has_executable(root, exe_name):
            problems.append(f"缺少可执行入口: {exe_name}(.exe)")

    for doc_name in REQUIRED_DOCS:
        if not (root / doc_name).is_file():
            problems.append(f"缺少分发文档: {doc_name}")
    docs_dir = root / "docs"
    if not docs_dir.is_dir():
        problems.append("缺少分发文档目录: docs/")
    else:
        for doc_name in REQUIRED_DOC_DIR_FILES:
            if not (docs_dir / doc_name).is_file():
                problems.append(f"缺少分发文档: docs/{doc_name}")
    licenses_dir = root / "licenses"
    if not licenses_dir.is_dir():
        problems.append("缺少分发许可证目录: licenses/")
    else:
        for relative in REQUIRED_LICENSE_FILES:
            if not (licenses_dir / relative).is_file():
                problems.append(
                    f"缺少许可证文件: licenses/{relative.as_posix()}"
                )
    if not _is_windows_bundle(root):
        for doc_name in REQUIRED_LINUX_DOCS:
            if not (root / doc_name).is_file():
                problems.append(f"缺少 Linux 分发文件: {doc_name}")
    problems.extend(_verify_build_info(root))

    problems.extend(_verify_i18n_resources(root))
    required_files = list(REQUIRED_INTERNAL_FILES)
    if SOURCE_ICON_PATH.is_file():
        required_files.append(Path("frame2x") / "gui" / "assets" / "frame2x.png")
    for relative in required_files:
        if not _has_bundled_file(root, relative):
            problems.append(f"缺少内置资源: {relative.as_posix()}")

    for child in sorted(root.iterdir()):
        if child.is_dir() and child.name.lower() in FORBIDDEN_ROOT_DIRS:
            problems.append(f"不应包含开发/外置目录: {child.name}")
    internal = root / "_internal"
    if internal.is_dir() and (internal / "tests").exists():
        problems.append("不应在 _internal/ 中包含 tests/")

    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        name_lower = path.name.lower()
        if path.is_dir():
            if name_lower in FORBIDDEN_ANY_DIRS:
                problems.append(f"禁止打包外置工具或开发环境目录: {rel}")
            continue

        if name_lower in FORBIDDEN_TOOL_NAMES:
            problems.append(f"禁止随包分发外部二进制工具: {rel}")
        elif name_lower.endswith(FORBIDDEN_MODEL_SUFFIXES):
            problems.append(f"禁止随包分发模型文件: {rel}")
        elif name_lower.startswith(FORBIDDEN_QT_PREFIXES):
            problems.append(f"未排除冗余 Qt 模块: {rel}")

    return problems


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify frame2x-app distribution directory contents"
    )
    parser.add_argument("bundle_dir", type=Path, help="path to onedir bundle directory")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    problems = verify_bundle(args.bundle_dir)
    if problems:
        for problem in problems:
            print(f"[ERROR] {problem}", file=sys.stderr)
        return 1
    print(f"Package guard passed: {args.bundle_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
