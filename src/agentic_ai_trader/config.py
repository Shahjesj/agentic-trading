"""Settings: which LLM provider each agent uses, and which market-data
source each market uses. Provider NAMES only — API keys live in environment
variables and are never stored here (see providers.py).

Persisted to config.json (provider names + data-source choices only).
"""
from __future__ import annotations

import json
import os
import sys

from .providers import ALL_PROVIDERS


def _base_dir() -> str:
    """Directory for user-writable files (config.json).

    In a PyInstaller exe, ``__file__`` points into the temp extraction
    folder (``_MEIPASS``), which is wiped on exit — so use the folder the
    exe itself lives in instead. In a source checkout, use the project root.
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


CONFIG_PATH = os.path.join(_base_dir(), "config.json")

DEFAULTS = {
    # Profile shown in the dashboard header avatar (display name +
    # trading nickname). No email, no keys — keys live in .env only.
    "profile": {"display_name": "", "nickname": ""},
    "providers": {
        "news": "gemini",
        "analyst": "openai",
        "risk": "local",
        "trader": "local",
    },
    "data_sources": {
        # ordered preference lists; first available feed wins
        "US": ["alpaca", "finnhub", "yfinance"],
        "IN": ["zerodha", "upstox", "angelone", "yfinance"],
    },
    "symbols": ["AAPL", "MSFT", "NVDA", "TSLA", "AMZN"],
    "starting_capital": 100000.0,
    "max_risk_per_trade_pct": 2.0,
    "max_position_pct": 10.0,
    "max_daily_loss_pct": 5.0,
    "max_drawdown_pct": 15.0,
    "max_exposure_pct": 60.0,
    # Decision engine — who decides: the LLM or the rules. The LLM reads
    # the full packet (news + indicators + positions + risk state) and
    # returns strict JSON; the Risk Agent still vets everything after.
    # mode "llm" needs a real key for the analyst's provider, else the
    # rules decide and the dashboard says so. See llm_decision.py.
    "decision": {"mode": "llm", "confidence_threshold": 0.55},
    # Live (real-money) trading — OFF by default. Broker choice + mode
    # only; keys live in .env, never here. See live/safety.py.
    "live": {"broker": None, "mode": "broker-paper", "live_enabled": False},
}

VALID_DATA_SOURCES = ["alpaca", "finnhub", "zerodha", "upstox", "angelone", "yfinance", "simulated"]


class Settings:
    def __init__(self, path: str | None = None):
        self.path = path or CONFIG_PATH
        self.data = json.loads(json.dumps(DEFAULTS))  # deep copy
        # env overrides (names only, never keys)
        for agent in ("news", "analyst", "risk", "trader"):
            env_val = os.environ.get(f"AGENT_{agent.upper()}_PROVIDER")
            if env_val and env_val.lower() in ALL_PROVIDERS:
                self.data["providers"][agent] = env_val.lower()
        self.load()

    def load(self) -> None:
        if os.path.exists(self.path):
            try:
                with open(self.path) as f:
                    saved = json.load(f)
                for key in ("providers", "data_sources", "live", "profile", "decision"):
                    if isinstance(saved.get(key), dict):
                        self.data[key].update(saved[key])
                for key in ("symbols", "starting_capital", "max_risk_per_trade_pct",
                            "max_position_pct", "max_daily_loss_pct",
                            "max_drawdown_pct", "max_exposure_pct"):
                    if key in saved:
                        self.data[key] = saved[key]
            except (json.JSONDecodeError, OSError):
                pass

    def save(self) -> None:
        with open(self.path, "w") as f:
            json.dump(self.data, f, indent=2)

    @property
    def providers(self) -> dict:
        return self.data["providers"]

    @property
    def data_sources(self) -> dict:
        return self.data["data_sources"]

    @property
    def symbols(self) -> list:
        return self.data["symbols"]

    @property
    def profile(self) -> dict:
        return self.data["profile"]

    def set_profile(self, display_name: str = "", nickname: str = "") -> dict:
        """Save the profile (header avatar). Names only — no keys here."""
        self.data["profile"] = {
            "display_name": (display_name or "").strip()[:60],
            "nickname": (nickname or "").strip()[:60],
        }
        self.save()
        return self.data["profile"]

    def set_symbols(self, symbols: list) -> bool:
        clean = [str(s).strip().upper() for s in symbols
                 if isinstance(s, str) and s.strip()][:20]
        if not clean:
            return False
        self.data["symbols"] = clean
        self.save()
        return True

    def set_starting_capital(self, capital: float) -> bool:
        try:
            value = float(capital)
        except (TypeError, ValueError):
            return False
        if value <= 0 or value > 100_000_000:
            return False
        self.data["starting_capital"] = value
        self.save()
        return True

    def set_decision(self, mode: str | None = None,
                     confidence_threshold: float | None = None) -> dict:
        """Set the decision engine: "llm" (LLM decides, rules are the
        fallback) or "rules" (rules only, no LLM call). Threshold 0.5–0.9."""
        if mode is not None:
            if mode not in ("llm", "rules"):
                return {"ok": False, "decision": self.data["decision"]}
            self.data["decision"]["mode"] = mode
        if confidence_threshold is not None:
            try:
                value = float(confidence_threshold)
            except (TypeError, ValueError):
                return {"ok": False, "decision": self.data["decision"]}
            if not 0.5 <= value <= 0.9:
                return {"ok": False, "decision": self.data["decision"]}
            self.data["decision"]["confidence_threshold"] = value
        self.save()
        return {"ok": True, "decision": self.data["decision"]}

    def set_provider(self, agent: str, provider: str) -> bool:
        if agent not in self.data["providers"]:
            return False
        if provider.lower() not in ALL_PROVIDERS:
            return False
        self.data["providers"][agent] = provider.lower()
        self.save()
        return True

    def set_data_sources(self, market: str, sources: list) -> bool:
        if market not in ("US", "IN"):
            return False
        clean = [s for s in sources if s in VALID_DATA_SOURCES]
        if not clean:
            return False
        self.data["data_sources"][market] = clean
        self.save()
        return True
