"""Tests for Phase 3 Fix 3C-S3: Higher-Timeframe (HTF) Candle Freshness Safety.

Enforces DEF-01:
STALE, INCOMPLETE, INVALID, OR FUTURE-DATED HTF DATA MUST NEVER CONTRIBUTE
TO TRADING SIGNALS, CONFIDENCE, OR HTF VETOES.
"""

from datetime import datetime, timezone, timedelta
import math
import calendar
import pandas as pd
import pytest

from config.settings import (
    CANDLE_PUBLICATION_GRACE_SECONDS,
    HTF_FRESHNESS_ENABLED,
    PRIMARY_TIMEFRAME,
)
from indicators.engine import (
    get_expected_completed_candle_bounds,
    normalize_candle_timestamp,
    validate_candle_data,
)
from strategy.engine import (
    TIMEFRAMES,
    analyze,
    analyze_timeframe,
    calculate_strategy,
    is_timeframe_ready,
    strategy_analyze,
)


def _get_bounds(tf: str, now_dt: datetime) -> tuple[datetime, datetime]:
    b = get_expected_completed_candle_bounds(tf, now_dt)
    return b["expected_open"].to_pydatetime(), b["expected_close"].to_pydatetime()


def _step_back(dt: datetime, tf: str) -> datetime:
    """Step back one candle period in UTC."""
    if tf == "1m":
        return dt - timedelta(minutes=1)
    elif tf == "5m":
        return dt - timedelta(minutes=5)
    elif tf == "15m":
        return dt - timedelta(minutes=15)
    elif tf == "30m":
        return dt - timedelta(minutes=30)
    elif tf == "1h":
        return dt - timedelta(hours=1)
    elif tf == "2h":
        return dt - timedelta(hours=2)
    elif tf == "4h":
        return dt - timedelta(hours=4)
    elif tf == "1d":
        return dt - timedelta(days=1)
    elif tf == "1w":
        return dt - timedelta(days=7)
    elif tf == "1M":
        # First of previous month
        year = dt.year
        month = dt.month - 1
        if month < 1:
            month = 12
            year -= 1
        return datetime(year, month, 1, 0, 0, 0, tzinfo=timezone.utc)
    return dt - timedelta(hours=1)


def _step_forward(dt: datetime, tf: str) -> datetime:
    """Step forward one candle period in UTC."""
    if tf == "1m":
        return dt + timedelta(minutes=1)
    elif tf == "5m":
        return dt + timedelta(minutes=5)
    elif tf == "15m":
        return dt + timedelta(minutes=15)
    elif tf == "30m":
        return dt + timedelta(minutes=30)
    elif tf == "1h":
        return dt + timedelta(hours=1)
    elif tf == "2h":
        return dt + timedelta(hours=2)
    elif tf == "4h":
        return dt + timedelta(hours=4)
    elif tf == "1d":
        return dt + timedelta(days=1)
    elif tf == "1w":
        return dt + timedelta(days=7)
    elif tf == "1M":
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
    """Generate a series of candles ending at last_completed_open (plus optional in-progress candle)."""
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
        else: # HOLD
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

        r = {
            "Open Time": op.isoformat(),
            "Open": prev_close_val,
            "High": max(close_val, prev_close_val) + 100.0,
            "Low": min(close_val, prev_close_val) - 100.0,
            "Close": close_val,
            "Volume": 1000.0,
            "EMA20": ema20_val,
            "EMA50": ema50_val,
            "RSI": rsi_val,
            "MACD": macd_val,
            "MACD_SIGNAL": macd_sig,
            "MACD_HIST": macd_h,
            "BBM": bbm_val,
            "ADX": adx_val,
        }
        if include_close_time and cl_time is not None:
            r["Close Time"] = cl_time.isoformat()
        rows.append(r)

    df = pd.DataFrame(rows)
    if corrupt_column and corrupt_column in df.columns:
        df.iloc[-1, df.columns.get_loc(corrupt_column)] = corrupt_value
    return df


def _make_all_tf_data(now_dt: datetime, side="BUY", stale_tf=None, stale_hours=12):
    """Build a complete multi-timeframe dataset where all timeframes are fresh as of now_dt,
    except optionally stale_tf which is shifted back by stale_hours."""
    data = {}
    for tf in TIMEFRAMES:
        exp_open, exp_close = _get_bounds(tf, now_dt)
        tf_side = side
        last_open = exp_open
        if stale_tf == tf:
            last_open = exp_open - timedelta(hours=stale_hours)
        df = _make_tf_candles(tf, last_open, count=60, side=tf_side)
        data[tf] = df
    return data


# =====================================================================
# 1-8: Fresh vs Stale across 4h, 1d, 1w, 1M
# =====================================================================

def test_01_4h_fresh():
    now_dt = datetime(2026, 11, 17, 13, 10, 0, tzinfo=timezone.utc)
    exp_open, exp_close = _get_bounds("4h", now_dt)
    df = _make_tf_candles("4h", exp_open, count=60, side="BUY")
    res = analyze_timeframe(df, "4h", now_dt=now_dt)
    assert res["ready"] is True
    assert res["status"] == "READY"
    assert res["freshness_status"] in ("READY", "FRESH")
    assert res["buy_score"] > 0.0


def test_02_4h_stale():
    now_dt = datetime(2026, 11, 17, 13, 10, 0, tzinfo=timezone.utc)
    exp_open, exp_close = _get_bounds("4h", now_dt)
    # Candle is 1 period (4 hours) older than expected
    stale_open = exp_open - timedelta(hours=4)
    df = _make_tf_candles("4h", stale_open, count=60, side="BUY")
    res = analyze_timeframe(df, "4h", now_dt=now_dt)
    assert res["ready"] is False
    assert res["status"] == "STALE"
    assert res["freshness_status"] == "STALE"
    assert res["buy_score"] == 0.0
    assert res["sell_score"] == 0.0
    assert res["signal"] == "HOLD"
    assert "STALE" in res["stale_reason"]


def test_03_1d_fresh():
    now_dt = datetime(2026, 11, 17, 13, 10, 0, tzinfo=timezone.utc)
    exp_open, exp_close = _get_bounds("1d", now_dt)
    assert exp_open == datetime(2026, 11, 16, 0, 0, 0, tzinfo=timezone.utc)
    df = _make_tf_candles("1d", exp_open, count=60, side="BUY")
    res = analyze_timeframe(df, "1d", now_dt=now_dt)
    assert res["ready"] is True
    assert res["status"] == "READY"
    assert res["freshness_status"] in ("READY", "FRESH")


def test_04_1d_stale():
    now_dt = datetime(2026, 11, 17, 13, 10, 0, tzinfo=timezone.utc)
    # 2 days old
    stale_open = datetime(2026, 11, 14, 0, 0, 0, tzinfo=timezone.utc)
    df = _make_tf_candles("1d", stale_open, count=60, side="BUY")
    res = analyze_timeframe(df, "1d", now_dt=now_dt)
    assert res["ready"] is False
    assert res["status"] == "STALE"
    assert res["buy_score"] == 0.0


def test_05_1w_fresh():
    # Tuesday 2026-11-17 -> expected completed 1w is 2026-11-09 to 2026-11-16
    now_dt = datetime(2026, 11, 17, 13, 10, 0, tzinfo=timezone.utc)
    exp_open, exp_close = _get_bounds("1w", now_dt)
    assert exp_open == datetime(2026, 11, 9, 0, 0, 0, tzinfo=timezone.utc)
    df = _make_tf_candles("1w", exp_open, count=60, side="BUY")
    res = analyze_timeframe(df, "1w", now_dt=now_dt)
    assert res["ready"] is True
    assert res["freshness_status"] in ("READY", "FRESH")


def test_06_1w_stale():
    now_dt = datetime(2026, 11, 17, 13, 10, 0, tzinfo=timezone.utc)
    # 2 weeks old
    stale_open = datetime(2026, 11, 2, 0, 0, 0, tzinfo=timezone.utc)
    df = _make_tf_candles("1w", stale_open, count=60, side="BUY")
    res = analyze_timeframe(df, "1w", now_dt=now_dt)
    assert res["ready"] is False
    assert res["status"] == "STALE"
    assert res["buy_score"] == 0.0


def test_07_1m_fresh():
    now_dt = datetime(2026, 11, 17, 13, 10, 0, tzinfo=timezone.utc)
    exp_open, exp_close = _get_bounds("1M", now_dt)
    assert exp_open == datetime(2026, 10, 1, 0, 0, 0, tzinfo=timezone.utc)
    df = _make_tf_candles("1M", exp_open, count=60, side="BUY")
    res = analyze_timeframe(df, "1M", now_dt=now_dt)
    assert res["ready"] is True
    assert res["freshness_status"] in ("READY", "FRESH")


def test_08_1m_stale():
    now_dt = datetime(2026, 11, 17, 13, 10, 0, tzinfo=timezone.utc)
    # 2 months old (September)
    stale_open = datetime(2026, 9, 1, 0, 0, 0, tzinfo=timezone.utc)
    df = _make_tf_candles("1M", stale_open, count=60, side="BUY")
    res = analyze_timeframe(df, "1M", now_dt=now_dt)
    assert res["ready"] is False
    assert res["status"] == "STALE"
    assert res["buy_score"] == 0.0


# =====================================================================
# 9-12: UTC Boundaries & Rollovers
# =====================================================================

def test_09_4h_utc_boundaries():
    for h in [0, 4, 8, 12, 16, 20]:
        now_dt = datetime(2026, 11, 17, h, 0, 30, tzinfo=timezone.utc)
        exp_open, exp_close = _get_bounds("4h", now_dt)
        expected_prev_h = (h - 4) % 24
        assert exp_close == datetime(2026, 11, 17, h, 0, 0, tzinfo=timezone.utc)


def test_10_1d_utc_boundary():
    now_dt = datetime(2026, 11, 17, 0, 0, 10, tzinfo=timezone.utc)
    exp_open, exp_close = _get_bounds("1d", now_dt)
    assert exp_open == datetime(2026, 11, 16, 0, 0, 0, tzinfo=timezone.utc)
    assert exp_close == datetime(2026, 11, 17, 0, 0, 0, tzinfo=timezone.utc)


def test_11_weekly_utc_rollover():
    # Exactly on Monday 00:00:10 UTC (2026-11-16 is Monday)
    now_dt = datetime(2026, 11, 16, 0, 0, 10, tzinfo=timezone.utc)
    exp_open, exp_close = _get_bounds("1w", now_dt)
    assert exp_open == datetime(2026, 11, 9, 0, 0, 0, tzinfo=timezone.utc)
    assert exp_close == datetime(2026, 11, 16, 0, 0, 0, tzinfo=timezone.utc)


def test_12_monthly_utc_rollover():
    # Exactly on 1st of month 00:01:00 UTC
    now_dt = datetime(2026, 12, 1, 0, 1, 0, tzinfo=timezone.utc)
    exp_open, exp_close = _get_bounds("1M", now_dt)
    assert exp_open == datetime(2026, 11, 1, 0, 0, 0, tzinfo=timezone.utc)
    assert exp_close == datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)


# =====================================================================
# 13-17: Calendar Awareness (Leap year, 28/29/30/31 days, year-end)
# =====================================================================

def test_13_feb_non_leap_year():
    # 2023 is non-leap (28 days)
    now_dt = datetime(2023, 3, 1, 0, 2, 0, tzinfo=timezone.utc)
    exp_open, exp_close = _get_bounds("1M", now_dt)
    assert exp_open == datetime(2023, 2, 1, 0, 0, 0, tzinfo=timezone.utc)
    assert exp_close == datetime(2023, 3, 1, 0, 0, 0, tzinfo=timezone.utc)
    
    # 1d candle for Feb 28
    exp_d_open, exp_d_close = _get_bounds("1d", now_dt)
    assert exp_d_open == datetime(2023, 2, 28, 0, 0, 0, tzinfo=timezone.utc)


def test_14_feb_leap_year():
    # 2024 is leap (29 days)
    now_dt = datetime(2024, 3, 1, 0, 2, 0, tzinfo=timezone.utc)
    exp_open, exp_close = _get_bounds("1M", now_dt)
    assert exp_open == datetime(2024, 2, 1, 0, 0, 0, tzinfo=timezone.utc)
    assert exp_close == datetime(2024, 3, 1, 0, 0, 0, tzinfo=timezone.utc)

    # 1d candle for Feb 29
    exp_d_open, exp_d_close = _get_bounds("1d", now_dt)
    assert exp_d_open == datetime(2024, 2, 29, 0, 0, 0, tzinfo=timezone.utc)


def test_15_30_day_months():
    # April (30 days) -> check May 1 rollover
    now_dt = datetime(2026, 5, 1, 0, 1, 0, tzinfo=timezone.utc)
    exp_open, exp_close = _get_bounds("1M", now_dt)
    assert exp_open == datetime(2026, 4, 1, 0, 0, 0, tzinfo=timezone.utc)
    assert exp_close == datetime(2026, 5, 1, 0, 0, 0, tzinfo=timezone.utc)

    exp_d_open, exp_d_close = _get_bounds("1d", now_dt)
    assert exp_d_open == datetime(2026, 4, 30, 0, 0, 0, tzinfo=timezone.utc)


def test_16_31_day_months():
    # July (31 days) -> check August 1 rollover
    now_dt = datetime(2026, 8, 1, 0, 1, 0, tzinfo=timezone.utc)
    exp_open, exp_close = _get_bounds("1M", now_dt)
    assert exp_open == datetime(2026, 7, 1, 0, 0, 0, tzinfo=timezone.utc)
    assert exp_close == datetime(2026, 8, 1, 0, 0, 0, tzinfo=timezone.utc)

    exp_d_open, exp_d_close = _get_bounds("1d", now_dt)
    assert exp_d_open == datetime(2026, 7, 31, 0, 0, 0, tzinfo=timezone.utc)


def test_17_year_end_rollover():
    # 2027-01-01 00:01:00 -> completed month is Dec 2026
    now_dt = datetime(2027, 1, 1, 0, 1, 0, tzinfo=timezone.utc)
    exp_open, exp_close = _get_bounds("1M", now_dt)
    assert exp_open == datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)
    assert exp_close == datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc)

    exp_d_open, exp_d_close = _get_bounds("1d", now_dt)
    assert exp_d_open == datetime(2026, 12, 31, 0, 0, 0, tzinfo=timezone.utc)


# =====================================================================
# 18-21: Timestamp Format Normalization
# =====================================================================

def test_18_inclusive_close_time_ms():
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    exp_open, exp_close = _get_bounds("4h", now_dt)
    df = _make_tf_candles("4h", exp_open, count=60, close_time_minus_ms=1)
    # Close Time = 11:59:59.999
    res = analyze_timeframe(df, "4h", now_dt=now_dt)
    assert res["ready"] is True
    assert res["freshness_status"] in ("READY", "FRESH")


def test_19_open_time_fallback():
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    exp_open, exp_close = _get_bounds("4h", now_dt)
    # Feed completely lacks Close Time column
    df = _make_tf_candles("4h", exp_open, count=60, include_close_time=False)
    assert "Close Time" not in df.columns
    res = analyze_timeframe(df, "4h", now_dt=now_dt)
    assert res["ready"] is True
    assert res["freshness_status"] in ("READY", "FRESH")


def test_20_millisecond_vs_second_timestamps():
    # Millisecond epoch timestamp (> 1e11)
    ms_ts = 1794916800000 # 2026-11-17 12:00:00 UTC in ms
    norm_ms = normalize_candle_timestamp(ms_ts)
    assert norm_ms == pd.Timestamp("2026-11-17 12:00:00+00:00")

    # Second epoch timestamp (> 1e8)
    sec_ts = 1794916800 # 2026-11-17 12:00:00 UTC in s
    norm_sec = normalize_candle_timestamp(sec_ts)
    assert norm_sec == pd.Timestamp("2026-11-17 12:00:00+00:00")


def test_21_tz_aware_vs_naive_timestamps():
    # Naive timestamp assumes UTC
    naive_ts = pd.Timestamp("2026-11-17 12:00:00")
    norm_naive = normalize_candle_timestamp(naive_ts)
    assert norm_naive.tzinfo is not None
    assert norm_naive == pd.Timestamp("2026-11-17 12:00:00+00:00")

    # Aware timestamp in non-UTC converts cleanly to UTC
    est_ts = pd.Timestamp("2026-11-17 07:00:00-05:00")
    norm_est = normalize_candle_timestamp(est_ts)
    assert norm_est == pd.Timestamp("2026-11-17 12:00:00+00:00")


# =====================================================================
# 22-26: Fail-Closed Invalid Data Rejections
# =====================================================================

def test_22_future_candle_rejection():
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    # Candle from tomorrow
    future_open = now_dt + timedelta(days=1)
    df = _make_tf_candles("4h", future_open, count=60)
    res = analyze_timeframe(df, "4h", now_dt=now_dt)
    assert res["ready"] is False
    assert res["status"] in ("UNREADY", "STALE")
    assert "future" in res["stale_reason"].lower()


def test_23_missing_timestamp_rejection():
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    exp_open, _ = _get_bounds("4h", now_dt)
    df = _make_tf_candles("4h", exp_open, count=60)
    df = df.drop(columns=["Open Time"])
    res = analyze_timeframe(df, "4h", now_dt=now_dt)
    assert res["ready"] is False
    assert res["status"] == "UNREADY"


def test_24_invalid_timestamp_rejection():
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    exp_open, _ = _get_bounds("4h", now_dt)
    df = _make_tf_candles("4h", exp_open, count=60)
    df.iloc[-1, df.columns.get_loc("Open Time")] = "CORRUPT_NOT_A_DATE"
    res = analyze_timeframe(df, "4h", now_dt=now_dt)
    assert res["ready"] is False
    assert res["status"] == "UNREADY"


def test_25_duplicate_timestamps_rejection():
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    exp_open, _ = _get_bounds("4h", now_dt)
    df = _make_tf_candles("4h", exp_open, count=60)
    # Duplicate last row's timestamp into second to last row
    df.iloc[-2, df.columns.get_loc("Open Time")] = df.iloc[-1]["Open Time"]
    res = analyze_timeframe(df, "4h", now_dt=now_dt)
    assert res["ready"] is False
    assert "duplicate" in res["stale_reason"].lower()


def test_26_out_of_order_timestamps_rejection():
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    exp_open, _ = _get_bounds("4h", now_dt)
    df = _make_tf_candles("4h", exp_open, count=60)
    # Swap last two rows' timestamps
    t_last = df.iloc[-1]["Open Time"]
    t_prev = df.iloc[-2]["Open Time"]
    df.iloc[-1, df.columns.get_loc("Open Time")] = t_prev
    df.iloc[-2, df.columns.get_loc("Open Time")] = t_last
    res = analyze_timeframe(df, "4h", now_dt=now_dt)
    assert res["ready"] is False
    assert "order" in res["stale_reason"].lower() or "monotonic" in res["stale_reason"].lower()


# =====================================================================
# 27-28: In-Progress vs Completed Only Feed
# =====================================================================

def test_27_in_progress_candle_filter():
    # Evaluation at 13:30. 4h candle opened at 12:00 is IN-PROGRESS (closes at 16:00).
    now_dt = datetime(2026, 11, 17, 13, 30, 0, tzinfo=timezone.utc)
    exp_open, _ = _get_bounds("4h", now_dt)
    assert exp_open == datetime(2026, 11, 17, 8, 0, 0, tzinfo=timezone.utc)
    
    # Feed includes the in-progress 12:00 candle
    df = _make_tf_candles("4h", exp_open, count=60, include_in_progress=True)
    assert len(df) == 61
    val = validate_candle_data(df, "4h", now_dt=now_dt)
    assert val["ready"] is True
    # The completed candle slice evaluated has 60 rows
    assert val["candles"] == 60


def test_28_feed_with_completed_only():
    now_dt = datetime(2026, 11, 17, 13, 30, 0, tzinfo=timezone.utc)
    exp_open, _ = _get_bounds("4h", now_dt)
    # Feed only includes completed candles (up to 08:00)
    df = _make_tf_candles("4h", exp_open, count=60, include_in_progress=False)
    val = validate_candle_data(df, "4h", now_dt=now_dt)
    assert val["ready"] is True
    assert val["candles"] == 60


# =====================================================================
# 29-32: Grace Period Variations
# =====================================================================

def test_29_exact_grace_period_boundary():
    # 4h candle closed at 12:00:00. At 12:02:59 (179 seconds), it is within 180s grace.
    eval_now = datetime(2026, 11, 17, 12, 2, 59, tzinfo=timezone.utc)
    # The new candle is not published yet, so last completed in feed is 04:00 to 08:00
    older_open = datetime(2026, 11, 17, 4, 0, 0, tzinfo=timezone.utc)
    df = _make_tf_candles("4h", older_open, count=60)
    val = validate_candle_data(df, "4h", now_dt=eval_now, grace_seconds=180)
    # Within grace period, prior completed candle is accepted
    assert val["ready"] is True
    assert val["status"] == "READY"


def test_30_beyond_grace_period_boundary():
    # At 12:03:01 (181 seconds), 180s grace has expired. Must fail closed as STALE.
    eval_now = datetime(2026, 11, 17, 12, 3, 1, tzinfo=timezone.utc)
    older_open = datetime(2026, 11, 17, 4, 0, 0, tzinfo=timezone.utc)
    df = _make_tf_candles("4h", older_open, count=60)
    val = validate_candle_data(df, "4h", now_dt=eval_now, grace_seconds=180)
    assert val["ready"] is False
    assert val["status"] == "STALE"


def test_31_zero_grace_period():
    # Zero grace: at 12:00:01, grace_seconds=0 requires the 12:00 candle immediately
    eval_now = datetime(2026, 11, 17, 12, 0, 1, tzinfo=timezone.utc)
    older_open = datetime(2026, 11, 17, 4, 0, 0, tzinfo=timezone.utc)
    df = _make_tf_candles("4h", older_open, count=60)
    val = validate_candle_data(df, "4h", now_dt=eval_now, grace_seconds=0)
    assert val["ready"] is False
    assert val["status"] == "STALE"


def test_32_custom_grace_period():
    # Custom grace of 300 seconds (5 mins)
    eval_now = datetime(2026, 11, 17, 12, 4, 0, tzinfo=timezone.utc) # 240s
    older_open = datetime(2026, 11, 17, 4, 0, 0, tzinfo=timezone.utc)
    df = _make_tf_candles("4h", older_open, count=60)
    # Fails under 180s grace
    assert validate_candle_data(df, "4h", now_dt=eval_now, grace_seconds=180)["ready"] is False
    # Passes under 300s grace
    assert validate_candle_data(df, "4h", now_dt=eval_now, grace_seconds=300)["ready"] is True


# =====================================================================
# 33-36: Stale vs Fresh 4h Veto and Confirmation Safety
# =====================================================================

def test_33_stale_4h_opposing_veto_exclusion():
    """Stale 4h SELL must NEVER veto a fresh 1h BUY."""
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    data = _make_all_tf_data(now_dt, side="BUY")
    
    # Force 4h to be SELL, but STALE (from 24h ago)
    stale_open = datetime(2026, 11, 16, 8, 0, 0, tzinfo=timezone.utc)
    data["4h"] = _make_tf_candles("4h", stale_open, count=60, side="SELL")

    res = analyze(data, now_dt=now_dt)
    assert res["timeframes"]["4h"]["ready"] is False
    assert res["timeframes"]["4h"]["status"] == "STALE"
    # Stale 4h cannot veto the BUY
    assert res["signal"] == "BUY"
    assert "BUY blocked" not in res["reason"]


def test_34_fresh_4h_opposing_veto_preserved():
    """Fresh higher-timeframe SELL with 3+ higher confirms properly blocks 1h BUY."""
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    data = _make_all_tf_data(now_dt, side="BUY")
    
    # 4h, 1d, 1w, 1M are FRESH but SELL -> higher_sell = 3
    for tf in ["4h", "1d", "1w", "1M"]:
        exp_open, _ = _get_bounds(tf, now_dt)
        data[tf] = _make_tf_candles(tf, exp_open, count=60, side="SELL")

    res = analyze(data, now_dt=now_dt)
    assert res["higher_sell_confirmations"] >= 3
    assert res["signal"] == "HOLD"
    assert "BUY blocked by strong higher-timeframe SELL conflict" in res["reason"]


def test_35_stale_4h_confirmation_exclusion():
    """Stale 4h BUY must not increment buy_confirmations."""
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    data = _make_all_tf_data(now_dt, side="BUY")

    # When 4h is fresh
    res_fresh = analyze(data, now_dt=now_dt)
    fresh_buy_conf = res_fresh["buy_confirmations"]

    # Now make 4h stale
    stale_open = datetime(2026, 11, 16, 8, 0, 0, tzinfo=timezone.utc)
    data["4h"] = _make_tf_candles("4h", stale_open, count=60, side="BUY")
    res_stale = analyze(data, now_dt=now_dt)
    
    # buy_confirmations decreased because stale 4h is excluded
    assert res_stale["buy_confirmations"] == fresh_buy_conf - 1
    assert res_stale["timeframes"]["4h"]["buy"] == 0.0


def test_36_fresh_4h_confirmation_preserved():
    """Fresh 4h BUY properly increments buy_confirmations and total_buy."""
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    data = _make_all_tf_data(now_dt, side="BUY")
    res = analyze(data, now_dt=now_dt)
    assert res["timeframes"]["4h"]["ready"] is True
    assert res["timeframes"]["4h"]["buy"] > 0.0


# =====================================================================
# 37-38: Stale vs Fresh 1d/1w/1M Scoring Contribution
# =====================================================================

def test_37_stale_1d_1w_1m_scoring_exclusion():
    """Stale 1d, 1w, 1M add exactly 0.0 to buy_score and sell_score."""
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    data = _make_all_tf_data(now_dt, side="BUY")
    
    # Make 1d, 1w, 1M stale
    for tf in ["1d", "1w", "1M"]:
        old_open = datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        data[tf] = _make_tf_candles(tf, old_open, count=60, side="BUY")

    res = analyze(data, now_dt=now_dt)
    for tf in ["1d", "1w", "1M"]:
        assert res["timeframes"][tf]["ready"] is False
        assert res["timeframes"][tf]["status"] == "STALE"
        assert res["timeframes"][tf]["buy"] == 0.0
        assert res["timeframes"][tf]["sell"] == 0.0


def test_38_fresh_1d_1w_1m_scoring_contribution():
    """Fresh 1d, 1w, 1M contribute their expected weighted score."""
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    data = _make_all_tf_data(now_dt, side="BUY")
    res = analyze(data, now_dt=now_dt)
    assert res["timeframes"]["1d"]["buy"] > 0.0
    assert res["timeframes"]["1w"]["buy"] > 0.0
    assert res["timeframes"]["1M"]["buy"] > 0.0


# =====================================================================
# 39-40: Diagnostics Fields Integrity
# =====================================================================

def test_39_stale_htf_diagnostic_fields():
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    old_open = datetime(2026, 11, 16, 8, 0, 0, tzinfo=timezone.utc)
    df = _make_tf_candles("4h", old_open, count=60, side="BUY")
    res = analyze_timeframe(df, "4h", now_dt=now_dt)
    
    assert res["ready"] is False
    assert res["status"] == "STALE"
    assert res["freshness_status"] == "STALE"
    assert res["latest_completed_time"] is not None
    assert res["expected_completed_time"] is not None
    assert isinstance(res["stale_reason"], str) and len(res["stale_reason"]) > 0


def test_40_fresh_htf_diagnostic_fields():
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    exp_open, _ = _get_bounds("4h", now_dt)
    df = _make_tf_candles("4h", exp_open, count=60, side="BUY")
    res = analyze_timeframe(df, "4h", now_dt=now_dt)
    
    assert res["ready"] is True
    assert res["status"] == "READY"
    assert res["freshness_status"] in ("READY", "FRESH")


# =====================================================================
# 41-43: Mandatory 1h vs Optional HTFs
# =====================================================================

def test_41_all_optional_htfs_unavailable_allows_1h_trading():
    """If 1h is fresh and quorum is met from lower/medium timeframes, bot still trades even if HTFs missing."""
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    data = _make_all_tf_data(now_dt, side="BUY")
    
    # Remove or corrupt all HTFs (4h, 1d, 1w, 1M)
    for tf in ["4h", "1d", "1w", "1M"]:
        data[tf] = pd.DataFrame() # empty

    res = analyze(data, now_dt=now_dt)
    assert res["timeframes"]["1h"]["ready"] is True
    # Quorum met by 30m, 15m, 5m, 2h
    assert res["signal"] == "BUY"


def test_42_mandatory_1h_stale_fails_closed_to_hold():
    """Mandatory 1h stale must immediately fail closed to HOLD with 0 confidence."""
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    data = _make_all_tf_data(now_dt, side="BUY")
    
    # Make 1h stale by 5 hours
    stale_open = datetime(2026, 11, 17, 7, 0, 0, tzinfo=timezone.utc)
    data["1h"] = _make_tf_candles("1h", stale_open, count=60, side="BUY")

    res = analyze(data, now_dt=now_dt)
    assert res["timeframes"]["1h"]["ready"] is False
    assert res["timeframes"]["1h"]["status"] == "STALE"
    assert res["signal"] == "HOLD"
    assert res["confidence"] == 0.0
    assert "Primary 1h direction is not confirmed" in res["reason"]


def test_43_mandatory_1h_fresh_allows_normal_evaluation():
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    data = _make_all_tf_data(now_dt, side="BUY")
    res = analyze(data, now_dt=now_dt)
    assert res["timeframes"]["1h"]["ready"] is True
    assert res["signal"] == "BUY"
    assert res["confidence"] > 0.0


# =====================================================================
# 44-50: Invariant Protections & Edge Cases
# =====================================================================

def test_44_indicator_readiness_under_51_candles_fails_closed():
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    exp_open, _ = _get_bounds("4h", now_dt)
    # Only 50 candles
    df = _make_tf_candles("4h", exp_open, count=50, side="BUY")
    res = analyze_timeframe(df, "4h", now_dt=now_dt)
    assert res["ready"] is False
    assert res["status"] == "UNREADY"


def test_45_indicator_nan_inf_fails_closed():
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    exp_open, _ = _get_bounds("4h", now_dt)
    
    # NaN in indicator
    df_nan = _make_tf_candles("4h", exp_open, count=60, corrupt_column="RSI", corrupt_value=float("nan"))
    assert analyze_timeframe(df_nan, "4h", now_dt=now_dt)["ready"] is False

    # Inf in indicator
    df_inf = _make_tf_candles("4h", exp_open, count=60, corrupt_column="EMA20", corrupt_value=float("inf"))
    assert analyze_timeframe(df_inf, "4h", now_dt=now_dt)["ready"] is False


def test_46_confirmation_quorum_invariant():
    """Less than MIN_DIRECTIONAL_CONFIRMATIONS (2) non-HOLD confirms results in HOLD."""
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    data = _make_all_tf_data(now_dt, side="BUY")
    # Make all medium/entry timeframes HOLD so only 1h is BUY (same=1 < 2)
    for tf in ["4h", "2h", "30m", "15m", "5m"]:
        exp_open, _ = _get_bounds(tf, now_dt)
        data[tf] = _make_tf_candles(tf, exp_open, count=60, side="HOLD")

    res = analyze(data, now_dt=now_dt)
    assert res["signal"] == "HOLD"
    assert "lacks enough lower/medium confirmation" in res["reason"]


def test_47_open_position_monitoring_unbroken(tmp_path):
    """Open position monitoring in PaperTradingEngine remains unbroken by HTF freshness logic."""
    from paper_trading.engine import PaperTradingEngine
    
    engine = PaperTradingEngine(
        initial_balance=10000.0,
        state_file=str(tmp_path / "paper_state.json"),
        journal_db=str(tmp_path / "journal.db"),
    )
    pos = engine.open_trade("BUY", 50000.0, 49000.0, 52000.0, 0.1)
    assert engine.has_open_position()
    assert float(engine.get_open_position()["remaining_position_size"]) == 0.1
    # Update market price
    engine.update_price(51000.0)
    assert engine.get_account_snapshot(51000.0)["unrealized_pnl"] > 0.0


def test_48_reconciliation_gaps_unbroken(tmp_path):
    """Offline gap reconciliation helper continues to operate without HTF interference."""
    from lifecycle.reconciler import reconcile_open_position
    from paper_trading.engine import PaperTradingEngine
    
    engine = PaperTradingEngine(
        initial_balance=10000.0,
        state_file=str(tmp_path / "paper_state.json"),
        journal_db=str(tmp_path / "journal.db"),
    )
    engine.open_trade("BUY", 50000.0, 49000.0, 52000.0, 0.1)
    res = reconcile_open_position(engine, symbol="BTCUSDT")
    assert "status" in res


def test_49_fundamental_observe_only_preserved():
    """Fundamental engine cannot alter technical signal even when HTFs are stale."""
    from fundamental.engine import apply_to_decision
    
    base_decision = {
        "signal": "HOLD",
        "confidence": 0.0,
        "reason": "Primary 1h direction is not confirmed (unready or stale: STALE).",
    }
    # Strong macro BUY signal
    macro_snap = {"signal": "BUY", "confidence": 99.0, "score": 85.0}
    final = apply_to_decision(base_decision, macro_snap, mode="OBSERVE")
    assert final["signal"] == "HOLD"
    assert final["confidence"] == 0.0
    assert final["fundamental_mode"] == "OBSERVE"
    assert final["fundamental_signal"] == "BUY"
    assert final["fundamental_confidence"] == 99.0
    assert final["reason"] == base_decision["reason"]


def test_50_deterministic_replay():
    """Repeated calls with identical timestamp and data yield identical freshness decisions."""
    now_dt = datetime(2026, 11, 17, 13, 0, 0, tzinfo=timezone.utc)
    data1 = _make_all_tf_data(now_dt, side="BUY")
    data2 = _make_all_tf_data(now_dt, side="BUY")

    res1 = calculate_strategy(data1, now_dt=now_dt)
    res2 = strategy_analyze(data2, now_dt=now_dt)

    assert res1["signal"] == res2["signal"]
    assert res1["buy_score"] == res2["buy_score"]
    assert res1["sell_score"] == res2["sell_score"]
    assert res1["confidence"] == res2["confidence"]
    assert res1["participation"] == res2["participation"]
    for tf in TIMEFRAMES:
        assert res1["timeframes"][tf]["ready"] == res2["timeframes"][tf]["ready"]
        assert res1["timeframes"][tf]["freshness_status"] == res2["timeframes"][tf]["freshness_status"]
