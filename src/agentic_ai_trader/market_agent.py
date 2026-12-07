"""Market Data Agent — owns the feed chain. Tries the configured live feeds
first (Alpaca / Finnhub / Indian brokers), then yfinance (delayed ~15 min),
then the simulated feed. Every quote carries its source + live/delayed label.
"""
from __future__ import annotations

from .bus import Agent, MessageBus
from .market import FEEDS, Quote, now_iso, simulated_quote, yfinance_quote


class MarketDataAgent(Agent):
    name = "market"

    def __init__(self, bus: MessageBus, data_sources: dict | None = None,
                 feed_overrides: dict | None = None):
        super().__init__(bus)
        self.data_sources = data_sources or {"US": ["alpaca", "finnhub", "yfinance"]}
        self.feeds = feed_overrides if feed_overrides is not None else FEEDS
        self.last_quotes: dict[str, Quote] = {}
        self.last_source: dict[str, str] = {}

    def market_of(self, symbol: str) -> str:
        return "IN" if symbol in ("RELIANCE", "TCS", "INFY", "HDFCBANK") else "US"

    def get_quote(self, symbol: str) -> Quote:
        """Walk the configured chain; first feed that returns a quote wins."""
        for source in self.data_sources.get(self.market_of(symbol), ["yfinance"]):
            if source == "yfinance":
                quote = yfinance_quote(symbol)
            elif source == "simulated":
                quote = simulated_quote(symbol)
            else:
                feed = self.feeds.get(source)
                quote = feed.fetch_quote(symbol) if feed and feed.available else None
            if quote:
                self.last_quotes[symbol] = quote
                self.last_source[symbol] = quote.source
                self.send("price_tick", {
                    "symbol": symbol, "price": quote.price, "timestamp": quote.timestamp,
                    "source": quote.source, "live": quote.live, "label": quote.label,
                    "latency_ms": round(quote.latency_ms, 1),
                    "change_pct": quote.change_pct,
                })
                return quote
        # last resort: simulated, always labelled so
        quote = simulated_quote(symbol)
        self.last_quotes[symbol] = quote
        self.last_source[symbol] = "simulated"
        self.send("price_tick", {"symbol": symbol, "price": quote.price,
                                 "timestamp": quote.timestamp, "source": "simulated",
                                 "live": False, "label": quote.label, "latency_ms": 0.0,
                                 "change_pct": None})
        return quote

    def get_quotes(self, symbols: list[str]) -> dict[str, Quote]:
        return {s: self.get_quote(s) for s in symbols}
