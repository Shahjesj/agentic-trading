"""Tests for the LLM Decision Engine (llm_decision.py) and its wiring
into the Analyst + Coordinator. All LLM calls here use fake providers —
no real API key, no network.
"""
import json
import time

import pytest

from agentic_ai_trader.bus import MessageBus
from agentic_ai_trader.coordinator import Coordinator
from agentic_ai_trader.config import Settings
from agentic_ai_trader.llm_decision import (
    LLMDecisionEngine, build_packet, build_prompt, disagreement,
    extract_decision_json, validate_decision,
)
from agentic_ai_trader.providers import BaseProvider, ProviderResult


class FakeProvider(BaseProvider):
    """Returns a canned LLM reply."""
    name = "fake"

    def __init__(self, text: str, delay: float = 0.0):
        self.text = text
        self.delay = delay
        self.calls = 0

    @property
    def available(self) -> bool:
        return True

    def complete(self, prompt: str, system: str = "") -> ProviderResult:
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        return ProviderResult(text=self.text, provider="fake", model="fake")


class ErrorProvider(BaseProvider):
    name = "fake-error"

    @property
    def available(self) -> bool:
        return True

    def complete(self, prompt: str, system: str = "") -> ProviderResult:
        raise RuntimeError("boom: provider exploded")


BUY_JSON = json.dumps({
    "decision": "BUY", "confidence": 0.8,
    "reasoning": "RSI oversold and news is positive, bounce likely.",
    "suggested_size_pct": 8.0, "risk_notes": "Earnings next week could gap it down.",
    "key_factors": ["RSI 28", "positive earnings news"],
})


def make_packet(symbol="AAPL", rsi=45.0, sentiment=0.1, price=150.0):
    return build_packet(
        symbol, closes=[140 + i for i in range(60)], volumes=[1000] * 60,
        headlines=[{"headline": "Apple beats estimates", "sentiment": sentiment,
                    "source": "Yahoo", "engine": "local"}],
        quote=type("Q", (), {"price": price, "source": "yfinance",
                             "label": "DELAYED ~15 min", "live": False,
                             "change_pct": 1.2})(),
        positions={}, cash=90_000.0, equity=100_000.0,
        risk_state={"daily_loss_pct": 0.0, "drawdown_pct": 0.0,
                    "exposure_pct": 0.0, "mode": "PAPER"},
        technicals={"trend": "up", "rsi14": rsi, "macd": {"histogram": 0.5},
                    "sma20": 148.0, "sma50": 145.0, "volume_ratio": 1.1},
    )


def fallback_rule(packet):
    return {"action": "HOLD", "confidence": 0.5, "reasoning": "rules say hold"}


# -- packet / prompt --------------------------------------------------------
def test_packet_contains_everything_the_llm_needs():
    packet = make_packet()
    assert packet["symbol"] == "AAPL"
    assert packet["price"] == 150.0
    assert packet["price_source"] == "yfinance"
    assert packet["price_freshness"] == "DELAYED ~15 min"
    assert packet["technicals"]["rsi14"] == 45.0
    assert packet["news"][0]["headline"] == "Apple beats estimates"
    assert packet["news_sentiment"] == 0.1
    assert packet["cash"] == 90_000.0
    assert packet["equity"] == 100_000.0
    assert packet["risk_state"]["mode"] == "PAPER"
    assert len(packet["closes_tail"]) == 10


def test_prompt_contains_packet_and_json_contract():
    prompt = build_prompt(make_packet())
    assert "BUY" in prompt and "SELL" in prompt and "HOLD" in prompt
    assert "confidence" in prompt and "suggested_size_pct" in prompt
    assert "AAPL" in prompt and "150.0" in prompt
    assert "STRICT JSON" in prompt


# -- JSON parsing / validation ----------------------------------------------
def test_parse_valid_json():
    parsed = extract_decision_json(BUY_JSON)
    decision, error = validate_decision(parsed)
    assert error == ""
    assert decision["decision"] == "BUY"
    assert decision["confidence"] == 0.8
    assert decision["suggested_size_pct"] == 8.0
    assert decision["key_factors"] == ["RSI 28", "positive earnings news"]


def test_parse_fenced_json():
    parsed = extract_decision_json(f"```json\n{BUY_JSON}\n```")
    decision, error = validate_decision(parsed)
    assert error == "" and decision["decision"] == "BUY"


def test_parse_malformed_returns_none_and_falls_back():
    assert extract_decision_json("not json at all") is None
    assert extract_decision_json("") is None
    decision, error = validate_decision({"decision": "MOON", "confidence": 0.9,
                                         "reasoning": "to the moon"})
    assert decision is None and "invalid decision" in error
    decision, error = validate_decision({"decision": "BUY", "confidence": 1.5,
                                         "reasoning": "x"})
    assert decision is None and "out of range" in error
    decision, error = validate_decision({"decision": "BUY", "confidence": 0.8})
    assert decision is None and "reasoning" in error


# -- engine decisions ---------------------------------------------------------
def test_llm_buy_flows_through_with_latency_logged():
    engine = LLMDecisionEngine(provider=FakeProvider(BUY_JSON), symbols=["AAPL"])
    decision = engine.decide(make_packet(), fallback_rule)
    assert decision["decision"] == "BUY"
    assert decision["confidence"] == 0.8
    assert decision["source"] == "llm"
    assert decision["fallback_used"] is False
    assert decision["latency_ms"] is not None and decision["latency_ms"] >= 0
    assert engine.last_decision is decision
    assert engine.last_latency_ms == decision["latency_ms"]


def test_whitelist_rejection_uses_fallback():
    engine = LLMDecisionEngine(provider=FakeProvider(BUY_JSON), symbols=["MSFT"])
    decision = engine.decide(make_packet(), fallback_rule)
    assert decision["decision"] == "HOLD"  # the rule fallback
    assert decision["fallback_used"] is True
    assert any("not in the trading whitelist" in n for n in decision["guardrail_notes"])


def test_low_confidence_downgraded_to_hold():
    low = json.dumps({"decision": "BUY", "confidence": 0.52,
                      "reasoning": "maybe up", "suggested_size_pct": 5.0,
                      "risk_notes": "weak", "key_factors": ["weak"]})
    engine = LLMDecisionEngine(provider=FakeProvider(low), symbols=["AAPL"],
                               confidence_threshold=0.55)
    decision = engine.decide(make_packet(), fallback_rule)
    assert decision["decision"] == "HOLD"
    assert decision["suggested_size_pct"] == 0.0
    assert any("below threshold" in n for n in decision["guardrail_notes"])


def test_indicator_disagreement_downgrades_buy_and_sell():
    assert disagreement({"rsi14": 85.0}, 0.1, "BUY") is not None
    assert disagreement({"rsi14": 45.0}, -0.7, "BUY") is not None
    assert disagreement({"rsi14": 15.0}, 0.1, "SELL") is not None
    assert disagreement({"rsi14": 45.0}, 0.7, "SELL") is not None
    assert disagreement({"rsi14": 45.0}, 0.1, "BUY") is None
    engine = LLMDecisionEngine(provider=FakeProvider(BUY_JSON), symbols=["AAPL"])
    decision = engine.decide(make_packet(rsi=88.0), fallback_rule)
    assert decision["decision"] == "HOLD"
    assert any("overbought" in n for n in decision["guardrail_notes"])


def test_size_clamped_to_position_cap():
    engine = LLMDecisionEngine(provider=FakeProvider(BUY_JSON), symbols=["AAPL"],
                               max_position_pct=5.0)
    decision = engine.decide(make_packet(), fallback_rule)
    assert decision["decision"] == "BUY"
    assert decision["suggested_size_pct"] == 5.0
    assert any("clamped" in n for n in decision["guardrail_notes"])


def test_fallback_on_provider_error():
    engine = LLMDecisionEngine(provider=ErrorProvider(), symbols=["AAPL"])
    decision = engine.decide(make_packet(), fallback_rule)
    assert decision["fallback_used"] is True
    assert decision["decision"] == "HOLD"
    assert any("LLM call failed" in n for n in decision["guardrail_notes"])


def test_fallback_on_timeout():
    engine = LLMDecisionEngine(provider=FakeProvider(BUY_JSON, delay=2.0),
                               symbols=["AAPL"], timeout_s=0.2)
    t0 = time.monotonic()
    decision = engine.decide(make_packet(), fallback_rule)
    elapsed = time.monotonic() - t0
    assert decision["fallback_used"] is True
    assert elapsed < 1.5  # the 15 s default never applies; the 0.2 s cap does


def test_fallback_on_malformed_llm_reply():
    engine = LLMDecisionEngine(provider=FakeProvider("lol no json here"),
                               symbols=["AAPL"])
    decision = engine.decide(make_packet(), fallback_rule)
    assert decision["fallback_used"] is True
    assert any("validation" in n for n in decision["guardrail_notes"])


def test_rules_only_mode_never_calls_the_llm():
    provider = FakeProvider(BUY_JSON)
    engine = LLMDecisionEngine(provider=provider, symbols=["AAPL"], mode="rules")
    decision = engine.decide(make_packet(), fallback_rule)
    assert provider.calls == 0
    assert decision["fallback_used"] is True
    assert decision["source"] == "rules-fallback"


def test_no_key_means_rules_decide():
    from agentic_ai_trader.providers import LocalProvider
    engine = LLMDecisionEngine(provider=LocalProvider(), provider_name="gemini",
                               symbols=["AAPL"])
    assert engine.enabled is False
    decision = engine.decide(make_packet(), fallback_rule)
    assert decision["fallback_used"] is True


def test_identical_packet_served_from_cache_without_second_llm_call():
    provider = FakeProvider(BUY_JSON)
    engine = LLMDecisionEngine(provider=provider, symbols=["AAPL"], cache_ttl_s=60.0)
    first = engine.decide(make_packet(), fallback_rule)
    second = engine.decide(make_packet(), fallback_rule)
    assert provider.calls == 1
    assert second["source"] == "cache"
    assert second["decision"] == first["decision"]


def test_confidence_threshold_validation():
    engine = LLMDecisionEngine(provider=FakeProvider(BUY_JSON))
    assert engine.set_confidence_threshold(0.7) is True
    assert engine.confidence_threshold == 0.7
    assert engine.set_confidence_threshold(0.95) is False
    assert engine.set_confidence_threshold(0.4) is False
    assert engine.set_mode("bogus") is False
    assert engine.set_mode("rules") is True


# -- wiring: analyst + coordinator -------------------------------------------
def test_coordinator_cycle_uses_llm_decision_with_mocked_provider():
    bus = MessageBus()
    settings = Settings()
    settings.data["symbols"] = ["AAPL"]
    coord = Coordinator(bus, settings)
    coord.decision_engine.set_provider(FakeProvider(BUY_JSON))
    coord.decision_engine.requested_provider = "fake"
    # deterministic market: no live feeds, simulated history only
    coord.market.data_sources = {"US": ["simulated"], "IN": ["simulated"]}
    coord.news.last_headlines = [
        {"symbol": "AAPL", "headline": "Apple beats estimates",
         "sentiment": 0.4, "source": "demo", "engine": "local"}]
    result = coord.run_cycle(symbols=["AAPL"], scan_news=False)
    action = result["actions"][0]
    assert action["decision_source"] in ("llm", "cache")
    assert action["action"] == "BUY"
    assert action["llm_decision"]["confidence"] == 0.8
    assert result["cycle_latency_ms"] is not None
    assert coord.last_cycle_latency_ms == result["cycle_latency_ms"]


def test_same_engine_drives_paper_and_live_modes():
    bus = MessageBus()
    settings = Settings()
    settings.data["symbols"] = ["AAPL"]
    coord = Coordinator(bus, settings)
    # paper: 10% cap; live: 5% cap — same engine, different cap applied
    assert coord.decision_engine.max_position_pct == 10.0
    coord.decision_engine.max_position_pct = 5.0  # what run_cycle does live
    engine = coord.decision_engine
    engine.set_provider(FakeProvider(BUY_JSON))
    decision = engine.decide(make_packet(), fallback_rule)
    assert decision["suggested_size_pct"] == 5.0


def test_decision_settings_round_trip_in_config(tmp_path):
    path = tmp_path / "config.json"
    settings = Settings(path=str(path))
    assert settings.data["decision"]["mode"] == "llm"
    assert settings.data["decision"]["confidence_threshold"] == 0.55
    out = settings.set_decision(mode="rules", confidence_threshold=0.7)
    assert out["ok"] is True
    reloaded = Settings(path=str(path))
    assert reloaded.data["decision"]["mode"] == "rules"
    assert reloaded.data["decision"]["confidence_threshold"] == 0.7
    assert settings.set_decision(mode="bogus")["ok"] is False
    assert settings.set_decision(confidence_threshold=0.95)["ok"] is False
