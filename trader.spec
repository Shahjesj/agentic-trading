# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the Agentic AI Trader one-file executable.

Build locally (Linux binary only — a Windows .exe cannot be built on
Linux; GitHub Actions builds that, see .github/workflows/build-exe.yml):

    python -m pip install -r requirements.txt pyinstaller
    python build_exe.py        # or: pyinstaller trader.spec

Output: dist/AgenticAITrader (Linux) / dist/AgenticAITrader.exe (Windows).
"""
import os

from PyInstaller.utils.hooks import collect_all

block_cipher = None

# uvicorn's protocol implementations are imported dynamically, so collect
# the whole package; same for fastapi's routing bits.
_tmp = collect_all("uvicorn")
uvicorn_datas, uvicorn_binaries, uvicorn_hidden = _tmp[0], _tmp[1], _tmp[2]
_tmp = collect_all("fastapi")
fastapi_datas, fastapi_binaries, fastapi_hidden = _tmp[0], _tmp[1], _tmp[2]

a = Analysis(
    ["launcher.py"],
    pathex=[os.path.join(SPECPATH, "src")],
    binaries=uvicorn_binaries + fastapi_binaries,
    datas=[
        # dashboard (app.py reads static/index.html relative to itself)
        (os.path.join(SPECPATH, "static"), "static"),
        (os.path.join(SPECPATH, ".env.example"), "."),
    ]
    + uvicorn_datas
    + fastapi_datas,
    hiddenimports=[
        "app",
        "agentic_ai_trader.launcher",
        "uvicorn.logging",
        "uvicorn.loops.auto",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto",
        "yfinance",
        "feedparser",
        "pandas",
        "numpy",
        "httpx",
        "anyio",
        "starlette",
    ]
    + uvicorn_hidden
    + fastapi_hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "scipy", "torch", "tensorflow"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="AgenticAITrader",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,  # keep the console: the launcher prints status + Ctrl+C stops it
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
