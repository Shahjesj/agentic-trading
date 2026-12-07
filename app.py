"""Agentic AI Trader — multi-agent paper-trading system.

PAPER TRADING ONLY. Simulated money, real (or simulated) market data,
no brokerage connection, no real orders, no real money.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel


class DataSourcesBody(BaseModel):
    market: str
    sources: list

from agentic_ai_trader.backtest import run_backtest
from agentic_ai_trader.bus import MessageBus
from agentic_ai_trader.config import Settings
from agentic_ai_trader.coordinator import Coordinator
from agentic_ai_trader.live import LiveManager
from agentic_ai_trader.live.keys import BROKER_KEY_FIELDS, keys_configured, save_keys
from agentic_ai_trader.market import live_feed_status
from agentic_ai_trader.providers import get_provider, provider_status

settings = Settings()
bus = MessageBus()
coordinator = Coordinator(bus, settings)
live_manager = LiveManager(bus, settings)
coordinator.live_manager = live_manager

app = FastAPI(title="Agentic AI Trader — PAPER by default; live trading opt-in only")


@app.get("/api/health")
def health():
    mode = live_manager.mode
    label = ("PAPER TRADING ONLY — simulated money, no real orders" if mode == "PAPER"
             else mode)
    return {"status": "ok", "mode": label,
            "note": "PAPER by default; BROKER-PAPER = real broker API, fake money; LIVE = real money, opt-in only"}


@app.get("/api/status")
def status():
    prices = {s: q.price for s, q in coordinator.market.last_quotes.items()}
    equity = coordinator.engine.equity(prices) if prices else coordinator.engine.starting_capital
    return {
        "mode": live_manager.mode,
        "starting_capital": coordinator.engine.starting_capital,
        "cash": round(coordinator.engine.cash, 2),
        "equity": round(equity, 2),
        "realised_pnl": round(coordinator.engine.realised_pnl, 2),
        "cycles": coordinator.cycles,
        "fills": len(coordinator.engine.fills),
        "vetoes": len(coordinator.risk.vetoes),
        "equity_curve": [round(v, 2) for v in coordinator.engine.equity_curve],
    }


@app.get("/api/quotes")
def quotes():
    out = {}
    for symbol, q in coordinator.market.last_quotes.items():
        out[symbol] = {
            "price": q.price, "timestamp": q.timestamp, "source": q.source,
            "live": q.live, "label": q.label, "latency_ms": round(q.latency_ms, 1),
            "change_pct": q.change_pct,
        }
    return out


@app.get("/api/positions")
def positions():
    prices = {s: q.price for s, q in coordinator.market.last_quotes.items()}
    return [
        {"symbol": p.symbol, "shares": p.shares, "avg_price": p.avg_price,
         "current_price": prices.get(p.symbol, p.avg_price),
         "value": round(p.shares * prices.get(p.symbol, p.avg_price), 2),
         "stop_loss": p.stop_loss, "take_profit": p.take_profit}
        for p in coordinator.engine.positions.values()
    ]


@app.get("/api/activity")
def activity(n: int = 100):
    return [{
        "type": e.type, "sender": e.sender, "timestamp": e.timestamp,
        "payload": e.payload,
    } for e in bus.recent(n)]


@app.get("/api/agents")
def agents():
    return {
        "news": {"provider_requested": settings.providers["news"],
                 "provider_actual": coordinator.news.engine},
        "analyst": {"provider_requested": settings.providers["analyst"],
                    "provider_actual": coordinator.analyst.engine},
        "risk": {"provider_requested": settings.providers["risk"],
                 "provider_actual": "local (hard-coded rules — never an LLM)"},
        "trader": {"provider_requested": settings.providers["trader"],
                   "provider_actual": "local (paper engine)"},
        "market": {"provider_requested": "live feeds first",
                   "provider_actual": coordinator.market.last_source},
        "llm_keys_configured": provider_status(),
        "live_feeds_configured": live_feed_status(),
    }


@app.get("/api/settings")
def get_settings():
    return settings.data


@app.post("/api/settings/provider")
def set_provider(agent: str, provider: str):
    ok = settings.set_provider(agent, provider)
    if ok:
        # rebuild the agent's provider so the change takes effect now
        new_provider = get_provider(provider)
        if agent == "news":
            coordinator.news.provider = new_provider
            coordinator.news.engine = new_provider.name
        elif agent == "analyst":
            coordinator.analyst.provider = new_provider
            coordinator.analyst.engine = new_provider.name
    return {"ok": ok, "providers": settings.providers}


@app.post("/api/settings/data-sources")
def set_data_sources(body: DataSourcesBody):
    ok = settings.set_data_sources(body.market, body.sources)
    if ok:
        coordinator.market.data_sources = settings.data_sources
    return {"ok": ok, "data_sources": settings.data_sources}


@app.post("/api/run-cycle")
def run_cycle():
    return coordinator.run_cycle(scan_news=True)


@app.post("/api/backtest")
def backtest(symbol: str = "AAPL", period: str = "6mo"):
    return run_backtest(symbol, starting_capital=coordinator.engine.starting_capital, period=period)


# ---------------------------------------------------------------------------
# Live (real-money) trading — broker connection, mode, kill switch, approvals.
# This connects to a BROKER account, not a crypto wallet. LIVE mode is off
# by default and needs LIVE_TRADING=true in .env AND the dashboard toggle.
# ---------------------------------------------------------------------------
class LiveConnectBody(BaseModel):
    broker: str
    keys: dict = {}


class LiveModeBody(BaseModel):
    mode: str  # broker-paper | live


class LiveToggleBody(BaseModel):
    enabled: bool


class LiveApproveBody(BaseModel):
    pending_id: str


@app.get("/api/live/status")
def live_status():
    out = live_manager.status()
    out["key_fields"] = {
        broker: [{"name": name, "label": label, "configured": keys_configured(broker).get(name, False)}
                 for name, label in BROKER_KEY_FIELDS[broker]]
        for broker in BROKER_KEY_FIELDS
    }
    return out


@app.post("/api/live/connect")
def live_connect(body: LiveConnectBody):
    broker = body.broker
    if broker not in BROKER_KEY_FIELDS:
        return {"connected": False, "detail": f"unknown broker: {broker}"}
    # Save the keys to the local .env file only (never in git, never logged).
    updates = {name: value for name, value in (body.keys or {}).items()
               if name in [n for n, _ in BROKER_KEY_FIELDS[broker]] and value}
    if updates:
        save_keys(updates)
    result = live_manager.connect(broker)
    result["mode"] = live_manager.mode
    return result


@app.post("/api/live/mode")
def live_mode(body: LiveModeBody):
    ok, detail = live_manager.set_mode(body.mode)
    return {"ok": ok, "detail": detail, "mode": live_manager.mode}


@app.post("/api/live/toggle")
def live_toggle(body: LiveToggleBody):
    ok, detail = live_manager.set_live_toggle(body.enabled)
    return {"ok": ok, "detail": detail, "mode": live_manager.mode,
            "live_enabled": live_manager.live_enabled}


@app.post("/api/live/kill")
def live_kill():
    return live_manager.kill_switch()


@app.post("/api/live/resume")
def live_resume():
    return live_manager.resume()


@app.post("/api/live/cancel-all")
def live_cancel_all():
    return live_manager.cancel_all_orders()


@app.get("/api/live/pending")
def live_pending():
    return [{
        "id": p.id, "symbol": p.order.symbol, "action": p.order.action,
        "shares": p.order.shares, "price": p.order.price,
        "agent": p.agent, "reasoning": p.reasoning,
        "risk_check": p.risk_reason, "created_at": p.created_at,
    } for p in live_manager.pending]


@app.post("/api/live/approve")
def live_approve(body: LiveApproveBody):
    return live_manager.approve(body.pending_id)


@app.post("/api/live/reject")
def live_reject(body: LiveApproveBody):
    return live_manager.reject(body.pending_id)


@app.get("/api/live/orders")
def live_orders(n: int = 50):
    return live_manager.recent_orders(n)


@app.get("/", response_class=HTMLResponse)
def dashboard():
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "index.html")) as f:
        return f.read()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
