"""PyInstaller entry point for the Agentic AI Trader exe.

Thin wrapper: puts ``src/`` on the path, then runs the launcher
(starts the server, opens the dashboard in the browser).
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from agentic_ai_trader.launcher import main

if __name__ == "__main__":
    raise SystemExit(main())
