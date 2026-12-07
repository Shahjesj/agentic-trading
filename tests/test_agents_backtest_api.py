"""Analyst signals, coordinator chain, backtest maths, API."""
from agentic_ai_trader.analyst import AnalystAgent
from agentic_ai_trader.backtest import max_drawdown, run_backtest
from agentic_ai_trader.bus import MessageBus
from agentic_ai_trader.config import Settings
from agentic_ai_trader.coordinator import Coordinator
from agentic_ai_trader.market import simulated_history


def test_analyst_buy_on_uptrend_and_good_news():
    bus = MessageBus()
    analyst = AnalystAgent(bus)
    analyst.news_sentiment["AAPL"] = 0.8
    closes = [100 + i * 0.8 for i in range(80)]  # steady uptrend, RSI high though
    result = analyst.signal("AAPL", closes)
    assert result["action"] in ("BUY", "HOLD")
    assert 0 <= result["confidence"] <= 1
    assert result["engine"] == "local"


def test_analyst_averages_news_sentiment():
    from agentic_ai_trader.bus import Event

    bus = MessageBus()
    analyst = AnalystAgent(bus)
    bus.publish(Event(type="news_event", sender="news",
                      payload={"symbol": "AAPL", "sentiment": 1.0}))
    bus.publish(Event(type="news_event", sender="news",
                      payload={"symbol": "AAPL", "sentiment": -1.0}))
    assert analyst.news_sentiment["AAPL"] == 0.0


def test_analyst_sell_on_downtrend():
    bus = MessageBus()
    analyst = AnalystAgent(bus)
    analyst.news_sentiment["TSLA"] = -0.9
    closes = [200 - i * 1.2 for i in range(80)]  # steady downtrend
    result = analyst.signal("TSLA", closes)
    assert result["action"] in ("SELL", "HOLD")


def test_max_drawdown():
    assert max_drawdown([100, 110, 90, 100]) == 18.18
    assert max_drawdown([100, 101, 102]) == 0.0


def test_backtest_on_simulated_history(monkeypatch):
    from agentic_ai_trader import backtest as bt

    monkeypatch.setattr(bt, "yfinance_history", lambda *a, **k: [])
    result = run_backtest("AAPL", starting_capital=100_000)
    assert result["data_source"] == "simulated"
    assert result["bars"] == 120
    assert result["final_equity"] > 0
    assert 0 <= result["max_drawdown_pct"] <= 100
    assert result["trades"] >= 0


def test_coordinator_cycle_with_fake_market(monkeypatch):
    from agentic_ai_trader import coordinator as coord_mod
    from agentic_ai_trader.market import Quote, now_iso

    bus = MessageBus()
    settings = Settings(path="/tmp/test-trader-config.json")
    coord = Coordinator(bus, settings)
    # stub history + quotes so no network is needed
    coord.history_cache["AAPL"] = simulated_history("AAPL", days=80)
    fake_quotes = {"AAPL": Quote(symbol="AAPL", price=150.0, timestamp=now_iso(),
                                 source="simulated", live=False, delay_note="SIMULATED")}
    monkeypatch.setattr(coord.market, "get_quotes", lambda symbols: fake_quotes)
    result = coord.run_cycle(symbols=["AAPL"], scan_news=False)
    assert result["cycle"] == 1
    assert "AAPL" in result["prices"]
    assert result["equity"] > 0
    # the chain left events on the bus: tick, signal, verdict and/or veto
    types = {e.type for e in bus.log}
    assert "price_tick" in types or "analyst_signal" in types


def test_api_endpoints():
    from fastapi.testclient import TestClient

    import app as app_module

    client = TestClient(app_module.app)
    assert client.get("/api/health").json()["status"] == "ok"
    assert "PAPER" in client.get("/api/health").json()["mode"]
    status = client.get("/api/status").json()
    assert status["starting_capital"] == 100_000
    agents = client.get("/api/agents").json()
    assert agents["risk"]["provider_actual"].startswith("local")
    assert "local" in agents["llm_keys_configured"]
    assert client.get("/").status_code == 200
