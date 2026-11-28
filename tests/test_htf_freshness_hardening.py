"""Phase 3 - Fix 3C-S3.1: Higher-Timeframe Freshness Hardening & Grace-Bound Tests.

Deterministic test suite covering:
1. GAP-A: Decision-bearing strategy entry points reject stale data when now_dt is omitted.
2. GAP-B: Strict, immutable upper ceiling on CANDLE_PUBLICATION_GRACE_SECONDS (<= 300s).
3. Concrete regression at 2026-11-17 08:30 UTC for 4h candle.
4. Determinism, calendar boundaries, leap year, backtesting replay timestamp, and safety invariants.
"""
from datetime import datetime, timezone, timedelta
import math
import os
from pathlib import Path
import pytest
import pandas as pd

from config.settings import (
    CANDLE_PUBLICATION_GRACE_SECONDS,
    DEFAULT_CANDLE_PUBLICATION_GRACE_SECONDS,
    HTF_FRESHNESS_ENABLED,
    MAX_CANDLE_PUBLICATION_GRACE_SECONDS,
    PRIMARY_TIMEFRAME,
    validate_grace_seconds,
)
from indicators.engine import (
    get_expected_completed_candle_bounds,
    normalize_candle_timestamp,
    validate_candle_data,
)
from strategy.engine import (
    TIMEFRAMES,
    TIMEFRAME_WEIGHTS,
    analyze,
    analyze_timeframe,
    calculate_strategy,
    has_valid_data,
    is_timeframe_ready,
    strategy_analyze,
)


def _step_back(dt: datetime, tf: str) -> datetime:
    """Step back one candle period in UTC."""
    if tf == "1m": return dt - timedelta(minutes=1)
    if tf == "5m": return dt - timedelta(minutes=5)
    if tf == "15m": return dt - timedelta(minutes=15)
    if tf == "30m": return dt - timedelta(minutes=30)
    if tf == "1h": return dt - timedelta(hours=1)
    if tf == "2h": return dt - timedelta(hours=2)
    if tf == "4h": return dt - timedelta(hours=4)
    if tf == "1d": return dt - timedelta(days=1)
    if tf == "1w": return dt - timedelta(days=7)
    if tf == "1M":
        year = dt.year
        month = dt.month - 1
        if month < 1:
            month = 12
            year -= 1
        return datetime(year, month, 1, 0, 0, 0, tzinfo=timezone.utc)
    return dt - timedelta(hours=1)


def _step_forward(dt: datetime, tf: str) -> datetime:
    """Step forward one candle period in UTC."""
    if tf == "1m": return dt + timedelta(minutes=1)
    if tf == "5m": return dt + timedelta(minutes=5)
    if tf == "15m": return dt + timedelta(minutes=15)
    if tf == "30m": return dt + timedelta(minutes=30)
    if tf == "1h": return dt + timedelta(hours=1)
    if tf == "2h": return dt + timedelta(hours=2)
    if tf == "4h": return dt + timedelta(hours=4)
    if tf == "1d": return dt + timedelta(days=1)
    if tf == "1w": return dt + timedelta(days=7)
    if tf == "1M":
        year = dt.year
        month = dt.month + 1
        if month > 12:
            month = 1
            year += 1
        return datetime(year, month, 1, 0, 0, 0, tzinfo=timezone.utc)
    return dt + timedelta(hours=1)


def _make_tf_candles(
    tf: str,
    last_completed_open: datetime,
    count: int = 60,
    side: str = "BUY",
    include_close_time: bool = True,
    close_time_minus_ms: int = 1,
    include_in_progress: bool = False,
    corrupt_column: str | None = None,
    corrupt_value=None,
) -> pd.DataFrame:
    """Generate a series of candles ending at last_completed_open."""
    opens = [last_completed_open]
    for _ in range(count - 1):
        prev = _step_back(opens[-1], tf)
        opens.append(prev)
    opens.reverse()

    if include_in_progress:
        next_open = _step_forward(opens[-1], tf)
        opens.append(next_open)

    rows = []
    for op in opens:
        nxt = _step_forward(op, tf)
        cl_time = nxt - timedelta(milliseconds=close_time_minus_ms) if include_close_time else None

        if side == "BUY":
            close_val = 50200.0
            prev_close_val = 50000.0
            ema20_val = 51000.0
            ema50_val = 49000.0
            rsi_val = 60.0
            macd_val = 10.0
            macd_sig = 5.0
            macd_h = 5.0
            bbm_val = 49500.0
            adx_val = 30.0
        elif side == "SELL":
            close_val = 47800.0
            prev_close_val = 48000.0
            ema20_val = 47000.0
            ema50_val = 49000.0
            rsi_val = 40.0
            macd_val = -10.0
            macd_sig = -5.0
            macd_h = -5.0
            bbm_val = 48500.0
            adx_val = 30.0
        else:  # HOLD
            close_val = 50000.0
            prev_close_val = 50000.0
            ema20_val = 50000.0
            ema50_val = 50000.0
            rsi_val = 50.0
            macd_val = 0.0
            macd_sig = 0.0
            macd_h = 0.0
            bbm_val = 50000.0
            adx_val = 15.0

        row = {
            "Open Time": pd.Timestamp(op),
            "Open": 50000.0,
            "High": 50500.0,
            "Low": 49500.0,
            "Close": close_val,
            "Volume": 100.0,
            "EMA20": ema20_val,
            "EMA50": ema50_val,
            "RSI": rsi_val,
            "MACD": macd_val,
            "MACD_SIGNAL": macd_sig,
            "MACD_HIST": macd_h,
            "BBM": bbm_val,
            "ADX": adx_val,
        }
        if cl_time is not None:
            row["Close Time"] = pd.Timestamp(cl_time)
        rows.append(row)

    df = pd.DataFrame(rows)
    if corrupt_column and corrupt_column in df.columns:
        df.iloc[-1, df.columns.get_loc(corrupt_column)] = corrupt_value
    return df


def _build_full_mtf(
    eval_now: datetime,
    side: str = "BUY",
    corrupt_tf: str | None = None,
    corrupt_col: str | None = None,
    corrupt_val=None,
    stale_tf: str | None = None,
    stale_tf_side: str | None = None,
    stale_steps: int = 1,
) -> dict:
    """Build a complete dictionary of 10 timeframes aligned to eval_now."""
    data = {}
    for tf in TIMEFRAMES:
        bounds = get_expected_completed_candle_bounds(tf, eval_now)
        last_open = bounds["expected_open"]
        tf_side = side

        if stale_tf == tf:
            cur = last_open
            for _ in range(stale_steps):
                cur = _step_back(cur, tf)
            last_open = cur
            if stale_tf_side:
                tf_side = stale_tf_side

        is_corrupt = (corrupt_tf == tf)
        df = _make_tf_candles(
            tf=tf,
            last_completed_open=last_open,
            count=60,
            side=tf_side,
            corrupt_column=corrupt_col if is_corrupt else None,
            corrupt_value=corrupt_val if is_corrupt else None,
        )
        data[tf] = df
    return data


# ==============================================================================
# 1. GAP-A TESTS: DIRECT PUBLIC ENTRY POINTS OMITTING now_dt
# ==============================================================================

def test_01_direct_analyze_without_now_dt_rejects_stale_4h():
    """Direct analyze(data) without now_dt resolves against current UTC time and rejects stale 4h."""
    now_wall = datetime.now(timezone.utc)
    # Build data aligned to wall clock, but 4h is 24 hours stale
    data = _build_full_mtf(now_wall, side="BUY", stale_tf="4h", stale_steps=6)
    res = analyze(data)  # now_dt omitted
    assert res["timeframes"]["4h"]["ready"] is False
    assert res["timeframes"]["4h"]["status"] == "STALE"
    assert res["timeframes"]["4h"]["buy_score"] == 0.0


def test_02_direct_strategy_analyze_without_now_dt_rejects_stale_4h():
    """Direct strategy_analyze(data) without now_dt rejects stale 4h influence."""
    now_wall = datetime.now(timezone.utc)
    data = _build_full_mtf(now_wall, side="BUY", stale_tf="4h", stale_steps=6)
    res = strategy_analyze(data)  # now_dt omitted
    assert res["timeframes"]["4h"]["ready"] is False
    assert res["timeframes"]["4h"]["status"] == "STALE"


def test_03_direct_calculate_strategy_without_now_dt_rejects_stale_influence():
    """Direct calculate_strategy(data) without now_dt rejects stale 4h influence."""
    now_wall = datetime.now(timezone.utc)
    data = _build_full_mtf(now_wall, side="BUY", stale_tf="4h", stale_steps=6)
    res = calculate_strategy(data)  # now_dt omitted
    assert res["timeframes"]["4h"]["ready"] is False
    assert res["timeframes"]["4h"]["status"] == "STALE"


def test_04_direct_analyze_timeframe_without_now_dt_enforces_freshness():
    """Direct analyze_timeframe(df, '4h') without now_dt validates against wall clock, rejecting stale data."""
    stale_time = datetime(2024, 1, 1, 4, 0, 0, tzinfo=timezone.utc)
    df_stale = _make_tf_candles("4h", stale_time, count=60, side="BUY")
    res = analyze_timeframe(df_stale, "4h")  # now_dt omitted
    assert res["ready"] is False
    assert res["status"] == "STALE"
    assert res["buy"] == 0.0
    assert res["signal"] == "HOLD"


def test_05_explicit_now_dt_preserves_deterministic_behavior():
    """Explicit now_dt guarantees 100% deterministic identical outputs across repeated calls."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    data = _build_full_mtf(eval_now, side="BUY")
    res1 = analyze(data, now_dt=eval_now)
    res2 = analyze(data, now_dt=eval_now)
    assert res1["signal"] == res2["signal"]
    assert res1["confidence"] == res2["confidence"]
    assert res1["buy_score"] == res2["buy_score"]
    assert res1["sell_score"] == res2["sell_score"]
    assert res1 == res2


def test_06_all_timeframes_receive_same_evaluation_timestamp():
    """In analyze(data, now_dt=...), all 10 timeframes are evaluated against the same timestamp."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    data = _build_full_mtf(eval_now, side="BUY")
    res = analyze(data, now_dt=eval_now)
    for tf in TIMEFRAMES:
        bounds = get_expected_completed_candle_bounds(tf, eval_now)
        expected_open = bounds["expected_open"].isoformat()
        assert res["timeframes"][tf]["expected_completed_time"] == expected_open


def test_07_stale_1h_produces_hold_zero_confidence():
    """When the primary 1h timeframe is stale, final signal MUST be HOLD with confidence 0.0."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    data = _build_full_mtf(eval_now, side="BUY", stale_tf="1h", stale_steps=2)
    res = analyze(data, now_dt=eval_now)
    assert res["timeframes"]["1h"]["ready"] is False
    assert res["timeframes"]["1h"]["status"] == "STALE"
    assert res["primary_signal"] == "HOLD"
    assert res["signal"] == "HOLD"
    assert res["confidence"] == 0.0
    assert "Primary 1h direction is not confirmed" in res["reason"]


def test_08_fresh_1h_produces_valid_technical_decision():
    """When 1h and medium timeframes are fresh and bullish, final signal is BUY with positive confidence."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    data = _build_full_mtf(eval_now, side="BUY")
    res = analyze(data, now_dt=eval_now)
    assert res["timeframes"]["1h"]["ready"] is True
    assert res["primary_signal"] == "BUY"
    assert res["signal"] == "BUY"
    assert res["confidence"] > 0.0


def test_09_stale_opposing_4h_cannot_veto():
    """Stale opposing 4h (SELL) must NOT veto a valid 1h BUY signal."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    data = _build_full_mtf(eval_now, side="BUY", stale_tf="4h", stale_tf_side="SELL", stale_steps=2)
    res = analyze(data, now_dt=eval_now)
    assert res["timeframes"]["4h"]["ready"] is False
    assert res["timeframes"]["4h"]["status"] == "STALE"
    assert res["timeframes"]["4h"]["sell"] == 0.0
    assert res["signal"] == "BUY"


def test_10_fresh_opposing_4h_can_still_veto():
    """Fresh opposing 4h (SELL) participates and can veto when higher timeframes conflict."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    data = _build_full_mtf(eval_now, side="BUY")
    # Make fresh higher timeframes SELL
    for htf in ["1d", "1w", "1M"]:
        bounds = get_expected_completed_candle_bounds(htf, eval_now)
        data[htf] = _make_tf_candles(htf, bounds["expected_open"], count=60, side="SELL")
    res = analyze(data, now_dt=eval_now)
    assert res["higher_sell_confirmations"] == 3
    assert res["signal"] == "HOLD"
    assert "BUY blocked by strong higher-timeframe SELL conflict" in res["reason"]


def test_11_stale_confirming_4h_cannot_boost_confidence():
    """Stale confirming 4h (BUY) must be excluded and cannot contribute points or boost confidence."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    data_all_fresh = _build_full_mtf(eval_now, side="BUY")
    res_fresh = analyze(data_all_fresh, now_dt=eval_now)

    data_stale_4h = _build_full_mtf(eval_now, side="BUY", stale_tf="4h", stale_steps=2)
    res_stale = analyze(data_stale_4h, now_dt=eval_now)

    assert res_stale["timeframes"]["4h"]["ready"] is False
    assert res_stale["timeframes"]["4h"]["buy_score"] == 0.0
    assert res_stale["buy_score"] < res_fresh["buy_score"]


def test_12_stale_1d_excluded_from_scoring_and_veto():
    """Stale 1d candle must be marked STALE, produce 0 score, and cannot veto."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    data = _build_full_mtf(eval_now, side="BUY", stale_tf="1d", stale_tf_side="SELL", stale_steps=2)
    res = analyze(data, now_dt=eval_now)
    assert res["timeframes"]["1d"]["ready"] is False
    assert res["timeframes"]["1d"]["status"] == "STALE"
    assert res["timeframes"]["1d"]["sell_score"] == 0.0
    assert res["signal"] == "BUY"


def test_13_stale_1w_excluded_from_scoring_and_veto():
    """Stale 1w candle must be marked STALE, produce 0 score, and cannot veto."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    data = _build_full_mtf(eval_now, side="BUY", stale_tf="1w", stale_tf_side="SELL", stale_steps=2)
    res = analyze(data, now_dt=eval_now)
    assert res["timeframes"]["1w"]["ready"] is False
    assert res["timeframes"]["1w"]["status"] == "STALE"
    assert res["timeframes"]["1w"]["sell_score"] == 0.0
    assert res["signal"] == "BUY"


def test_14_stale_1M_excluded_from_scoring_and_veto():
    """Stale 1M candle must be marked STALE, produce 0 score, and cannot veto."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    data = _build_full_mtf(eval_now, side="BUY", stale_tf="1M", stale_tf_side="SELL", stale_steps=2)
    res = analyze(data, now_dt=eval_now)
    assert res["timeframes"]["1M"]["ready"] is False
    assert res["timeframes"]["1M"]["status"] == "STALE"
    assert res["timeframes"]["1M"]["sell_score"] == 0.0
    assert res["signal"] == "BUY"


def test_15_historical_backtest_uses_replay_timestamp():
    """Historical backtest pass uses replay timestamp so historical candles are deemed fresh at replay time."""
    replay_time = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
    data = _build_full_mtf(replay_time, side="BUY")
    res = strategy_analyze(data, now_dt=replay_time)
    assert res["timeframes"]["1h"]["ready"] is True
    assert res["timeframes"]["4h"]["ready"] is True
    assert res["signal"] == "BUY"


def test_16_historical_replay_without_valid_timestamp_fails_safely():
    """Invalid or unparsable evaluation timestamp fails safely, returning HOLD with 0.0 confidence."""
    data = _build_full_mtf(datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc), side="BUY")
    res = analyze(data, now_dt="NOT_A_TIMESTAMP")
    assert res["signal"] == "HOLD"
    assert res["confidence"] == 0.0
    assert res["primary_signal"] == "HOLD"
    assert "invalid or unparsable" in res["reason"]


def test_17_historical_replay_does_not_inspect_future_candles():
    """Candles with timestamps in the future relative to replay timestamp are rejected as FUTURE_DATED."""
    replay_time = datetime(2024, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
    future_time = replay_time + timedelta(hours=1)
    df_future = _make_tf_candles("1h", future_time, count=60, side="BUY")
    val = validate_candle_data(df_future, "1h", now_dt=replay_time)
    assert val["ready"] is False
    assert val["status"] == "FUTURE_DATED"


# ==============================================================================
# 2. GAP-B TESTS: GRACE BOUNDS & SAFETY CEILING (<= 300s)
# ==============================================================================

def test_18_grace_unset_defaults_to_180():
    """When grace is unset/omitted, the default 180 seconds is enforced."""
    assert DEFAULT_CANDLE_PUBLICATION_GRACE_SECONDS == 180
    assert validate_grace_seconds(180) == 180


def test_19_grace_0_accepted():
    """Grace of 0 seconds is accepted (strict instantaneous boundary)."""
    assert validate_grace_seconds(0) == 0


def test_20_grace_180_accepted():
    """Default grace of 180 seconds is accepted."""
    assert validate_grace_seconds(180) == 180


def test_21_grace_300_accepted():
    """Maximum permitted grace of 300 seconds is accepted."""
    assert validate_grace_seconds(300) == 300
    assert MAX_CANDLE_PUBLICATION_GRACE_SECONDS == 300


def test_22_grace_301_rejected():
    """Grace of 301 seconds exceeds the 300s ceiling and must raise ValueError."""
    with pytest.raises(ValueError, match="exceeds maximum allowed bound of 300s"):
        validate_grace_seconds(301)


def test_23_grace_86400_rejected():
    """Grace of 86400 seconds (24h) must be strictly rejected with ValueError."""
    with pytest.raises(ValueError, match="exceeds maximum allowed bound of 300s"):
        validate_grace_seconds(86400)


def test_24_negative_grace_rejected():
    """Negative grace must be strictly rejected with ValueError."""
    with pytest.raises(ValueError, match="cannot be negative"):
        validate_grace_seconds(-1)
    with pytest.raises(ValueError, match="cannot be negative"):
        validate_grace_seconds(-180)


def test_25_invalid_grace_types_and_strings_rejected():
    """Booleans, None, strings, and non-finite floats must be rejected."""
    for invalid in [True, False, None, float("nan"), float("inf"), float("-inf"), 180.5, "invalid", "301"]:
        with pytest.raises(ValueError):
            validate_grace_seconds(invalid)


def test_26_direct_helpers_cannot_bypass_grace_ceiling():
    """Direct helper calls to analyze, analyze_timeframe, validate_candle_data, or get_expected_completed_candle_bounds cannot pass grace_seconds > 300."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    df = _make_tf_candles("4h", datetime(2026, 11, 17, 4, 0, 0, tzinfo=timezone.utc), count=60)
    data = {"4h": df}

    with pytest.raises(ValueError, match="exceeds maximum allowed bound of 300s"):
        get_expected_completed_candle_bounds("4h", eval_now, grace_seconds=86400)

    with pytest.raises(ValueError, match="exceeds maximum allowed bound of 300s"):
        validate_candle_data(df, "4h", now_dt=eval_now, grace_seconds=86400)

    with pytest.raises(ValueError, match="exceeds maximum allowed bound of 300s"):
        analyze_timeframe(df, "4h", now_dt=eval_now, grace_seconds=86400)

    with pytest.raises(ValueError, match="exceeds maximum allowed bound of 300s"):
        analyze(data, now_dt=eval_now, grace_seconds=86400)


def test_27_exactly_180s_publication_boundary():
    """At 180s grace: elapsed 179s is in grace; elapsed 180s is expired."""
    # 4h block opens at 08:00:00. Preceding candle closed at 08:00:00 (opened at 04:00:00).
    # Pre-preceding candle opened at 00:00:00.
    t_179 = datetime(2026, 11, 17, 8, 2, 59, tzinfo=timezone.utc)  # elapsed = 179s
    b_179 = get_expected_completed_candle_bounds("4h", t_179, grace_seconds=180)
    assert b_179["in_grace_period"] is True
    assert b_179["grace_accepted_open"] == pd.Timestamp(datetime(2026, 11, 17, 0, 0, 0, tzinfo=timezone.utc))

    t_180 = datetime(2026, 11, 17, 8, 3, 0, tzinfo=timezone.utc)  # elapsed = 180s
    b_180 = get_expected_completed_candle_bounds("4h", t_180, grace_seconds=180)
    assert b_180["in_grace_period"] is False
    assert b_180["grace_accepted_open"] is None


def test_28_exactly_300s_maximum_grace_boundary():
    """At 300s maximum grace: elapsed 299s is in grace; elapsed 300s is expired."""
    t_299 = datetime(2026, 11, 17, 8, 4, 59, tzinfo=timezone.utc)  # elapsed = 299s
    b_299 = get_expected_completed_candle_bounds("4h", t_299, grace_seconds=300)
    assert b_299["in_grace_period"] is True
    assert b_299["grace_accepted_open"] == pd.Timestamp(datetime(2026, 11, 17, 0, 0, 0, tzinfo=timezone.utc))

    t_300 = datetime(2026, 11, 17, 8, 5, 0, tzinfo=timezone.utc)  # elapsed = 300s
    b_300 = get_expected_completed_candle_bounds("4h", t_300, grace_seconds=300)
    assert b_300["in_grace_period"] is False
    assert b_300["grace_accepted_open"] is None


def test_29_missing_expected_4h_candle_after_grace_marked_stale():
    """At 08:30 (elapsed 1800s > 180s grace), if only 00:00 candle is present, it MUST be STALE."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    # Available latest completed is 00:00 (04:00 candle is missing)
    df_00 = _make_tf_candles("4h", datetime(2026, 11, 17, 0, 0, 0, tzinfo=timezone.utc), count=60, side="BUY")
    val = validate_candle_data(df_00, "4h", now_dt=eval_now, grace_seconds=180)
    assert val["ready"] is False
    assert val["status"] == "STALE"


def test_30_missing_expected_weekly_candle_after_grace_marked_stale():
    """On Wednesday (2 days into the week), if the last completed week candle is 2 weeks old, marked STALE."""
    eval_now = datetime(2026, 11, 18, 12, 0, 0, tzinfo=timezone.utc)  # Wednesday
    bounds = get_expected_completed_candle_bounds("1w", eval_now)
    # Previous expected completed open was Monday Nov 9
    stale_weekly_open = bounds["expected_open"] - timedelta(days=7)
    df = _make_tf_candles("1w", stale_weekly_open, count=60, side="BUY")
    val = validate_candle_data(df, "1w", now_dt=eval_now)
    assert val["ready"] is False
    assert val["status"] == "STALE"


def test_31_missing_expected_monthly_candle_after_grace_marked_stale():
    """On the 15th of the month, if the last completed month candle is 2 months old, marked STALE."""
    eval_now = datetime(2026, 11, 15, 12, 0, 0, tzinfo=timezone.utc)
    bounds = get_expected_completed_candle_bounds("1M", eval_now)
    # Expected completed is Oct 1 (2026-10-01). Stale is Sept 1 (2026-09-01)
    stale_monthly_open = datetime(2026, 9, 1, 0, 0, 0, tzinfo=timezone.utc)
    df = _make_tf_candles("1M", stale_monthly_open, count=60, side="BUY")
    val = validate_candle_data(df, "1M", now_dt=eval_now)
    assert val["ready"] is False
    assert val["status"] == "STALE"


def test_32_february_leap_and_non_leap_behavior_preserved():
    """February leap year (2024: 29 days) and non-leap year (2025: 28 days) month boundaries work correctly."""
    # March 1, 2024 (leap year) -> expected completed month is Feb 1, 2024
    t_leap = datetime(2024, 3, 1, 12, 0, 0, tzinfo=timezone.utc)
    b_leap = get_expected_completed_candle_bounds("1M", t_leap)
    assert b_leap["expected_open"] == pd.Timestamp(datetime(2024, 2, 1, 0, 0, 0, tzinfo=timezone.utc))

    # March 1, 2025 (non-leap year) -> expected completed month is Feb 1, 2025
    t_non_leap = datetime(2025, 3, 1, 12, 0, 0, tzinfo=timezone.utc)
    b_non_leap = get_expected_completed_candle_bounds("1M", t_non_leap)
    assert b_non_leap["expected_open"] == pd.Timestamp(datetime(2025, 2, 1, 0, 0, 0, tzinfo=timezone.utc))


def test_33_in_progress_candle_scoring_remains_excluded():
    """An in-progress candle must be trimmed; scoring occurs strictly on completed candles."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    # 4h block: expected completed is 04:00. In-progress is 08:00 (closes at 12:00)
    df = _make_tf_candles("4h", datetime(2026, 11, 17, 4, 0, 0, tzinfo=timezone.utc), count=60, include_in_progress=True)
    val = validate_candle_data(df, "4h", now_dt=eval_now)
    assert val["ready"] is True
    # The returned completed_df must exclude the in-progress candle
    assert len(val["completed_df"]) == 60
    assert val["completed_df"]["Open Time"].iloc[-1] == pd.Timestamp(datetime(2026, 11, 17, 4, 0, 0, tzinfo=timezone.utc))


def test_34_minimum_51_completed_candles_preserved():
    """Fewer than 51 completed candles results in INSUFFICIENT_HISTORY and UNREADY."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    for count in [0, 1, 25, 50]:
        df = _make_tf_candles("4h", datetime(2026, 11, 17, 4, 0, 0, tzinfo=timezone.utc), count=count)
        val = validate_candle_data(df, "4h", now_dt=eval_now)
        assert val["ready"] is False
        assert val["status"] in ("MISSING", "INSUFFICIENT_HISTORY")


def test_35_nine_indicator_finiteness_preserved():
    """Non-finite indicator value on row -1 or -2 makes candle data UNREADY."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    for bad_val in [float("nan"), float("inf"), float("-inf")]:
        df = _make_tf_candles(
            "4h",
            datetime(2026, 11, 17, 4, 0, 0, tzinfo=timezone.utc),
            count=60,
            corrupt_column="RSI",
            corrupt_value=bad_val,
        )
        val = validate_candle_data(df, "4h", now_dt=eval_now)
        assert val["ready"] is False
        assert val["status"] == "UNREADY"


def test_36_three_entry_timeframe_quorum_preserved():
    """Multi-timeframe entry participation scales up to 3 confirmations (1.0)."""
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)
    data = _build_full_mtf(eval_now, side="BUY")
    res = analyze(data, now_dt=eval_now)
    assert res["ready_entry_confirmations"] >= 3
    assert res["participation"] == 1.0


def test_37_open_position_monitoring_unaffected(tmp_path):
    """Open position stop-loss and take-profit monitoring functions cleanly without regressions."""
    from paper_trading.engine import PaperTradingEngine

    paper = PaperTradingEngine(10000.0, state_file=str(tmp_path / "paper_state.json"))
    res = paper.open_trade("BUY", 50000.0, 49000.0, 52000.0, 0.1, 100.0, 2.0)
    assert res["success"] is True

    # Price moves within bounds -> position stays OPEN
    upd = paper.update_price(50500.0)
    assert upd["status"] in ("OPEN", "HOLD")

    # Price hits stop loss -> position closes on STOP_LOSS
    upd_sl = paper.update_price(48900.0)
    assert upd_sl["status"] == "CLOSED"
    assert upd_sl.get("reason") == "STOP_LOSS"


def test_38_reconciliation_unaffected(tmp_path):
    """Gap reconciliation functions cleanly without regressions."""
    from lifecycle.reconciler import reconcile_open_position
    from paper_trading.engine import PaperTradingEngine

    paper = PaperTradingEngine(10000.0, state_file=str(tmp_path / "paper_state.json"))
    res = reconcile_open_position(paper, symbol="BTCUSDT")
    assert res["status"] == "NOT_NEEDED"
    assert res["processed"] == 0


def test_39_fundamental_observe_only_unchanged():
    """Fundamental engine remains strictly OBSERVE-only and cannot mutate technical signals or orders."""
    from config.settings import FUNDAMENTAL_MODE
    from fundamental.engine import apply_to_decision

    assert FUNDAMENTAL_MODE == "OBSERVE"
    base_decision = {"signal": "BUY", "confidence": 85.0}
    strong_bearish_fundamental = {"signal": "SELL", "confidence": 99.0}
    out = apply_to_decision(base_decision, strong_bearish_fundamental)
    assert out["signal"] == "BUY"
    assert out["confidence"] == 85.0
    assert out["fundamental_mode"] == "OBSERVE"
    assert out["fundamental_signal"] == "SELL"
    assert out["fundamental_confidence"] == 99.0


def test_40_canonical_financial_files_unchanged():
    """Canonical paper_state.json, trading_journal.db, signals.csv, and trades.csv have not been modified.

    HISTORICAL AUDIT EVIDENCE & BASELINE REALIGNMENT:
    - Pre-Fix 3C-S4 Baseline (Fix 3C-S3.1 close):
        paper_state.json:   FA12CC7CDE2E727726B3C283C7D8A37F75850B719641EC6A33190D19C3CB2A3D
        trading_journal.db: 55D603C912342FB9B505CA14B6310DA992961B6EC3179AC53DFC64951F3826A8
        signals.csv:        BC864634B870DBC97BD67C0055E46D1CAAF877BEBE166A1F07DF4D5971E11EE3
        trades.csv:         ABSENT
    - Historical Incident Investigation (Fix 3C-S4):
        An unisolated draft of test_31 executed production_main(once=True) with TradeJournal()
        relying on import-time default arguments, which appended 9 informational HOLD/STALE_BLOCK
        records to trading_journal.db and signals.csv.
        Forensic audit confirmed ZERO financial corruption: trades=0, trade_events=0,
        open_position=null, balance=$10,000.00 intact.
    - Forensically Verified Current Baseline (Fix 3C-S4 accepted baseline):
        paper_state.json:   FA12CC7CDE2E727726B3C283C7D8A37F75850B719641EC6A33190D19C3CB2A3D (UNCHANGED)
        trading_journal.db: 08EFCB04744C3B4130DFB0A8744EDB3FF098D59B41FDB9A8504D2F7F6243CFBD
        signals.csv:        D73D3794D2CAC9CBEF6946A73A1E9B60E000EB9B931968BDB691AD4038A8B2AE
        trades.csv:         ABSENT
        SQLite WAL / SHM:   ABSENT
    """
    import hashlib
    import pytest

    base = Path(__file__).resolve().parent.parent / "data"

    # Canonical paper_state.json
    state_file = base / "paper_state.json"
    if not state_file.exists():
        pytest.skip("Canonical production financial files absent in portable source distribution (privacy protection)")
    assert hashlib.sha256(state_file.read_bytes()).hexdigest().upper() == "FA12CC7CDE2E727726B3C283C7D8A37F75850B719641EC6A33190D19C3CB2A3D"

    # Canonical trading_journal.db (forensically verified baseline)
    db_file = base / "trading_journal.db"
    assert db_file.exists(), "Canonical trading_journal.db must exist"
    assert hashlib.sha256(db_file.read_bytes()).hexdigest().upper() == "08EFCB04744C3B4130DFB0A8744EDB3FF098D59B41FDB9A8504D2F7F6243CFBD"

    # Canonical signals.csv (forensically verified baseline)
    signals_file = base / "signals.csv"
    assert signals_file.exists(), "Canonical signals.csv must exist"
    assert hashlib.sha256(signals_file.read_bytes()).hexdigest().upper() == "D73D3794D2CAC9CBEF6946A73A1E9B60E000EB9B931968BDB691AD4038A8B2AE"

    # trades.csv must remain absent
    assert not (base / "trades.csv").exists(), "trades.csv must remain absent"

    # SQLite WAL/SHM must remain absent
    assert not (base / "trading_journal.db-wal").exists(), "SQLite WAL file must be absent"
    assert not (base / "trading_journal.db-shm").exists(), "SQLite SHM file must be absent"


# ==============================================================================
# 3. CONCRETE OWNER-SPECIFIED REGRESSION SCENARIO
# ==============================================================================

def test_concrete_regression_0830_stale_4h_and_rejected_86400_grace():
    """
    Concrete regression specified in prompt:
    Evaluation: 2026-11-17 08:30 UTC.
    Timeframe: 4h.
    Expected completed candle: 04:00-08:00 UTC.
    Available latest completed candle: 00:00-04:00 UTC.

    With default 180s grace, 00:00 candle MUST be STALE.
    Attempted 86400s grace configuration MUST be rejected with ValueError.
    00:00 candle is NEVER accepted as fresh under oversized configuration.
    Actual strategy decision comparison: stale 4h produces 0 score and cannot veto.
    """
    eval_now = datetime(2026, 11, 17, 8, 30, 0, tzinfo=timezone.utc)

    # 1. 00:00 candle under default 180s grace
    df_00 = _make_tf_candles("4h", datetime(2026, 11, 17, 0, 0, 0, tzinfo=timezone.utc), count=60, side="SELL")
    val = validate_candle_data(df_00, "4h", now_dt=eval_now, grace_seconds=180)
    assert val["ready"] is False
    assert val["status"] == "STALE"

    # 2. Attempted 86400s grace configuration MUST be rejected
    with pytest.raises(ValueError, match="exceeds maximum allowed bound of 300s"):
        validate_grace_seconds(86400)

    with pytest.raises(ValueError, match="exceeds maximum allowed bound of 300s"):
        validate_candle_data(df_00, "4h", now_dt=eval_now, grace_seconds=86400)

    # 3. Decision comparison: Stale 4h SELL cannot veto 1h BUY
    data = _build_full_mtf(eval_now, side="BUY")
    data["4h"] = df_00  # Stale 4h SELL
    res = analyze(data, now_dt=eval_now)
    assert res["timeframes"]["4h"]["ready"] is False
    assert res["timeframes"]["4h"]["status"] == "STALE"
    assert res["timeframes"]["4h"]["sell_score"] == 0.0
    assert res["primary_signal"] == "BUY"
    assert res["signal"] == "BUY"
