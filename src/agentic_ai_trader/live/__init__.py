"""Live (real-money) trading support for the Agentic AI Trader.

Everything in here is OFF by default. Live mode needs
``LIVE_TRADING=true`` in .env AND the dashboard toggle, and even then
the first 10 live trades wait for the user's approval.

Start in BROKER-PAPER mode (Alpaca paper account — real broker API,
fake money) to test the whole pipeline with zero real money at stake.
"""
from __future__ import annotations

from .base import BrokerAdapter, BrokerBalance, BrokerOrderResult, BrokerPosition
from .manager import BROKERS, LiveManager, PendingOrder, build_adapter
from .safety import LiveSafety, live_env_opt_in

__all__ = [
    "BrokerAdapter", "BrokerBalance", "BrokerOrderResult", "BrokerPosition",
    "LiveManager", "LiveSafety", "PendingOrder", "build_adapter",
    "live_env_opt_in", "BROKERS",
]
