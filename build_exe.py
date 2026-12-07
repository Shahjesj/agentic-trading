#!/usr/bin/env python3
"""Build the Agentic AI Trader one-file executable with PyInstaller.

Usage:
    python build_exe.py            # builds dist/AgenticAITrader[.exe]

A Windows .exe cannot be built on Linux/macOS — the GitHub Actions
workflow (.github/workflows/build-exe.yml) builds it on a Windows
runner when you push a tag like v1.0.0.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    print("Building Agentic AI Trader executable ...")
    cmd = [sys.executable, "-m", "PyInstaller", "--clean", "--noconfirm", "trader.spec"]
    result = subprocess.run(cmd, cwd=HERE)
    if result.returncode != 0:
        print("Build FAILED.")
        return result.returncode
    name = "AgenticAITrader.exe" if sys.platform.startswith("win") else "AgenticAITrader"
    path = os.path.join(HERE, "dist", name)
    if os.path.exists(path):
        size_mb = os.path.getsize(path) / (1024 * 1024)
        print(f"Built: {path} ({size_mb:.1f} MB)")
        print("Run it: double-click it (or ./dist/" + name + ") — the dashboard opens in your browser.")
        print("API keys go in a .env file next to the exe (see .env.example).")
    else:
        print(f"Build finished but {path} was not found.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
