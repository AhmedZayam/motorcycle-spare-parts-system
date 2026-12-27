# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller one-directory build for the single-user Collective Edition."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_all

ROOT = Path(SPECPATH).resolve()

datas = [
    (str(ROOT / "app" / "fonts"), "app/fonts"),
    (
        str(ROOT / "database" / "shop_collective_template_v204.db"),
        "database",
    ),
    (
        str(ROOT / "app" / "investor_portal_assets"),
        "app/investor_portal_assets",
    ),
]
binaries = []
hiddenimports = []

# ReportLab loads fonts, encodings and some helper modules dynamically.
reportlab_datas, reportlab_binaries, reportlab_hidden = collect_all("reportlab")
datas += reportlab_datas
binaries += reportlab_binaries
hiddenimports += reportlab_hidden

# Cryptography's backend contains native extension modules and runtime data.
crypto_datas, crypto_binaries, crypto_hidden = collect_all("cryptography")
datas += crypto_datas
binaries += crypto_binaries
hiddenimports += crypto_hidden

# Pillow supports customer-supplied company logos in PDF invoices.
pillow_datas, pillow_binaries, pillow_hidden = collect_all("PIL")
datas += pillow_datas
binaries += pillow_binaries
hiddenimports += pillow_hidden

a = Analysis(
    [str(ROOT / "run_collective.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "fastapi",
        "uvicorn",
        "psycopg",
        "psycopg_pool",
        "pydantic",
        "httpx",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MotorcycleSpareParts",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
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
    name="MotorcycleSpareParts",
)
