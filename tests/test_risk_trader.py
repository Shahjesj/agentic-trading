"""Risk Agent vetoes + position sizing, paper-trading engine fills."""
from agentic_ai_trader.bus import MessageBus
from agentic_ai_trader.risk import Order, RiskAgent
from agentic_ai_trader.trader import PaperEngine


def make_risk():
    return RiskAgent(MessageBus())


def test_size_position_caps_risk():
    risk = make_risk()
    # equity 100k, 2% risk = $2000; entry 100, stop 97 -> $3/share -> 666 by risk,
    # but the 10% position cap (max $10,000 / $100 = 100 shares) binds first
    assert risk.size_position(100_000, 100.0, 97.0) == 100
    assert risk.size_position(100_000, 100.0, 100.0) == 0  # no stop distance


def test_veto_position_too_big():
    risk = make_risk()
    order = Order("AAPL", "BUY", 200.0, shares=1000)  # $200k > 10% of 100k
    ok, reason = risk.vet(order, 100_000, 0, 100_000, {})
    assert ok is False and ("too big" in reason or "exposure cap" in reason)
    assert len(risk.vetoes) == 1


def test_veto_not_enough_cash():
    risk = make_risk()
    order = Order("AAPL", "BUY", 200.0, shares=40)  # $8,000 within 10% cap
    ok, reason = risk.vet(order, 100_000, 0, 5_000, {})
    assert ok is False and "cash" in reason


def test_veto_daily_loss_halt():
    risk = make_risk()
    risk.day_start_equity = 100_000
    order = Order("AAPL", "BUY", 100.0, shares=10)
    ok, reason = risk.vet(order, 94_000, 0, 94_000, {})  # -6% day
    assert ok is False and "daily loss" in reason


def test_veto_drawdown_halt():
    risk = make_risk()
    risk.peak_equity = 120_000
    order = Order("AAPL", "BUY", 100.0, shares=10)
    ok, reason = risk.vet(order, 100_000, 0, 100_000, {})  # -16.7% from peak
    assert ok is False and "drawdown" in reason


def test_veto_sell_more_than_held():
    risk = make_risk()
    order = Order("AAPL", "SELL", 100.0, shares=50)
    ok, _ = risk.vet(order, 100_000, 0, 100_000, {"AAPL": 10})
    assert ok is False


def test_approve_small_trade():
    risk = make_risk()
    order = Order("AAPL", "BUY", 100.0, shares=10)
    ok, reason = risk.vet(order, 100_000, 0, 100_000, {})
    assert ok is True


def test_paper_buy_and_sell():
    engine = PaperEngine(100_000)
    fill = engine.execute(Order("AAPL", "BUY", 100.0, 10))
    assert fill is not None
    assert engine.cash < 100_000  # paid price + fee + slippage
    assert engine.positions["AAPL"].shares == 10
    fill2 = engine.execute(Order("AAPL", "SELL", 110.0, 10))
    assert fill2 is not None
    assert "AAPL" not in engine.positions
    assert engine.realised_pnl > 0


def test_paper_buy_rejected_without_cash():
    engine = PaperEngine(100)
    assert engine.execute(Order("AAPL", "BUY", 100.0, 10)) is None


def test_stop_loss_fires():
    engine = PaperEngine(100_000)
    engine.execute(Order("AAPL", "BUY", 100.0, 10, stop_loss=97.0))
    exits = engine.check_stops({"AAPL": 96.0})
    assert len(exits) == 1
    assert "AAPL" not in engine.positions
