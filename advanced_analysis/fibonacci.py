from __future__ import annotations

import pandas as pd

from .common import atr_value, confirmed_swings, latest_close, score_signal


def analyze(df: pd.DataFrame) -> dict:
    swings = confirmed_swings(df, left=3, right=3, lookback=160)
    close = latest_close(df)
    atr = max(atr_value(df), 1e-12) if df is not None and not df.empty else 1e-12
    if len(swings) < 2 or close <= 0:
        return {"signal": "HOLD", "score": 0.0, "confidence": 0.0, "leg": None, "reasons": []}

    a, b = swings[-2], swings[-1]
    if a["type"] == b["type"]:
        return {"signal": "HOLD", "score": 0.0, "confidence": 0.0, "leg": None, "reasons": []}

    low = min(a["price"], b["price"])
    high = max(a["price"], b["price"])
    span = high - low
    if span < 1.25 * atr:
        return {"signal": "HOLD", "score": 0.0, "confidence": 0.0, "leg": None, "reasons": ["latest swing leg is too small relative to ATR"]}

    bullish_leg = a["type"] == "LOW" and b["type"] == "HIGH"
    score = 0.0
    reasons: list[str] = []

    if bullish_leg:
        retracement = (high - close) / span
        side = "BULLISH"
        golden_low = high - span * 0.705
        golden_high = high - span * 0.50
        if 0.50 <= retracement <= 0.705:
            score = 70.0
            reasons.append("bullish impulse retraced into the 50%-70.5% Fibonacci value zone")
        elif 0.382 <= retracement <= 0.786:
            score = 40.0
            reasons.append("bullish impulse is in a normal Fibonacci retracement zone")
    else:
        retracement = (close - low) / span
        side = "BEARISH"
        golden_low = low + span * 0.50
        golden_high = low + span * 0.705
        if 0.50 <= retracement <= 0.705:
            score = -70.0
            reasons.append("bearish impulse retraced into the 50%-70.5% Fibonacci value zone")
        elif 0.382 <= retracement <= 0.786:
            score = -40.0
            reasons.append("bearish impulse is in a normal Fibonacci retracement zone")

    signal, confidence = score_signal(score)
    return {
        "signal": signal,
        "score": round(score, 2),
        "confidence": round(confidence, 2),
        "leg": {
            "side": side,
            "start": a,
            "end": b,
            "low": low,
            "high": high,
            "retracement": round(retracement, 4),
            "golden_zone_low": golden_low,
            "golden_zone_high": golden_high,
            "extension_1_272": high + 0.272 * span if bullish_leg else low - 0.272 * span,
            "extension_1_618": high + 0.618 * span if bullish_leg else low - 0.618 * span,
        },
        "reasons": reasons,
    }
