"""Coordinator / Orchestrator — runs the decision loop and keeps the chain
visible: news -> market tick -> analyst signal -> risk verdict -> execution.
Every step is logged on the bus with a timestamp.
"""
from __future__ import annotations

from .analyst import AnalystAgent
from .bus import Agent, MessageBus
from .market import simulated_history, yfinance_history
from .market_agent import MarketDataAgent
from .news import NewsAgent
from .risk import Order, RiskAgent
from .trader import PaperEngine, TraderAgent


class Coordinator(Agent):
    name = "coordinator"

    def __init__(self, bus: MessageBus, settings, market_agent=None,
                 news_agent=None, analyst_agent=None, risk_agent=None,
                 trader_agent=None, engine=None):
        super().__init__(bus)
        self.settings = settings
        self.engine = engine or PaperEngine(settings.data.get("starting_capital", 100_000.0))
        self.market = market_agent or MarketDataAgent(bus, settings.data_sources)
        self.news = news_agent or NewsAgent(bus, settings.providers.get("news", "local"))
        self.analyst = analyst_agent or AnalystAgent(bus, settings.providers.get("analyst", "local"))
        self.risk = risk_agent or RiskAgent(
            bus, starting_capital=self.engine.starting_capital,
            max_risk_per_trade_pct=settings.data.get("max_risk_per_trade_pct", 2.0),
            max_position_pct=settings.data.get("max_position_pct", 10.0),
            max_daily_loss_pct=settings.data.get("max_daily_loss_pct", 5.0),
            max_drawdown_pct=settings.data.get("max_drawdown_pct", 15.0),
            max_exposure_pct=settings.data.get("max_exposure_pct", 60.0),
        )
        self.trader = trader_agent or TraderAgent(bus, self.engine)
        self.cycles = 0
        self.history_cache: dict[str, list[dict]] = {}

    def history(self, symbol: str) -> list[dict]:
        if symbol not in self.history_cache:
            bars = yfinance_history(symbol, period="6mo")
            source = "yfinance (real)"
            if not bars:
                bars = simulated_history(symbol)
                source = "simulated"
            self.history_cache[symbol] = bars
            self.say(f"📈 {symbol}: loaded {len(bars)} historical bars ({source})", symbol=symbol)
        return self.history_cache[symbol]

    def run_cycle(self, symbols: list[str] | None = None, scan_news: bool = False) -> dict:
        """One full decision loop over all symbols."""
        symbols = symbols or self.settings.symbols
        self.cycles += 1
        if scan_news:
            self.news.scan(symbols)
        quotes = self.market.get_quotes(symbols)
        prices = {s: q.price for s, q in quotes.items()}
        # stop-loss / take-profit exits first
        for fill in self.engine.check_stops(prices):
            self.say(f"🎯 EXIT {fill.symbol}: stop/target hit, sold {fill.shares} @ ${fill.price:.2f}",
                     symbol=fill.symbol)
        actions = []
        for symbol in symbols:
            bars = self.history(symbol)
            closes = [b["close"] for b in bars] + [quotes[symbol].price]
            volumes = [b["volume"] for b in bars]
            signal = self.analyst.signal(symbol, closes, volumes)
            if signal["action"] == "HOLD":
                actions.append({**signal, "executed": False, "veto": None})
                continue
            stop, target = self.risk.suggest_stops(quotes[symbol].price, signal["action"])
            if signal["action"] == "BUY":
                shares = self.risk.size_position(self.engine.equity(prices), quotes[symbol].price, stop)
            else:
                pos = self.engine.positions.get(symbol)
                shares = pos.shares if pos else 0
            order = Order(symbol, signal["action"], quotes[symbol].price, shares,
                          stop, target, reason=signal["reasoning"][:200])
            equity = self.engine.equity(prices)
            approved, reason = self.risk.vet(
                order, equity, self.engine.positions_value(prices), self.engine.cash,
                {s: p.shares for s, p in self.engine.positions.items()})
            if not approved:
                actions.append({**signal, "executed": False, "veto": reason})
                continue
            if shares <= 0:
                actions.append({**signal, "executed": False, "veto": "position size is 0"})
                continue
            fill = self.trader.execute(order)
            actions.append({**signal, "executed": fill is not None, "veto": None,
                            "fill_price": fill.price if fill else None, "shares": shares})
        self.engine.equity_curve.append(self.engine.equity(prices))
        return {"cycle": self.cycles, "prices": prices, "actions": actions,
                "equity": self.engine.equity(prices), "cash": self.engine.cash}

    def run_session(self, cycles: int = 3, scan_news: bool = True) -> dict:
        results = []
        for _ in range(cycles):
            results.append(self.run_cycle(scan_news=scan_news and _ == 0))
        return {"cycles": results, "final_equity": self.engine.equity(
            {s: q.price for s, q in self.market.last_quotes.items()}),
            "fills": len(self.engine.fills), "vetoes": len(self.risk.vetoes)}
