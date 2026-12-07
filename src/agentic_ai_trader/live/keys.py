"""Broker-key storage: keys go into the local ``.env`` file ONLY.

- Never into git (``.env`` is gitignored), never into config.json,
  never into logs (values are redacted with ``providers.redact``).
- The dashboard "Connect broker" form posts keys here; this module
  writes them as ``KEY=VALUE`` lines, preserving every other line in
  the file. Keys are also set in ``os.environ`` for the running process
  so the adapter can use them immediately.
"""
from __future__ import annotations

import os

from ..config import _base_dir
from ..providers import redact

BROKER_KEY_FIELDS = {
    "alpaca": [
        ("APCA_API_KEY_ID", "Alpaca key ID"),
        ("APCA_API_SECRET_KEY", "Alpaca secret key"),
    ],
    "zerodha": [
        ("KITE_API_KEY", "Kite API key"),
        ("KITE_ACCESS_TOKEN", "Kite access token (expires daily)"),
    ],
}

# Backwards-compatible aliases accepted by the Alpaca adapter.
ALPACA_ALIASES = {"APCA_API_KEY_ID": "ALPACA_API_KEY",
                  "APCA_API_SECRET_KEY": "ALPACA_API_SECRET"}


def env_path(base_dir: str | None = None) -> str:
    return os.path.join(base_dir or _base_dir(), ".env")


def save_keys(updates: dict, base_dir: str | None = None) -> str:
    """Write ``updates`` (name -> value) into the .env file, preserving
    all other lines. Returns the path written. Values are never logged."""
    path = env_path(base_dir)
    lines: list[str] = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
    seen: set[str] = set()
    out: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        if "=" in stripped and not stripped.startswith("#"):
            key = stripped.partition("=")[0].strip()
            if key in updates:
                out.append(f"{key}={updates[key]}\n")
                seen.add(key)
                continue
        out.append(raw)
    for key, value in updates.items():
        if key not in seen:
            out.append(f"{key}={value}\n")
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(out)
    for key, value in updates.items():
        os.environ[key] = value
    return path


def keys_configured(broker: str) -> dict:
    """Which of the broker's key fields are set (values never included)."""
    return {name: bool(os.environ.get(name))
            for name, _ in BROKER_KEY_FIELDS.get(broker, [])}


def safe_detail(detail: str) -> str:
    """Redact any key value that may have leaked into a broker message."""
    return redact(detail)
