#!/bin/bash
# Agentic AI Trader — PAPER TRADING ONLY (simulated money, no real orders)
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
fi
.venv/bin/python demo.py
.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8000
