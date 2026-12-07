"""Tests for the profile + settings panel (avatar icon, API keys, trading
settings, danger zone).

All state is redirected to a tmp dir: the app module's ``settings`` is
swapped for a Settings() rooted at tmp_path, the live manager for one
rooted at tmp_path, and ``live.keys._base_dir`` so .env writes land in
tmp_path too. The real config.json / .env are never touched.
"""
import os

import pytest
from fastapi.testclient import TestClient

import app as app_module
from agentic_ai_trader.config import Settings
from agentic_ai_trader.live import LiveManager
from agentic_ai_trader.live.keys import mask_key

FAKE_GEMINI = "AIzaFakeGeminiKey1234567890"
FAKE_OPENAI = "sk-fakeopenai1234567890abcdef"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    settings = Settings(path=str(tmp_path / "config.json"))
    monkeypatch.setattr(app_module, "settings", settings)
    monkeypatch.setattr(app_module, "live_manager",
                        LiveManager(base_dir=str(tmp_path)))
    monkeypatch.setattr("agentic_ai_trader.live.keys._base_dir",
                        lambda: str(tmp_path))
    for var in ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
                "APCA_API_KEY_ID", "APCA_API_SECRET_KEY",
                "KITE_API_KEY", "KITE_ACCESS_TOKEN", "LIVE_TRADING"):
        monkeypatch.delenv(var, raising=False)
    return TestClient(app_module.app)


def test_profile_payload_shape(client):
    body = client.get("/api/profile").json()
    assert set(body) >= {"profile", "ai_keys", "broker_keys", "trading", "live"}
    assert body["ai_keys"]["GEMINI_API_KEY"] == {"configured": False, "masked": ""}
    assert body["broker_keys"]["alpaca"]["APCA_API_KEY_ID"]["configured"] is False
    assert body["trading"]["symbols"]
    assert body["live"]["limits"]["max_risk_per_trade_pct"] == 1.0
    assert body["live"]["mode"] in ("PAPER", "BROKER-PAPER", "LIVE")


def test_profile_save_round_trip(client):
    r = client.post("/api/profile", json={"display_name": "Shakhar Deb",
                                          "nickname": "Shahjesj"})
    assert r.json()["profile"] == {"display_name": "Shakhar Deb",
                                   "nickname": "Shahjesj"}
    assert client.get("/api/profile").json()["profile"]["nickname"] == "Shahjesj"


def test_mask_key():
    assert mask_key(FAKE_GEMINI) == "••••7890"
    assert mask_key("sk-fakeopenai1234567890abcdef") == "••••cdef"
    assert mask_key("") == ""
    assert mask_key(None) == ""
    assert mask_key("abc") == "••••"


def test_save_ai_key_writes_env_and_masks(client, tmp_path):
    r = client.post("/api/profile/keys", json={"keys": {"GEMINI_API_KEY": FAKE_GEMINI}})
    assert "GEMINI_API_KEY" in r.json()["saved"]
    # The full key is in the .env file (where it belongs) ...
    assert FAKE_GEMINI in (tmp_path / ".env").read_text()
    # ... but NEVER in any API response.
    assert FAKE_GEMINI not in r.text
    body = client.get("/api/profile").json()
    st = body["ai_keys"]["GEMINI_API_KEY"]
    assert st == {"configured": True, "masked": "••••7890"}
    assert FAKE_GEMINI not in client.get("/api/profile").text


def test_unknown_key_name_rejected(client, tmp_path):
    r = client.post("/api/profile/keys",
                    json={"keys": {"EVIL_KEY": "x", "OPENAI_API_KEY": FAKE_OPENAI}})
    assert r.json()["saved"] == ["OPENAI_API_KEY"]
    env = (tmp_path / ".env").read_text() if (tmp_path / ".env").exists() else ""
    assert "EVIL_KEY" not in env


def test_clear_key_removes_from_env_and_status(client, tmp_path):
    client.post("/api/profile/keys", json={"keys": {"GEMINI_API_KEY": FAKE_GEMINI}})
    assert os.environ.get("GEMINI_API_KEY") == FAKE_GEMINI
    r = client.post("/api/profile/keys/clear", json={"names": ["GEMINI_API_KEY"]})
    assert r.json()["removed"] == ["GEMINI_API_KEY"]
    assert os.environ.get("GEMINI_API_KEY") is None
    assert "GEMINI_API_KEY" not in (tmp_path / ".env").read_text()
    assert client.get("/api/profile").json()["ai_keys"]["GEMINI_API_KEY"]["configured"] is False


def test_trading_settings_save_and_bad_capital_rejected(client):
    r = client.post("/api/profile/trading",
                    json={"symbols": ["aapl", " RELIANCE "], "starting_capital": 50000})
    assert r.json()["ok_symbols"] is True
    assert r.json()["ok_capital"] is True
    assert r.json()["trading"]["symbols"] == ["AAPL", "RELIANCE"]
    assert r.json()["trading"]["starting_capital"] == 50000
    bad = client.post("/api/profile/trading", json={"starting_capital": -5})
    assert bad.json()["ok_capital"] is False
    assert client.get("/api/profile").json()["trading"]["starting_capital"] == 50000


def test_live_mode_still_gated_without_env_opt_in(client):
    r = client.post("/api/live/mode", json={"mode": "live"})
    assert r.json()["ok"] is False
    assert "LIVE_TRADING=true" in r.json()["detail"]
    assert client.get("/api/profile").json()["live"]["mode"] != "LIVE"


def test_key_test_endpoint_ok_and_invalid(client, monkeypatch):
    class FakeProvider:
        def complete(self, prompt, system=""):
            from agentic_ai_trader.providers import ProviderResult
            return ProviderResult(text="OK", provider="gemini")

    monkeypatch.setattr(app_module, "get_provider", lambda name: FakeProvider())
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_GEMINI)
    r = client.post("/api/profile/keys/test", json={"provider": "gemini"})
    assert r.json() == {"provider": "gemini", "ok": True,
                        "detail": "Key works — provider answered"}

    class BadProvider:
        def complete(self, prompt, system=""):
            raise RuntimeError(f"401 bad key {FAKE_GEMINI}")

    monkeypatch.setattr(app_module, "get_provider", lambda name: BadProvider())
    r = client.post("/api/profile/keys/test", json={"provider": "gemini"})
    assert r.json()["ok"] is False
    assert FAKE_GEMINI not in r.text  # error detail is redacted


def test_key_test_without_key(client):
    r = client.post("/api/profile/keys/test", json={"provider": "openai"})
    assert r.json() == {"provider": "openai", "ok": False, "detail": "No key set yet"}


def test_dashboard_has_avatar_and_settings_panel(client):
    html = client.get("/").text
    assert 'id="avatar-btn"' in html
    assert 'id="settings-panel"' in html
    assert "AI API keys" in html
    assert "Broker keys" in html
    assert "Trading settings" in html
    assert "Danger zone" in html
    assert 'get("settings") === "open"' in html  # ?settings=open deep-links the panel
