from __future__ import annotations

import pandas as pd

from .common import f, score_signal


def analyze(df: pd.DataFrame, window: int = 5) -> dict:
    """OHLCV order-flow proxy, NOT a true bid/ask footprint.

    True footprint charts require trade-by-trade aggressor volume at each price
    level.  The existing historical DB stores OHLCV only, so this component
    estimates pressure from close location, candle body and relative volume.
    Keeping the distinction explicit prevents false precision and preserves
    backtest compatibility with existing data.
    """
    if df is None or df.empty or len(df) < max(window, 3):
        return {"signal": "HOLD", "score": 0.0, "confidence": 0.0, "delta_ratio": 0.0, "reasons": [], "proxy": True}

    work = df.tail(max(window, 20)).copy()
    for c in ("Open", "High", "Low", "Close", "Volume"):
        work[c] = pd.to_numeric(work[c], errors="coerce")
    work = work.dropna(subset=["Open", "High", "Low", "Close", "Volume"])
    if len(work) < window:
        return {"signal": "HOLD", "score": 0.0, "confidence": 0.0, "delta_ratio": 0.0, "reasons": [], "proxy": True}

    sample = work.tail(window)
    ranges = (sample["High"] - sample["Low"]).replace(0.0, pd.NA)
    clv = ((2 * sample["Close"] - sample["High"] - sample["Low"]) / ranges).fillna(0.0).clip(-1.0, 1.0)
    body = ((sample["Close"] - sample["Open"]) / ranges).fillna(0.0).clip(-1.0, 1.0)
    pressure = 0.65 * clv + 0.35 * body
    proxy_delta = sample["Volume"] * pressure
    total_volume = float(sample["Volume"].sum())
    delta_ratio = float(proxy_delta.sum() / total_volume) if total_volume > 0 else 0.0

    score = max(-65.0, min(65.0, delta_ratio * 140.0))
    reasons: list[str] = []
    if delta_ratio >= 0.12:
        reasons.append("OHLCV pressure proxy shows net buying pressure")
    elif delta_ratio <= -0.12:
        reasons.append("OHLCV pressure proxy shows net selling pressure")

    row = work.iloc[-1]
    rng = max(f(row["High"] - row["Low"]), 1e-12)
    upper_wick = f(row["High"] - max(row["Open"], row["Close"])) / rng
    lower_wick = f(min(row["Open"], row["Close"]) - row["Low"]) / rng
    close_location = f((row["Close"] - row["Low"]) / rng)
    rolling_volume = work["Volume"].tail(20)
    baseline = f(rolling_volume.mean(), 0.0)
    volume_ratio = f(row["Volume"] / baseline, 0.0) if baseline > 0 else 0.0

    # High-volume rejection is an absorption *proxy*, deliberately low weight.
    if volume_ratio >= 1.35 and lower_wick >= 0.42 and close_location >= 0.60:
        score += 25.0
        reasons.append("high-volume lower-wick rejection suggests bullish absorption")
    if volume_ratio >= 1.35 and upper_wick >= 0.42 and close_location <= 0.40:
        score -= 25.0
        reasons.append("high-volume upper-wick rejection suggests bearish absorption")

    score = max(-100.0, min(100.0, score))
    signal, confidence = score_signal(score)
    return {
        "signal": signal,
        "score": round(score, 2),
        "confidence": round(confidence, 2),
        "delta_ratio": round(delta_ratio, 4),
        "volume_ratio": round(volume_ratio, 3),
        "upper_wick_fraction": round(upper_wick, 3),
        "lower_wick_fraction": round(lower_wick, 3),
        "proxy": True,
        "reasons": reasons,
    }
