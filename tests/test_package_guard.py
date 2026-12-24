"""Verification checks for built distribution directories and build helpers."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_package
import package_guard


def _write_build_info(root: Path) -> None:
    payload = {
        "app": "frame2x-app",
        "version": build_package.__version__,
        "platform": "test",
        "platform_tag": build_package.archive_platform_tag(),
        "python": "3.12.0",
        "release_python": "3.12",
        "pyinstaller": "6.22.3",
        "pyside6": "6.12.0",
        "source_commit": "test",
        "source_dirty": False,
        "built_at": "2026-12-10T00:00:00+00:00",
    }
    (root / "build-info.json").write_text(
        json.dumps(payload, indent=2) + "\n", encoding="utf-8"
    )


def _create_valid_bundle(root: Path, *, windows: bool = False) -> Path:
    suffix = ".exe" if windows else ""
    root.mkdir(parents=True, exist_ok=True)
    for exe in ("frame2x-app", "frame2x-run"):
        (root / f"{exe}{suffix}").write_text("bin", encoding="utf-8")
    for doc in ("LICENSE", "README.md", "THIRD_PARTY_LICENSES.md"):
        (root / doc).write_text("doc", encoding="utf-8")
    docs_dir = root / "docs"
    docs_dir.mkdir()
    for doc in package_guard.REQUIRED_DOC_DIR_FILES:
        (docs_dir / doc).write_text("doc", encoding="utf-8")
    licenses_dir = root / "licenses"
    for relative in package_guard.REQUIRED_LICENSE_FILES:
        target = licenses_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("license", encoding="utf-8")
    if not windows:
        (root / "frame2x-app.desktop").write_text("desktop", encoding="utf-8")
    _write_build_info(root)

    internal = root / "_internal"
    manifest = internal / "frame2x" / "i18n" / "locales.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(
        json.dumps(
            {
                "source": {"code": "zh_CN", "label": "简体中文"},
                "fallback": "en_US",
                "translations": [{"code": "en_US", "label": "English"}],
            }
        ),
        encoding="utf-8",
    )
    for relative in (
        Path("frame2x/i18n/en_US/gui.ts"),
        Path("frame2x/i18n/en_US/gui.qm"),
        Path("frame2x/gui/assets/frame2x.png"),
        Path("presets/groups/extract-and-encode.json"),
        Path("presets/groups/interpolate-upscale.json"),
    ):
        target = internal / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("asset", encoding="utf-8")
    return root


def test_package_guard_accepts_valid_linux_and_windows_bundles(tmp_path):
    linux_bundle = _create_valid_bundle(tmp_path / "linux", windows=False)
    windows_bundle = _create_valid_bundle(tmp_path / "win", windows=True)

    assert package_guard.verify_bundle(linux_bundle) == []
    assert package_guard.verify_bundle(windows_bundle) == []
    assert package_guard.main([str(linux_bundle)]) == 0


def test_package_guard_rejects_external_tools_and_models(tmp_path):
    bundle = _create_valid_bundle(tmp_path / "dist")
    tools_dir = bundle / "tools" / "rife-ncnn-vulkan"
    tools_dir.mkdir(parents=True)
    (tools_dir / "rife-ncnn-vulkan").write_text("bin", encoding="utf-8")
    (tools_dir / "flow.param").write_text("param", encoding="utf-8")
    (bundle / "_internal" / "weights.bin").write_text("bin", encoding="utf-8")
    (bundle / "_internal" / "ffmpeg.exe").write_text("exe", encoding="utf-8")
    (bundle / "_internal" / "ac_cli.exe").write_text("exe", encoding="utf-8")

    problems = package_guard.verify_bundle(bundle)
    joined = "\n".join(problems)
    assert "tools" in joined
    assert "rife-ncnn-vulkan" in joined
    assert "flow.param" in joined
    assert "weights.bin" in joined
    assert "ffmpeg.exe" in joined
    assert "ac_cli.exe" in joined
    assert package_guard.main([str(bundle)]) == 1


def test_package_guard_rejects_bloated_qt_and_missing_assets(tmp_path):
    bundle = _create_valid_bundle(tmp_path / "dist")
    (bundle / "_internal" / "frame2x" / "i18n" / "en_US" / "gui.qm").unlink()
    (bundle / "_internal" / "Qt6WebEngineCore.dll").write_text("dll", encoding="utf-8")
    qpdf = bundle / "_internal" / "PySide6" / "plugins" / "imageformats" / "qpdf.dll"
    qpdf.parent.mkdir(parents=True)
    qpdf.write_text("dll", encoding="utf-8")
    vkb = (
        bundle
        / "_internal"
        / "PySide6"
        / "Qt"
        / "plugins"
        / "platforminputcontexts"
        / "libqtvirtualkeyboardplugin.so"
    )
    vkb.parent.mkdir(parents=True)
    vkb.write_text("plugin", encoding="utf-8")
    vkb_lib = (
        bundle
        / "_internal"
        / "PySide6"
        / "Qt"
        / "lib"
        / "libQt6VirtualKeyboard.so.6"
    )
    vkb_lib.parent.mkdir(parents=True)
    vkb_lib.write_text("lib", encoding="utf-8")
    (bundle / ".docs").mkdir()

    problems = package_guard.verify_bundle(bundle)
    joined = "\n".join(problems)
    assert "frame2x/i18n/en_US/gui.qm" in joined
    assert "Qt6WebEngineCore.dll" in joined
    assert "qpdf.dll" in joined
    assert "libqtvirtualkeyboardplugin.so" in joined
    assert "libQt6VirtualKeyboard.so.6" in joined
    assert ".docs" in joined


def test_package_guard_requires_linux_desktop_and_build_info(tmp_path):
    bundle = _create_valid_bundle(tmp_path / "dist")
    (bundle / "frame2x-app.desktop").unlink()
    (bundle / "build-info.json").write_text("{}\n", encoding="utf-8")

    problems = package_guard.verify_bundle(bundle)
    joined = "\n".join(problems)
    assert "frame2x-app.desktop" in joined
    assert "构建信息缺少字段" in joined


def test_package_guard_requires_bundled_docs_tree(tmp_path):
    bundle = _create_valid_bundle(tmp_path / "dist")
    (bundle / "docs" / "tools.md").unlink()

    problems = package_guard.verify_bundle(bundle)
    assert any("docs/tools.md" in problem for problem in problems)

    (bundle / "docs" / "tools.md").write_text("doc", encoding="utf-8")
    for child in (bundle / "docs").iterdir():
        child.unlink()
    (bundle / "docs").rmdir()

    problems = package_guard.verify_bundle(bundle)
    assert any("docs/" in problem for problem in problems)


def test_package_guard_requires_license_files(tmp_path):
    bundle = _create_valid_bundle(tmp_path / "dist")
    (bundle / "licenses" / "libwebp" / "LICENSE.txt").unlink()

    problems = package_guard.verify_bundle(bundle)
    assert any(
        "licenses/libwebp/LICENSE.txt" in problem for problem in problems
    )

    shutil.rmtree(bundle / "licenses")
    problems = package_guard.verify_bundle(bundle)
    assert any("licenses/" in problem for problem in problems)


def test_build_package_prepare_only_compiles_registered_qm(tmp_path):
    source_dir = tmp_path / "source"
    locale_dir = source_dir / "en_US"
    locale_dir.mkdir(parents=True)
    (source_dir / "locales.json").write_text(
        json.dumps(
            {
                "source": {"code": "zh_CN", "label": "简体中文"},
                "fallback": "en_US",
                "translations": [{"code": "en_US", "label": "English"}],
            }
        ),
        encoding="utf-8",
    )
    draft_dir = source_dir / "fr_FR"
    draft_dir.mkdir()
    (draft_dir / "gui.ts").write_text("draft", encoding="utf-8")
    output_dir = tmp_path / "output"
    qm_copy = output_dir / "en_US" / "gui.qm"
    ts_src = ROOT / "src" / "frame2x" / "i18n" / "en_US" / "gui.ts"
    tmp_ts = locale_dir / "gui.ts"
    tmp_ts.write_text(ts_src.read_text(encoding="utf-8"), encoding="utf-8")

    compiled = build_package.compile_translations(source_dir, output_dir)
    assert compiled == [qm_copy]
    assert qm_copy.is_file()
    assert qm_copy.stat().st_size > 0
    assert not tmp_ts.with_suffix(".qm").exists()
    assert not (output_dir / "fr_FR" / "gui.qm").exists()


def test_copy_distribution_docs_satisfies_guard_with_staged_bundle(tmp_path):
    bundle = _create_valid_bundle(tmp_path / "bundle", windows=os.name == "nt")
    docs = ["LICENSE", "README.md", "THIRD_PARTY_LICENSES.md"]
    if (bundle / "frame2x-app.desktop").is_file():
        docs.append("frame2x-app.desktop")
    for doc in docs:
        (bundle / doc).unlink()
    for doc in (bundle / "docs").iterdir():
        doc.unlink()
    (bundle / "docs").rmdir()
    shutil.rmtree(bundle / "licenses")

    build_package.copy_distribution_docs(bundle)

    assert package_guard.verify_bundle(bundle) == []
    assert (bundle / "docs" / "tools.md").is_file()
    assert (bundle / "licenses" / "Qt" / "LGPL-3.0-only.txt").is_file()
    assert (bundle / "licenses" / "FFmpeg" / "ffmpeg-attribution.json").is_file()
    assert not (bundle / "TOOLS_README.txt").exists()
    assert not (bundle / "THIRD_PARTY_LICENSES.txt").exists()


def test_clean_previous_archives_removes_current_platform_archives(tmp_path):
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    archive = build_package.archive_path(dist_dir, "0.0.1")
    checksum = archive.with_name(archive.name + ".sha256")
    archive.write_text("old", encoding="utf-8")
    checksum.write_text("old", encoding="utf-8")
    keep = dist_dir / "keep.txt"
    keep.write_text("keep", encoding="utf-8")

    removed = build_package.clean_previous_archives(dist_dir)

    assert set(removed) == {archive, checksum}
    assert not archive.exists()
    assert not checksum.exists()
    assert keep.is_file()


def test_write_build_info_records_release_toolchain(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()

    path = build_package.write_build_info(bundle)
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["app"] == "frame2x-app"
    assert payload["version"] == build_package.__version__
    assert payload["release_python"] == "3.12"
    assert payload["platform_tag"] == build_package.archive_platform_tag()
    assert set(package_guard.REQUIRED_BUILD_INFO_KEYS) <= payload.keys()


def test_release_python_check_is_explicit():
    assert build_package.release_python_error((3, 12, 10)) is None
    error = build_package.release_python_error((3, 14, 4))
    assert error is not None
    assert "3.12" in error
    assert "3.14" in error


def test_package_guard_requires_locale_manifest(tmp_path):
    bundle = _create_valid_bundle(tmp_path / "dist")
    manifest = bundle / "_internal" / "frame2x" / "i18n" / "locales.json"
    manifest.unlink()

    problems = package_guard.verify_bundle(bundle)

    assert any("locales.json" in problem for problem in problems)


def test_package_guard_rejects_unregistered_locale_resources(tmp_path):
    bundle = _create_valid_bundle(tmp_path / "dist")
    draft = bundle / "_internal" / "frame2x" / "i18n" / "fr_FR"
    draft.mkdir()
    (draft / "gui.ts").write_text("draft", encoding="utf-8")

    problems = package_guard.verify_bundle(bundle)

    assert any("未注册语言" in problem and "fr_FR" in problem for problem in problems)
