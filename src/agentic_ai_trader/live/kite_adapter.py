"""Zerodha Kite adapter (India) — official ``kiteconnect`` SDK.

Keys: ``KITE_API_KEY`` / ``KITE_ACCESS_TOKEN``. The access token is a
daily session token: generate it each morning from the Kite Connect
login flow (https://kite.trade/connect/login), then paste it into the
dashboard or .env. Orders are MARKET orders, product CNC (delivery),
on the NSE, variety ``regular``.

Currency is INR throughout; the live safety limits use the INR max
order value (₹100,000) for this adapter.
"""
from __future__ import annotations

import os

from .base import BrokerAdapter, BrokerBalance, BrokerOrderResult, BrokerPosition


def kite_keys() -> tuple[str, str]:
    return os.environ.get("KITE_API_KEY", ""), os.environ.get("KITE_ACCESS_TOKEN", "")


class KiteAdapter(BrokerAdapter):
    name = "zerodha"
    currency = "INR"

    def __init__(self, api_key: str = "", access_token: str = "", paper: bool = True,
                 client=None):
        # Kite has no paper-trading mode: "paper" here means the adapter
        # is used for connection checks only until the user enables LIVE.
        super().__init__(paper=paper, client=client)
        self.api_key = api_key or kite_keys()[0]
        self.access_token = access_token or kite_keys()[1]
        if self.client is None:
            if not self.api_key or not self.access_token:
                raise ValueError("Kite API key/access token not set — add KITE_API_KEY and KITE_ACCESS_TOKEN to .env")
            from kiteconnect import KiteConnect

            self.client = KiteConnect(api_key=self.api_key)
            self.client.set_access_token(self.access_token)

    def place_order(self, symbol: str, action: str, shares: int) -> BrokerOrderResult:
        from kiteconnect import KiteConnect

        tx = (KiteConnect.TRANSACTION_TYPE_BUY if action.upper() == "BUY"
              else KiteConnect.TRANSACTION_TYPE_SELL)
        try:
            order_id = self.client.place_order(
                variety=KiteConnect.VARIETY_REGULAR,
                exchange=KiteConnect.EXCHANGE_NSE,
                tradingsymbol=symbol,
                transaction_type=tx,
                quantity=int(shares),
                product=KiteConnect.PRODUCT_CNC,
                order_type=KiteConnect.ORDER_TYPE_MARKET,
            )
        except Exception as exc:  # noqa: BLE001 — broker errors surface as messages
            return BrokerOrderResult(order_id="", symbol=symbol, action=action.upper(),
                                     shares=shares, status="error", message=str(exc)[:200])
        return BrokerOrderResult(order_id=str(order_id), symbol=symbol,
                                 action=action.upper(), shares=shares, status="submitted")

    def get_positions(self) -> list[BrokerPosition]:
        try:
            raw = self.client.positions()
        except Exception:  # noqa: BLE001
            return []
        out = []
        for p in (raw or {}).get("net", []) or []:
            out.append(BrokerPosition(
                symbol=str(self._get(p, "tradingsymbol", default="")),
                shares=self._num(self._get(p, "quantity", default=0)),
                avg_price=self._num(self._get(p, "average_price", default=0)),
                current_price=self._num(self._get(p, "last_price", default=0)),
                market_value=self._num(self._get(p, "value", default=0)),
            ))
        return out

    def get_balance(self) -> BrokerBalance:
        margins = self.client.margins("equity")
        equity = (margins or {}).get("equity", {}) or {}
        available = equity.get("available", {}) or {}
        return BrokerBalance(
            cash=self._num(available.get("cash", 0)),
            equity=self._num(equity.get("net", 0)) or self._num(available.get("cash", 0)),
            buying_power=self._num(available.get("cash", 0)),
            currency="INR",
        )

    def cancel_all(self) -> int:
        from kiteconnect import KiteConnect

        try:
            orders = self.client.orders()
        except Exception:  # noqa: BLE001
            return 0
        cancelled = 0
        for order in orders or []:
            if str(self._get(order, "status", default="")).upper() in ("OPEN", "TRIGGER PENDING"):
                try:
                    self.client.cancel_order(
                        variety=KiteConnect.VARIETY_REGULAR,
                        order_id=self._get(order, "order_id"),
                    )
                    cancelled += 1
                except Exception:  # noqa: BLE001
                    continue
        return cancelled

    def check_connection(self) -> dict:
        try:
            self.client.margins("equity")
        except Exception as exc:  # noqa: BLE001
            return {"connected": False,
                    "detail": f"Kite connection failed: {str(exc)[:120]} (access token expires daily — regenerate it)"}
        return {"connected": True, "detail": "Zerodha Kite connected (equity margins readable)"}
