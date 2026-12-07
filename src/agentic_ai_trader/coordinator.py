"""Coordinator / Orchestrator — runs the decision loop and keeps the chain
visible: news -> market tick -> analyst signal -> risk verdict -> execution.
Every step is logged on the bus with a timestamp.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

from .analyst import AnalystAgent
from .bus import Agent, MessageBus
from .indicators import analyse
from .llm_decision import (
    DEFAULT_CONFIDENCE_THRESHOLD, LLMDecisionEngine, build_packet,
)
from .market import simulated_history, yfinance_history
from .market_agent import MarketDataAgent
from .news import NewsAgent
from .risk import Order, RiskAgent
from .trader import PaperEngine, TraderAgent


class Coordinator(Agent):
    name = "coordinator"

    def __init__(self, bus: MessageBus, settings, market_agent=None,
                 news_agent=None, analyst_agent=None, risk_agent=None,
                 trader_agent=None, engine=None, live_manager=None):
        super().__init__(bus)
        self.settings = settings
        self.live_manager = live_manager  # None = paper engine only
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
        # LLM Decision Engine — one engine drives BOTH paper and live
        # decisions. Same packet, same guardrails; only the execution path
        # (paper engine vs live broker) differs afterwards.
        decision_cfg = settings.data.get("decision", {})
        self.decision_engine = LLMDecisionEngine(
            provider=self.analyst.provider,
            provider_name=settings.providers.get("analyst", "openai"),
            mode=decision_cfg.get("mode", "llm"),
            confidence_threshold=decision_cfg.get(
                "confidence_threshold", DEFAULT_CONFIDENCE_THRESHOLD),
            max_position_pct=settings.data.get("max_position_pct", 10.0),
            symbols=settings.symbols,
        )
        self.analyst.decision_engine = self.decision_engine
        self.last_cycle_latency_ms: float | None = None
        self.last_cycle_llm_latency_ms: float | None = None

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

    def _decision_packet(self, symbol: str, closes: list[float],
                         volumes: list[float] | None, quote, prices: dict) -> dict:
        """The full packet the LLM decides from: news + indicators + price
        (+ source/freshness) + positions + cash + risk state."""
        tech = analyse(closes, volumes)
        headlines = [h for h in self.news.last_headlines if h.get("symbol") == symbol]
        equity = self.engine.equity(prices)
        positions_value = self.engine.positions_value(prices)
        positions = {
            s: {"shares": p.shares, "avg_price": round(p.avg_price, 2),
                "value": round(p.shares * prices.get(s, p.avg_price), 2)}
            for s, p in self.engine.positions.items()
        }
        peak = max(self.risk.peak_equity, equity)
        risk_state = {
            "daily_loss_pct": round(
                (self.risk.day_start_equity - equity) / self.risk.day_start_equity * 100, 2)
                if self.risk.day_start_equity else 0.0,
            "drawdown_pct": round((peak - equity) / peak * 100, 2) if peak else 0.0,
            "exposure_pct": round(positions_value / equity * 100, 2) if equity else 0.0,
            "cash": round(self.engine.cash, 2),
            "open_positions": len(self.engine.positions),
            "vetoes_this_session": len(self.risk.vetoes),
            "mode": ("LIVE" if getattr(self, "live_manager", None) is not None
                     and self.live_manager.active else "PAPER"),
        }
        return build_packet(symbol, closes, volumes, headlines, quote,
                            positions, self.engine.cash, equity, risk_state, tech)

    def run_cycle(self, symbols: list[str] | None = None, scan_news: bool = False) -> dict:
        """One full decision loop over all symbols.

        News + market fetches run in parallel (thread pool); the LLM call
        per symbol has a 15 s timeout with a rule-based fallback. Latency
        for the whole cycle is recorded and returned.
        """
        t0 = time.monotonic()
        symbols = symbols or self.settings.symbols
        self.cycles += 1
        # Parallel fetch: news RSS and market quotes are independent.
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="cycle-fetch") as pool:
            fut_quotes = pool.submit(self.market.get_quotes, symbols)
            fut_news = pool.submit(self.news.scan, symbols) if scan_news else None
            quotes = fut_quotes.result()
            if fut_news is not None:
                fut_news.result()
        prices = {s: q.price for s, q in quotes.items()}
        # stop-loss / take-profit exits first (paper engine, or live broker)
        live = getattr(self, "live_manager", None)
        if live is not None and live.active:
            for exit in live.check_stops(prices):
                self.say(f"🎯 LIVE EXIT {exit['symbol']}: {exit['reason']} "
                         f"({exit.get('status', '')})", symbol=exit["symbol"])
        for fill in self.engine.check_stops(prices):
            self.say(f"🎯 EXIT {fill.symbol}: stop/target hit, sold {fill.shares} @ ${fill.price:.2f}",
                     symbol=fill.symbol)
        actions = []
        # The LLM's suggested size is clamped to the Risk Agent caps:
        # 5% position in live mode, 10% in paper mode.
        self.decision_engine.max_position_pct = (
            5.0 if (live is not None and live.active) else 10.0)
        for symbol in symbols:
            bars = self.history(symbol)
            closes = [b["close"] for b in bars] + [quotes[symbol].price]
            volumes = [b["volume"] for b in bars]
            packet = self._decision_packet(symbol, closes, volumes,
                                           quotes[symbol], prices)
            signal = self.analyst.signal(symbol, closes, volumes, packet=packet)
            if signal["action"] == "HOLD":
                actions.append({**signal, "executed": False, "veto": None})
                continue
            stop, target = self.risk.suggest_stops(quotes[symbol].price, signal["action"])
            if signal["action"] == "BUY":
                if live is not None and live.active:
                    # live sizing: 1% risk / 5% position / max order value
                    shares = live.safety.size_position(
                        self.engine.equity(prices), quotes[symbol].price, stop,
                        currency=live.adapter.currency)
                else:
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
            live = getattr(self, "live_manager", None)
            if live is not None and live.active:
                # Route to the real broker (or its approval queue) instead
                # of the simulated paper engine.
                result = live.execute(order, agent="analyst",
                                      reasoning=signal["reasoning"])
                status = result["status"]
                actions.append({**signal,
                                "executed": status == "executed",
                                "veto": None if status in ("executed", "pending-approval")
                                        else result.get("detail"),
                                "live_status": status,
                                "pending_id": result.get("pending_id"),
                                "fill_price": None, "shares": shares})
                continue
            fill = self.trader.execute(order)
            actions.append({**signal, "executed": fill is not None, "veto": None,
                            "fill_price": fill.price if fill else None, "shares": shares})
        self.engine.equity_curve.append(self.engine.equity(prices))
        cycle_latency_ms = round((time.monotonic() - t0) * 1000, 1)
        self.last_cycle_latency_ms = cycle_latency_ms
        llm_latencies = [a.get("llm_decision", {}).get("latency_ms")
                         for a in actions
                         if a.get("llm_decision") and a["llm_decision"].get("latency_ms") is not None]
        self.last_cycle_llm_latency_ms = (round(max(llm_latencies), 1)
                                          if llm_latencies else None)
        self.say(f"⏱️ cycle {self.cycles} took {cycle_latency_ms:.0f} ms "
                 f"(LLM max {self.last_cycle_llm_latency_ms} ms)" if self.last_cycle_llm_latency_ms is not None
                 else f"⏱️ cycle {self.cycles} took {cycle_latency_ms:.0f} ms (no LLM call)")
        return {"cycle": self.cycles, "prices": prices, "actions": actions,
                "equity": self.engine.equity(prices), "cash": self.engine.cash,
                "cycle_latency_ms": cycle_latency_ms,
                "llm_latency_ms": self.last_cycle_llm_latency_ms}

    def run_session(self, cycles: int = 3, scan_news: bool = True) -> dict:
        results = []
        for _ in range(cycles):
            results.append(self.run_cycle(scan_news=scan_news and _ == 0))
        return {"cycles": results, "final_equity": self.engine.equity(
            {s: q.price for s, q in self.market.last_quotes.items()}),
            "fills": len(self.engine.fills), "vetoes": len(self.risk.vetoes)}
