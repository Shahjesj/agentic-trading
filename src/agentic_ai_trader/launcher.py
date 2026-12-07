"""One-click launcher for the Agentic AI Trader exe.

When the app is packaged with PyInstaller this module is the entry point.
It:
  1. loads ``.env`` from the folder the exe lives in (and the working
     directory) — API keys come from there, never baked into the binary;
  2. starts the FastAPI server on 127.0.0.1:8000 in a background thread;
  3. waits until /api/health answers, then opens the dashboard in the
     default browser;
  4. prints clear console messages and shuts down cleanly on Ctrl+C.

Kept dependency-free (stdlib only) so it works in the frozen binary.
``app`` is imported lazily inside ``start_server`` so importing this module
never starts a server — that also keeps the unit tests fast.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser

HOST = "127.0.0.1"
PORT = 8000


def load_dotenv_file(path: str) -> dict:
    """Load ``KEY=VALUE`` lines from a .env file into os.environ.

    Existing environment variables are never overwritten (a real env var
    always wins over the file). Lines starting with ``#`` and blank lines
    are ignored; values may be quoted with single or double quotes.
    Returns the dict of variables actually set from the file.
    """
    loaded: dict = {}
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return loaded
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value
            loaded[key] = value
    return loaded


def find_env_file() -> str | None:
    """Locate the .env file to load: exe folder first, then cwd, then
    (source checkout) the project root. Returns None if there is none."""
    candidates = []
    if getattr(sys, "frozen", False):
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(sys.executable)), ".env"))
    candidates.append(os.path.join(os.getcwd(), ".env"))
    # project root (two levels up from this file's package dir) — dev only
    candidates.append(
        os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            ".env",
        )
    )
    seen: set = set()
    for path in candidates:
        path = os.path.normpath(path)
        if path not in seen:
            seen.add(path)
            if os.path.isfile(path):
                return path
    return None


def wait_for_health(url: str, timeout: float = 30.0) -> bool:
    """Poll ``url`` until it returns HTTP 200 or the timeout elapses."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.5)
    return False


def start_server(port: int = PORT):
    """Start the FastAPI app with uvicorn in a background thread.

    Returns ``(server, thread)``. Call ``server.should_exit = True`` and
    ``thread.join()`` to stop it cleanly.
    """
    # Import here (after .env loading) so Settings() sees the env vars.
    import uvicorn

    import app as app_module

    config = uvicorn.Config(
        app_module.app, host=HOST, port=port, log_level="warning"
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return server, thread


def stop_server(server, thread, timeout: float = 10.0) -> None:
    server.should_exit = True
    thread.join(timeout=timeout)


def main(port: int = PORT, open_browser: bool = True) -> int:
    # Print status lines immediately (stdout is block-buffered when the
    # exe is double-clicked / output is redirected).
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass
    print("=" * 60, flush=True)
    print("  Agentic AI Trader  —  PAPER TRADING ONLY")
    print("  Simulated money. No real orders. No broker connected.")
    print("=" * 60)

    env_path = find_env_file()
    if env_path:
        loaded = load_dotenv_file(env_path)
        names = ", ".join(sorted(loaded)) if loaded else "(no new keys)"
        print(f"Loaded settings from: {env_path}")
        print(f"Keys set from .env: {names}")
    else:
        print("No .env file found — running with no API keys (local mode).")
        print("To add keys, copy .env.example to .env next to this exe")
        print("and fill in GEMINI_API_KEY / OPENAI_API_KEY / etc.")

    print(f"\nStarting server on http://{HOST}:{port} ...")
    server, thread = start_server(port)
    url = f"http://{HOST}:{port}"
    if wait_for_health(f"{url}/api/health", timeout=30.0):
        print(f"Server is up: {url}")
        print("Opening the dashboard in your browser ...")
        if open_browser:
            webbrowser.open(url)
    else:
        print(f"ERROR: server did not answer at {url}/api/health within 30 s.")
        print("Check the messages above and try again.")
        stop_server(server, thread)
        return 1

    print("\nTrader is running. Press Ctrl+C to stop.")
    print("Your data stays on this computer; nothing is uploaded anywhere.")
    try:
        while thread.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nStopping ...")
    stop_server(server, thread)
    print("Stopped. Goodbye.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
