"""Live-trading safety — HARD limits enforced in code, never by an LLM.

These limits are stricter than the paper Risk Agent's, and they apply
only to real-broker orders (BROKER-PAPER and LIVE):

  - max risk per trade:      1% of equity (position sized from stop distance)
  - max position:            5% of equity in one symbol
  - max order value:         $5,000 (USD brokers) / ₹100,000 (INR brokers)
  - max daily loss:          2% — trading halts for the rest of the day
  - max total drawdown:     10% — trading halts until MANUALLY re-enabled
  - kill switch:             stops ALL live trading immediately, in-memory
                             AND via a ``KILL_SWITCH`` file in the app folder
                             (so it survives a restart while the file exists)

LIVE mode itself is off by default and needs TWO things:
  1. ``LIVE_TRADING=true`` in .env (persistent opt-in), and
  2. the dashboard "Enable live trading" toggle (per-session opt-in).

BROKER-PAPER mode (Alpaca paper account — real broker API, fake money)
needs neither; it is the safe way to test the whole live pipeline.
"""
from __future__ import annotations

import os
from datetime import date

from ..config import _base_dir
from ..risk import Order

KILL_SWITCH_FILE = "KILL_SWITCH"

# Hard limits — change these only by editing this file, never via an LLM.
MAX_RISK_PER_TRADE_PCT = 1.0
MAX_POSITION_PCT = 5.0
MAX_DAILY_LOSS_PCT = 2.0
MAX_DRAWDOWN_PCT = 10.0
MAX_ORDER_VALUE_USD = 5_000.0
MAX_ORDER_VALUE_INR = 100_000.0
APPROVAL_FIRST_N = 10  # first N live trades need dashboard approval


def live_env_opt_in() -> bool:
    """The persistent opt-in: LIVE_TRADING=true in the environment/.env."""
    return os.environ.get("LIVE_TRADING", "").strip().lower() == "true"


class LiveSafety:
    """Tracks equity, halts and the kill switch for live/broker orders."""

    def __init__(self, starting_equity: float = 0.0,
                 max_risk_per_trade_pct: float = MAX_RISK_PER_TRADE_PCT,
                 max_position_pct: float = MAX_POSITION_PCT,
                 max_daily_loss_pct: float = MAX_DAILY_LOSS_PCT,
                 max_drawdown_pct: float = MAX_DRAWDOWN_PCT,
                 max_order_value_usd: float = MAX_ORDER_VALUE_USD,
                 max_order_value_inr: float = MAX_ORDER_VALUE_INR,
                 base_dir: str | None = None):
        self.max_risk_per_trade_pct = max_risk_per_trade_pct
        self.max_position_pct = max_position_pct
        self.max_daily_loss_pct = max_daily_loss_pct
        self.max_drawdown_pct = max_drawdown_pct
        self.max_order_value_usd = max_order_value_usd
        self.max_order_value_inr = max_order_value_inr
        self.base_dir = base_dir or _base_dir()
        self.starting_equity = starting_equity
        self.peak_equity = starting_equity
        self.day_start_equity = starting_equity
        self.day = date.today()
        self.halted_day: date | None = None       # daily-loss halt (auto-resets)
        self.halted_drawdown = False              # needs manual re-enable
        self.kill_engaged = False
        self.vetoes: list[dict] = []

    # -- kill switch ------------------------------------------------------
    @property
    def kill_switch_path(self) -> str:
        return os.path.join(self.base_dir, KILL_SWITCH_FILE)

    def engage_kill_switch(self) -> None:
        """Stop all live trading now, and persist it to a file."""
        self.kill_engaged = True
        try:
            with open(self.kill_switch_path, "w", encoding="utf-8") as f:
                f.write("Live trading stopped by kill switch.\n"
                        "Delete this file (or use Resume in the dashboard) to re-enable.\n")
        except OSError:
            pass

    def clear_kill_switch(self) -> None:
        self.kill_engaged = False
        try:
            os.remove(self.kill_switch_path)
        except OSError:
            pass

    def is_killed(self) -> bool:
        """True if the in-memory switch is on OR the flag file exists."""
        return self.kill_engaged or os.path.exists(self.kill_switch_path)

    # -- equity tracking --------------------------------------------------
    def update_equity(self, equity: float) -> None:
        """Call with the broker's current equity before vetting an order."""
        today = date.today()
        if today != self.day:
            # new trading day: daily-loss halt lifts automatically
            self.day = today
            self.day_start_equity = equity
            self.halted_day = None
        if equity <= 0:
            return
        if self.day_start_equity <= 0:
            self.day_start_equity = equity
        if self.starting_equity <= 0:
            self.starting_equity = equity
            self.peak_equity = equity
        self.peak_equity = max(self.peak_equity, equity)
        if self.daily_loss_pct(equity) >= self.max_daily_loss_pct:
            self.halted_day = today
        if self.drawdown_pct(equity) >= self.max_drawdown_pct:
            self.halted_drawdown = True

    def daily_loss_pct(self, equity: float) -> float:
        if self.day_start_equity <= 0:
            return 0.0
        return (self.day_start_equity - equity) / self.day_start_equity * 100

    def drawdown_pct(self, equity: float) -> float:
        if self.peak_equity <= 0:
            return 0.0
        return (self.peak_equity - equity) / self.peak_equity * 100

    @property
    def halted(self) -> bool:
        return self.is_killed() or self.halted_day is not None or self.halted_drawdown

    def halt_reason(self) -> str:
        if self.is_killed():
            return "kill switch engaged"
        if self.halted_day is not None:
            return f"max daily loss hit ({self.max_daily_loss_pct}%) — halted for today"
        if self.halted_drawdown:
            return f"max drawdown hit ({self.max_drawdown_pct}%) — halted until manually re-enabled"
        return ""

    def manual_resume(self) -> None:
        """Re-enable after a drawdown halt. Does NOT lift the kill switch
        or a same-day daily-loss halt."""
        self.halted_drawdown = False

    # -- position sizing --------------------------------------------------
    def size_position(self, equity: float, entry: float, stop_loss: float,
                      currency: str = "USD") -> int:
        """Shares such that a stop-loss hit loses at most 1% of equity,
        capped at 5% of equity in one symbol and at the max order value."""
        risk_amount = equity * self.max_risk_per_trade_pct / 100
        risk_per_share = abs(entry - stop_loss)
        if risk_per_share <= 0 or entry <= 0:
            return 0
        by_risk = int(risk_amount // risk_per_share)
        by_cap = int((equity * self.max_position_pct / 100) // entry)
        max_value = (self.max_order_value_inr if currency == "INR"
                     else self.max_order_value_usd)
        by_value = int(max_value // entry)
        return max(0, min(by_risk, by_cap, by_value))

    # -- vetting ----------------------------------------------------------
    def vet(self, order: Order, equity: float, positions_value: float,
            cash: float, currency: str = "USD") -> tuple[bool, str]:
        """Return (approved, reason). Every check is arithmetic, never an LLM."""
        if self.is_killed():
            return self._veto(order, "kill switch engaged — all live trading stopped")
        if self.halted_day is not None:
            return self._veto(order, self.halt_reason())
        if self.halted_drawdown:
            return self._veto(order, self.halt_reason())
        if order.action == "BUY":
            order_value = order.price * order.shares
            max_value = (self.max_order_value_inr if currency == "INR"
                         else self.max_order_value_usd)
            if order_value > max_value:
                return self._veto(
                    order, f"order too big: {order_value:,.0f} > max order value {max_value:,.0f}")
            if order_value > equity * self.max_position_pct / 100:
                return self._veto(
                    order, f"position too big: {order_value:,.0f} > {self.max_position_pct}% of equity")
            if order_value > cash:
                return self._veto(
                    order, f"not enough cash: need {order_value:,.0f}, have {cash:,.0f}")
        return True, "within all live limits"

    def _veto(self, order: Order, reason: str) -> tuple[bool, str]:
        self.vetoes.append({"symbol": order.symbol, "action": order.action,
                            "reason": reason})
        return False, reason
