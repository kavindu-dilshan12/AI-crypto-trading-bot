from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pandas as pd

from config.settings import (
    ENTRY_CONFIRM_ATR,
    ENTRY_INVALIDATION_ATR,
    ENTRY_MAX_CHASE_ATR,
    ENTRY_MAX_RETEST_DISTANCE_ATR,
    ENTRY_MIN_LOWER_TF_CONFIRMATIONS,
    ENTRY_RETEST_TOLERANCE_ATR,
    PRIMARY_TIMEFRAME,
)


def safe_float(row: Any, column: str, default: float = 0.0) -> float:
    try:
        result = float(row[column])
        if pd.isna(result):
            return default
        return result
    except (KeyError, TypeError, ValueError):
        return default


def analyze_primary_market(mtf_data: dict) -> dict:
    """Independent 1h market confirmation layer using completed candles."""
    if PRIMARY_TIMEFRAME not in mtf_data or mtf_data[PRIMARY_TIMEFRAME] is None or mtf_data[PRIMARY_TIMEFRAME].empty:
        raise ValueError(f"Primary timeframe {PRIMARY_TIMEFRAME} is unavailable.")

    row = mtf_data[PRIMARY_TIMEFRAME].iloc[-1]
    close = safe_float(row, "Close")
    ema20 = safe_float(row, "EMA20")
    ema50 = safe_float(row, "EMA50")
    rsi = safe_float(row, "RSI")
    macd = safe_float(row, "MACD")
    macd_signal = safe_float(row, "MACD_SIGNAL")
    adx = safe_float(row, "ADX")
    atr = safe_float(row, "ATR")

    score = 0.0
    if ema20 > ema50:
        score += 60
    elif ema20 < ema50:
        score -= 60

    if macd > macd_signal:
        score += 40
    elif macd < macd_signal:
        score -= 40

    if rsi > 55:
        score += 30
    elif rsi < 45:
        score -= 30

    if adx >= 25:
        if score > 0:
            score += 20
        elif score < 0:
            score -= 20

    if score >= 100:
        signal = "STRONG BUY"
    elif score >= 50:
        signal = "BUY"
    elif score <= -100:
        signal = "STRONG SELL"
    elif score <= -50:
        signal = "SELL"
    else:
        signal = "HOLD"

    return {
        "signal": signal,
        "total": score,
        "trend": score,
        "momentum": score,
        "close": close,
        "ema20": ema20,
        "ema50": ema50,
        "rsi": rsi,
        "macd": macd,
        "macd_signal": macd_signal,
        "adx": adx,
        "atr": atr,
    }


def lower_timeframe_confirmation(mtf_data: dict, side: str) -> tuple[bool, int, list[str]]:
    """Confirm entry with the latest completed 5m/15m candles.

    A timeframe votes for BUY when price is above EMA20 and MACD is not below
    its signal line. SELL is the mirror image. Missing/NaN data does not vote.
    """
    side = str(side).upper().strip()
    if side not in {"BUY", "SELL"}:
        return False, 0, []

    votes = 0
    reasons: list[str] = []
    for tf in ("5m", "15m"):
        df = mtf_data.get(tf)
        if df is None or df.empty:
            continue
        row = df.iloc[-1]
        close = safe_float(row, "Close", float("nan"))
        ema20 = safe_float(row, "EMA20", float("nan"))
        macd = safe_float(row, "MACD", float("nan"))
        macd_signal = safe_float(row, "MACD_SIGNAL", float("nan"))
        if any(pd.isna(v) for v in (close, ema20, macd, macd_signal)):
            continue

        aligned = (
            close >= ema20 and macd >= macd_signal
            if side == "BUY"
            else close <= ema20 and macd <= macd_signal
        )
        if aligned:
            votes += 1
            reasons.append(f"{tf} aligned")

    required = max(0, int(ENTRY_MIN_LOWER_TF_CONFIRMATIONS))
    return votes >= required, votes, reasons


def create_pending_entry(signal: str, confidence: float, market: dict, now_epoch: float) -> dict:
    side = str(signal).upper().strip()
    if side not in {"BUY", "SELL"}:
        raise ValueError("Pending entry signal must be BUY or SELL.")

    anchor = float(market.get("close", 0.0) or 0.0)
    atr = float(market.get("atr", 0.0) or 0.0)
    if anchor <= 0:
        raise ValueError("Pending entry requires a valid anchor price.")
    if atr <= 0:
        atr = anchor * 0.01

    return {
        "signal": side,
        "confidence": float(confidence),
        "anchor": anchor,
        "trigger": anchor,  # backwards-compatible display field
        "atr": atr,
        "created_at": float(now_epoch),
        "created_iso": datetime.fromtimestamp(float(now_epoch), tz=timezone.utc).isoformat(),
        "retest_seen": False,
        "retest_seen_at": None,
        "status": "WAITING_RETEST",
        "last_reason": "Waiting for pullback/retest.",
    }


def evaluate_pending_entry(pending: dict, live_price: float, mtf_data: dict | None = None) -> dict:
    """Stateful pullback -> retest -> confirmation entry gate.

    BUY: price must revisit the anchor area, then recover at least
    ENTRY_CONFIRM_ATR above it. SELL is mirrored. An entry is cancelled if
    price invalidates too far in the opposite direction, and is never chased
    beyond ENTRY_MAX_CHASE_ATR.
    """
    price = float(live_price)
    side = str(pending["signal"]).upper()
    anchor = float(pending.get("anchor", pending.get("trigger")))
    atr = max(float(pending.get("atr", 0.0)), anchor * 0.0001)

    invalid = atr * ENTRY_INVALIDATION_ATR
    retest_tol = atr * ENTRY_RETEST_TOLERANCE_ATR
    retest_max = atr * ENTRY_MAX_RETEST_DISTANCE_ATR
    confirm = atr * ENTRY_CONFIRM_ATR
    max_chase = atr * ENTRY_MAX_CHASE_ATR

    if side == "BUY":
        if price <= anchor - invalid:
            pending["status"] = "CANCELLED"
            pending["last_reason"] = "BUY pending invalidated below retest range."
            return {"action": "CANCEL", "reason": pending["last_reason"], "pending": pending}
        in_retest_zone = (anchor - retest_max) <= price <= (anchor + retest_tol)
        confirmed = price >= anchor + confirm
        chasing = price > anchor + max_chase
    else:
        if price >= anchor + invalid:
            pending["status"] = "CANCELLED"
            pending["last_reason"] = "SELL pending invalidated above retest range."
            return {"action": "CANCEL", "reason": pending["last_reason"], "pending": pending}
        in_retest_zone = (anchor - retest_tol) <= price <= (anchor + retest_max)
        confirmed = price <= anchor - confirm
        chasing = price < anchor - max_chase

    if in_retest_zone and not pending.get("retest_seen", False):
        pending["retest_seen"] = True
        pending["retest_seen_at"] = datetime.now(timezone.utc).isoformat()
        pending["status"] = "WAITING_CONFIRMATION"
        pending["last_reason"] = "Retest seen; waiting for confirmation move."

    if not pending.get("retest_seen", False):
        return {"action": "WAIT", "reason": "Waiting for pullback/retest.", "pending": pending}

    if chasing:
        pending["status"] = "WAITING_RETEST"
        pending["retest_seen"] = False
        pending["last_reason"] = "Confirmation moved too far; refusing to chase and waiting for a new retest."
        return {"action": "WAIT", "reason": pending["last_reason"], "pending": pending}

    if not confirmed:
        return {"action": "WAIT", "reason": "Retest seen; confirmation not reached yet.", "pending": pending}

    if mtf_data is not None:
        aligned, votes, reasons = lower_timeframe_confirmation(mtf_data, side)
        if not aligned:
            pending["status"] = "WAITING_LTF_CONFIRMATION"
            pending["last_reason"] = f"Price confirmed but lower timeframes are not aligned ({votes} votes)."
            return {"action": "WAIT", "reason": pending["last_reason"], "pending": pending}
        pending["ltf_votes"] = votes
        pending["ltf_reasons"] = reasons

    pending["status"] = "READY"
    pending["last_reason"] = "Retest and confirmation passed."
    return {"action": "ENTER", "reason": pending["last_reason"], "pending": pending}
