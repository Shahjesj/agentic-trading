"""Provider layer: selection, missing-key fallback, key never logged."""
import os

from agentic_ai_trader.providers import (
    get_provider, provider_status, redact, safe_log, parse_json_safely,
)


def test_local_provider_always_available():
    p = get_provider("local")
    assert p.name == "local"
    assert p.available is True
    assert p.complete("hello").text == ""


def test_missing_key_falls_back_to_local(monkeypatch):
    for var in ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    assert get_provider("gemini").name == "local"
    assert get_provider("openai").name == "local"
    assert get_provider("anthropic").name == "local"


def test_key_present_selects_provider(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaTestKey1234567890")
    p = get_provider("gemini")
    assert p.name == "gemini"
    assert p.available is True


def test_unknown_provider_falls_back_to_local():
    assert get_provider("not-a-provider").name == "local"


def test_key_never_in_logs(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-testsecretkey123456")
    message = "using key sk-testsecretkey123456 for openai"
    assert "sk-testsecretkey123456" not in redact(message)
    assert "sk-testsecretkey123456" not in safe_log(message)
    assert "[REDACTED-KEY]" in safe_log(message)


def test_provider_status_never_includes_key_values(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSecretValue999")
    status = provider_status()
    assert status["gemini"] is True
    assert "AIzaSecretValue999" not in str(status)


def test_parse_json_safely():
    assert parse_json_safely('{"score": 0.6}') == {"score": 0.6}
    assert parse_json_safely('Here it is: {"score": -0.2, "why": "bad"} done') == {
        "score": -0.2, "why": "bad"}
    assert parse_json_safely("no json here") is None
    assert parse_json_safely("") is None
