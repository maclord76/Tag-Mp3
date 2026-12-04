# -*- mode: python ; coding: utf-8 -*-

import os
import sys
from pathlib import Path

# Resolve native dependencies from Python and Windows, independently of the
# DLL directories that the application used to launch PyInstaller adds to PATH.
windows_dir = Path(os.environ["SystemRoot"])
os.environ["PATH"] = os.pathsep.join(map(str, (
    Path(sys.base_prefix),
    windows_dir / "System32",
    windows_dir,
)))

a = Analysis(
    ['gui.py'],
    pathex=[],
    binaries=[],
    datas=[('styles.qss', '.')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='Tagger',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
