"""Trader / Executor Agent + paper-trading engine.

SIMULATED MONEY ONLY. Orders fill at the current (real or simulated) price
with modelled slippage + fees. No brokerage connection, no real orders.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .bus import Agent, MessageBus
from .risk import Order

FEE_PER_TRADE = 1.00
SLIPPAGE_PCT = 0.05  # 0.05% against the trader


@dataclass
class Position:
    symbol: str
    shares: int
    avg_price: float
    stop_loss: float = 0.0
    take_profit: float = 0.0


@dataclass
class Fill:
    symbol: str
    action: str
    shares: int
    price: float
    fee: float
    timestamp: str = ""


class PaperEngine:
    """The simulated brokerage account."""

    def __init__(self, starting_capital: float = 100_000.0):
        self.starting_capital = starting_capital
        self.cash = starting_capital
        self.positions: dict[str, Position] = {}
        self.fills: list[Fill] = []
        self.trade_pnls: list[float] = []  # realised PnL of each closed sale
        self.equity_curve: list[float] = [starting_capital]
        self.realised_pnl = 0.0

    def positions_value(self, prices: dict[str, float]) -> float:
        return sum(p.shares * prices.get(sym, p.avg_price) for sym, p in self.positions.items())

    def equity(self, prices: dict[str, float]) -> float:
        return self.cash + self.positions_value(prices)

    def execute(self, order: Order, fill_timestamp: str = "") -> Fill | None:
        fill_price = order.price * (1 + SLIPPAGE_PCT / 100) if order.action == "BUY" else order.price * (1 - SLIPPAGE_PCT / 100)
        fill_price = round(fill_price, 2)
        if order.action == "BUY":
            cost = fill_price * order.shares + FEE_PER_TRADE
            if cost > self.cash:
                return None
            self.cash -= cost
            pos = self.positions.get(order.symbol)
            if pos:
                total = pos.avg_price * pos.shares + fill_price * order.shares
                pos.shares += order.shares
                pos.avg_price = total / pos.shares
                pos.stop_loss, pos.take_profit = order.stop_loss, order.take_profit
            else:
                self.positions[order.symbol] = Position(order.symbol, order.shares, fill_price,
                                                        order.stop_loss, order.take_profit)
        else:  # SELL
            pos = self.positions.get(order.symbol)
            if not pos or pos.shares < order.shares:
                return None
            proceeds = fill_price * order.shares - FEE_PER_TRADE
            self.cash += proceeds
            pnl = (fill_price - pos.avg_price) * order.shares - FEE_PER_TRADE
            self.realised_pnl += pnl
            self.trade_pnls.append(pnl)
            pos.shares -= order.shares
            if pos.shares == 0:
                del self.positions[order.symbol]
        fill = Fill(order.symbol, order.action, order.shares, fill_price, FEE_PER_TRADE, fill_timestamp)
        self.fills.append(fill)
        return fill

    def check_stops(self, prices: dict[str, float], timestamp: str = "") -> list[Fill]:
        """Stop-loss / take-profit exits. Returns the fills they caused."""
        exits = []
        for symbol, pos in list(self.positions.items()):
            price = prices.get(symbol)
            if price is None:
                continue
            if pos.stop_loss and price <= pos.stop_loss:
                exits.append(self.execute(Order(symbol, "SELL", price, pos.shares,
                                                reason="stop-loss hit"), timestamp))
            elif pos.take_profit and price >= pos.take_profit:
                exits.append(self.execute(Order(symbol, "SELL", price, pos.shares,
                                                reason="take-profit hit"), timestamp))
        return [f for f in exits if f]


class TraderAgent(Agent):
    name = "trader"

    def __init__(self, bus: MessageBus, engine: PaperEngine):
        super().__init__(bus)
        self.engine = engine

    def execute(self, order: Order) -> Fill | None:
        fill = self.engine.execute(order)
        if fill:
            self.send("trade_executed", {
                "symbol": order.symbol, "action": order.action, "shares": order.shares,
                "price": fill.price, "fee": fill.fee, "reason": order.reason,
            })
            self.say(f"💰 EXECUTED {order.action} {order.shares} {order.symbol} @ ${fill.price:.2f} (fee ${fill.fee:.2f})",
                     symbol=order.symbol, action=order.action)
        else:
            self.say(f"⚠️ EXECUTION FAILED {order.action} {order.shares} {order.symbol} — insufficient cash/shares",
                     symbol=order.symbol)
        return fill
