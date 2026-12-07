"""Backtesting — run the whole agent chain (analyst + risk + paper engine)
over REAL historical prices from yfinance (simulated only if yfinance fails,
and labelled so). Reports return, win rate, max drawdown, trade count.
Backtests do not predict the future.
"""
from __future__ import annotations

from .analyst import AnalystAgent
from .bus import MessageBus
from .market import simulated_history, yfinance_history
from .risk import Order, RiskAgent
from .trader import PaperEngine


def max_drawdown(equity_curve: list[float]) -> float:
    peak = equity_curve[0]
    worst = 0.0
    for value in equity_curve:
        peak = max(peak, value)
        worst = max(worst, (peak - value) / peak * 100)
    return round(worst, 2)


def run_backtest(symbol: str, starting_capital: float = 100_000.0,
                 period: str = "6mo") -> dict:
    bus = MessageBus()
    bars = yfinance_history(symbol, period=period)
    source = "yfinance (real historical)"
    if not bars:
        bars = simulated_history(symbol, days=120)
        source = "simulated"
    closes = [b["close"] for b in bars]
    volumes = [b["volume"] for b in bars]

    analyst = AnalystAgent(bus)
    risk = RiskAgent(bus, starting_capital=starting_capital)
    engine = PaperEngine(starting_capital)
    wins, losses = 0, 0
    trades = 0

    for i in range(60, len(closes)):
        window_closes = closes[: i + 1]
        window_vols = volumes[: i + 1]
        price = closes[i]
        # exits on stops
        for fill in engine.check_stops({symbol: price}):
            trades += 1
        signal = analyst.signal(symbol, window_closes, window_vols)
        if signal["action"] == "HOLD":
            engine.equity_curve.append(engine.equity({symbol: price}))
            continue
        stop, target = risk.suggest_stops(price, signal["action"])
        if signal["action"] == "BUY":
            shares = risk.size_position(engine.equity({symbol: price}), price, stop)
            if shares <= 0:
                continue
        else:
            pos = engine.positions.get(symbol)
            shares = pos.shares if pos else 0
            if shares <= 0:
                continue
        order = Order(symbol, signal["action"], price, shares, stop, target)
        approved, _ = risk.vet(order, engine.equity({symbol: price}),
                               engine.positions_value({symbol: price}), engine.cash,
                               {s: p.shares for s, p in engine.positions.items()})
        if not approved:
            engine.equity_curve.append(engine.equity({symbol: price}))
            continue
        fill = engine.execute(order)
        if fill:
            trades += 1
        engine.equity_curve.append(engine.equity({symbol: price}))

    final_equity = engine.equity({symbol: closes[-1]})
    total_return = (final_equity - starting_capital) / starting_capital * 100
    closed = [f for f in engine.fills if f.action == "SELL"]
    win_rate = round(sum(1 for p in engine.trade_pnls if p > 0) / max(len(engine.trade_pnls), 1) * 100, 1) if engine.trade_pnls else 0.0
    return {
        "symbol": symbol,
        "data_source": source,
        "bars": len(bars),
        "starting_capital": starting_capital,
        "final_equity": round(final_equity, 2),
        "total_return_pct": round(total_return, 2),
        "trades": trades,
        "closed_trades": len(closed),
        "win_rate_pct": win_rate,
        "max_drawdown_pct": max_drawdown(engine.equity_curve),
        "realised_pnl": round(engine.realised_pnl, 2),
        "vetoes": len(risk.vetoes),
    }
