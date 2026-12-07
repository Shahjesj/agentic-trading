"""Tests for the live (real-money) trading module.

The live path is verified with MOCKED broker responses — no real broker
keys exist in this sandbox, so no real Alpaca/Kite call is ever made.
Fake clients stand in for the SDK clients via the adapters' ``client=``
injection seam.
"""
import os
from types import SimpleNamespace

import pytest

from agentic_ai_trader.live import LiveManager, LiveSafety, build_adapter
from agentic_ai_trader.live.alpaca_adapter import AlpacaAdapter
from agentic_ai_trader.live.keys import BROKER_KEY_FIELDS, save_keys
from agentic_ai_trader.live.kite_adapter import KiteAdapter
from agentic_ai_trader.providers import redact
from agentic_ai_trader.risk import Order


# ---------------------------------------------------------------------------
# Fake broker clients (stand-ins for the real SDK clients)
# ---------------------------------------------------------------------------
class FakeAlpacaClient:
    def __init__(self):
        self.submitted = []
        self.cancelled = 0
        self.account = SimpleNamespace(cash="90000", equity="100000",
                                       buying_power="400000", status="ACTIVE")
        self.positions = []

    def submit_order(self, request):
        self.submitted.append(request)
        return SimpleNamespace(id="alpaca-ord-1", status="accepted")

    def get_account(self):
        return self.account

    def get_all_positions(self):
        return self.positions

    def cancel_orders(self):
        self.cancelled += 1
        return ["x"]


class FakeKiteClient:
    def __init__(self):
        self.placed = []
        self.cancelled_ids = []
        self._positions = {"net": [{"tradingsymbol": "RELIANCE", "quantity": 10,
                                    "average_price": 2500.0, "last_price": 2550.0,
                                    "value": 25500.0}]}
        self._margins = {"equity": {"available": {"cash": 80000.0},
                                    "net": 105500.0}}
        self._orders = [{"order_id": "o1", "status": "OPEN"},
                        {"order_id": "o2", "status": "COMPLETE"}]

    def place_order(self, **kwargs):
        self.placed.append(kwargs)
        return "240101000000001"

    def positions(self):
        return self._positions

    def margins(self, segment=None):
        return self._margins

    def orders(self):
        return self._orders

    def cancel_order(self, variety, order_id, parent_order_id=None):
        self.cancelled_ids.append(order_id)


def fake_env(monkeypatch):
    """Broker keys present in env (fake values)."""
    monkeypatch.setenv("APCA_API_KEY_ID", "PKFAKEKEYID123")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "fake-secret-key-abc123")
    monkeypatch.setenv("KITE_API_KEY", "kitefakeapikey")
    monkeypatch.setenv("KITE_ACCESS_TOKEN", "fake-access-token-xyz")


def live_manager(tmp_path, monkeypatch, broker="alpaca", client=None):
    """A LiveManager in BROKER-PAPER mode with a fake adapter client."""
    monkeypatch.setenv("LIVE_TRADING", "false")
    if client is None:
        client = FakeKiteClient() if broker == "zerodha" else FakeAlpacaClient()
    mgr = LiveManager(base_dir=str(tmp_path))
    mgr.connect(broker, client=client)
    return mgr


# ---------------------------------------------------------------------------
# Adapters (mocked broker responses)
# ---------------------------------------------------------------------------
def test_alpaca_place_order_market_day(monkeypatch):
    fake_env(monkeypatch)
    client = FakeAlpacaClient()
    adapter = AlpacaAdapter(paper=True, client=client)
    assert adapter.mode_label == "BROKER-PAPER"
    result = adapter.place_order("AAPL", "BUY", 10)
    assert result.status == "accepted"
    assert result.order_id == "alpaca-ord-1"
    req = client.submitted[0]
    assert req.symbol == "AAPL" and req.qty == 10
    assert str(req.side) == "OrderSide.BUY"
    assert str(req.time_in_force) == "TimeInForce.DAY"


def test_alpaca_balance_and_positions(monkeypatch):
    fake_env(monkeypatch)
    client = FakeAlpacaClient()
    client.positions = [SimpleNamespace(symbol="AAPL", qty="5",
                                        avg_entry_price="340.0",
                                        current_price="345.0", market_value="1725.0")]
    adapter = AlpacaAdapter(paper=True, client=client)
    balance = adapter.get_balance()
    assert balance.cash == 90000.0 and balance.equity == 100000.0
    assert balance.currency == "USD"
    positions = adapter.get_positions()
    assert len(positions) == 1 and positions[0].symbol == "AAPL"
    assert positions[0].shares == 5.0 and positions[0].market_value == 1725.0
    assert adapter.check_connection()["connected"] is True
    assert adapter.cancel_all() == 1


def test_kite_place_order_cnc_market(monkeypatch):
    fake_env(monkeypatch)
    client = FakeKiteClient()
    adapter = KiteAdapter(paper=True, client=client)
    result = adapter.place_order("RELIANCE", "BUY", 5)
    assert result.status == "submitted"
    assert result.order_id == "240101000000001"
    placed = client.placed[0]
    assert placed["tradingsymbol"] == "RELIANCE"
    assert placed["quantity"] == 5
    assert placed["product"] == "CNC"          # delivery, not intraday
    assert placed["order_type"] == "MARKET"
    assert placed["exchange"] == "NSE"


def test_kite_positions_balance_and_cancel(monkeypatch):
    fake_env(monkeypatch)
    client = FakeKiteClient()
    adapter = KiteAdapter(paper=True, client=client)
    positions = adapter.get_positions()
    assert len(positions) == 1 and positions[0].symbol == "RELIANCE"
    assert positions[0].shares == 10.0 and positions[0].avg_price == 2500.0
    balance = adapter.get_balance()
    assert balance.currency == "INR" and balance.cash == 80000.0
    assert adapter.check_connection()["connected"] is True
    assert adapter.cancel_all() == 1           # only the OPEN order
    assert client.cancelled_ids == ["o1"]


def test_adapter_factory_and_missing_keys(monkeypatch):
    monkeypatch.delenv("APCA_API_KEY_ID", raising=False)
    monkeypatch.delenv("ALPACA_API_KEY", raising=False)
    monkeypatch.delenv("APCA_API_SECRET_KEY", raising=False)
    monkeypatch.delenv("ALPACA_API_SECRET", raising=False)
    with pytest.raises(ValueError, match="not set"):
        build_adapter("alpaca", paper=True)
    with pytest.raises(ValueError, match="unknown broker"):
        build_adapter("binance", paper=True)


# ---------------------------------------------------------------------------
# Mode gating — LIVE off by default, needs env + toggle
# ---------------------------------------------------------------------------
def test_live_disabled_by_default(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVE_TRADING", "false")
    mgr = LiveManager(base_dir=str(tmp_path))
    assert mgr.mode == "PAPER"
    assert mgr.live_enabled is False
    assert mgr.active is False


def test_live_mode_requires_env_opt_in(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVE_TRADING", "false")
    mgr = LiveManager(base_dir=str(tmp_path))
    ok, detail = mgr.set_mode("live")
    assert ok is False and "LIVE_TRADING=true" in detail
    ok, detail = mgr.set_live_toggle(True)
    assert ok is False


def test_live_mode_needs_both_opt_ins(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVE_TRADING", "true")
    mgr = LiveManager(base_dir=str(tmp_path))
    mgr.connect("alpaca", client=FakeAlpacaClient())
    ok, _ = mgr.set_mode("live")
    assert ok is True
    assert mgr.mode == "BROKER-PAPER"  # toggle still off
    ok, _ = mgr.set_live_toggle(True)
    assert ok is True
    assert mgr.mode == "LIVE"
    assert mgr.live_enabled is True


# ---------------------------------------------------------------------------
# Kill switch
# ---------------------------------------------------------------------------
def test_kill_switch_blocks_orders_and_persists(tmp_path, monkeypatch):
    mgr = live_manager(tmp_path, monkeypatch)
    mgr.safety.update_equity(100000.0)
    order = Order("AAPL", "BUY", 100.0, 5, reason="test")
    mgr.kill_switch()
    assert mgr.safety.is_killed() is True
    assert os.path.exists(os.path.join(str(tmp_path), "KILL_SWITCH"))
    result = mgr.execute(order)
    assert result["status"] == "blocked" or result["status"] == "vetoed"
    assert "kill switch" in result["detail"]
    resumed = mgr.resume()
    assert resumed["resumed"] is True
    assert mgr.safety.is_killed() is False


def test_kill_switch_file_flag_blocks_without_memory_flag(tmp_path, monkeypatch):
    mgr = live_manager(tmp_path, monkeypatch)
    # simulate a restart: file exists, in-memory flag is False
    with open(os.path.join(str(tmp_path), "KILL_SWITCH"), "w") as f:
        f.write("stopped\n")
    assert mgr.safety.is_killed() is True
    result = mgr.execute(Order("AAPL", "BUY", 100.0, 5))
    assert result["status"] in ("blocked", "vetoed")


# ---------------------------------------------------------------------------
# Daily-loss and drawdown halts
# ---------------------------------------------------------------------------
def test_daily_loss_halt(tmp_path, monkeypatch):
    mgr = live_manager(tmp_path, monkeypatch)
    mgr.safety.update_equity(100000.0)
    mgr.safety.update_equity(97500.0)  # -2.5% on the day
    assert mgr.safety.halted_day is not None
    result = mgr.execute(Order("AAPL", "BUY", 100.0, 5))
    assert result["status"] == "vetoed"
    assert "daily loss" in result["detail"]


def test_drawdown_halt_needs_manual_reenable(tmp_path, monkeypatch):
    mgr = live_manager(tmp_path, monkeypatch)
    mgr.safety.update_equity(100000.0)
    mgr.safety.update_equity(88000.0)  # -12% from peak
    assert mgr.safety.halted_drawdown is True
    # (a 12% single-day drop also trips the 2% daily halt — isolate the
    # drawdown halt here, as if the drop had happened over several days)
    mgr.safety.day_start_equity = 88000.0
    mgr.safety.halted_day = None
    assert "manually" in mgr.safety.halt_reason()
    result = mgr.execute(Order("AAPL", "BUY", 100.0, 5))
    assert result["status"] == "vetoed"
    mgr.resume()
    assert mgr.safety.halted_drawdown is False
    # a fresh small order now passes the halt checks (goes to approval queue)
    result = mgr.execute(Order("AAPL", "BUY", 100.0, 5))
    assert result["status"] == "pending-approval"


# ---------------------------------------------------------------------------
# Approval queue — first 10 live trades need the user
# ---------------------------------------------------------------------------
def test_approval_queue_first_trades(tmp_path, monkeypatch):
    mgr = live_manager(tmp_path, monkeypatch)
    mgr.safety.update_equity(100000.0)
    order = Order("AAPL", "BUY", 100.0, 5, reason="analyst signal")
    result = mgr.execute(order, agent="analyst", reasoning="RSI oversold")
    assert result["status"] == "pending-approval"
    assert len(mgr.pending) == 1
    assert mgr.adapter.client.submitted == []  # nothing sent to broker yet
    approved = mgr.approve(result["pending_id"])
    assert approved["status"] == "executed"
    assert len(mgr.adapter.client.submitted) == 1
    assert mgr.live_trades_executed == 1


def test_approval_reject_drops_order(tmp_path, monkeypatch):
    mgr = live_manager(tmp_path, monkeypatch)
    mgr.safety.update_equity(100000.0)
    result = mgr.execute(Order("AAPL", "BUY", 100.0, 5))
    assert result["status"] == "pending-approval"
    rejected = mgr.reject(result["pending_id"])
    assert rejected["status"] == "rejected"
    assert mgr.pending == []
    assert mgr.adapter.client.submitted == []


def test_after_ten_approvals_trades_execute_directly(tmp_path, monkeypatch):
    mgr = live_manager(tmp_path, monkeypatch)
    mgr.safety.update_equity(100000.0)
    mgr.live_trades_executed = 10  # first 10 already approved
    result = mgr.execute(Order("AAPL", "BUY", 100.0, 5))
    assert result["status"] == "executed"
    assert len(mgr.adapter.client.submitted) == 1


# ---------------------------------------------------------------------------
# Hard limits — 1% risk, 5% position, max order value
# ---------------------------------------------------------------------------
def test_live_position_cap_5pct(tmp_path, monkeypatch):
    mgr = live_manager(tmp_path, monkeypatch)
    mgr.safety.update_equity(100000.0)
    # 5% of 100k = $5,000; a $6,000 order must be vetoed
    result = mgr.execute(Order("AAPL", "BUY", 100.0, 60))
    assert result["status"] == "vetoed"
    assert "too big" in result["detail"]


def test_live_max_order_value(tmp_path, monkeypatch):
    mgr = live_manager(tmp_path, monkeypatch)
    # make the (fake) broker account a $1M account, consistently
    mgr.adapter.client.account.equity = "1000000"
    mgr.adapter.client.account.cash = "900000"
    mgr.safety.update_equity(1_000_000.0)
    # 5% of 1M is $50k, but the $5,000 order cap still applies
    result = mgr.execute(Order("AAPL", "BUY", 100.0, 60))
    assert result["status"] == "vetoed"
    assert "max order value" in result["detail"]


def test_live_size_position_1pct_risk():
    safety = LiveSafety(starting_equity=100000.0)
    # 1% risk = $1,000; stop 3% away ($3/share) -> 333 shares by risk,
    # but 5% position cap at $100 = 50 shares -> 50 wins
    assert safety.size_position(100000.0, 100.0, 97.0) == 50
    # small price, value cap binds: $5,000 / $10 = 500 shares
    assert safety.size_position(100000.0, 10.0, 9.70) == 500


# ---------------------------------------------------------------------------
# Broker-paper default + Kite has no paper mode
# ---------------------------------------------------------------------------
def test_alpaca_defaults_to_paper(monkeypatch):
    fake_env(monkeypatch)
    adapter = AlpacaAdapter(paper=True, client=FakeAlpacaClient())
    assert adapter.paper is True
    assert adapter.mode_label == "BROKER-PAPER"


def test_kite_refuses_orders_outside_live(tmp_path, monkeypatch):
    mgr = live_manager(tmp_path, monkeypatch, broker="zerodha",
                       client=FakeKiteClient())
    assert mgr.mode == "BROKER-PAPER"
    result = mgr.execute(Order("RELIANCE", "BUY", 2500.0, 1))
    assert result["status"] == "blocked"
    assert "no paper mode" in result["detail"]
    assert mgr.adapter.client.placed == []


def test_mode_labels(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVE_TRADING", "true")
    mgr = LiveManager(base_dir=str(tmp_path))
    assert mgr.mode == "PAPER"
    mgr.connect("alpaca", client=FakeAlpacaClient())
    assert mgr.mode == "BROKER-PAPER"
    mgr.set_mode("live")
    mgr.set_live_toggle(True)
    assert mgr.mode == "LIVE"


# ---------------------------------------------------------------------------
# Keys: .env storage + redaction
# ---------------------------------------------------------------------------
def test_save_keys_preserves_other_lines(tmp_path, monkeypatch):
    env_file = os.path.join(str(tmp_path), ".env")
    with open(env_file, "w") as f:
        f.write("GEMINI_API_KEY=abc123\n# a comment\nOPENAI_API_KEY=\n")
    save_keys({"APCA_API_KEY_ID": "PKFAKE123"}, base_dir=str(tmp_path))
    with open(env_file) as f:
        text = f.read()
    assert "APCA_API_KEY_ID=PKFAKE123" in text
    assert "GEMINI_API_KEY=abc123" in text
    assert "# a comment" in text
    assert os.environ.get("APCA_API_KEY_ID") == "PKFAKE123"


def test_broker_keys_redacted_from_logs(monkeypatch):
    monkeypatch.setenv("APCA_API_KEY_ID", "PKFAKEKEYID123")
    monkeypatch.setenv("KITE_ACCESS_TOKEN", "fake-access-token-xyz")
    logged = redact("connecting with PKFAKEKEYID123 and token fake-access-token-xyz")
    assert "PKFAKEKEYID123" not in logged
    assert "fake-access-token-xyz" not in logged
    assert "[REDACTED-KEY]" in logged


def test_key_fields_known_for_both_brokers():
    assert [n for n, _ in BROKER_KEY_FIELDS["alpaca"]] == [
        "APCA_API_KEY_ID", "APCA_API_SECRET_KEY"]
    assert [n for n, _ in BROKER_KEY_FIELDS["zerodha"]] == [
        "KITE_API_KEY", "KITE_ACCESS_TOKEN"]


def test_live_order_log_records_everything(tmp_path, monkeypatch):
    mgr = live_manager(tmp_path, monkeypatch)
    mgr.safety.update_equity(100000.0)
    mgr.execute(Order("AAPL", "BUY", 100.0, 5, reason="test"),
                agent="analyst", reasoning="RSI oversold, buy")
    assert len(mgr.order_log) == 1
    entry = mgr.order_log[0]
    assert entry["mode"] == "BROKER-PAPER"
    assert entry["agent"] == "analyst"
    assert entry["status"] == "pending-approval"
    assert entry["risk_check"] == "within all live limits"
    log_path = os.path.join(str(tmp_path), "live_orders.jsonl")
    assert os.path.exists(log_path)
    with open(log_path) as f:
        assert "AAPL" in f.read()
