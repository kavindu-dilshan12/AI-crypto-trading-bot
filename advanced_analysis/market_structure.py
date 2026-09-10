from __future__ import annotations

import pandas as pd

from .common import confirmed_swings, latest_close, score_signal


def analyze(df: pd.DataFrame) -> dict:
    swings = confirmed_swings(df)
    highs = [s for s in swings if s["type"] == "HIGH"]
    lows = [s for s in swings if s["type"] == "LOW"]
    close = latest_close(df)

    score = 0.0
    reasons: list[str] = []
    structure = "UNDEFINED"
    bos = "NONE"
    shift = "NONE"

    if len(highs) >= 2 and len(lows) >= 2:
        h1, h2 = highs[-2], highs[-1]
        l1, l2 = lows[-2], lows[-1]
        if h2["price"] > h1["price"] and l2["price"] > l1["price"]:
            structure = "HH_HL"
            score += 55.0
            reasons.append("confirmed higher-high / higher-low structure")
        elif h2["price"] < h1["price"] and l2["price"] < l1["price"]:
            structure = "LH_LL"
            score -= 55.0
            reasons.append("confirmed lower-high / lower-low structure")
        else:
            structure = "RANGE_OR_TRANSITION"
            reasons.append("mixed swing structure")

    # Close beyond a confirmed pivot.  When that break is against the existing
    # swing structure, label it as a CHOCH/MSS-style transition instead of
    # pretending the old trend and the new break can both be fully trusted.
    if highs and close > highs[-1]["price"]:
        bos = "BULLISH_BOS"
        if structure == "LH_LL":
            shift = "BULLISH_CHOCH"
            score += 65.0
            reasons.append("bullish character shift: close broke the last swing high against bearish structure")
        else:
            score += 35.0
            reasons.append("close broke above last confirmed swing high")
    elif lows and close < lows[-1]["price"]:
        bos = "BEARISH_BOS"
        if structure == "HH_HL":
            shift = "BEARISH_CHOCH"
            score -= 65.0
            reasons.append("bearish character shift: close broke the last swing low against bullish structure")
        else:
            score -= 35.0
            reasons.append("close broke below last confirmed swing low")

    score = max(-100.0, min(100.0, score))
    signal, confidence = score_signal(score)
    return {
        "signal": signal,
        "score": round(score, 2),
        "confidence": round(confidence, 2),
        "structure": structure,
        "bos": bos,
        "shift": shift,
        "last_swing_high": highs[-1] if highs else None,
        "last_swing_low": lows[-1] if lows else None,
        "reasons": reasons,
        "swing_count": len(swings),
    }
