"""Risk Agent — vets every proposed trade against HARD limits written in
code. These limits are never delegated to an LLM: the LLM may advise, but
the veto is arithmetic.

Limits (defaults, configurable in settings):
  - max risk per trade: 2% of capital (position sized from stop-loss distance)
  - max position: 10% of portfolio value in one symbol
  - max daily loss: 5% — trading halts for the day once hit
  - max drawdown: 15% from peak equity — trading halts
  - max exposure: 60% of portfolio in open positions
"""
from __future__ import annotations

from dataclasses import dataclass

from .bus import Agent, MessageBus


@dataclass
class Order:
    symbol: str
    action: str  # BUY or SELL
    price: float
    shares: int = 0
    stop_loss: float = 0.0
    take_profit: float = 0.0
    reason: str = ""


class RiskAgent(Agent):
    name = "risk"

    def __init__(self, bus: MessageBus, starting_capital: float = 100_000.0,
                 max_risk_per_trade_pct: float = 2.0, max_position_pct: float = 10.0,
                 max_daily_loss_pct: float = 5.0, max_drawdown_pct: float = 15.0,
                 max_exposure_pct: float = 60.0):
        super().__init__(bus)
        self.starting_capital = starting_capital
        self.max_risk_per_trade_pct = max_risk_per_trade_pct
        self.max_position_pct = max_position_pct
        self.max_daily_loss_pct = max_daily_loss_pct
        self.max_drawdown_pct = max_drawdown_pct
        self.max_exposure_pct = max_exposure_pct
        self.peak_equity = starting_capital
        self.day_start_equity = starting_capital
        self.vetoes: list[dict] = []

    # -- position sizing -------------------------------------------------
    def size_position(self, equity: float, entry: float, stop_loss: float) -> int:
        """Shares such that a stop-loss hit loses at most max_risk% of equity,
        capped so the position itself never exceeds max_position% of equity
        (a 2% risk with a 3% stop would otherwise imply a ~66% position)."""
        risk_amount = equity * self.max_risk_per_trade_pct / 100
        risk_per_share = abs(entry - stop_loss)
        if risk_per_share <= 0:
            return 0
        by_risk = int(risk_amount // risk_per_share)
        by_cap = int((equity * self.max_position_pct / 100) // entry)
        return max(0, min(by_risk, by_cap))

    def suggest_stops(self, price: float, action: str) -> tuple[float, float]:
        if action == "BUY":
            return round(price * 0.97, 2), round(price * 1.06, 2)  # -3% stop, +6% target
        return round(price * 1.03, 2), round(price * 0.94, 2)

    # -- vetting ---------------------------------------------------------
    def vet(self, order: Order, equity: float, positions_value: float,
            cash: float, open_positions: dict) -> tuple[bool, str]:
        """Return (approved, reason). A veto is logged on the bus."""
        # drawdown halt
        self.peak_equity = max(self.peak_equity, equity)
        drawdown = (self.peak_equity - equity) / self.peak_equity * 100
        if drawdown >= self.max_drawdown_pct:
            return self._veto(order, f"max drawdown hit ({drawdown:.1f}% >= {self.max_drawdown_pct}%) — trading halted")
        # daily loss halt
        daily_loss = (self.day_start_equity - equity) / self.day_start_equity * 100
        if daily_loss >= self.max_daily_loss_pct:
            return self._veto(order, f"max daily loss hit ({daily_loss:.1f}% >= {self.max_daily_loss_pct}%) — trading halted today")
        # exposure cap
        if order.action == "BUY":
            exposure = (positions_value + order.price * order.shares) / equity * 100
            if exposure > self.max_exposure_pct:
                return self._veto(order, f"exposure cap: {exposure:.1f}% > {self.max_exposure_pct}%")
            # position cap
            pos_value = order.price * order.shares
            if pos_value > equity * self.max_position_pct / 100:
                return self._veto(order, f"position too big: ${pos_value:,.0f} > {self.max_position_pct}% of equity")
            # cash check
            if pos_value > cash:
                return self._veto(order, f"not enough cash: need ${pos_value:,.0f}, have ${cash:,.0f}")
        if order.action == "SELL":
            held = open_positions.get(order.symbol, 0)
            if held < order.shares:
                return self._veto(order, f"cannot sell {order.shares} {order.symbol}: only {held} held")
        self.send("risk_verdict", {"symbol": order.symbol, "approved": True,
                                   "reason": "within all limits", "action": order.action})
        return True, "within all limits"

    def _veto(self, order: Order, reason: str) -> tuple[bool, str]:
        record = {"symbol": order.symbol, "approved": False, "reason": reason, "action": order.action}
        self.vetoes.append(record)
        self.send("risk_verdict", record)
        self.say(f"🛑 VETO {order.symbol} {order.action}: {reason}", symbol=order.symbol)
        return False, reason
