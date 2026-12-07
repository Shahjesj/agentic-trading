"""Tests for the one-click executable packaging (launcher, .env, spec, workflow).

These cover the packaging layer only — the app itself is covered by the
other test files. No network is needed except the local server smoke test.
"""
import json
import os
import socket
import sys
import urllib.request

import pytest

from agentic_ai_trader.launcher import (
    find_env_file,
    load_dotenv_file,
    start_server,
    stop_server,
    wait_for_health,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_load_dotenv_parses_and_never_overwrites(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment line\n"
        "\n"
        "GEMINI_API_KEY=test-gemini-key\n"
        'OPENAI_API_KEY="sk-test-openai"\n'
        "EMPTY_VALUE=\n"
        "NO_EQUALS_LINE\n"
    )
    # a real env var must always win over the file
    monkeypatch.setenv("GEMINI_API_KEY", "real-key-from-env")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    loaded = load_dotenv_file(str(env_file))
    assert os.environ["GEMINI_API_KEY"] == "real-key-from-env"
    assert "GEMINI_API_KEY" not in loaded
    assert loaded["OPENAI_API_KEY"] == "sk-test-openai"
    assert os.environ["OPENAI_API_KEY"] == "sk-test-openai"
    assert loaded["EMPTY_VALUE"] == ""


def test_load_dotenv_missing_file_returns_empty():
    assert load_dotenv_file("/nonexistent/path/.env") == {}


def test_find_env_file_prefers_cwd(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=x\n")
    monkeypatch.chdir(tmp_path)
    found = find_env_file()
    assert found is not None
    assert os.path.normpath(found) == os.path.normpath(str(env_file))


def test_config_path_frozen_uses_exe_dir(tmp_path, monkeypatch):
    """When frozen, config.json must live next to the exe, not in _MEIPASS."""
    import importlib

    import agentic_ai_trader.config as config_mod

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "AgenticAITrader"))
    importlib.reload(config_mod)
    try:
        assert config_mod.CONFIG_PATH == str(tmp_path / "config.json")
        # and a Settings() there can actually save/load
        settings = config_mod.Settings(path=str(tmp_path / "config.json"))
        settings.data["starting_capital"] = 12345.0
        settings.save()
        assert json.loads((tmp_path / "config.json").read_text())["starting_capital"] == 12345.0
    finally:
        monkeypatch.delattr(sys, "frozen", raising=False)
        importlib.reload(config_mod)


def test_packaged_server_serves_health_and_dashboard():
    """Smoke test the exact path the exe uses: start_server + /api/health + /."""
    port = _free_port()
    server, thread = start_server(port)
    try:
        assert wait_for_health(f"http://127.0.0.1:{port}/api/health", timeout=20.0)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as resp:
            body = json.loads(resp.read())
        assert body["status"] == "ok"
        assert "PAPER TRADING ONLY" in body["mode"]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
            html = resp.read().decode()
        assert "Agentic AI Trader" in html
    finally:
        stop_server(server, thread)


def test_spec_references_launcher_and_static():
    spec = os.path.join(ROOT, "trader.spec")
    assert os.path.isfile(spec), "trader.spec must be committed"
    text = open(spec).read()
    assert "launcher.py" in text
    assert "static" in text
    assert "AgenticAITrader" in text
    assert "onefile" in text.lower() or "EXE(" in text


def test_workflow_builds_windows_and_linux():
    pytest.importorskip("yaml")
    import yaml

    path = os.path.join(ROOT, ".github", "workflows", "build-exe.yml")
    assert os.path.isfile(path), "build-exe.yml must exist"
    data = yaml.safe_load(open(path))
    # triggers on published releases (YAML parses `on:` as boolean True)
    triggers = data.get(True, data.get("on"))
    assert "published" in str(triggers)
    matrix = str(data["jobs"]["build"]["strategy"]["matrix"])
    assert "windows-latest" in matrix
    assert "ubuntu-latest" in matrix
    assert "build_exe.py" in str(data["jobs"])
    assert "upload-release-asset" in str(data["jobs"])


def test_env_example_has_no_real_keys():
    path = os.path.join(ROOT, ".env.example")
    assert os.path.isfile(path)
    for line in open(path):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        assert line.split("=", 1)[1].strip() == "", f".env.example must not contain a real value: {line}"
    text = open(path).read()
    assert "GEMINI_API_KEY" in text
    assert "ALPACA_API_KEY" in text
