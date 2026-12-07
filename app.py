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
from agentic_ai_trader.live.keys import (
    AI_KEY_FIELDS, ALL_KEY_NAMES, BROKER_KEY_FIELDS, key_statuses,
    keys_configured, remove_keys, save_keys,
)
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
        "cycle_latency_ms": coordinator.last_cycle_latency_ms,
        "llm_latency_ms": coordinator.last_cycle_llm_latency_ms,
        "last_llm_decision": coordinator.decision_engine.last_decision,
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
            # The decision engine uses the analyst's provider — keep it in sync.
            coordinator.decision_engine.set_provider(new_provider)
            coordinator.decision_engine.requested_provider = provider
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


# ---------------------------------------------------------------------------
# LLM Decision Engine — who decides (LLM vs rules) and how confident the
# LLM must be. The engine feeds the full packet to the LLM and guards the
# answer; the Risk Agent still vets every signal afterwards.
# ---------------------------------------------------------------------------
class DecisionSettingsBody(BaseModel):
    mode: str | None = None
    confidence_threshold: float | None = None


@app.get("/api/decision")
def get_decision():
    out = coordinator.decision_engine.status()
    out["cycle_latency_ms"] = coordinator.last_cycle_latency_ms
    return out


@app.post("/api/decision/settings")
def set_decision_settings(body: DecisionSettingsBody):
    result = settings.set_decision(mode=body.mode,
                                   confidence_threshold=body.confidence_threshold)
    if result["ok"]:
        engine = coordinator.decision_engine
        if body.mode is not None:
            engine.set_mode(body.mode)
        if body.confidence_threshold is not None:
            engine.set_confidence_threshold(body.confidence_threshold)
    out = coordinator.decision_engine.status()
    out["ok"] = result["ok"]
    out["decision"] = result["decision"]
    return out


# ---------------------------------------------------------------------------
# Profile + settings panel — one place for the profile icon, API keys and
# trading settings. Keys go to the local .env file only; the API never
# returns a full key value, only configured/masked status.
# ---------------------------------------------------------------------------
class ProfileBody(BaseModel):
    display_name: str = ""
    nickname: str = ""


class ProfileKeysBody(BaseModel):
    keys: dict = {}


class ProfileTestBody(BaseModel):
    provider: str


class ProfileClearBody(BaseModel):
    names: list = []


class ProfileTradingBody(BaseModel):
    symbols: list | None = None
    starting_capital: float | None = None


def _profile_payload() -> dict:
    live = live_manager.status()
    return {
        "profile": settings.profile,
        "ai_keys": key_statuses(AI_KEY_FIELDS),
        "broker_keys": {
            broker: key_statuses(fields)
            for broker, fields in BROKER_KEY_FIELDS.items()
        },
        "trading": {
            "symbols": settings.symbols,
            "starting_capital": settings.data["starting_capital"],
        },
        "live": {
            "mode": live["mode"], "broker": live["broker"],
            "connected": live["connected"], "detail": live["detail"],
            "live_env_opt_in": live["live_env_opt_in"],
            "live_toggle": live["live_toggle"],
            "kill_switch": live["kill_switch"],
            "halted": live["halted"], "halt_reason": live["halt_reason"],
            "limits": live["limits"],
        },
    }


@app.get("/api/profile")
def get_profile():
    return _profile_payload()


@app.post("/api/profile")
def save_profile(body: ProfileBody):
    return {"profile": settings.set_profile(body.display_name, body.nickname)}


@app.post("/api/profile/keys")
def save_profile_keys(body: ProfileKeysBody):
    """Save keys to .env, then immediately re-check connections so the
    panel shows the new status without a restart."""
    updates = {name: value for name, value in (body.keys or {}).items()
               if name in ALL_KEY_NAMES and value}
    if updates:
        save_keys(updates)
    reconnected = {}
    for broker in BROKER_KEY_FIELDS:
        fields = keys_configured(broker)
        if all(fields.values()) and any(n in updates for n, _ in BROKER_KEY_FIELDS[broker]):
            # All of this broker's keys are now present — re-check it live.
            reconnected[broker] = live_manager.connect(broker)
    payload = _profile_payload()
    payload["saved"] = sorted(updates)
    payload["reconnected"] = reconnected
    return payload


@app.post("/api/profile/keys/test")
def test_profile_key(body: ProfileTestBody):
    """One tiny real call to check an AI provider key: ok / invalid."""
    from agentic_ai_trader.providers import redact

    provider = (body.provider or "").lower()
    if provider not in ("gemini", "openai", "anthropic"):
        return {"provider": provider, "ok": False, "detail": "unknown provider"}
    if not os.environ.get(
            {"gemini": "GEMINI_API_KEY", "openai": "OPENAI_API_KEY",
             "anthropic": "ANTHROPIC_API_KEY"}[provider]):
        return {"provider": provider, "ok": False, "detail": "No key set yet"}
    try:
        result = get_provider(provider).complete("Reply with the single word OK.")
        ok = bool(result.text.strip())
        return {"provider": provider, "ok": ok,
                "detail": "Key works — provider answered" if ok else "Provider gave an empty reply"}
    except Exception as exc:  # noqa: BLE001 — bad key, no network, etc.
        return {"provider": provider, "ok": False,
                "detail": redact(str(exc))[:160] or "Provider rejected the key"}


@app.post("/api/profile/keys/clear")
def clear_profile_keys(body: ProfileClearBody):
    names = [n for n in (body.names or []) if n in ALL_KEY_NAMES]
    removed = remove_keys(names)
    if live_manager.broker and any(
            n in names for n, _ in BROKER_KEY_FIELDS.get(live_manager.broker, [])):
        live_manager.disconnect()
    payload = _profile_payload()
    payload["removed"] = removed
    return payload


@app.post("/api/profile/trading")
def save_profile_trading(body: ProfileTradingBody):
    ok_symbols = settings.set_symbols(body.symbols) if body.symbols is not None else None
    ok_capital = (settings.set_starting_capital(body.starting_capital)
                  if body.starting_capital is not None else None)
    return {"ok_symbols": ok_symbols, "ok_capital": ok_capital,
            "trading": {"symbols": settings.symbols,
                        "starting_capital": settings.data["starting_capital"]},
            "note": "Starting capital applies after a restart."}


@app.post("/api/profile/disconnect")
def disconnect_profile_broker():
    live_manager.disconnect()
    return {"connected": False, "detail": "Broker disconnected"}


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
