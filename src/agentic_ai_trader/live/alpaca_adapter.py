"""Alpaca adapter (US stocks) — official ``alpaca-py`` SDK.

Keys: ``APCA_API_KEY_ID`` / ``APCA_API_SECRET_KEY`` (Alpaca's standard
names). The project's older ``ALPACA_API_KEY`` / ``ALPACA_API_SECRET``
names are accepted as a fallback so one key pair serves both the live
price feed and order placement.

``paper=True`` (the default) points the SDK at Alpaca's paper-trading
endpoint (https://paper-api.alpaca.markets) — real broker API, fake
money. ``paper=False`` is real money and is only used when live mode
is explicitly enabled (see live/safety.py).
"""
from __future__ import annotations

import os

from .base import BrokerAdapter, BrokerBalance, BrokerOrderResult, BrokerPosition


def alpaca_keys() -> tuple[str, str]:
    """Return (key_id, secret), preferring APCA_* names, falling back to ALPACA_*."""
    key_id = os.environ.get("APCA_API_KEY_ID") or os.environ.get("ALPACA_API_KEY", "")
    secret = os.environ.get("APCA_API_SECRET_KEY") or os.environ.get("ALPACA_API_SECRET", "")
    return key_id, secret


class AlpacaAdapter(BrokerAdapter):
    name = "alpaca"
    currency = "USD"

    def __init__(self, api_key: str = "", secret_key: str = "", paper: bool = True,
                 client=None):
        super().__init__(paper=paper, client=client)
        self.api_key = api_key or alpaca_keys()[0]
        self.secret_key = secret_key or alpaca_keys()[1]
        if self.client is None:
            if not self.api_key or not self.secret_key:
                raise ValueError("Alpaca API key/secret not set — add APCA_API_KEY_ID and APCA_API_SECRET_KEY to .env")
            from alpaca.trading.client import TradingClient

            self.client = TradingClient(self.api_key, self.secret_key, paper=paper)

    def place_order(self, symbol: str, action: str, shares: int) -> BrokerOrderResult:
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest

        side = OrderSide.BUY if action.upper() == "BUY" else OrderSide.SELL
        request = MarketOrderRequest(
            symbol=symbol, qty=shares, side=side, time_in_force=TimeInForce.DAY
        )
        try:
            order = self.client.submit_order(request)
        except Exception as exc:  # noqa: BLE001 — broker errors surface as messages
            return BrokerOrderResult(order_id="", symbol=symbol, action=action.upper(),
                                     shares=shares, status="error", message=str(exc)[:200])
        order_id = str(self._get(order, "id", default=""))
        status = str(self._get(order, "status", default="submitted"))
        return BrokerOrderResult(order_id=order_id, symbol=symbol, action=action.upper(),
                                 shares=shares, status=status)

    def get_positions(self) -> list[BrokerPosition]:
        try:
            raw = self.client.get_all_positions()
        except Exception:  # noqa: BLE001
            return []
        out = []
        for p in raw or []:
            out.append(BrokerPosition(
                symbol=str(self._get(p, "symbol", default="")),
                shares=self._num(self._get(p, "qty", default=0)),
                avg_price=self._num(self._get(p, "avg_entry_price", default=0)),
                current_price=self._num(self._get(p, "current_price", default=0)),
                market_value=self._num(self._get(p, "market_value", default=0)),
            ))
        return out

    def get_balance(self) -> BrokerBalance:
        account = self.client.get_account()
        return BrokerBalance(
            cash=self._num(self._get(account, "cash", default=0)),
            equity=self._num(self._get(account, "equity", default=0)),
            buying_power=self._num(self._get(account, "buying_power", default=0)),
            currency="USD",
        )

    def cancel_all(self) -> int:
        try:
            cancelled = self.client.cancel_orders()
        except Exception:  # noqa: BLE001
            return 0
        return len(cancelled or [])

    def check_connection(self) -> dict:
        try:
            account = self.client.get_account()
        except Exception as exc:  # noqa: BLE001
            return {"connected": False, "detail": f"Alpaca connection failed: {str(exc)[:120]}"}
        status = str(self._get(account, "status", default=""))
        return {"connected": True,
                "detail": f"Alpaca {'paper' if self.paper else 'LIVE'} account connected (status: {status or 'ok'})"}
