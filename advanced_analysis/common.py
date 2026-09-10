from __future__ import annotations

from math import isfinite
from typing import Any

import pandas as pd


def f(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
        return out if isfinite(out) else default
    except (TypeError, ValueError):
        return default


def atr_value(df: pd.DataFrame, fallback_fraction: float = 0.01) -> float:
    if df is None or df.empty:
        return 0.0
    row = df.iloc[-1]
    atr = f(row.get("ATR"), 0.0)
    if atr > 0:
        return atr
    close = f(row.get("Close"), 0.0)
    if close <= 0:
        return 0.0
    # Causal fallback using recent true ranges when ATR is unavailable.
    tail = df.tail(20)
    if all(c in tail.columns for c in ("High", "Low")):
        ranges = pd.to_numeric(tail["High"], errors="coerce") - pd.to_numeric(tail["Low"], errors="coerce")
        median_range = f(ranges.dropna().median(), 0.0)
        if median_range > 0:
            return median_range
    return close * fallback_fraction


def _timestamp(row: pd.Series) -> str:
    value = row.get("Open Time", "")
    try:
        return pd.Timestamp(value).isoformat()
    except Exception:
        return str(value)


def confirmed_swings(
    df: pd.DataFrame,
    *,
    left: int = 3,
    right: int = 3,
    lookback: int = 160,
) -> list[dict]:
    """Return only pivots that are already confirmed by closed candles.

    A pivot needs ``right`` later closed candles, so the last ``right`` rows can
    never become pivots in the current snapshot. The implementation uses plain
    numeric lists in the hot loop so advanced backtests remain practical.
    """
    if df is None or df.empty or len(df) < left + right + 3:
        return []

    work = df.tail(max(lookback, left + right + 3)).copy().reset_index(drop=True)
    highs = pd.to_numeric(work["High"], errors="coerce").tolist()
    lows = pd.to_numeric(work["Low"], errors="coerce").tolist()
    times = work["Open Time"].tolist() if "Open Time" in work.columns else list(range(len(work)))
    out: list[dict] = []

    for i in range(left, len(work) - right):
        h = f(highs[i], float("nan"))
        l = f(lows[i], float("nan"))
        if not isfinite(h) or not isfinite(l):
            continue

        h_window = [f(v, float("nan")) for v in highs[i-left:i+right+1]]
        l_window = [f(v, float("nan")) for v in lows[i-left:i+right+1]]
        if not all(isfinite(v) for v in h_window + l_window):
            continue
        time_value = times[i]
        try:
            time_text = pd.Timestamp(time_value).isoformat()
        except Exception:
            time_text = str(time_value)

        if h >= max(h_window):
            if h > min(highs[i-left:i]) and h > min(highs[i+1:i+right+1]):
                out.append({"type": "HIGH", "index": i, "price": h, "time": time_text})

        if l <= min(l_window):
            if l < max(lows[i-left:i]) and l < max(lows[i+1:i+right+1]):
                out.append({"type": "LOW", "index": i, "price": l, "time": time_text})

    out.sort(key=lambda item: (item["index"], 0 if item["type"] == "LOW" else 1))
    return compress_swings(out)


def compress_swings(swings: list[dict]) -> list[dict]:
    """Collapse consecutive same-type pivots to the more extreme one."""
    if not swings:
        return []
    compressed: list[dict] = []
    for swing in swings:
        if not compressed or compressed[-1]["type"] != swing["type"]:
            compressed.append(dict(swing))
            continue
        previous = compressed[-1]
        replace = (
            swing["type"] == "HIGH" and swing["price"] >= previous["price"]
        ) or (
            swing["type"] == "LOW" and swing["price"] <= previous["price"]
        )
        if replace:
            compressed[-1] = dict(swing)
    return compressed


def score_signal(score: float, threshold: float = 20.0) -> tuple[str, float]:
    score = max(-100.0, min(100.0, f(score)))
    if score >= threshold:
        signal = "BUY"
    elif score <= -threshold:
        signal = "SELL"
    else:
        signal = "HOLD"
    return signal, min(100.0, abs(score))


def latest_close(df: pd.DataFrame) -> float:
    if df is None or df.empty:
        return 0.0
    return f(df.iloc[-1].get("Close"), 0.0)
