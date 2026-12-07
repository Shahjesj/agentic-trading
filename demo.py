"""End-to-end demo: backtests on real history + a live paper-trading session.
Writes samples/demo_results.json and prints the numbers.
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from agentic_ai_trader.backtest import run_backtest
from agentic_ai_trader.bus import MessageBus
from agentic_ai_trader.config import Settings
from agentic_ai_trader.coordinator import Coordinator

BASE = os.path.dirname(os.path.abspath(__file__))


def main():
    settings = Settings(path=os.path.join(BASE, "config.json"))
    bus = MessageBus()
    coord = Coordinator(bus, settings)

    print("=== BACKTESTS (real historical prices via yfinance) ===")
    backtests = {}
    for symbol in settings.symbols:
        result = run_backtest(symbol, starting_capital=settings.data["starting_capital"])
        backtests[symbol] = result
        print(f"{symbol}: {result['data_source']}, {result['bars']} bars, "
              f"return {result['total_return_pct']}%, trades {result['trades']}, "
              f"win rate {result['win_rate_pct']}%, max drawdown {result['max_drawdown_pct']}%, "
              f"final ${result['final_equity']:,.2f}")

    print("\n=== LIVE PAPER-TRADING SESSION (3 cycles) ===")
    session = coord.run_session(cycles=3, scan_news=True)
    prices = {s: q.price for s, q in coord.market.last_quotes.items()}
    print(f"Quotes used:")
    for symbol, quote in coord.market.last_quotes.items():
        print(f"  {symbol}: ${quote.price:.2f} — {quote.label} (tick {quote.timestamp})")
    print(f"Final equity: ${session['final_equity']:,.2f} "
          f"(started ${coord.engine.starting_capital:,.2f})")
    print(f"Fills: {session['fills']}, risk vetoes: {session['vetoes']}")
    print(f"Open positions: {len(coord.engine.positions)}")

    results = {
        "mode": "PAPER TRADING ONLY — simulated money, no real orders",
        "backtests": backtests,
        "session": {
            "cycles": 3,
            "starting_capital": coord.engine.starting_capital,
            "final_equity": round(session["final_equity"], 2),
            "fills": session["fills"],
            "vetoes": session["vetoes"],
            "open_positions": [
                {"symbol": p.symbol, "shares": p.shares, "avg_price": p.avg_price}
                for p in coord.engine.positions.values()
            ],
            "quotes": [
                {"symbol": q.symbol, "price": q.price, "source": q.source,
                 "live": q.live, "label": q.label, "timestamp": q.timestamp}
                for q in coord.market.last_quotes.values()
            ],
        },
        "agent_activity": [
            {"type": e.type, "sender": e.sender, "timestamp": e.timestamp, "payload": e.payload}
            for e in bus.recent(200)
        ],
    }
    os.makedirs(os.path.join(BASE, "samples"), exist_ok=True)
    with open(os.path.join(BASE, "samples", "demo_results.json"), "w") as f:
        json.dump(results, f, indent=2)
    print("\nWrote samples/demo_results.json")


if __name__ == "__main__":
    main()
