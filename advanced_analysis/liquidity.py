from __future__ import annotations

import pandas as pd

from .common import atr_value, confirmed_swings, f, latest_close, score_signal


def _equal_pool(items: list[dict], tolerance: float) -> dict | None:
    if len(items) < 2:
        return None
    recent = items[-6:]
    best = None
    for i in range(len(recent)):
        for j in range(i + 1, len(recent)):
            a, b = recent[i], recent[j]
            distance = abs(a["price"] - b["price"])
            if distance <= tolerance:
                candidate = {
                    "price": (a["price"] + b["price"]) / 2.0,
                    "distance": distance,
                    "first_time": a["time"],
                    "last_time": b["time"],
                }
                if best is None or candidate["last_time"] > best["last_time"]:
                    best = candidate
    return best


def analyze(df: pd.DataFrame) -> dict:
    if df is None or df.empty:
        return {"signal": "HOLD", "score": 0.0, "confidence": 0.0, "reasons": []}

    work = df.tail(120).copy().reset_index(drop=True)
    swings = confirmed_swings(work, left=2, right=2, lookback=120)
    highs = [s for s in swings if s["type"] == "HIGH"]
    lows = [s for s in swings if s["type"] == "LOW"]
    atr = max(atr_value(work), 1e-12)
    close = latest_close(work)
    tolerance = atr * 0.18

    equal_highs = _equal_pool(highs, tolerance)
    equal_lows = _equal_pool(lows, tolerance)
    score = 0.0
    reasons: list[str] = []
    recent_sweep = "NONE"
    sweep_level = None

    # Sweep detector checks the last three closed candles against pivots that
    # existed before those candles.  Wick-through + close-back-inside is the
    # key requirement; a simple breakout is not labelled a sweep.
    tail_start = max(0, len(work) - 3)
    for absolute_i in range(tail_start, len(work)):
        row = work.iloc[absolute_i]
        high = f(row.get("High"))
        low = f(row.get("Low"))
        candle_close = f(row.get("Close"))

        prior_highs = [s for s in highs if s["index"] < absolute_i]
        prior_lows = [s for s in lows if s["index"] < absolute_i]
        if prior_highs:
            level = min((s["price"] for s in prior_highs if s["price"] >= candle_close - 2 * atr), default=max(s["price"] for s in prior_highs))
            if high > level + 0.02 * atr and candle_close < level:
                recent_sweep = "BEARISH_BUY_SIDE_SWEEP"
                sweep_level = level
                score -= 80.0
                reasons.append("buy-side liquidity swept and candle closed back below the swing level")
                break

        if prior_lows:
            level = max((s["price"] for s in prior_lows if s["price"] <= candle_close + 2 * atr), default=min(s["price"] for s in prior_lows))
            if low < level - 0.02 * atr and candle_close > level:
                recent_sweep = "BULLISH_SELL_SIDE_SWEEP"
                sweep_level = level
                score += 80.0
                reasons.append("sell-side liquidity swept and candle closed back above the swing level")
                break

    # Equal highs/lows are treated mainly as liquidity maps, not directional
    # signals by themselves.  A nearby pool only adds a small contextual vote.
    nearest_above = None
    nearest_below = None
    candidates_above = [s["price"] for s in highs if s["price"] > close]
    candidates_below = [s["price"] for s in lows if s["price"] < close]
    if equal_highs and equal_highs["price"] > close:
        candidates_above.append(equal_highs["price"])
    if equal_lows and equal_lows["price"] < close:
        candidates_below.append(equal_lows["price"])
    if candidates_above:
        nearest_above = min(candidates_above)
    if candidates_below:
        nearest_below = max(candidates_below)

    if equal_highs:
        reasons.append(f"equal-high liquidity pool near {equal_highs['price']:.2f}")
    if equal_lows:
        reasons.append(f"equal-low liquidity pool near {equal_lows['price']:.2f}")

    score = max(-100.0, min(100.0, score))
    signal, confidence = score_signal(score)
    return {
        "signal": signal,
        "score": round(score, 2),
        "confidence": round(confidence, 2),
        "recent_sweep": recent_sweep,
        "sweep_level": sweep_level,
        "equal_highs": equal_highs,
        "equal_lows": equal_lows,
        "nearest_liquidity_above": nearest_above,
        "nearest_liquidity_below": nearest_below,
        "atr": atr,
        "reasons": reasons,
    }
