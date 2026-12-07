"""Sentiment scoring + indicators."""
from agentic_ai_trader.indicators import analyse, ema, macd, rsi, sma
from agentic_ai_trader.news import keyword_sentiment


def test_sentiment_positive():
    assert keyword_sentiment("Apple beats earnings as iPhone sales surge to record levels") > 0.3


def test_sentiment_negative():
    assert keyword_sentiment("Tesla recalls vehicles as deliveries miss estimates and losses mount") < -0.3


def test_sentiment_neutral():
    assert keyword_sentiment("The company held its quarterly meeting on Tuesday") == 0.0


def test_sma():
    assert sma([1, 2, 3, 4, 5], 3) == 4.0
    assert sma([1, 2], 5) is None


def test_rsi_in_range():
    closes = [100 + i for i in range(30)]  # steady uptrend
    value = rsi(closes)
    assert value is not None and 0 <= value <= 100
    assert value > 70  # strong uptrend -> overbought


def test_rsi_needs_data():
    assert rsi([100, 101]) is None


def test_macd():
    closes = [100 + (i % 5) for i in range(40)]
    result = macd(closes)
    assert result is not None
    assert set(result) == {"macd", "signal", "histogram"}
    assert macd([100, 101]) is None


def test_analyse_trend():
    closes = list(range(100, 160))
    out = analyse(closes)
    assert out["trend"] == "up"
    assert out["price"] == 159
    assert out["sma20"] is not None
