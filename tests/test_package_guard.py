"""Verification checks for built distribution directories and build helpers."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_package
import package_guard


def _create_valid_bundle(root: Path, *, windows: bool = False) -> Path:
    suffix = ".exe" if windows else ""
    root.mkdir(parents=True, exist_ok=True)
    for exe in ("frame2x-app", "frame2x-run"):
        (root / f"{exe}{suffix}").write_text("bin", encoding="utf-8")
    for doc in ("LICENSE", "THIRD_PARTY_LICENSES.txt", "TOOLS_README.txt"):
        (root / doc).write_text("doc", encoding="utf-8")

    internal = root / "_internal"
    for relative in (
        Path("frame2x/gui/i18n/frame2x_en.qm"),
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
    (bundle / "_internal" / "ffmpeg.exe").write_text("exe", encoding="utf-8")

    problems = package_guard.verify_bundle(bundle)
    joined = "\n".join(problems)
    assert "tools" in joined
    assert "rife-ncnn-vulkan" in joined
    assert "flow.param" in joined
    assert "ffmpeg.exe" in joined
    assert package_guard.main([str(bundle)]) == 1


def test_package_guard_rejects_bloated_qt_and_missing_assets(tmp_path):
    bundle = _create_valid_bundle(tmp_path / "dist")
    (bundle / "_internal" / "frame2x" / "gui" / "i18n" / "frame2x_en.qm").unlink()
    (bundle / "_internal" / "Qt6WebEngineCore.dll").write_text("dll", encoding="utf-8")
    (bundle / ".docs").mkdir()

    problems = package_guard.verify_bundle(bundle)
    joined = "\n".join(problems)
    assert "frame2x_en.qm" in joined
    assert "Qt6WebEngineCore.dll" in joined
    assert ".docs" in joined


def test_build_package_prepare_only_compiles_qm(tmp_path, monkeypatch):
    qm_copy = tmp_path / "frame2x_en.qm"
    ts_src = ROOT / "src" / "frame2x" / "gui" / "i18n" / "frame2x_en.ts"
    tmp_ts = tmp_path / "frame2x_en.ts"
    tmp_ts.write_text(ts_src.read_text(encoding="utf-8"), encoding="utf-8")

    compiled = build_package.compile_translations(tmp_path)
    assert compiled == [qm_copy]
    assert qm_copy.is_file()
    assert qm_copy.stat().st_size > 0


def test_copy_distribution_docs_satisfies_guard_with_staged_bundle(tmp_path):
    bundle = _create_valid_bundle(tmp_path / "bundle")
    for doc in ("LICENSE", "THIRD_PARTY_LICENSES.txt", "TOOLS_README.txt"):
        (bundle / doc).unlink()

    build_package.copy_distribution_docs(bundle)

    assert package_guard.verify_bundle(bundle) == []
