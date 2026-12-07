"""LiveManager — wires a broker adapter, the safety limits and the
approval queue together, and is the ONLY path from an agent decision
to a real broker order.

Modes (the label is shown on every screen and log line):
  - PAPER        — simulated paper engine only; no broker involved.
  - BROKER-PAPER — real broker API, fake money (Alpaca paper account).
  - LIVE         — real money. Needs ``LIVE_TRADING=true`` in .env AND
                   the dashboard toggle, both. Off by default.

Execution flow for a broker order:
  1. kill switch / halt checks (LiveSafety)
  2. hard-limit vet (LiveSafety.vet — arithmetic, never an LLM)
  3. approval queue — the first ``APPROVAL_FIRST_N`` live trades wait
     for the user's Approve/Reject on the dashboard (default ON)
  4. place the order through the broker adapter
  5. log the full order (agent, reasoning, price, size, risk check,
     broker order id) to ``live_orders.jsonl`` — keys never in the log

Zerodha Kite has no paper mode: in BROKER-PAPER mode with Kite, orders
are refused and only connection/balance checks run — real Kite orders
happen only in LIVE mode.
"""
from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from ..bus import Event, MessageBus
from ..config import _base_dir
from ..providers import redact
from ..risk import Order
from .alpaca_adapter import AlpacaAdapter
from .base import BrokerAdapter, BrokerOrderResult
from .kite_adapter import KiteAdapter
from .safety import APPROVAL_FIRST_N, LiveSafety, live_env_opt_in

BROKERS = ("alpaca", "zerodha")
ORDER_LOG_FILE = "live_orders.jsonl"


@dataclass
class PendingOrder:
    id: str
    order: Order
    agent: str
    reasoning: str
    risk_reason: str
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


def build_adapter(broker: str, paper: bool = True, client=None) -> BrokerAdapter:
    """Build the adapter for ``broker`` from the keys in the environment."""
    if broker == "alpaca":
        return AlpacaAdapter(paper=paper, client=client)
    if broker == "zerodha":
        return KiteAdapter(paper=paper, client=client)
    raise ValueError(f"unknown broker: {broker}")


class LiveManager:
    def __init__(self, bus: MessageBus | None = None, settings=None,
                 base_dir: str | None = None, adapter: BrokerAdapter | None = None):
        self.bus = bus
        self.settings = settings
        self.base_dir = base_dir or _base_dir()
        self.broker: str | None = None
        self.adapter: BrokerAdapter | None = adapter
        self.broker_mode: str = "broker-paper"  # broker-paper | live
        self.live_toggle: bool = False           # dashboard opt-in (per session)
        self.safety = LiveSafety(base_dir=self.base_dir)
        self.pending: list[PendingOrder] = []
        self.live_trades_executed = 0
        self.stops: dict[str, tuple[float, float]] = {}  # symbol -> (stop, target)
        self.order_log: list[dict] = []
        if settings is not None:
            saved = (settings.data.get("live") or {})
            self.broker = saved.get("broker") or None
            self.broker_mode = saved.get("mode", "broker-paper")
            self.live_toggle = bool(saved.get("live_enabled", False))

    # -- mode ---------------------------------------------------------------
    @property
    def mode(self) -> str:
        """PAPER | BROKER-PAPER | LIVE — shown on every screen and log line."""
        if self.adapter is None:
            return "PAPER"
        if self.broker_mode == "live" and self.live_toggle and live_env_opt_in():
            return "LIVE"
        return "BROKER-PAPER"

    @property
    def active(self) -> bool:
        """True when orders should go to the broker instead of the paper engine."""
        return self.adapter is not None

    @property
    def live_enabled(self) -> bool:
        """Both opt-ins present: env var AND dashboard toggle."""
        return live_env_opt_in() and self.live_toggle

    def set_mode(self, broker_mode: str) -> tuple[bool, str]:
        """Switch broker mode. LIVE needs the .env opt-in first."""
        if broker_mode not in ("broker-paper", "live"):
            return False, "mode must be 'broker-paper' or 'live'"
        if broker_mode == "live" and not live_env_opt_in():
            return False, ("LIVE mode needs LIVE_TRADING=true in .env first — "
                           "add it, restart, then enable the dashboard toggle")
        self.broker_mode = broker_mode
        self._save_settings()
        return True, f"broker mode set to {broker_mode}"

    def set_live_toggle(self, enabled: bool) -> tuple[bool, str]:
        if enabled and not live_env_opt_in():
            return False, "LIVE_TRADING=true is not set in .env — live toggle refused"
        self.live_toggle = bool(enabled)
        self._save_settings()
        return True, f"live toggle {'ON' if enabled else 'OFF'}"

    def _save_settings(self) -> None:
        if self.settings is None:
            return
        self.settings.data["live"] = {
            "broker": self.broker,
            "mode": self.broker_mode,
            "live_enabled": self.live_toggle,
        }
        self.settings.save()

    # -- connection ---------------------------------------------------------
    def connect(self, broker: str, client=None) -> dict:
        """Build the adapter for ``broker`` and test the connection.
        In BROKER-PAPER mode Alpaca uses its paper endpoint; Kite has no
        paper mode, so it connects for balance/position checks only."""
        if broker not in BROKERS:
            return {"connected": False, "detail": f"unknown broker: {broker}"}
        paper = self.broker_mode != "live"
        try:
            adapter = build_adapter(broker, paper=paper, client=client)
            result = adapter.check_connection()
        except Exception as exc:  # noqa: BLE001 — missing keys etc.
            return {"connected": False, "detail": redact(str(exc))[:200]}
        if result.get("connected"):
            self.adapter = adapter
            self.broker = broker
            try:
                balance = adapter.get_balance()
                self.safety.update_equity(balance.equity)
            except Exception:  # noqa: BLE001
                pass
            self._save_settings()
            self._say(f"🔌 Connected to {broker} ({self.mode}) — {result.get('detail', '')}")
        return result

    def disconnect(self) -> None:
        self.adapter = None
        self.broker = None
        self._save_settings()

    # -- execution ----------------------------------------------------------
    def execute(self, order: Order, agent: str = "analyst", reasoning: str = "") -> dict:
        """Route one agent-approved order to the broker (or the queue).

        Returns a dict with ``status``:
          paper-only | blocked | vetoed | pending-approval | executed | error
        """
        if self.adapter is None:
            return {"status": "paper-only", "detail": "no broker connected"}
        if self.broker == "zerodha" and self.mode != "LIVE":
            return {"status": "blocked",
                    "detail": "Zerodha Kite has no paper mode — orders need LIVE mode; connection/balance checks only"}
        try:
            balance = self.adapter.get_balance()
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "detail": f"could not read broker balance: {redact(str(exc))[:120]}"}
        self.safety.update_equity(balance.equity)
        positions_value = sum(
            p.market_value for p in self._safe_positions())
        approved, reason = self.safety.vet(
            order, balance.equity, positions_value, balance.cash,
            currency=self.adapter.currency)
        if not approved:
            self._log(order, agent, reasoning, reason, "vetoed", "")
            return {"status": "vetoed", "detail": reason}
        if self.live_trades_executed < APPROVAL_FIRST_N:
            pending = PendingOrder(id=uuid.uuid4().hex[:8], order=order,
                                   agent=agent, reasoning=reasoning[:200],
                                   risk_reason=reason)
            self.pending.append(pending)
            self._log(order, agent, reasoning, reason, "pending-approval", "")
            self._say(f"⏳ LIVE order #{pending.id} waiting for your approval: "
                      f"{order.action} {order.shares} {order.symbol} @ {order.price}")
            return {"status": "pending-approval", "pending_id": pending.id,
                    "detail": f"trade {self.live_trades_executed + 1} of the first "
                              f"{APPROVAL_FIRST_N} — waiting for your approval"}
        return self._place(order, agent, reasoning, reason)

    def _place(self, order: Order, agent: str, reasoning: str,
               risk_reason: str) -> dict:
        result: BrokerOrderResult = self.adapter.place_order(
            order.symbol, order.action, order.shares)
        if result.status == "error":
            self._log(order, agent, reasoning, risk_reason, "error", "", result.message)
            return {"status": "error", "detail": result.message}
        self.live_trades_executed += 1
        if order.stop_loss or order.take_profit:
            self.stops[order.symbol] = (order.stop_loss, order.take_profit)
        self._log(order, agent, reasoning, risk_reason, "executed", result.order_id)
        self._say(f"💸 [{self.mode}] EXECUTED {order.action} {order.shares} "
                  f"{order.symbol} @ {order.price} (broker order {result.order_id})")
        return {"status": "executed", "order_id": result.order_id,
                "detail": f"{self.mode} order {result.order_id} placed"}

    def approve(self, pending_id: str) -> dict:
        """User approved a queued order on the dashboard — place it now."""
        for i, pending in enumerate(self.pending):
            if pending.id == pending_id:
                del self.pending[i]
                return self._place(pending.order, pending.agent,
                                   pending.reasoning, pending.risk_reason)
        return {"status": "error", "detail": f"no pending order {pending_id}"}

    def reject(self, pending_id: str) -> dict:
        for i, pending in enumerate(self.pending):
            if pending.id == pending_id:
                del self.pending[i]
                self._log(pending.order, pending.agent, pending.reasoning,
                          pending.risk_reason, "rejected-by-user", "")
                return {"status": "rejected", "detail": f"order {pending_id} rejected"}
        return {"status": "error", "detail": f"no pending order {pending_id}"}

    def cancel_all_orders(self) -> dict:
        if self.adapter is None:
            return {"cancelled": 0, "detail": "no broker connected"}
        count = self.adapter.cancel_all()
        return {"cancelled": count, "detail": f"cancelled {count} open order(s)"}

    def check_stops(self, prices: dict[str, float]) -> list[dict]:
        """Stop-loss / take-profit exits for live positions. Only runs
        when a broker is connected; sells through the broker."""
        exits = []
        if self.adapter is None:
            return exits
        for symbol, (stop, target) in list(self.stops.items()):
            price = prices.get(symbol)
            if price is None:
                continue
            if stop and price <= stop:
                reason = "stop-loss hit"
            elif target and price >= target:
                reason = "take-profit hit"
            else:
                continue
            held = next((p for p in self._safe_positions() if p.symbol == symbol), None)
            if not held or held.shares <= 0:
                del self.stops[symbol]
                continue
            # Stop/target exits bypass the approval queue: closing a
            # position reduces risk, it must not wait for a human tap.
            order = Order(symbol, "SELL", price, int(held.shares), reason=reason)
            try:
                balance = self.adapter.get_balance()
            except Exception:  # noqa: BLE001
                continue
            self.safety.update_equity(balance.equity)
            approved, risk_reason = self.safety.vet(
                order, balance.equity, 0.0, balance.cash, currency=self.adapter.currency)
            if not approved:
                continue
            result = self._place(order, agent="trader", reasoning=reason,
                                 risk_reason=risk_reason)
            exits.append({"symbol": symbol, "reason": reason, **result})
            del self.stops[symbol]
        return exits

    # -- safety shortcuts ---------------------------------------------------
    def kill_switch(self) -> dict:
        self.safety.engage_kill_switch()
        cancelled = self.cancel_all_orders().get("cancelled", 0)
        self._say(f"🛑 KILL SWITCH — live trading stopped, {cancelled} open order(s) cancelled")
        return {"killed": True, "cancelled": cancelled,
                "detail": "kill switch engaged — all live trading stopped"}

    def resume(self) -> dict:
        """Manual re-enable after a drawdown halt or kill switch."""
        self.safety.clear_kill_switch()
        self.safety.manual_resume()
        return {"resumed": True, "detail": "live trading re-enabled (daily-loss halt still applies today if hit)"}

    # -- status / log -------------------------------------------------------
    def status(self) -> dict:
        connected = False
        detail = "no broker connected"
        balance = None
        if self.adapter is not None:
            try:
                result = self.adapter.check_connection()
                connected = bool(result.get("connected"))
                detail = result.get("detail", "")
                bal = self.adapter.get_balance()
                balance = {"cash": round(bal.cash, 2), "equity": round(bal.equity, 2),
                           "currency": bal.currency}
            except Exception as exc:  # noqa: BLE001
                detail = redact(str(exc))[:120]
        return {
            "mode": self.mode,
            "broker": self.broker,
            "broker_mode": self.broker_mode,
            "connected": connected,
            "detail": detail,
            "balance": balance,
            "live_env_opt_in": live_env_opt_in(),
            "live_toggle": self.live_toggle,
            "live_enabled": self.live_enabled,
            "kill_switch": self.safety.is_killed(),
            "halted": self.safety.halted,
            "halt_reason": self.safety.halt_reason(),
            "pending": len(self.pending),
            "live_trades_executed": self.live_trades_executed,
            "approval_remaining": max(0, APPROVAL_FIRST_N - self.live_trades_executed),
            "limits": {
                "max_risk_per_trade_pct": self.safety.max_risk_per_trade_pct,
                "max_position_pct": self.safety.max_position_pct,
                "max_daily_loss_pct": self.safety.max_daily_loss_pct,
                "max_drawdown_pct": self.safety.max_drawdown_pct,
                "max_order_value_usd": self.safety.max_order_value_usd,
                "max_order_value_inr": self.safety.max_order_value_inr,
                "approval_first_n": APPROVAL_FIRST_N,
            },
        }

    def _safe_positions(self):
        try:
            return self.adapter.get_positions()
        except Exception:  # noqa: BLE001
            return []

    def _say(self, message: str) -> None:
        if self.bus is not None:
            self.bus.publish(Event(type="agent_message", sender="live",
                                   payload={"message": message}))

    def _log(self, order: Order, agent: str, reasoning: str, risk_reason: str,
             status: str, broker_order_id: str, error: str = "") -> None:
        entry = {
            "mode": self.mode,
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "agent": agent,
            "symbol": order.symbol,
            "action": order.action,
            "shares": order.shares,
            "price": order.price,
            "stop_loss": order.stop_loss,
            "take_profit": order.take_profit,
            "reasoning": redact(reasoning)[:200],
            "risk_check": risk_reason,
            "status": status,
            "broker_order_id": broker_order_id,
            "error": redact(error)[:200],
        }
        self.order_log.append(entry)
        try:
            with open(os.path.join(self.base_dir, ORDER_LOG_FILE), "a",
                      encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError:
            pass

    def recent_orders(self, n: int = 50) -> list[dict]:
        return self.order_log[-n:]
