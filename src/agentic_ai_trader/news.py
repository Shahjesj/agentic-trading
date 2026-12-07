"""News Agent — watches the news, scores sentiment per symbol, publishes
events to the bus. Sources: Yahoo Finance RSS per symbol (free, no key) plus
a built-in demo feed when offline. Sentiment: LLM (if the agent's provider
has a key) or a keyword lexicon fallback — the event always says which one.
"""
from __future__ import annotations

import re
import urllib.request
import xml.etree.ElementTree as ET

from .bus import Agent, MessageBus
from .providers import BaseProvider, get_provider, parse_json_safely

POSITIVE = {
    "beat", "beats", "record", "surge", "surged", "soar", "soars", "growth",
    "profit", "profits", "strong", "upgrade", "upgraded", "buy", "bullish",
    "rally", "gain", "gains", "outperform", "win", "wins", "approval",
    "launch", "partnership", "dividend", "buyback", "expansion", "breakthrough",
}
NEGATIVE = {
    "miss", "missed", "fall", "falls", "plunge", "plunged", "drop", "drops",
    "loss", "losses", "weak", "downgrade", "downgraded", "sell", "bearish",
    "crash", "lawsuit", "fraud", "recall", "layoff", "layoffs", "debt",
    "warning", "cut", "cuts", "decline", "slump", "investigation", "fine",
}

DEMO_NEWS = [
    {"symbol": "AAPL", "headline": "Apple beats earnings expectations as iPhone sales surge to record levels", "source": "demo feed"},
    {"symbol": "MSFT", "headline": "Microsoft cloud growth accelerates, Azure revenue beats forecasts", "source": "demo feed"},
    {"symbol": "NVDA", "headline": "Nvidia unveils breakthrough AI chip as demand for data-centre GPUs soars", "source": "demo feed"},
    {"symbol": "TSLA", "headline": "Tesla recalls vehicles over safety concerns as deliveries miss estimates", "source": "demo feed"},
    {"symbol": "AMZN", "headline": "Amazon announces strong holiday quarter with record profits", "source": "demo feed"},
]


def keyword_sentiment(text: str) -> float:
    """Lexicon sentiment in [-1, 1]. Simple but transparent and testable."""
    words = set(re.findall(r"[a-z]+", text.lower()))
    pos = len(words & POSITIVE)
    neg = len(words & NEGATIVE)
    if pos == 0 and neg == 0:
        return 0.0
    return round((pos - neg) / max(pos + neg, 1), 3)


class NewsAgent(Agent):
    name = "news"

    def __init__(self, bus: MessageBus, provider_name: str = "gemini",
                 provider: BaseProvider | None = None):
        super().__init__(bus)
        self.requested_provider = provider_name
        self.provider = provider or get_provider(provider_name)
        self.engine = self.provider.name  # what is ACTUALLY in use
        self.last_headlines: list[dict] = []

    def _llm_sentiment(self, headline: str) -> float | None:
        if self.provider.name == "local":
            return None
        prompt = (
            "Score the sentiment of this financial headline for the stock it "
            "mentions, from -1 (very negative) to +1 (very positive). Reply with "
            "only JSON like {\"score\": 0.6, \"why\": \"...\"}.\n\nHeadline: "
            f"{headline}"
        )
        try:
            result = self.provider.complete(prompt, system="You score financial news sentiment.")
            parsed = parse_json_safely(result.text)
            if parsed and "score" in parsed:
                score = float(parsed["score"])
                return max(-1.0, min(1.0, score))
        except Exception:
            return None
        return None

    def score(self, headline: str) -> tuple[float, str]:
        """Return (score, engine_used). LLM first, keyword fallback."""
        llm = self._llm_sentiment(headline)
        if llm is not None:
            return llm, self.provider.name
        return keyword_sentiment(headline), "local (keyword)"

    def fetch_rss(self, symbol: str) -> list[dict]:
        url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={symbol}&region=US&lang=en-US"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "agentic-ai-trader/1.0"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                root = ET.fromstring(resp.read())
            items = []
            for item in list(root.iter("item"))[:5]:
                title = item.findtext("title") or ""
                items.append({"symbol": symbol, "headline": title, "source": "Yahoo Finance RSS"})
            return items
        except Exception:
            return []

    def scan(self, symbols: list[str], use_demo: bool = False) -> list[dict]:
        """Fetch + score news for each symbol, publish one event per headline."""
        scored = []
        for symbol in symbols:
            headlines = [h for h in DEMO_NEWS if h["symbol"] == symbol] if use_demo else self.fetch_rss(symbol)
            if not headlines and not use_demo:
                headlines = [h for h in DEMO_NEWS if h["symbol"] == symbol]
            for item in headlines:
                score, engine = self.score(item["headline"])
                record = {
                    "symbol": symbol,
                    "headline": item["headline"],
                    "source": item.get("source", "RSS"),
                    "sentiment": score,
                    "engine": engine,
                }
                scored.append(record)
                self.last_headlines.append(record)
                self.send("news_event", record)
                self.say(
                    f"📰 {symbol}: sentiment {score:+.2f} ({engine}) — {item['headline'][:90]}",
                    symbol=symbol, sentiment=score,
                )
        return scored
