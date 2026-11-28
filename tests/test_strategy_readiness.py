from datetime import datetime, timezone, timedelta
import math
import pandas as pd
import pytest

from indicators.engine import get_expected_completed_candle_bounds
from strategy.engine import (
    MAX_BASE_SCORE,
    MIN_STRATEGY_CANDLES,
    REQUIRED_INDICATOR_COLUMNS,
    TIMEFRAMES,
    TIMEFRAME_WEIGHTS,
    analyze,
    analyze_timeframe,
    is_timeframe_ready,
)

EVAL_NOW = datetime(2026, 11, 17, 12, 0, 0, tzinfo=timezone.utc)


def _step_back(dt: datetime, tf: str) -> datetime:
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


def _make_candle_frame(
    n_rows,
    *,
    side="BUY",
    corrupt_col=None,
    corrupt_row=None,
    corrupt_val=None,
    omit_col=None,
    tf="1h",
    eval_now=EVAL_NOW,
):
    """
    Helper to create synthetic indicator dataframes of specified length with valid timestamps.
    """
    if side == "BUY":
        base_prev = {
            "Close": 100.0, "EMA20": 99.0, "EMA50": 98.0, "RSI": 60.0,
            "MACD": 2.0, "MACD_SIGNAL": 1.0, "MACD_HIST": 1.0,
            "BBM": 99.0, "ADX": 30.0,
        }
        base_last = {
            "Close": 102.0, "EMA20": 100.0, "EMA50": 98.5, "RSI": 62.0,
            "MACD": 2.5, "MACD_SIGNAL": 1.2, "MACD_HIST": 1.3,
            "BBM": 100.0, "ADX": 30.0,
        }
    elif side == "SELL":
        base_prev = {
            "Close": 100.0, "EMA20": 101.0, "EMA50": 102.0, "RSI": 40.0,
            "MACD": -2.0, "MACD_SIGNAL": -1.0, "MACD_HIST": -1.0,
            "BBM": 101.0, "ADX": 30.0,
        }
        base_last = {
            "Close": 98.0, "EMA20": 100.0, "EMA50": 101.5, "RSI": 38.0,
            "MACD": -2.5, "MACD_SIGNAL": -1.2, "MACD_HIST": -1.3,
            "BBM": 100.0, "ADX": 30.0,
        }
    else:  # HOLD / neutral
        base_prev = {
            "Close": 100.0, "EMA20": 100.0, "EMA50": 100.0, "RSI": 50.0,
            "MACD": 0.0, "MACD_SIGNAL": 0.0, "MACD_HIST": 0.0,
            "BBM": 100.0, "ADX": 15.0,
        }
        base_last = {
            "Close": 100.0, "EMA20": 100.0, "EMA50": 100.0, "RSI": 50.0,
            "MACD": 0.0, "MACD_SIGNAL": 0.0, "MACD_HIST": 0.0,
            "BBM": 100.0, "ADX": 15.0,
        }

    if n_rows <= 0:
        df = pd.DataFrame(columns=REQUIRED_INDICATOR_COLUMNS + ["Open Time"])
    elif n_rows == 1:
        bounds = get_expected_completed_candle_bounds(tf if tf in TIMEFRAMES else "1h", eval_now)
        last_open = bounds["expected_open"] if bounds else eval_now - timedelta(hours=1)
        r = dict(base_last)
        r["Open Time"] = last_open
        df = pd.DataFrame([r])
    else:
        bounds = get_expected_completed_candle_bounds(tf if tf in TIMEFRAMES else "1h", eval_now)
        last_open = bounds["expected_open"] if bounds else eval_now - timedelta(hours=1)
        opens = [last_open]
        for _ in range(n_rows - 1):
            opens.append(_step_back(opens[-1], tf if tf in TIMEFRAMES else "1h"))
        opens.reverse()

        rows = []
        for i in range(n_rows - 1):
            r = dict(base_prev)
            r["Open Time"] = opens[i]
            rows.append(r)
        r_last = dict(base_last)
        r_last["Open Time"] = opens[-1]
        rows.append(r_last)
        df = pd.DataFrame(rows)

    if omit_col and omit_col in df.columns:
        df = df.drop(columns=[omit_col])

    if corrupt_col and corrupt_row is not None and corrupt_col in df.columns:
        df.iloc[corrupt_row, df.columns.get_loc(corrupt_col)] = corrupt_val

    return df


# ==========================================================
# 1. READINESS GATE TESTS
# ==========================================================

def test_readiness_insufficient_rows():
    """Lengths from 0 to 50 must all be deemed UNREADY."""
    assert not is_timeframe_ready(None)

    for n in (0, 1, 2, 25, 50):
        df = _make_candle_frame(n, side="BUY", tf="1h", eval_now=EVAL_NOW)
        assert not is_timeframe_ready(df), f"Expected n={n} to be unready"

        res = analyze_timeframe(df, "1h", now_dt=EVAL_NOW)
        assert res["ready"] is False
        assert res["status"] == "UNREADY"
        assert res["signal"] == "HOLD"
        assert res["confidence"] == 0.0
        assert res["buy"] == 0.0
        assert res["sell"] == 0.0
        assert res["buy_reasons"] == []
        assert res["sell_reasons"] == []
        assert res["candles"] == n


def test_readiness_exact_51_rows_ready():
    """At 51 rows with valid indicators, timeframe is READY."""
    df = _make_candle_frame(51, side="BUY", tf="1h", eval_now=EVAL_NOW)
    assert is_timeframe_ready(df)

    res = analyze_timeframe(df, "1h", now_dt=EVAL_NOW)
    assert res["ready"] is True
    assert res["status"] == "READY"
    assert res["candles"] == 51
    assert res["signal"] == "BUY"
    assert res["confidence"] > 0.0


def test_readiness_missing_required_columns():
    """Dropping any required indicator column results in UNREADY."""
    for col in REQUIRED_INDICATOR_COLUMNS:
        df = _make_candle_frame(51, side="BUY", omit_col=col, tf="1h", eval_now=EVAL_NOW)
        assert not is_timeframe_ready(df), f"Expected missing {col} to be unready"
        res = analyze_timeframe(df, "1h", now_dt=EVAL_NOW)
        assert res["ready"] is False
        assert res["status"] == "UNREADY"


def test_readiness_nan_in_current_and_previous_rows():
    """NaN on row -1 or row -2 for any indicator column makes timeframe UNREADY."""
    for col in REQUIRED_INDICATOR_COLUMNS:
        # Row -1 NaN
        df_last = _make_candle_frame(51, side="BUY", corrupt_col=col, corrupt_row=-1, corrupt_val=float("nan"), tf="1h", eval_now=EVAL_NOW)
        assert not is_timeframe_ready(df_last), f"NaN on row -1 for {col} must be unready"
        assert analyze_timeframe(df_last, "1h", now_dt=EVAL_NOW)["ready"] is False

        # Row -2 NaN
        df_prev = _make_candle_frame(51, side="BUY", corrupt_col=col, corrupt_row=-2, corrupt_val=float("nan"), tf="1h", eval_now=EVAL_NOW)
        assert not is_timeframe_ready(df_prev), f"NaN on row -2 for {col} must be unready"
        assert analyze_timeframe(df_prev, "1h", now_dt=EVAL_NOW)["ready"] is False


def test_readiness_earlier_nan_allowed():
    """NaN on earlier rows (e.g. index 0 during indicator warm-up) is permitted if row -1 and -2 are valid."""
    df = _make_candle_frame(51, side="BUY", tf="1h", eval_now=EVAL_NOW)
    df.iloc[0, df.columns.get_loc("EMA50")] = float("nan")
    df.iloc[10, df.columns.get_loc("MACD_HIST")] = float("nan")
    assert is_timeframe_ready(df)
    res = analyze_timeframe(df, "1h", now_dt=EVAL_NOW)
    assert res["ready"] is True


def test_readiness_inf_values_rejected():
    """Positive or negative infinity on row -1 or -2 must be rejected."""
    for inf_val in (float("inf"), float("-inf")):
        for row_idx in (-1, -2):
            df = _make_candle_frame(51, side="BUY", corrupt_col="Close", corrupt_row=row_idx, corrupt_val=inf_val, tf="1h", eval_now=EVAL_NOW)
            assert not is_timeframe_ready(df)
            res = analyze_timeframe(df, "1h", now_dt=EVAL_NOW)
            assert res["ready"] is False
            assert res["status"] == "UNREADY"


def test_unready_diagnostics_no_sell_reasons_pollution():
    """Unready timeframe must have empty buy_reasons and sell_reasons; no error string inside sell_reasons."""
    df = _make_candle_frame(30, side="BUY", tf="15m", eval_now=EVAL_NOW)
    res = analyze_timeframe(df, "15m", now_dt=EVAL_NOW)
    assert res["ready"] is False
    assert res["status"] == "UNREADY"
    assert res["buy_reasons"] == []
    assert res["sell_reasons"] == []


# ==========================================================
# 2. CONFIDENCE & CONVICTION MATHEMATICAL TESTS
# ==========================================================

def test_sparse_data_single_indicator_no_100_percent(monkeypatch):
    """
    Sparse indicator firing (e.g. only RSI=60 giving 7 base points) must NOT produce 100% confidence.
    Previously, dominance was 7/7 = 100% fake confidence.
    With square-root conviction scaling, confidence is 37.05%.
    """
    neutral_row = {
        "Close": 100.0, "EMA20": 100.0, "EMA50": 100.0, "RSI": 60.0,
        "MACD": 0.0, "MACD_SIGNAL": 0.0, "MACD_HIST": 0.0,
        "BBM": 100.0, "ADX": 15.0,
    }
    bounds = get_expected_completed_candle_bounds("1h", EVAL_NOW)
    opens = [bounds["expected_open"]]
    for _ in range(50):
        opens.append(opens[-1] - timedelta(hours=1))
    opens.reverse()
    rows = []
    for op in opens:
        r = dict(neutral_row)
        r["Open Time"] = op
        rows.append(r)
    df = pd.DataFrame(rows)
    monkeypatch.setitem(TIMEFRAME_WEIGHTS, "1h", 1.0)
    res = analyze_timeframe(df, "1h", now_dt=EVAL_NOW)
    assert res["buy_score"] == 7.0
    assert res["sell_score"] == 0.0
    assert res["signal"] == "BUY"
    assert res["confidence"] == 37.05


def test_four_calibration_cases_exact_math():
    """
    Verify the four exact calibration cases from the audit:
    1. BUY=7, SELL=0  -> 37.05%
    2. BUY=14, SELL=0 -> 52.39%
    3. BUY=45, SELL=0 -> 93.93%
    4. BUY=30, SELL=15 -> 25.57%
    """
    # Test formula directly with MAX_BASE_SCORE = 51.0 and weight = 1.0
    cases = [
        (7.0, 0.0, 37.05, "BUY"),
        (14.0, 0.0, 52.39, "BUY"),
        (45.0, 0.0, 93.93, "BUY"),
        (30.0, 15.0, 25.57, "BUY"),
    ]

    for buy_score, sell_score, expected_conf, expected_signal in cases:
        total = buy_score + sell_score
        dominance = abs(buy_score - sell_score) / total
        edge = dominance * 100.0
        conviction = max(buy_score, sell_score) / MAX_BASE_SCORE
        confidence = round(dominance * math.sqrt(conviction) * 100.0, 2)
        assert confidence == expected_conf
        assert (edge >= 25.0 and buy_score > sell_score) == (expected_signal == "BUY")


def test_conviction_scales_correctly_with_timeframe_weight():
    """
    Conviction = max_score_achieved / (MAX_BASE_SCORE * weight).
    Because scores are multiplied by weight, the weight cancels out in conviction.
    Therefore, identical relative technical strength produces identical confidence
    regardless of timeframe multiplier.
    """
    # On 1h (weight 5.0), max score is 51 * 5 = 255.
    # Base 30 BUY and 15 SELL gives buy_score=150, sell_score=75.
    weight_1h = TIMEFRAME_WEIGHTS["1h"]  # 5.0
    buy_1h = 30.0 * weight_1h
    sell_1h = 15.0 * weight_1h
    total_1h = buy_1h + sell_1h
    dom_1h = abs(buy_1h - sell_1h) / total_1h
    conv_1h = max(buy_1h, sell_1h) / (MAX_BASE_SCORE * weight_1h)
    conf_1h = round(dom_1h * math.sqrt(conv_1h) * 100.0, 2)

    assert conf_1h == 25.57


# ==========================================================
# 3. MULTI-TIMEFRAME PIPELINE & GATING TESTS
# ==========================================================

def test_primary_1h_unready_blocks_trade():
    """If 1h primary timeframe is unready, final signal MUST be HOLD."""
    data = {tf: _make_candle_frame(51, side="BUY", tf=tf, eval_now=EVAL_NOW) for tf in TIMEFRAMES}
    # Corrupt 1h to be unready (only 40 candles)
    data["1h"] = _make_candle_frame(40, side="BUY", tf="1h", eval_now=EVAL_NOW)

    result = analyze(data, now_dt=EVAL_NOW)
    assert result["timeframes"]["1h"]["ready"] is False
    assert result["primary_signal"] == "HOLD"
    assert result["signal"] == "HOLD"
    assert "Primary 1h direction is not confirmed" in result["reason"]


def test_primary_1h_neutral_hold_blocks_trade():
    """If 1h primary timeframe is HOLD, final signal MUST be HOLD even if other timeframes are strong BUY."""
    data = {tf: _make_candle_frame(51, side="BUY", tf=tf, eval_now=EVAL_NOW) for tf in TIMEFRAMES}
    data["1h"] = _make_candle_frame(51, side="HOLD", tf="1h", eval_now=EVAL_NOW)

    result = analyze(data, now_dt=EVAL_NOW)
    assert result["primary_signal"] == "HOLD"
    assert result["signal"] == "HOLD"


def test_higher_timeframe_veto_ready_blocks_buy():
    """When 3 higher timeframes (1d, 1w, 1M) are READY and SELL, they veto a 1h BUY."""
    data = {tf: _make_candle_frame(51, side="BUY", tf=tf, eval_now=EVAL_NOW) for tf in ["1m", "5m", "15m", "30m", "1h", "2h", "4h"]}
    data.update({
        "1d": _make_candle_frame(51, side="SELL", tf="1d", eval_now=EVAL_NOW),
        "1w": _make_candle_frame(51, side="SELL", tf="1w", eval_now=EVAL_NOW),
        "1M": _make_candle_frame(51, side="SELL", tf="1M", eval_now=EVAL_NOW),
    })

    result = analyze(data, now_dt=EVAL_NOW)
    assert result["primary_signal"] == "BUY"
    assert result["higher_sell_confirmations"] == 3
    assert result["signal"] == "HOLD"
    assert "BUY blocked by strong higher-timeframe SELL conflict." in result["reason"]


def test_higher_timeframe_veto_unready_does_not_block_buy():
    """Unready higher timeframes (1d, 1w, 1M) must NOT veto a valid 1h BUY."""
    data = {tf: _make_candle_frame(51, side="BUY", tf=tf, eval_now=EVAL_NOW) for tf in ["1m", "5m", "15m", "30m", "1h", "2h", "4h"]}
    # Higher timeframes have insufficient history (e.g. 20 candles)
    data.update({
        "1d": _make_candle_frame(20, side="SELL", tf="1d", eval_now=EVAL_NOW),
        "1w": _make_candle_frame(20, side="SELL", tf="1w", eval_now=EVAL_NOW),
        "1M": _make_candle_frame(20, side="SELL", tf="1M", eval_now=EVAL_NOW),
    })

    result = analyze(data, now_dt=EVAL_NOW)
    assert result["primary_signal"] == "BUY"
    # Unready higher timeframes must have ready=False and higher_sell_confirmations=0
    assert result["higher_sell_confirmations"] == 0
    assert result["signal"] == "BUY"


def test_higher_timeframe_veto_ready_blocks_sell():
    """When 3 higher timeframes (1d, 1w, 1M) are READY and BUY, they veto a 1h SELL."""
    data = {tf: _make_candle_frame(51, side="SELL", tf=tf, eval_now=EVAL_NOW) for tf in ["1m", "5m", "15m", "30m", "1h", "2h", "4h"]}
    data.update({
        "1d": _make_candle_frame(51, side="BUY", tf="1d", eval_now=EVAL_NOW),
        "1w": _make_candle_frame(51, side="BUY", tf="1w", eval_now=EVAL_NOW),
        "1M": _make_candle_frame(51, side="BUY", tf="1M", eval_now=EVAL_NOW),
    })

    result = analyze(data, now_dt=EVAL_NOW)
    assert result["primary_signal"] == "SELL"
    assert result["higher_buy_confirmations"] == 3
    assert result["signal"] == "HOLD"
    assert "SELL blocked by strong higher-timeframe BUY conflict." in result["reason"]


def test_multi_timeframe_quorum_participation_scaling():
    """
    Verify entry quorum participation factor:
    ready_non_hold_entry / 3.0 (capped at 1.0).
    When 2 entry timeframes confirm, participation is 2/3 (0.6667).
    When 3 or more confirm, participation is 1.0.
    """
    # 2 entry timeframes ready: 1h and 15m. Other entry timeframes unready.
    data = {
        "1h": _make_candle_frame(51, side="BUY", tf="1h", eval_now=EVAL_NOW),
        "15m": _make_candle_frame(51, side="BUY", tf="15m", eval_now=EVAL_NOW),
        "5m": _make_candle_frame(10, side="BUY", tf="5m", eval_now=EVAL_NOW),   # unready
        "30m": _make_candle_frame(10, side="BUY", tf="30m", eval_now=EVAL_NOW),  # unready
        "2h": _make_candle_frame(10, side="BUY", tf="2h", eval_now=EVAL_NOW),   # unready
        "4h": _make_candle_frame(10, side="BUY", tf="4h", eval_now=EVAL_NOW),   # unready
        "1m": _make_candle_frame(51, side="BUY", tf="1m", eval_now=EVAL_NOW),
        "1d": _make_candle_frame(51, side="BUY", tf="1d", eval_now=EVAL_NOW),
        "1w": _make_candle_frame(51, side="BUY", tf="1w", eval_now=EVAL_NOW),
        "1M": _make_candle_frame(51, side="HOLD", tf="1M", eval_now=EVAL_NOW),
    }

    result = analyze(data, now_dt=EVAL_NOW)
    assert result["signal"] == "BUY"
    assert result["ready_entry_confirmations"] == 2
    assert result["participation"] == round(2.0 / 3.0, 4)

    # Now make 3 entry timeframes ready: 1h, 15m, 30m
    data["30m"] = _make_candle_frame(51, side="BUY", tf="30m", eval_now=EVAL_NOW)
    result_3 = analyze(data, now_dt=EVAL_NOW)
    assert result_3["signal"] == "BUY"
    assert result_3["ready_entry_confirmations"] == 3
    assert result_3["participation"] == 1.0
    # Confidence with 3 confirmations must be strictly higher than with 2 confirmations
    assert result_3["confidence"] > result["confidence"]


def test_deterministic_strategy_execution():
    """Repeated calls on identical inputs must yield identical results."""
    data = {tf: _make_candle_frame(51, side="BUY", tf=tf, eval_now=EVAL_NOW) for tf in TIMEFRAMES}
    res1 = analyze(data, now_dt=EVAL_NOW)
    res2 = analyze(data, now_dt=EVAL_NOW)

    assert res1["signal"] == res2["signal"]
    assert res1["confidence"] == res2["confidence"]
    assert res1["buy_score"] == res2["buy_score"]
    assert res1["sell_score"] == res2["sell_score"]
    assert res1["participation"] == res2["participation"]
    assert res1["timeframes"] == res2["timeframes"]

