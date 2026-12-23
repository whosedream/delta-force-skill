# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for portable one-click DeltaForceHelper.exe (--onedir)."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).resolve()

datas = [
    (str(ROOT / "games"), "games"),
    (str(ROOT / "config.production.example.json"), "."),
    (str(ROOT / ".env.example"), "."),
]
if (ROOT / "web").exists():
    datas.append((str(ROOT / "web"), "web"))

binaries = []
hiddenimports = [
    "automation",
    "control_panel",
    "production",
    "sale_test",
    "win32api",
    "win32con",
    "win32event",
    "win32gui",
    "win32process",
    "win32ts",
    "win32ui",
    "pywintypes",
    "cv2",
    "PIL",
    "psutil",
    "dotenv",
    "requests",
    "truststore",
    "yaml",
    "omegaconf",
    "pyclipper",
    "shapely",
    *collect_submodules("scripts"),
]

for pkg in ("rapidocr", "onnxruntime"):
    pkg_datas, pkg_bins, pkg_hidden = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_bins
    hiddenimports += pkg_hidden

a = Analysis(
    [str(ROOT / "app_entry.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "mypy", "ruff"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DeltaForceHelper",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    uac_admin=True,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="DeltaForceHelper",
)
