from __future__ import annotations

import pandas as pd

from .common import atr_value, f, latest_close, score_signal


def _zones(df: pd.DataFrame, lookback: int = 90) -> list[dict]:
    if df is None or len(df) < 3:
        return []
    work = df.tail(lookback).copy().reset_index(drop=True)
    zones: list[dict] = []
    atr = max(atr_value(work), 1e-12)
    min_gap = atr * 0.05

    for i in range(2, len(work)):
        first = work.iloc[i - 2]
        third = work.iloc[i]
        first_high = f(first.get("High"))
        first_low = f(first.get("Low"))
        third_high = f(third.get("High"))
        third_low = f(third.get("Low"))

        if third_low > first_high and third_low - first_high >= min_gap:
            zones.append({"type": "BULLISH", "low": first_high, "high": third_low, "created_index": i})
        elif third_high < first_low and first_low - third_high >= min_gap:
            zones.append({"type": "BEARISH", "low": third_high, "high": first_low, "created_index": i})

    # Keep only zones not fully traded through after creation.
    active = []
    for zone in zones:
        later = work.iloc[zone["created_index"] + 1 :]
        if zone["type"] == "BULLISH":
            filled = (pd.to_numeric(later.get("Low"), errors="coerce") <= zone["low"]).any() if not later.empty else False
        else:
            filled = (pd.to_numeric(later.get("High"), errors="coerce") >= zone["high"]).any() if not later.empty else False
        if not bool(filled):
            active.append(zone)
    return active


def analyze(df: pd.DataFrame) -> dict:
    if df is None or df.empty:
        return {"signal": "HOLD", "score": 0.0, "confidence": 0.0, "reasons": [], "active_zones": []}

    close = latest_close(df)
    atr = max(atr_value(df), 1e-12)
    active = _zones(df)
    score = 0.0
    reasons: list[str] = []
    nearest = None
    nearest_distance = float("inf")

    for zone in active[-12:]:
        if close < zone["low"]:
            distance = zone["low"] - close
        elif close > zone["high"]:
            distance = close - zone["high"]
        else:
            distance = 0.0
        if distance < nearest_distance:
            nearest = zone
            nearest_distance = distance

    if nearest is not None and nearest_distance <= 0.30 * atr:
        strength = 65.0 if nearest_distance == 0 else 40.0
        if nearest["type"] == "BULLISH":
            score += strength
            reasons.append("price is inside/near an unfilled bullish fair-value gap")
        else:
            score -= strength
            reasons.append("price is inside/near an unfilled bearish fair-value gap")

    signal, confidence = score_signal(score)
    return {
        "signal": signal,
        "score": round(score, 2),
        "confidence": round(confidence, 2),
        "nearest_zone": nearest,
        "distance_atr": None if nearest is None else round(nearest_distance / atr, 3),
        "active_zones": active[-8:],
        "reasons": reasons,
    }
