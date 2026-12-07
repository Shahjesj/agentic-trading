@echo off
REM Agentic AI Trader — PAPER TRADING ONLY (simulated money, no real orders)
REM Double-click this file to run the trader from source on Windows.
REM No Python install needed if you use the .exe from GitHub Releases instead.
cd /d "%~dp0"
if not exist .venv (
  python -m venv .venv
  .venv\Scripts\pip install -q -r requirements.txt
)
.venv\Scripts\python demo.py
.venv\Scripts\python -m uvicorn app:app --host 127.0.0.1 --port 8000
