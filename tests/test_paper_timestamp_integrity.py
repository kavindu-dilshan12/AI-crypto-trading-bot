"""Tests for Phase 3 Fix 3A2.1: Timestamp Integrity Hardening.

Verifies:
1. Numeric epoch-ms candle replay is skipped.
2. Numeric epoch-ms identity survives JSON reload.
3. Cross-format replay: numeric ms versus ISO UTC.
4. Cross-format replay: pd.Timestamp versus ISO UTC.
5. Explicit malformed timestamp is rejected without mutation.
6. Explicit NaN/Infinity timestamp is rejected without an exception.
7. Invalid Close Time with valid Open Time cannot bypass safety.
8. Timestamp-less legacy synthetic candle remains compatible.
9. Out-of-order candle cannot mutate balance or stop.
10. Valid live tick after a completed candle still triggers an active stop.
"""

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import pandas as pd
import pytest

from paper_trading.engine import PaperTradingEngine


def _make_engine(tmp_path: Path, balance: float = 10000.0) -> PaperTradingEngine:
    state_file = tmp_path / "paper_state.json"
    return PaperTradingEngine(initial_balance=balance, state_file=str(state_file))


# 1. Numeric epoch-ms candle replay is skipped
def test_numeric_epoch_ms_candle_replay_is_skipped(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0, break_even_enabled=True, break_even_trigger_r=1.0)
    c_ms = {"Open": 100.0, "High": 106.0, "Low": 100.0, "Close": 105.0, "Close Time": 1772366400000}
    r1 = engine.process_candle(c_ms)
    assert r1["status"] == "OPEN"
    assert engine.open_position["stop_loss"] == 100.0
    bal1 = engine.balance

    # Replay with identical numeric ms
    r2 = engine.process_candle(c_ms)
    assert r2["status"] == "OPEN"
    assert r2["reason"] == "DUPLICATE_CANDLE_SKIPPED"
    assert r2["events"] == []
    assert engine.balance == bal1
    assert len(engine.trade_history) == 0


# 2. Numeric epoch-ms identity survives JSON reload
def test_numeric_epoch_ms_identity_survives_json_reload(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0)
    c_ms = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0, "Close Time": 1772366400000}
    engine.process_candle(c_ms)

    # Reload from disk
    engine2 = PaperTradingEngine(state_file=engine.state_file)
    assert engine2.open_position["last_processed_candle_time"] == "2026-03-01T12:00:00+00:00"

    # Replay on reloaded engine
    r_rep = engine2.process_candle(c_ms)
    assert r_rep["status"] == "OPEN"
    assert r_rep["reason"] == "DUPLICATE_CANDLE_SKIPPED"
    assert r_rep["events"] == []


# 3. Cross-format replay: numeric ms versus ISO UTC
def test_cross_format_replay_numeric_ms_vs_iso_utc(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0)
    # First call with numeric ms
    c1 = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0, "Close Time": 1772366400000}
    engine.process_candle(c1)

    # Replay with ISO Z
    c2 = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0, "Close Time": "2026-03-01T12:00:00Z"}
    r2 = engine.process_candle(c2)
    assert r2["reason"] == "DUPLICATE_CANDLE_SKIPPED"

    # Replay with ISO +00:00
    c3 = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0, "Close Time": "2026-03-01T12:00:00+00:00"}
    r3 = engine.process_candle(c3)
    assert r3["reason"] == "DUPLICATE_CANDLE_SKIPPED"


# 4. Cross-format replay: pd.Timestamp versus ISO UTC
def test_cross_format_replay_pd_timestamp_vs_iso_utc(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0)
    # First call with pd.Timestamp
    c1 = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0, "Close Time": pd.Timestamp("2026-03-01 12:00:00", tz="UTC")}
    engine.process_candle(c1)

    # Replay with ISO Z
    c2 = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0, "Close Time": "2026-03-01T12:00:00Z"}
    r2 = engine.process_candle(c2)
    assert r2["reason"] == "DUPLICATE_CANDLE_SKIPPED"


# 5. Explicit malformed timestamp is rejected without mutation
def test_explicit_malformed_timestamp_rejected_without_mutation(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0, break_even_enabled=True, break_even_trigger_r=1.0)
    init_bal = engine.balance

    # Candle has high=106.0 (would trigger BE if processed), but malformed Close Time
    c_mal = {"Open": 100.0, "High": 106.0, "Low": 100.0, "Close": 105.0, "Close Time": "not-a-valid-date"}
    res = engine.process_candle(c_mal)
    assert res["status"] == "ERROR"
    assert "Invalid candle Close Time timestamp" in res["reason"]
    assert res["events"] == []

    # Verify zero mutations
    assert engine.open_position["stop_loss"] == 95.0
    assert engine.open_position["break_even_activated"] is False
    assert engine.balance == init_bal
    assert len(engine.trade_history) == 0


# 6. Explicit NaN/Infinity timestamp is rejected without an exception
def test_explicit_nan_inf_timestamp_rejected_without_exception(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0)

    # Test NaN
    c_nan = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0, "Close Time": float("nan")}
    r_nan = engine.process_candle(c_nan)
    assert r_nan["status"] == "ERROR"
    assert "Invalid candle Close Time timestamp" in r_nan["reason"]

    # Test Inf
    c_inf = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0, "Close Time": float("inf")}
    r_inf = engine.process_candle(c_inf)
    assert r_inf["status"] == "ERROR"
    assert "Invalid candle Close Time timestamp" in r_inf["reason"]

    # Test -Inf
    c_ninf = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0, "Close Time": float("-inf")}
    r_ninf = engine.process_candle(c_ninf)
    assert r_ninf["status"] == "ERROR"
    assert "Invalid candle Close Time timestamp" in r_ninf["reason"]

    assert engine.open_position["stop_loss"] == 95.0


# 7. Invalid Close Time with valid Open Time cannot bypass safety
def test_invalid_close_time_with_valid_open_time_cannot_bypass_safety(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0, break_even_enabled=True, break_even_trigger_r=1.0)

    # Close Time is explicitly present but None/invalid; Open Time is valid
    c_mixed = {"Open": 100.0, "High": 106.0, "Low": 100.0, "Close": 105.0, "Close Time": None, "Open Time": "2026-03-01T11:00:00Z"}
    res = engine.process_candle(c_mixed)
    assert res["status"] == "ERROR"
    assert "Invalid candle Close Time timestamp" in res["reason"]
    assert engine.open_position["stop_loss"] == 95.0


# 8. Timestamp-less legacy synthetic candle remains compatible
def test_timestamp_less_legacy_synthetic_candle_remains_compatible(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0)
    c_pure = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0}
    res = engine.process_candle(c_pure)
    assert res["status"] == "OPEN"
    assert res["reason"] == "RECONCILED_CANDLE"
    assert engine.open_position["last_processed_candle_time"] is None


# 9. Out-of-order candle cannot mutate balance or stop
def test_out_of_order_candle_cannot_mutate_balance_or_stop(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0, partial_tp_enabled=True, partial_tp_r=1.0)
    # Process candle at 13:00:00, taking partial TP
    c1 = {"Open": 100.0, "High": 106.0, "Low": 100.0, "Close": 105.0, "Close Time": "2026-03-01T13:00:00Z"}
    engine.process_candle(c1)
    bal_after = engine.balance
    size_after = engine.open_position["remaining_position_size"]

    # Out-of-order candle at 12:00:00 touches initial stop 95.0
    c_old = {"Open": 100.0, "High": 101.0, "Low": 94.0, "Close": 99.0, "Close Time": "2026-03-01T12:00:00Z"}
    r_old = engine.process_candle(c_old)
    assert r_old["status"] == "OPEN"
    assert r_old["reason"] == "OUT_OF_ORDER_CANDLE_SKIPPED"
    assert r_old["events"] == []
    assert engine.balance == bal_after
    assert engine.open_position["remaining_position_size"] == size_after


# 10. Valid live tick after a completed candle still triggers an active stop
def test_valid_live_tick_after_completed_candle_triggers_active_stop(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0, break_even_enabled=True, break_even_trigger_r=1.0)
    # Candle at 12:00:00 moves BE stop to 100.0
    engine.process_candle({"Open": 100.0, "High": 106.0, "Low": 100.0, "Close": 105.0, "Close Time": "2026-03-01T12:00:00Z"})

    # Live tick after candle close at 99.8
    r_tick = engine.update_price(99.8, event_time="2026-03-01T12:00:02Z")
    assert r_tick["status"] == "CLOSED"
    assert r_tick["reason"] == "STOP_LOSS"
    assert engine.trade_history[-1]["exit_price"] == 99.8

