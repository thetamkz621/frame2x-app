# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir spec for frame2x-app (GUI + headless CLI)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"
ASSETS = SRC / "frame2x" / "gui" / "assets"
I18N = SRC / "frame2x" / "i18n"
I18N_BUILD = Path(os.environ.get("FRAME2X_I18N_BUILD_DIR", ROOT / "build" / "i18n"))
I18N_MANIFEST = I18N / "locales.json"
I18N_DATA = json.loads(I18N_MANIFEST.read_text(encoding="utf-8"))
LOCALE_CODES = tuple(item["code"] for item in I18N_DATA["translations"])
CORE_I18N_IMPORTS = [f"frame2x.i18n.{code}.core" for code in LOCALE_CODES]
PRESETS = ROOT / "presets" / "groups"

EXCLUDES = [
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DRender",
    "PySide6.QtBluetooth",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtLocation",
    "PySide6.QtNfc",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtPositioning",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickControls2",
    "PySide6.QtQuickWidgets",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSpatialAudio",
    "PySide6.QtSql",
    "PySide6.QtStateMachine",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtTest",
    "PySide6.QtUiTools",
    "PySide6.QtWebChannel",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebSockets",
    "pytest",
    "ruff",
    "tkinter",
]

DATAS: list[tuple[str, str]] = [
    (str(I18N_MANIFEST), "frame2x/i18n"),
]
for locale_code in LOCALE_CODES:
    ts_file = I18N / locale_code / "gui.ts"
    qm_file = I18N_BUILD / locale_code / "gui.qm"
    if not ts_file.is_file() or not qm_file.is_file():
        raise RuntimeError(f"缺少已注册语言的翻译资源: {locale_code}")
    DATAS.append((str(ts_file), f"frame2x/i18n/{locale_code}"))
    DATAS.append((str(qm_file), f"frame2x/i18n/{locale_code}"))
for asset_file in sorted(ASSETS.glob("*")):
    if asset_file.is_file():
        DATAS.append((str(asset_file), "frame2x/gui/assets"))
for preset_file in sorted(PRESETS.glob("*.json")):
    DATAS.append((str(preset_file), "presets/groups"))

if sys.platform == "win32" and (ASSETS / "frame2x.ico").is_file():
    ICON_ARG = str(ASSETS / "frame2x.ico")
else:
    ICON_ARG = None

gui_a = Analysis(
    [str(ROOT / "packaging" / "entry_gui.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=DATAS,
    hiddenimports=CORE_I18N_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,
)

cli_a = Analysis(
    [str(ROOT / "packaging" / "entry_cli.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=[],
    hiddenimports=CORE_I18N_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,
)


def _without_unused_qt(entries):
    """Drop unused QtPdf and Qt Virtual Keyboard libraries and plugins."""

    markers = (
        "qt6pdf",
        "qtpdf",
        "qpdf",
        "qt6virtualkeyboard",
        "qtvirtualkeyboard",
    )
    return [
        entry
        for entry in entries
        if not any(marker in Path(entry[0]).name.lower() for marker in markers)
    ]


for _analysis in (gui_a, cli_a):
    _analysis.binaries = _without_unused_qt(_analysis.binaries)
    _analysis.datas = _without_unused_qt(_analysis.datas)

MERGE(
    (gui_a, "frame2x-app", "frame2x-app"),
    (cli_a, "frame2x-run", "frame2x-run"),
)

gui_pyz = PYZ(gui_a.pure)
cli_pyz = PYZ(cli_a.pure)

gui_exe = EXE(
    gui_pyz,
    gui_a.scripts,
    [],
    exclude_binaries=True,
    name="frame2x-app",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=ICON_ARG,
)

cli_exe = EXE(
    cli_pyz,
    cli_a.scripts,
    [],
    exclude_binaries=True,
    name="frame2x-run",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    icon=ICON_ARG,
)

coll = COLLECT(
    gui_exe,
    gui_a.binaries,
    gui_a.datas,
    cli_exe,
    cli_a.binaries,
    cli_a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="frame2x-app",
)
