"""Live broker adapters — one common interface, every broker behind it.

Two brokers are supported:
  - Alpaca (US stocks) — official ``alpaca-py`` SDK, paper + live.
  - Zerodha Kite (India) — official ``kiteconnect`` SDK.

Both adapters are constructed with an optional ``client`` argument so
tests can inject a fake client; in production the real SDK client is
built from the API keys (env vars / .env only, never hardcoded).
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class BrokerPosition:
    symbol: str
    shares: float
    avg_price: float
    current_price: float = 0.0
    market_value: float = 0.0


@dataclass
class BrokerOrderResult:
    order_id: str
    symbol: str
    action: str  # BUY or SELL
    shares: int
    status: str = "submitted"  # submitted | accepted | filled | rejected | error
    message: str = ""


@dataclass
class BrokerBalance:
    cash: float
    equity: float
    buying_power: float = 0.0
    currency: str = "USD"


class BrokerAdapter:
    """Common interface every broker adapter implements."""

    name = "base"
    currency = "USD"

    def __init__(self, paper: bool = True, client=None):
        self.paper = paper
        self.client = client

    # -- required ---------------------------------------------------------
    def place_order(self, symbol: str, action: str, shares: int) -> BrokerOrderResult:
        raise NotImplementedError

    def get_positions(self) -> list[BrokerPosition]:
        raise NotImplementedError

    def get_balance(self) -> BrokerBalance:
        raise NotImplementedError

    def cancel_all(self) -> int:
        """Cancel every open order. Returns the number cancelled."""
        raise NotImplementedError

    def check_connection(self) -> dict:
        """Return {"connected": bool, "detail": str} — never includes keys."""
        raise NotImplementedError

    # -- helpers ----------------------------------------------------------
    @property
    def mode_label(self) -> str:
        """BROKER-PAPER (real broker API, fake money) or LIVE (real money)."""
        return "BROKER-PAPER" if self.paper else "LIVE"

    def _num(self, value, default: float = 0.0) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    def _get(self, obj, *names, default=None):
        """Attribute-or-dict access: SDK models are objects, fakes are dicts."""
        for name in names:
            if isinstance(obj, dict):
                if name in obj and obj[name] is not None:
                    return obj[name]
            elif hasattr(obj, name):
                value = getattr(obj, name)
                if value is not None:
                    return value
        return default
