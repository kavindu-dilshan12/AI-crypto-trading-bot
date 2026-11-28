from __future__ import annotations

import math
import pandas as pd

from config.settings import (
    RECONCILIATION_ENABLED, RECONCILIATION_GAP_SECONDS, RECONCILIATION_INTERVAL,
    RECONCILIATION_MAX_DAYS, RECONCILIATION_REQUEST_PAUSE_SECONDS,
)


def _utc(value):
    ts = pd.Timestamp(value)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def reconciliation_needed(position: dict | None, now=None) -> bool:
    if not RECONCILIATION_ENABLED or not position:
        return False
    last = position.get("last_market_check_time") or position.get("open_time")
    if not last:
        return False
    current = pd.Timestamp.now(tz="UTC") if now is None else _utc(now)
    return (current - _utc(last)).total_seconds() > float(RECONCILIATION_GAP_SECONDS)


def reconcile_open_position(paper, *, symbol: str, journal=None, now=None) -> dict:
    """Backfill completed 1m candles missed during an offline/network gap using Architecture B.

    Pure OHLC reconciliation with causal closed-candle filtering, partial tail and
    head gap recording, and fail-closed persistence on shadow staging state.
    """
    position = paper.get_open_position()
    if not reconciliation_needed(position, now):
        return {"status": "NOT_NEEDED", "processed": 0, "events": []}

    end_ts = pd.Timestamp.now(tz="UTC") if now is None else _utc(now)
    last_check = position.get("last_market_check_time") or position.get("open_time")
    entry_time = position.get("open_time")
    start_ts = _utc(last_check)
    entry_ts = _utc(entry_time) if entry_time else start_ts

    max_start = end_ts - pd.to_timedelta(max(1, int(RECONCILIATION_MAX_DAYS)), unit="D")
    truncated = start_ts < max_start
    if truncated:
        start_ts = max_start

    if end_ts <= start_ts:
        return {"status": "NOT_NEEDED", "processed": 0, "events": []}

    # Fetch candles from Binance API with fail-closed error handling
    from api.market_data import get_candles_between
    try:
        raw_candles = get_candles_between(
            symbol=symbol,
            interval=RECONCILIATION_INTERVAL,
            start_time=start_ts,
            end_time=end_ts,
            request_pause_seconds=RECONCILIATION_REQUEST_PAUSE_SECONDS,
        )
    except Exception as exc:
        # API failure: durably record unverified gap on live paper before returning
        paper.record_unverified_gap(start_ts, end_ts, reason=f"API_FAILURE: {exc}")
        return {
            "status": "ERROR",
            "reason": f"Historical candle fetch failed: {exc}",
            "processed": 0,
            "events": [],
            "unresolved_gap": {"start": str(start_ts), "end": str(end_ts), "reason": "API_FAILURE"},
        }

    records = []
    if raw_candles is not None:
        records = raw_candles.to_dict("records") if hasattr(raw_candles, "to_dict") else list(raw_candles)

    # Filter strictly eligible completed 1m candles
    eligible_candles = []
    validation_error = None
    prev_open_ms = None

    for c in records:
        if not isinstance(c, dict):
            validation_error = "Malformed candle: expected dictionary"
            break
        try:
            c_open = _utc(c.get("Open Time"))
            c_close = _utc(c.get("Close Time")) if c.get("Close Time") is not None else c_open + pd.Timedelta(minutes=1)
        except Exception as exc:
            validation_error = f"Malformed candle timestamp: {exc}"
            break

        # Causal filtering:
        # Candle entire interval must be strictly >= start_ts and >= entry_ts
        if c_open < start_ts or c_open < entry_ts:
            # Overlapping candle (disconnect tail bar or mid-candle entry bar)
            continue
        if c_close > end_ts:
            # Incomplete candle (reconnect head bar)
            continue

        # Numeric safety validation
        try:
            o = float(c["Open"])
            h = float(c["High"])
            l = float(c["Low"])
            cl = float(c["Close"])
        except Exception as exc:
            validation_error = f"Non-numeric OHLC values: {exc}"
            break

        if not all(math.isfinite(v) and v > 0 for v in (o, h, l, cl)):
            validation_error = "Candle OHLC contains non-finite or non-positive values"
            break
        if h < l or h < max(o, cl) or l > min(o, cl):
            validation_error = "Invalid candle geometry: High must be >= Low, Open, and Close"
            break

        # Chronology & continuity check
        open_ms = int(c_open.timestamp() * 1000)
        if prev_open_ms is not None:
            if open_ms == prev_open_ms:
                # Duplicate candle in sequence: skip idempotently
                continue
            elif open_ms < prev_open_ms:
                validation_error = "Historical candles out of chronological order"
                break
            elif open_ms > prev_open_ms + 60000:
                # Non-contiguous gap in historical response
                validation_error = f"Missing historical candle between {prev_open_ms} and {open_ms}"
                break
        prev_open_ms = open_ms
        eligible_candles.append(c)

    if validation_error:
        # Fail-closed: persist unresolved gap on live paper, preserve retryable cursor, return error
        paper.record_unverified_gap(start_ts, end_ts, reason=f"HISTORICAL_DATA_INVALID: {validation_error}")
        return {
            "status": "ERROR",
            "reason": validation_error,
            "processed": 0,
            "events": [],
            "unresolved_gap": {"start": str(start_ts), "end": str(end_ts), "reason": "HISTORICAL_DATA_INVALID"},
        }

    # Execute on isolated shadow state
    shadow = paper.clone_shadow()

    # Step A: Partial tail gap handling
    if eligible_candles:
        first_candle_open = _utc(eligible_candles[0]["Open Time"])
        if start_ts < first_candle_open:
            shadow.record_unverified_gap(start_ts, first_candle_open, reason="PARTIAL_TAIL")
    else:
        # No eligible completed candles in gap (e.g. short 10s-59s intrabar gap)
        shadow.record_unverified_gap(start_ts, end_ts, reason="SHORT_GAP")

    # Step B: Replay eligible completed candles
    result = shadow.reconcile_candles(eligible_candles)
    if eligible_candles:
        shadow.set_coverage_fidelity("BAR_EXTREMA_APPROXIMATE")

    # Step C: Partial head gap handling (only if position remains open)
    if shadow.has_open_position():
        if eligible_candles:
            last_candle_close = _utc(eligible_candles[-1].get("Close Time") or (_utc(eligible_candles[-1]["Open Time"]) + pd.Timedelta(minutes=1)))
            if last_candle_close < end_ts:
                shadow.record_unverified_gap(last_candle_close, end_ts, reason="PARTIAL_HEAD")
        shadow.open_position["last_market_check_time"] = shadow._iso(end_ts)

    # Step D: Commit shadow state atomically to disk and live memory
    try:
        paper.commit_shadow(shadow)
    except Exception as exc:
        return {
            "status": "ERROR",
            "reason": f"Shadow commit failed: {exc}",
            "processed": 0,
            "events": [],
        }

    # Step E: Synchronize journal with results
    if journal is not None:
        if result.get("status") == "CLOSED" and result.get("trade"):
            try:
                journal.sync_closed_trade(result["trade"], symbol)
            except Exception:
                pass
        for event in result.get("events", []):
            try:
                journal.log_trade_event(
                    event,
                    position=result.get("trade") or result.get("position") or paper.get_open_position(),
                    balance=paper.get_balance()
                )
            except Exception:
                pass

    result["truncated"] = truncated
    result["from"] = str(start_ts)
    result["to"] = str(end_ts)
    return result


def check_and_record_reconciliation_latency_gap(paper, tick_time=None) -> bool:
    """Record RECONCILIATION_LATENCY_GAP if unobserved elapsed time since last_market_check_time
    exceeds RECONCILIATION_GAP_SECONDS before advancing the live ticker cursor.

    Returns True if no gap needed or gap was successfully recorded/persisted (idempotent).
    Returns False if gap persistence failed (caller should abort price update to preserve retryable state).
    """
    if not paper.has_open_position():
        return True
    pos = paper.get_open_position()
    last_check = pos.get("last_market_check_time") or pos.get("open_time")
    if not last_check:
        return True
    current = pd.Timestamp.now(tz="UTC") if tick_time is None else _utc(tick_time)
    try:
        last_dt = _utc(last_check)
        elapsed = (current - last_dt).total_seconds()
        if elapsed > float(RECONCILIATION_GAP_SECONDS):
            recorded = paper.record_unverified_gap(last_check, current, reason="RECONCILIATION_LATENCY_GAP")
            if not recorded:
                start_iso = paper._iso(last_check) if hasattr(paper, "_iso") else str(last_check)
                end_iso = paper._iso(current) if hasattr(paper, "_iso") else str(current)
                intervals = pos.get("unverified_intervals", [])
                if any(i.get("start") == start_iso and i.get("end") == end_iso and i.get("reason") == "RECONCILIATION_LATENCY_GAP" for i in intervals):
                    return True
                return False
        return True
    except Exception:
        return False

