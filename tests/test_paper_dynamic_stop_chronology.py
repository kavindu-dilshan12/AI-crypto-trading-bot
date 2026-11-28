"""Tests for Phase 3 Fix 3A2: Dynamic Stop Chronology (Policy A) & Replay Safety.

Verifies:
1. BUY continuation candle remains OPEN after BE activation.
2. SELL continuation candle remains OPEN after BE activation.
3. BUY trailing-stop continuation remains OPEN.
4. SELL trailing-stop continuation remains OPEN.
5. Identical candle replay after BE tightening.
6. Identical candle replay after trailing tightening.
7. Identical candle replay after partial TP.
8. Out-of-order historical candle rejected or skipped without mutation.
9. Same UTC candle timestamp represented as Z, +00:00, Timestamp, or epoch ms.
10. BUY next-candle adverse gap through tightened stop.
11. SELL next-candle adverse gap through tightened stop.
12. Pre-existing stop gap protection preserved.
13. Original SL and TP ambiguity remains stop-first.
14. Partial TP and full TP in the same candle.
15. Partial TP without full TP leaves runner OPEN.
16. Live tick after candle close can trigger tightened stop.
17. State reload preserves processed-candle identity.
18. Legacy schema-v5 position loads correctly.
19. Invalid and non-finite OHLC data remain rejected.
20. Balance, equity, P&L, and event consistency.
21. Deterministic repeated execution.
22. Timestamp-less production-path safety.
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


# 1. BUY continuation candle remains OPEN after BE activation
def test_buy_continuation_candle_remains_open_after_be_activation(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade(
        "BUY", 100.0, 95.0, 120.0, 1.0,
        break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0,
        trailing_stop_enabled=False, partial_tp_enabled=False
    )
    # Candle K: Low=100.0 touches entry, High=106.0 reaches 1.2R (moves BE to 100.0), Close=105.0
    candle_k = {"Open": 100.0, "High": 106.0, "Low": 100.0, "Close": 105.0, "Close Time": "2026-03-01T12:00:00Z"}
    res = engine.process_candle(candle_k)
    assert res["status"] == "OPEN"
    assert res["reason"] == "RECONCILED_CANDLE"
    assert engine.has_open_position()
    assert engine.open_position["stop_loss"] == 100.0
    assert engine.open_position["break_even_activated"] is True
    assert any(e["type"] == "BREAK_EVEN" for e in res.get("events", []))


# 2. SELL continuation candle remains OPEN after BE activation
def test_sell_continuation_candle_remains_open_after_be_activation(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade(
        "SELL", 100.0, 105.0, 80.0, 1.0,
        break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0,
        trailing_stop_enabled=False, partial_tp_enabled=False
    )
    # Candle K: High=100.0 touches entry, Low=94.0 reaches 1.2R (moves BE to 100.0), Close=95.0
    candle_k = {"Open": 100.0, "High": 100.0, "Low": 94.0, "Close": 95.0, "Close Time": "2026-03-01T12:00:00Z"}
    res = engine.process_candle(candle_k)
    assert res["status"] == "OPEN"
    assert res["reason"] == "RECONCILED_CANDLE"
    assert engine.has_open_position()
    assert engine.open_position["stop_loss"] == 100.0
    assert engine.open_position["break_even_activated"] is True
    assert any(e["type"] == "BREAK_EVEN" for e in res.get("events", []))


# 3. BUY trailing-stop continuation remains OPEN
def test_buy_trailing_stop_continuation_remains_open(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade(
        "BUY", 100.0, 95.0, 120.0, 1.0,
        break_even_enabled=False, trailing_stop_enabled=True,
        trailing_trigger_r=1.5, trailing_distance_r=0.75, partial_tp_enabled=False
    )
    # Risk=5.0. High=108.0 (1.6R >= 1.5R). Candidate = 108.0 - 3.75 = 104.25.
    # Low=100.0 <= 104.25 would have closed under old code. Under Policy A: remains OPEN!
    candle_k = {"Open": 100.0, "High": 108.0, "Low": 100.0, "Close": 107.0, "Close Time": "2026-03-01T12:00:00Z"}
    res = engine.process_candle(candle_k)
    assert res["status"] == "OPEN"
    assert engine.has_open_position()
    assert engine.open_position["stop_loss"] == 104.25
    assert engine.open_position["trailing_activated"] is True


# 4. SELL trailing-stop continuation remains OPEN
def test_sell_trailing_stop_continuation_remains_open(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade(
        "SELL", 100.0, 105.0, 80.0, 1.0,
        break_even_enabled=False, trailing_stop_enabled=True,
        trailing_trigger_r=1.5, trailing_distance_r=0.75, partial_tp_enabled=False
    )
    # Risk=5.0. Low=92.0 (1.6R >= 1.5R). Candidate = 92.0 + 3.75 = 95.75.
    # High=100.0 >= 95.75 would have closed under old code. Under Policy A: remains OPEN!
    candle_k = {"Open": 100.0, "High": 100.0, "Low": 92.0, "Close": 93.0, "Close Time": "2026-03-01T12:00:00Z"}
    res = engine.process_candle(candle_k)
    assert res["status"] == "OPEN"
    assert engine.has_open_position()
    assert engine.open_position["stop_loss"] == 95.75
    assert engine.open_position["trailing_activated"] is True


# 5. Identical candle replay after BE tightening
def test_identical_candle_replay_after_be_tightening(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade(
        "BUY", 100.0, 95.0, 120.0, 1.0,
        break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0,
        trailing_stop_enabled=False, partial_tp_enabled=False
    )
    candle_k = {"Open": 100.0, "High": 106.0, "Low": 100.0, "Close": 105.0, "Close Time": "2026-03-01T12:00:00Z"}
    res1 = engine.process_candle(candle_k)
    assert res1["status"] == "OPEN"
    assert engine.open_position["stop_loss"] == 100.0
    bal_after_call1 = engine.balance

    # Replay identical candle
    res2 = engine.process_candle(candle_k)
    assert res2["status"] == "OPEN"
    assert res2["reason"] == "DUPLICATE_CANDLE_SKIPPED"
    assert res2["events"] == []
    assert engine.has_open_position()
    assert engine.open_position["stop_loss"] == 100.0
    assert engine.balance == bal_after_call1
    assert len(engine.trade_history) == 0


# 6. Identical candle replay after trailing tightening
def test_identical_candle_replay_after_trailing_tightening(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade(
        "BUY", 100.0, 95.0, 120.0, 1.0,
        break_even_enabled=False, trailing_stop_enabled=True,
        trailing_trigger_r=1.5, trailing_distance_r=0.75, partial_tp_enabled=False
    )
    candle_k = {"Open": 100.0, "High": 108.0, "Low": 100.0, "Close": 107.0, "Close Time": "2026-03-01T12:00:00Z"}
    res1 = engine.process_candle(candle_k)
    assert res1["status"] == "OPEN"
    assert engine.open_position["stop_loss"] == 104.25

    res2 = engine.process_candle(candle_k)
    assert res2["status"] == "OPEN"
    assert res2["reason"] == "DUPLICATE_CANDLE_SKIPPED"
    assert res2["events"] == []
    assert engine.has_open_position()
    assert engine.open_position["stop_loss"] == 104.25


# 7. Identical candle replay after partial TP
def test_identical_candle_replay_after_partial_tp(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade(
        "BUY", 100.0, 95.0, 120.0, 1.0,
        partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5,
        break_even_enabled=False, trailing_stop_enabled=False
    )
    candle_k = {"Open": 100.0, "High": 106.0, "Low": 100.0, "Close": 105.0, "Close Time": "2026-03-01T12:00:00Z"}
    res1 = engine.process_candle(candle_k)
    assert res1["status"] == "OPEN"
    assert engine.open_position["remaining_position_size"] == 0.5
    assert engine.balance == 10002.5

    # Replay
    res2 = engine.process_candle(candle_k)
    assert res2["status"] == "OPEN"
    assert res2["reason"] == "DUPLICATE_CANDLE_SKIPPED"
    assert res2["events"] == []
    assert engine.open_position["remaining_position_size"] == 0.5
    assert engine.balance == 10002.5


# 8. Out-of-order historical candle rejected or skipped without mutation
def test_out_of_order_historical_candle_skipped_without_mutation(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0)
    candle_newer = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0, "Close Time": "2026-03-01T13:00:00Z"}
    engine.process_candle(candle_newer)

    # Older candle arrives late, touching initial SL 95.0
    candle_older = {"Open": 100.0, "High": 101.0, "Low": 94.0, "Close": 99.0, "Close Time": "2026-03-01T12:00:00Z"}
    res = engine.process_candle(candle_older)
    assert res["status"] == "OPEN"
    assert res["reason"] == "OUT_OF_ORDER_CANDLE_SKIPPED"
    assert res["events"] == []
    assert engine.has_open_position()
    assert len(engine.trade_history) == 0


# 9. Same UTC candle timestamp represented as Z, +00:00, Timestamp, or epoch ms
def test_same_utc_candle_timestamp_represented_differently(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0)

    # Process with Z string
    c1 = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0, "Close Time": "2026-03-01T12:00:00Z"}
    engine.process_candle(c1)

    # Replay with +00:00 string
    c2 = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0, "Close Time": "2026-03-01T12:00:00+00:00"}
    r2 = engine.process_candle(c2)
    assert r2["reason"] == "DUPLICATE_CANDLE_SKIPPED"

    # Replay with pd.Timestamp
    c3 = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0, "Close Time": pd.Timestamp("2026-03-01 12:00:00", tz="UTC")}
    r3 = engine.process_candle(c3)
    assert r3["reason"] == "DUPLICATE_CANDLE_SKIPPED"

    # Replay with epoch ms
    ms = int(pd.Timestamp("2026-03-01 12:00:00", tz="UTC").timestamp() * 1000)
    c4 = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0, "Close Time": ms}
    r4 = engine.process_candle(c4)
    assert r4["reason"] == "DUPLICATE_CANDLE_SKIPPED"


# 10. BUY next-candle adverse gap through tightened stop
def test_buy_next_candle_adverse_gap_through_tightened_stop(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade(
        "BUY", 100.0, 95.0, 120.0, 1.0,
        break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0,
        trailing_stop_enabled=False, partial_tp_enabled=False
    )
    # Candle K: triggers BE stop at 100.0
    c_k = {"Open": 100.0, "High": 106.0, "Low": 100.0, "Close": 105.0, "Close Time": "2026-03-01T12:00:00Z"}
    engine.process_candle(c_k)

    # Candle K+1: Opens at 99.0 (gapping below active stop 100.0)
    c_k1 = {"Open": 99.0, "High": 99.5, "Low": 98.0, "Close": 98.5, "Close Time": "2026-03-01T13:00:00Z"}
    res = engine.process_candle(c_k1)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "RECONCILED_STOP_LOSS"
    trade = engine.trade_history[-1]
    assert trade["exit_price"] == 99.0
    assert trade["realized_pnl"] == -1.0
    assert engine.balance == 9999.0


# 11. SELL next-candle adverse gap through tightened stop
def test_sell_next_candle_adverse_gap_through_tightened_stop(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade(
        "SELL", 100.0, 105.0, 80.0, 1.0,
        break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0,
        trailing_stop_enabled=False, partial_tp_enabled=False
    )
    # Candle K: triggers BE stop at 100.0
    c_k = {"Open": 100.0, "High": 100.0, "Low": 94.0, "Close": 95.0, "Close Time": "2026-03-01T12:00:00Z"}
    engine.process_candle(c_k)

    # Candle K+1: Opens at 101.0 (gapping above active stop 100.0)
    c_k1 = {"Open": 101.0, "High": 102.0, "Low": 100.5, "Close": 101.5, "Close Time": "2026-03-01T13:00:00Z"}
    res = engine.process_candle(c_k1)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "RECONCILED_STOP_LOSS"
    trade = engine.trade_history[-1]
    assert trade["exit_price"] == 101.0
    assert trade["realized_pnl"] == -1.0
    assert engine.balance == 9999.0


# 12. Pre-existing stop gap protection preserved
def test_pre_existing_stop_gap_protection_preserved(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0)
    # Opens through initial stop 95.0
    candle = {"Open": 93.0, "High": 94.0, "Low": 92.0, "Close": 92.5, "Close Time": "2026-03-01T12:00:00Z"}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    assert engine.trade_history[-1]["exit_price"] == 93.0


# 13. Original SL and TP ambiguity remains stop-first
def test_original_sl_and_tp_ambiguity_remains_stop_first(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, break_even_enabled=False, trailing_stop_enabled=False, partial_tp_enabled=False)
    # Both initial SL (94.0 <= 95.0) and TP (112.0 >= 110.0) touched
    candle = {"Open": 100.0, "High": 112.0, "Low": 94.0, "Close": 105.0, "Close Time": "2026-03-01T12:00:00Z"}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "RECONCILED_STOP_AMBIGUOUS"
    assert engine.trade_history[-1]["exit_price"] == 95.0


# 14. Partial TP and full TP in the same candle
def test_partial_tp_and_full_tp_in_the_same_candle(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade(
        "BUY", 100.0, 95.0, 110.0, 1.0,
        partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5,
        break_even_enabled=True, break_even_trigger_r=1.0, trailing_stop_enabled=False
    )
    # Candle hits partial TP at 105 (+1.0R) and full TP at 110 (+2.0R)
    candle = {"Open": 100.0, "High": 111.0, "Low": 100.0, "Close": 110.5, "Close Time": "2026-03-01T12:00:00Z"}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "RECONCILED_TAKE_PROFIT"
    trade = engine.trade_history[-1]
    assert trade["partial_realized_pnl"] == 2.5
    assert trade["final_leg_pnl"] == 5.0
    assert trade["realized_pnl"] == 7.5
    assert engine.balance == 10007.5


# 15. Partial TP without full TP leaves runner OPEN
def test_partial_tp_without_full_tp_leaves_runner_open(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade(
        "BUY", 100.0, 95.0, 110.0, 1.0,
        partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5,
        break_even_enabled=True, break_even_trigger_r=1.0, trailing_stop_enabled=False
    )
    candle = {"Open": 100.0, "High": 108.0, "Low": 100.0, "Close": 107.0, "Close Time": "2026-03-01T12:00:00Z"}
    res = engine.process_candle(candle)
    assert res["status"] == "OPEN"
    assert engine.open_position["remaining_position_size"] == 0.5
    assert engine.balance == 10002.5


# 16. Live tick after candle close can trigger tightened stop
def test_live_tick_after_candle_close_can_trigger_tightened_stop(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade(
        "BUY", 100.0, 95.0, 120.0, 1.0,
        break_even_enabled=True, break_even_trigger_r=1.0, trailing_stop_enabled=False, partial_tp_enabled=False
    )
    # Candle K closes, moves BE stop to 100.0
    engine.process_candle({"Open": 100.0, "High": 106.0, "Low": 100.0, "Close": 105.0, "Close Time": "2026-03-01T12:00:00Z"})

    # Next live tick arrives after candle close at 99.8
    res = engine.update_price(99.8, event_time="2026-03-01T12:00:02Z")
    assert res["status"] == "CLOSED"
    assert res["reason"] == "STOP_LOSS"
    assert engine.trade_history[-1]["exit_price"] == 99.8


# 17. State reload preserves processed-candle identity
def test_state_reload_preserves_processed_candle_identity(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0)
    c = {"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0, "Close Time": "2026-03-01T12:00:00Z"}
    engine.process_candle(c)

    # Reload from disk
    engine2 = PaperTradingEngine(state_file=engine.state_file)
    assert engine2.open_position["last_processed_candle_time"] == "2026-03-01T12:00:00+00:00"

    # Replay on reloaded engine
    res = engine2.process_candle(c)
    assert res["reason"] == "DUPLICATE_CANDLE_SKIPPED"


# 18. Legacy schema-v5 position loads correctly
def test_legacy_schema_v5_position_loads_correctly(tmp_path):
    state_file = tmp_path / "legacy_v5.json"
    legacy_data = {
        "schema_version": 5,
        "initial_balance": 10000.0,
        "balance": 10000.0,
        "open_position": {
            "trade_id": 1,
            "signal": "BUY",
            "entry_price": 100.0,
            "stop_loss": 95.0,
            "take_profit": 120.0,
            "position_size": 1.0,
            "initial_risk_distance": 5.0,
            "remaining_position_size": 1.0,
            "original_position_size": 1.0,
            "current_price": 100.0,
            "highest_price": 100.0,
            "lowest_price": 100.0,
            "unrealized_pnl": 0.0,
            "realized_pnl": 0.0,
            "partial_realized_pnl": 0.0,
            "partial_taken": False,
            "break_even_activated": False,
            "trailing_activated": False,
            "open_time": "2026-03-01T12:00:00+00:00",
            "last_market_check_time": "2026-03-01T12:00:00+00:00",
            "last_market_check_price": 100.0,
            "reconciliation_count": 0,
            "reconciliation_notes": [],
            "status": "OPEN"
        },
        "trade_history": [],
        "trade_counter": 1,
        "equity_peak": 10000.0,
        "max_equity_drawdown": 0.0
    }
    state_file.write_text(json.dumps(legacy_data), encoding="utf-8")
    engine = PaperTradingEngine(state_file=str(state_file))
    assert engine.has_open_position()
    assert engine.open_position["last_processed_candle_time"] is None


# 19. Invalid and non-finite OHLC data remain rejected
def test_invalid_and_non_finite_ohlc_data_remain_rejected(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0)
    assert engine.process_candle("invalid")["status"] == "ERROR"
    assert engine.process_candle({"Open": float("nan"), "High": 105.0, "Low": 98.0, "Close": 100.0})["status"] == "ERROR"
    assert engine.process_candle({"Open": 100.0, "High": 90.0, "Low": 95.0, "Close": 92.0})["status"] == "ERROR"  # High < Low


# 20. Balance, equity, P&L, and event consistency
def test_balance_equity_pnl_and_event_consistency(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0, partial_tp_enabled=True, partial_tp_r=1.0)
    # Candle moves to 105, partial TP fires
    engine.process_candle({"Open": 100.0, "High": 106.0, "Low": 100.0, "Close": 105.0, "Close Time": "2026-03-01T12:00:00Z"})
    eq = engine.get_equity()
    assert eq == engine.balance + engine.open_position["unrealized_pnl"]


# 21. Deterministic repeated execution
def test_deterministic_repeated_execution(tmp_path):
    e1 = _make_engine(tmp_path / "e1")
    e2 = _make_engine(tmp_path / "e2")
    for e in (e1, e2):
        e.open_trade("BUY", 100.0, 95.0, 120.0, 1.0, break_even_enabled=True, break_even_trigger_r=1.0)
        e.process_candle({"Open": 100.0, "High": 106.0, "Low": 100.0, "Close": 105.0, "Close Time": "2026-03-01T12:00:00Z"})
    assert e1.balance == e2.balance
    assert e1.open_position["stop_loss"] == e2.open_position["stop_loss"]
    assert e1.open_position["last_processed_candle_time"] == e2.open_position["last_processed_candle_time"]


# 22. Timestamp-less production-path safety
def test_timestamp_less_production_path_safety(tmp_path):
    engine = _make_engine(tmp_path)
    engine.open_trade("BUY", 100.0, 95.0, 120.0, 1.0)
    # Synthetic candle without timestamp
    res = engine.process_candle({"Open": 100.0, "High": 102.0, "Low": 99.0, "Close": 101.0})
    assert res["status"] == "OPEN"
    assert engine.open_position["last_processed_candle_time"] is None

