# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir --windowed build specification for TelemetryStudio (Windows)."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent

datas = []
binaries = []

# Bundle .cube LUTs, Gyroflow lens profiles, and read-only assets
assets_luts = ROOT / "assets" / "luts"
if assets_luts.is_dir():
    datas.append((str(assets_luts), "assets/luts"))

assets_lenses = ROOT / "assets" / "lens_profiles"
if assets_lenses.is_dir():
    datas.append((str(assets_lenses), "assets/lens_profiles"))

for icon_name in ("icon.ico", "icon.png"):
    icon_file = ROOT / "assets" / icon_name
    if icon_file.is_file():
        datas.append((str(icon_file), "assets"))

# Bundle ffmpeg.exe & ffprobe.exe from bin/ when present
bin_dir = ROOT / "bin"
for exe_name in ("ffmpeg.exe", "ffprobe.exe"):
    exe_path = bin_dir / exe_name
    if exe_path.is_file():
        binaries.append((str(exe_path), "bin"))

# Bundle portable Gyroflow CLI folder verbatim into _internal/bin/gyroflow/
# (kept in datas so Gyroflow's own DLLs & lens profiles stay isolated from PySide6)
gyroflow_dir = bin_dir / "gyroflow"
if (gyroflow_dir / "Gyroflow.exe").is_file():
    datas.append((str(gyroflow_dir), "bin/gyroflow"))

datas += collect_data_files("garmin_fit_sdk")
hiddenimports = collect_submodules("garmin_fit_sdk")

icon_ico = ROOT / "assets" / "icon.ico"

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "scipy", "IPython"],
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TelemetryStudio",
    icon=str(icon_ico) if icon_ico.is_file() else None,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # --windowed: no console window on Windows
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TelemetryStudio",
)
