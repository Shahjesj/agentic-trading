"""Technical indicators — pure functions, easy to test."""
from __future__ import annotations


def sma(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    return sum(values[-period:]) / period


def ema(values: list[float], period: int) -> float | None:
    if len(values) < period:
        return None
    k = 2 / (period + 1)
    e = sum(values[:period]) / period
    for v in values[period:]:
        e = v * k + e * (1 - k)
    return e


def rsi(closes: list[float], period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, period + 1):
        change = closes[-i] - closes[-i - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def macd(closes: list[float]) -> dict | None:
    if len(closes) < 26:
        return None
    fast = ema(closes, 12)
    slow = ema(closes, 26)
    if fast is None or slow is None:
        return None
    line = fast - slow
    # signal line: EMA-9 of the MACD line approximated over the series
    macd_series = []
    for i in range(26, len(closes) + 1):
        f = ema(closes[:i], 12)
        s = ema(closes[:i], 26)
        macd_series.append(f - s)
    signal = ema(macd_series, 9) if len(macd_series) >= 9 else macd_series[-1]
    return {"macd": line, "signal": signal, "histogram": line - signal}


def analyse(closes: list[float], volumes: list[float] | None = None) -> dict:
    """Full technical snapshot for one symbol."""
    out: dict = {
        "sma20": sma(closes, 20),
        "sma50": sma(closes, 50),
        "rsi14": rsi(closes),
        "macd": macd(closes),
        "price": closes[-1] if closes else None,
    }
    if out["sma50"]:
        out["trend"] = "up" if out["price"] > out["sma50"] else "down"
    else:
        out["trend"] = "unknown"
    if volumes:
        avg_vol = sum(volumes[-20:]) / min(20, len(volumes))
        out["volume_ratio"] = (volumes[-1] / avg_vol) if avg_vol else None
    return out
