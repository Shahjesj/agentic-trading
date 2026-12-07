"""Market-data layer: live feeds first, yfinance delayed fallback, simulated
last resort. The label is the point — the dashboard and logs must always say
exactly which mode a price came from, and never pretend delayed is live.

Priority (per market, configurable in settings):
  US: Alpaca live -> Finnhub live -> yfinance (delayed ~15 min) -> simulated
  IN: Zerodha / Upstox / Angel One websocket-or-REST -> yfinance -> simulated

Live feeds (all free tiers, key via env var only, never in code):
  - Alpaca:   ALPACA_API_KEY + ALPACA_API_SECRET — free paper-trading account,
              live US quotes via data.alpaca.markets (IEX feed on free tier).
  - Finnhub:  FINNHUB_API_KEY — free tier, real-time US quotes (rate-limited).
  - Zerodha:  KITE_API_KEY + KITE_ACCESS_TOKEN — Kite Connect quote API.
  - Upstox:   UPSTOX_API_KEY — v2 market-quote API (India instruments).
  - Angel One: ANGEL_API_KEY (+ ANGEL_JWT) — SmartAPI quote endpoint.

True tick-by-tick live data normally needs a broker/exchange feed; these
free routes give near-real-time quotes, not exchange ticks. yfinance is
delayed ~15 minutes. Simulated prices are clearly labelled SIMULATED.
"""
from __future__ import annotations

import math
import os
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

# ---------------------------------------------------------------- labels


@dataclass
class Quote:
    symbol: str
    price: float
    timestamp: str
    source: str            # e.g. "alpaca", "finnhub", "yfinance", "simulated"
    live: bool             # True only for a live feed
    delay_note: str        # human label, e.g. "LIVE", "DELAYED ~15 min", "SIMULATED"
    latency_ms: float = 0.0
    previous_close: float | None = None

    @property
    def label(self) -> str:
        if self.live:
            return f"LIVE ({self.source})"
        if self.source == "simulated":
            return "SIMULATED DATA"
        return f"DELAYED ~15 min ({self.source})"

    @property
    def change_pct(self) -> float | None:
        if self.previous_close:
            return (self.price - self.previous_close) / self.previous_close * 100
        return None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------- live feeds


class LiveFeed:
    """Base class for a live quote feed. Subclasses need only a key in env."""

    name = "live"
    env_vars: list[str] = []

    @property
    def available(self) -> bool:
        return all(os.environ.get(v) for v in self.env_vars)

    def fetch_quote(self, symbol: str) -> Quote | None:
        raise NotImplementedError


class AlpacaFeed(LiveFeed):
    name = "alpaca"
    env_vars = ["ALPACA_API_KEY", "ALPACA_API_SECRET"]

    def fetch_quote(self, symbol: str) -> Quote | None:
        t0 = time.time()
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(
                    "https://data.alpaca.markets/v2/stocks/quotes/latest",
                    params={"symbols": symbol},
                    headers={
                        "APCA-API-KEY-ID": os.environ["ALPACA_API_KEY"],
                        "APCA-API-SECRET-KEY": os.environ["ALPACA_API_SECRET"],
                    },
                )
                resp.raise_for_status()
                quote = resp.json()["quotes"][symbol]
                ask, bid = float(quote["ap"]), float(quote["bp"])
                price = (ask + bid) / 2
                return Quote(
                    symbol=symbol, price=price, timestamp=quote.get("t", now_iso()),
                    source="alpaca", live=True, delay_note="LIVE",
                    latency_ms=(time.time() - t0) * 1000,
                )
        except Exception:
            return None


class FinnhubFeed(LiveFeed):
    name = "finnhub"
    env_vars = ["FINNHUB_API_KEY"]

    def fetch_quote(self, symbol: str) -> Quote | None:
        t0 = time.time()
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(
                    "https://finnhub.io/api/v1/quote",
                    params={"symbol": symbol, "token": os.environ["FINNHUB_API_KEY"]},
                )
                resp.raise_for_status()
                data = resp.json()
                if not data.get("c"):
                    return None
                return Quote(
                    symbol=symbol, price=float(data["c"]),
                    timestamp=datetime.fromtimestamp(data["t"], tz=timezone.utc).isoformat()
                    if data.get("t") else now_iso(),
                    source="finnhub", live=True, delay_note="LIVE",
                    latency_ms=(time.time() - t0) * 1000,
                    previous_close=float(data["pc"]) if data.get("pc") else None,
                )
        except Exception:
            return None


class ZerodhaFeed(LiveFeed):
    """Kite Connect quote API. Needs a Kite API key + a login access token
    (tokens expire daily; the user generates one each morning)."""

    name = "zerodha"
    env_vars = ["KITE_API_KEY", "KITE_ACCESS_TOKEN"]

    def fetch_quote(self, symbol: str) -> Quote | None:
        t0 = time.time()
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(
                    "https://api.kite.trade/quote",
                    params={"i": f"NSE:{symbol}"},
                    headers={
                        "X-Kite-Version": "3",
                        "Authorization": f"token {os.environ['KITE_API_KEY']}:{os.environ['KITE_ACCESS_TOKEN']}",
                    },
                )
                resp.raise_for_status()
                data = resp.json()["data"][f"NSE:{symbol}"]
                return Quote(
                    symbol=symbol, price=float(data["last_price"]), timestamp=now_iso(),
                    source="zerodha", live=True, delay_note="LIVE",
                    latency_ms=(time.time() - t0) * 1000,
                )
        except Exception:
            return None


class UpstoxFeed(LiveFeed):
    """Upstox v2 market-quote API. Instrument keys look like
    'NSE_EQ|INE002A01018'; map common tickers in INSTRUMENTS."""

    name = "upstox"
    env_vars = ["UPSTOX_API_KEY"]
    INSTRUMENTS = {
        "RELIANCE": "NSE_EQ|INE002A01018",
        "TCS": "NSE_EQ|INE467B01029",
        "INFY": "NSE_EQ|INE009A01021",
        "HDFCBANK": "NSE_EQ|INE040A01034",
    }

    def fetch_quote(self, symbol: str) -> Quote | None:
        key = self.INSTRUMENTS.get(symbol)
        if not key:
            return None
        t0 = time.time()
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(
                    "https://api.upstox.com/v2/market-quote/quotes",
                    params={"instrument_key": key},
                    headers={"Authorization": f"Bearer {os.environ['UPSTOX_API_KEY']}"},
                )
                resp.raise_for_status()
                data = resp.json()["data"][key]
                return Quote(
                    symbol=symbol, price=float(data["last_price"]), timestamp=now_iso(),
                    source="upstox", live=True, delay_note="LIVE",
                    latency_ms=(time.time() - t0) * 1000,
                )
        except Exception:
            return None


class AngelOneFeed(LiveFeed):
    """Angel One SmartAPI quote endpoint. Needs API key + a JWT session token
    (generated by logging in; expires daily)."""

    name = "angelone"
    env_vars = ["ANGEL_API_KEY", "ANGEL_JWT"]

    def fetch_quote(self, symbol: str) -> Quote | None:
        t0 = time.time()
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(
                    "https://apiconnect.angelone.in/rest/secure/angelbroking/market/v1/quote/",
                    headers={
                        "X-PrivateKey": os.environ["ANGEL_API_KEY"],
                        "Authorization": f"Bearer {os.environ['ANGEL_JWT']}",
                        "Content-Type": "application/json",
                    },
                    json={"mode": "LTP", "exchangeTokens": {"NSE": [symbol]}},
                )
                resp.raise_for_status()
                fetched = resp.json()["data"]["fetched"][0]
                return Quote(
                    symbol=symbol, price=float(fetched["ltp"]), timestamp=now_iso(),
                    source="angelone", live=True, delay_note="LIVE",
                    latency_ms=(time.time() - t0) * 1000,
                )
        except Exception:
            return None


FEEDS: dict[str, LiveFeed] = {
    "alpaca": AlpacaFeed(),
    "finnhub": FinnhubFeed(),
    "zerodha": ZerodhaFeed(),
    "upstox": UpstoxFeed(),
    "angelone": AngelOneFeed(),
}


def live_feed_status() -> dict:
    """Which live feeds have keys configured (never includes key values)."""
    return {name: feed.available for name, feed in FEEDS.items()}


# ---------------------------------------------------------------- yfinance (delayed)


def yfinance_quote(symbol: str) -> Quote | None:
    """Real price via yfinance. Free, but delayed ~15 minutes — labelled so."""
    t0 = time.time()
    try:
        import yfinance as yf

        ticker = yf.Ticker(symbol)
        info = ticker.fast_info
        price = float(info["last_price"])
        prev = float(info["previous_close"]) if info.get("previous_close") else None
        return Quote(
            symbol=symbol, price=price, timestamp=now_iso(), source="yfinance",
            live=False, delay_note="DELAYED ~15 min",
            latency_ms=(time.time() - t0) * 1000, previous_close=prev,
        )
    except Exception:
        return None


def yfinance_history(symbol: str, period: str = "6mo", interval: str = "1d"):
    """Real historical bars for backtesting. Returns a list of dicts."""
    import yfinance as yf

    df = yf.download(symbol, period=period, interval=interval, progress=False, auto_adjust=True)
    if df is None or df.empty:
        return []
    # yfinance >=0.2.4 returns MultiIndex columns for multi-ticker; single ticker is flat
    bars = []
    for ts, row in df.iterrows():
        close = row["Close"]
        if hasattr(close, "iloc"):
            close = close.iloc[0]
        volume = row["Volume"]
        if hasattr(volume, "iloc"):
            volume = volume.iloc[0]
        bars.append({
            "date": ts.strftime("%Y-%m-%d"),
            "close": float(close),
            "volume": float(volume) if volume == volume else 0.0,
        })
    return bars


# ---------------------------------------------------------------- simulated (last resort)


BASE_PRICES = {"AAPL": 232.0, "MSFT": 428.0, "NVDA": 138.0, "TSLA": 248.0, "AMZN": 205.0,
               "RELIANCE": 2950.0, "TCS": 4100.0, "INFY": 1850.0, "HDFCBANK": 1750.0}


def simulated_quote(symbol: str, rng: random.Random | None = None) -> Quote:
    rng = rng or random.Random(hash(symbol) % 10_000)
    base = BASE_PRICES.get(symbol, 100.0)
    price = base * (1 + rng.gauss(0, 0.004))
    return Quote(symbol=symbol, price=round(price, 2), timestamp=now_iso(),
                 source="simulated", live=False, delay_note="SIMULATED", latency_ms=0.0,
                 previous_close=base)


def simulated_history(symbol: str, days: int = 120, seed: int = 42) -> list[dict]:
    """Realistic geometric Brownian motion series — only used when yfinance
    is unavailable, and labelled as simulated everywhere it appears."""
    rng = random.Random(seed + hash(symbol) % 1000)
    base = BASE_PRICES.get(symbol, 100.0)
    price = base * 0.85
    bars = []
    for i in range(days):
        price *= math.exp(rng.gauss(0.0008, 0.018))
        bars.append({"date": f"day-{i:03d}", "close": round(price, 2),
                     "volume": float(rng.randint(8_000_000, 60_000_000))})
    return bars
