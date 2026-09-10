from __future__ import annotations

import pandas as pd

from .common import confirmed_swings, score_signal


def analyze(df: pd.DataFrame) -> dict:
    """Low-weight objective wave-structure heuristic.

    This is intentionally not presented as a definitive Elliott Wave count.
    Elliott labels can be subjective; the bot only checks whether several
    *confirmed* swing highs/lows are progressing in the same direction.
    """
    swings = confirmed_swings(df, left=3, right=3, lookback=200)
    highs = [s for s in swings if s["type"] == "HIGH"][-3:]
    lows = [s for s in swings if s["type"] == "LOW"][-3:]
    score = 0.0
    pattern = "UNDEFINED"
    reasons: list[str] = []

    if len(highs) >= 3 and len(lows) >= 3:
        high_prices = [s["price"] for s in highs]
        low_prices = [s["price"] for s in lows]
        if high_prices[0] < high_prices[1] < high_prices[2] and low_prices[0] < low_prices[1] < low_prices[2]:
            score = 65.0
            pattern = "BULLISH_IMPULSE_LIKE"
            reasons.append("three confirmed highs and lows are stepping upward")
        elif high_prices[0] > high_prices[1] > high_prices[2] and low_prices[0] > low_prices[1] > low_prices[2]:
            score = -65.0
            pattern = "BEARISH_IMPULSE_LIKE"
            reasons.append("three confirmed highs and lows are stepping downward")
        else:
            pattern = "CORRECTIVE_OR_MIXED"
            reasons.append("confirmed swing sequence is corrective/mixed")
    elif len(highs) >= 2 and len(lows) >= 2:
        if highs[-1]["price"] > highs[-2]["price"] and lows[-1]["price"] > lows[-2]["price"]:
            score = 35.0
            pattern = "BULLISH_DEVELOPING"
        elif highs[-1]["price"] < highs[-2]["price"] and lows[-1]["price"] < lows[-2]["price"]:
            score = -35.0
            pattern = "BEARISH_DEVELOPING"

    signal, confidence = score_signal(score)
    return {
        "signal": signal,
        "score": round(score, 2),
        "confidence": round(confidence, 2),
        "pattern": pattern,
        "reasons": reasons,
        "note": "Objective swing heuristic only; not a definitive Elliott Wave count.",
    }
