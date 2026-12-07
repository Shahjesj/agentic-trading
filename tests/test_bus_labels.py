"""Message bus flow + data-source labels (live / delayed / simulated)."""
from agentic_ai_trader.bus import Event, MessageBus
from agentic_ai_trader.market import Quote, now_iso
from agentic_ai_trader.market_agent import MarketDataAgent


def test_bus_publish_subscribe():
    bus = MessageBus()
    seen = []
    bus.subscribe("news_event", lambda e: seen.append(e))
    bus.publish(Event(type="news_event", sender="news", payload={"symbol": "AAPL"}))
    assert len(seen) == 1
    assert bus.by_type("news_event")[0].payload["symbol"] == "AAPL"


def test_bus_log_keeps_order():
    bus = MessageBus()
    for t in ("a", "b", "c"):
        bus.publish(Event(type=t, sender="x"))
    assert [e.type for e in bus.recent(3)] == ["a", "b", "c"]


class FakeLiveFeed:
    name = "fake-live"
    available = True

    def fetch_quote(self, symbol):
        return Quote(symbol=symbol, price=123.45, timestamp=now_iso(),
                     source="fake-live", live=True, delay_note="LIVE", latency_ms=12.0)


class FakeDeadFeed:
    name = "fake-dead"
    available = True

    def fetch_quote(self, symbol):
        return None


def test_label_live_feed():
    bus = MessageBus()
    agent = MarketDataAgent(bus, {"US": ["fake-live", "yfinance"]},
                            feed_overrides={"fake-live": FakeLiveFeed()})
    quote = agent.get_quote("AAPL")
    assert quote.live is True
    assert quote.label == "LIVE (fake-live)"
    assert quote.source == "fake-live"


def test_label_falls_back_to_delayed_when_live_fails(monkeypatch):
    # dead live feed -> yfinance; monkeypatch yfinance_quote to avoid network
    from agentic_ai_trader import market_agent as ma

    def fake_yf(symbol):
        return Quote(symbol=symbol, price=200.0, timestamp=now_iso(),
                     source="yfinance", live=False, delay_note="DELAYED ~15 min", latency_ms=5.0)

    monkeypatch.setattr(ma, "yfinance_quote", fake_yf)
    bus = MessageBus()
    agent = MarketDataAgent(bus, {"US": ["fake-live", "yfinance"]},
                            feed_overrides={"fake-live": FakeDeadFeed()})
    quote = agent.get_quote("AAPL")
    assert quote.live is False
    assert quote.source == "yfinance"
    assert quote.label == "DELAYED ~15 min (yfinance)"
    assert "DELAYED" in quote.label


def test_label_simulated_last_resort(monkeypatch):
    from agentic_ai_trader import market_agent as ma

    monkeypatch.setattr(ma, "yfinance_quote", lambda symbol: None)
    bus = MessageBus()
    agent = MarketDataAgent(bus, {"US": ["yfinance"]}, feed_overrides={})
    quote = agent.get_quote("AAPL")
    assert quote.source == "simulated"
    assert quote.live is False
    assert quote.label == "SIMULATED DATA"


def test_quote_change_pct():
    q = Quote(symbol="AAPL", price=110.0, timestamp=now_iso(), source="yfinance",
              live=False, delay_note="DELAYED ~15 min", previous_close=100.0)
    assert q.change_pct == 10.0
