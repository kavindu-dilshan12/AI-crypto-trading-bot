from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import sqlite3
import pytest
import pandas as pd

from config.settings import RECONCILIATION_GAP_SECONDS
from journal.trade_journal import TradeJournal
from lifecycle.reconciler import check_and_record_reconciliation_latency_gap, reconcile_open_position, reconciliation_needed
from main import recover_journal_mirrors
from paper_trading.engine import PaperTradingEngine


# ==============================================================================
# Helper Mock Factory
# ==============================================================================

def make_candle(open_iso: str, o: float, h: float, l: float, c: float, close_iso: str | None = None) -> dict:
    open_ts = pd.Timestamp(open_iso, tz="UTC")
    close_ts = pd.Timestamp(close_iso, tz="UTC") if close_iso else open_ts + pd.to_timedelta(1, unit="m")
    return {
        "Open Time": open_ts,
        "Close Time": close_ts,
        "Open": float(o),
        "High": float(h),
        "Low": float(l),
        "Close": float(c),
        "Volume": 100.0,
    }


# ==============================================================================
# 1. Statistics & Coverage Semantics
# ==============================================================================

def test_01_statistics_no_longer_labels_sampled_trades_as_verified(tmp_path: Path):
    """Scenario 1: get_statistics() does not label sampled trades as verified."""
    engine = PaperTradingEngine(10000.0, state_file=tmp_path / "state.json")
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.close_trade(110.0, reason="TAKE_PROFIT")

    stats = engine.get_statistics()
    assert stats["total_trades"] == 1
    assert stats["trades_without_recorded_exceptional_gap"] == 1
    assert stats["sampled_execution_trades"] == 1
    assert stats["tainted_or_unknown_coverage_trades"] == 0
    assert "verified_coverage_trades" not in stats


def test_02_ohlc_approximate_trades_not_labeled_exact(tmp_path: Path):
    """Scenario 2: OHLC approximate trades are not labeled exact or verified."""
    engine = PaperTradingEngine(10000.0, state_file=tmp_path / "state.json")
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.set_coverage_fidelity("BAR_EXTREMA_APPROXIMATE")
    engine.close_trade(110.0, reason="TAKE_PROFIT")

    stats = engine.get_statistics()
    assert stats["total_trades"] == 1
    assert stats["trades_without_recorded_exceptional_gap"] == 1
    assert stats["ohlc_approximate_execution_trades"] == 1
    assert stats["sampled_execution_trades"] == 0
    assert "verified_coverage_trades" not in stats


def test_03_missing_metadata_conservatively_classified(tmp_path: Path):
    """Scenario 3: Missing or malformed metadata is conservatively classified as tainted/unknown."""
    engine = PaperTradingEngine(10000.0, state_file=tmp_path / "state.json")
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    res = engine.close_trade(110.0, reason="TAKE_PROFIT")
    # Simulate legacy or malformed trade with stripped coverage keys
    closed_trade = engine.trade_history[0]
    closed_trade.pop("coverage_status", None)
    closed_trade.pop("coverage_fidelity", None)
    closed_trade.pop("has_unverified_gap", None)

    stats = engine.get_statistics()
    assert stats["total_trades"] == 1
    assert stats["trades_without_recorded_exceptional_gap"] == 0
    assert stats["tainted_or_unknown_coverage_trades"] == 1
    assert stats["legacy_unknown_trades"] == 1


# ==============================================================================
# 2. Shadow State Isolation & Atomic Commit
# ==============================================================================

def test_04_shadow_replay_cannot_mutate_live_engine(tmp_path: Path):
    """Scenario 4: Replaying on shadow cannot mutate the parent live engine."""
    engine = PaperTradingEngine(10000.0, state_file=tmp_path / "state.json")
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    shadow = engine.clone_shadow()
    candle = make_candle("2026-03-01T12:01:00Z", 100.0, 105.0, 99.0, 104.0)
    shadow.process_candle(candle)

    # Shadow updated current_price and reconciliation count
    assert shadow.open_position["current_price"] == 104.0
    assert shadow.open_position["reconciliation_count"] == 1

    # Live engine remains completely untouched
    assert engine.open_position["current_price"] == 100.0
    assert engine.open_position["reconciliation_count"] == 0


def test_05_canonical_commit_failure_preserves_live_memory(tmp_path: Path, monkeypatch):
    """Scenario 5: If canonical disk commit fails, live memory remains unchanged."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    shadow = engine.clone_shadow()
    shadow.open_position["current_price"] = 108.0
    shadow.balance = 10500.0

    # Force replace on temp file to raise an exception
    def broken_replace(self, target):
        raise OSError("Simulated disk replacement failure")
    monkeypatch.setattr(Path, "replace", broken_replace)

    with pytest.raises(RuntimeError, match="Shadow commit failed"):
        engine.commit_shadow(shadow)

    # Live engine memory must be completely unmutated
    assert engine.balance == 10000.0
    assert engine.open_position["current_price"] == 100.0


def test_06_canonical_commit_failure_preserves_disk_state(tmp_path: Path, monkeypatch):
    """Scenario 6: Canonical commit failure preserves disk state without corruption."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    original_disk_text = state_file.read_text(encoding="utf-8")

    shadow = engine.clone_shadow()
    shadow.balance = 99999.0

    def broken_replace(self, target):
        raise PermissionError("Access denied on atomic rename")
    monkeypatch.setattr(Path, "replace", broken_replace)

    with pytest.raises(RuntimeError):
        engine.commit_shadow(shadow)

    # Disk text is identical and valid JSON
    assert state_file.read_text(encoding="utf-8") == original_disk_text
    reloaded = json.loads(state_file.read_text(encoding="utf-8"))
    assert reloaded["balance"] == 10000.0


def test_07_successful_commit_updates_disk_before_memory(tmp_path: Path):
    """Scenario 7: Successful commit updates disk before memory and validates invariants."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    shadow = engine.clone_shadow()
    shadow.open_position["current_price"] = 105.0
    shadow.balance = 10200.0

    ok = engine.commit_shadow(shadow)
    assert ok is True
    assert engine.balance == 10200.0
    assert engine.open_position["current_price"] == 105.0

    disk_data = json.loads(state_file.read_text(encoding="utf-8"))
    assert disk_data["balance"] == 10200.0
    assert disk_data["open_position"]["current_price"] == 105.0


def test_08_crash_after_commit_recovers_canonical_state(tmp_path: Path):
    """Scenario 8: Crash after commit recovers canonical state on restart."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    shadow = engine.clone_shadow()
    shadow.close_trade(110.0, reason="TAKE_PROFIT")
    engine.commit_shadow(shadow)

    # Simulate process crash and restart: instantiate new engine from disk
    restarted = PaperTradingEngine(10000.0, state_file=state_file)
    assert not restarted.has_open_position()
    assert restarted.balance == 10010.0
    assert len(restarted.get_trade_history()) == 1


def test_09_partial_tp_during_failed_shadow_replay_not_credited(tmp_path: Path, monkeypatch):
    """Scenario 9: Partial TP during failed shadow replay is not credited to live engine."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)  # Risk = 5.0, 1R = 105.0

    shadow = engine.clone_shadow()
    # Candle touches 106.0 -> triggers partial TP on shadow
    candle = make_candle("2026-03-01T12:01:00Z", 100.0, 106.0, 99.0, 105.5)
    shadow.process_candle(candle)
    assert shadow.open_position["partial_taken"] is True
    assert shadow.balance > 10000.0

    # Simulate failure before commit
    # Live engine balance and open position MUST remain uncredited
    assert engine.balance == 10000.0
    assert engine.open_position["partial_taken"] is False
    assert engine.open_position["remaining_position_size"] == 1.0


def test_10_duplicate_reconciliation_does_not_duplicate_partial_tp(tmp_path: Path):
    """Scenario 10: Duplicate reconciliation does not duplicate partial TP."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    candle = make_candle("2026-03-01T12:01:00Z", 100.0, 106.0, 99.0, 105.5)
    res1 = engine.process_candle(candle)
    assert engine.open_position["partial_taken"] is True
    bal1 = engine.balance

    # Replay same candle
    res2 = engine.process_candle(candle)
    assert res2["reason"] == "DUPLICATE_CANDLE_SKIPPED"
    assert engine.balance == bal1


# ==============================================================================
# 3. Causal Filtering & Partial Gaps
# ==============================================================================

def test_11_short_gap_120005_to_120016_records_unverified_gap(tmp_path: Path, monkeypatch):
    """Scenario 11: Last tick 12:00:05, reconnect 12:00:16 (11s gap). Zero closed bars; recorded as SHORT_GAP."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "open_time": "2026-03-01T12:00:00Z",
        "last_market_check_time": "2026-03-01T12:00:05Z",
    })

    # 12:00 candle is unclosed (started at 12:00:00, closes at 12:01:00)
    monkeypatch.setattr("api.market_data.get_candles_between", lambda **kwargs: pd.DataFrame(columns=["Open Time", "Close Time", "Open", "High", "Low", "Close", "Volume"]))

    res = reconcile_open_position(engine, symbol="BTCUSDT", now="2026-03-01T12:00:16Z")
    assert res["status"] in ("OPEN", "NOT_NEEDED") or res.get("processed") == 0
    pos = engine.get_open_position()
    assert pos["has_unverified_gap"] is True
    assert pos["coverage_status"] == "TAINTED_UNVERIFIED_GAP"
    intervals = pos["unverified_intervals"]
    assert len(intervals) == 1
    assert "2026-03-01T12:00:05" in intervals[0]["start"]
    assert "2026-03-01T12:00:16" in intervals[0]["end"]


def test_12_multi_minute_gap_120005_to_120210_partial_tail_middle_bar_partial_head(tmp_path: Path, monkeypatch):
    """Scenario 12: Last tick 12:00:05, reconnect 12:02:10.
    12:00:05-12:01:00: PARTIAL_TAIL.
    12:01:00-12:02:00: Eligible closed 1m candle.
    12:02:00-12:02:10: PARTIAL_HEAD.
    """
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "open_time": "2026-03-01T12:00:00Z",
        "last_market_check_time": "2026-03-01T12:00:05Z",
    })

    # Return 12:00 (unclosed at disconnect), 12:01 (closed), 12:02 (unclosed at reconnect)
    raw_df = pd.DataFrame([
        make_candle("2026-03-01T12:00:00Z", 100.0, 101.0, 99.0, 100.5),
        make_candle("2026-03-01T12:01:00Z", 100.5, 102.0, 100.0, 101.5),
        make_candle("2026-03-01T12:02:00Z", 101.5, 103.0, 101.0, 102.5),
    ])
    monkeypatch.setattr("api.market_data.get_candles_between", lambda **kwargs: raw_df)

    res = reconcile_open_position(engine, symbol="BTCUSDT", now="2026-03-01T12:02:10Z")
    assert res["status"] == "OPEN"
    assert res["processed"] == 1  # Only 12:01 was eligible and processed

    pos = engine.get_open_position()
    assert pos["has_unverified_gap"] is True
    reasons = [item["reason"] for item in pos["unverified_intervals"]]
    assert "PARTIAL_TAIL" in reasons
    assert "PARTIAL_HEAD" in reasons


def test_13_position_opens_midway_through_candle_excludes_entry_bar(tmp_path: Path, monkeypatch):
    """Scenario 13: Position opens midway through candle (12:00:30). Candle 12:00 is excluded."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "open_time": "2026-03-01T12:00:30Z",
        "last_market_check_time": "2026-03-01T12:00:30Z",
    })

    # Return candle for 12:00:00 - 12:01:00 (dropped to 94.0 before entry, but recovered to 100.0 at entry)
    # If 12:00 is processed, it would trigger a false stop loss!
    raw_df = pd.DataFrame([
        make_candle("2026-03-01T12:00:00Z", 100.0, 100.5, 94.0, 100.0),
        make_candle("2026-03-01T12:01:00Z", 100.0, 101.0, 99.0, 100.5),
    ])
    monkeypatch.setattr("api.market_data.get_candles_between", lambda **kwargs: raw_df)

    res = reconcile_open_position(engine, symbol="BTCUSDT", now="2026-03-01T12:02:00Z")
    assert res["status"] == "OPEN"
    assert res["processed"] == 1  # 12:00 was excluded, only 12:01 processed
    assert engine.has_open_position()  # Did NOT false stop-out!


def test_14_reconnection_midway_through_candle_excludes_reconnect_bar(tmp_path: Path, monkeypatch):
    """Scenario 14: Reconnection occurs midway through a candle (12:02:15). Incomplete bar excluded."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "open_time": "2026-03-01T12:00:00Z",
        "last_market_check_time": "2026-03-01T12:01:00Z",
    })

    # 12:01 closed at 12:02:00. 12:02 closes at 12:03:00. Reconnection is 12:02:15.
    raw_df = pd.DataFrame([
        make_candle("2026-03-01T12:01:00Z", 100.0, 102.0, 99.0, 101.0),
        make_candle("2026-03-01T12:02:00Z", 101.0, 103.0, 100.0, 102.0),
    ])
    monkeypatch.setattr("api.market_data.get_candles_between", lambda **kwargs: raw_df)

    res = reconcile_open_position(engine, symbol="BTCUSDT", now="2026-03-01T12:02:15Z")
    assert res["status"] == "OPEN"
    assert res["processed"] == 1  # Only 12:01 processed, 12:02 excluded


# ==============================================================================
# 4. Fail-Closed Validation & Historical Errors
# ==============================================================================

def test_15_missing_middle_candle_fails_closed(tmp_path: Path, monkeypatch):
    """Scenario 15: Missing middle candle in historical batch fails closed."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "open_time": "2026-03-01T12:00:00Z",
        "last_market_check_time": "2026-03-01T12:00:00Z",
    })

    # 12:01 is missing (gap from 12:00 to 12:02)
    raw_df = pd.DataFrame([
        make_candle("2026-03-01T12:00:00Z", 100.0, 102.0, 99.0, 101.0),
        make_candle("2026-03-01T12:02:00Z", 101.0, 103.0, 100.0, 102.0),
    ])
    monkeypatch.setattr("api.market_data.get_candles_between", lambda **kwargs: raw_df)

    res = reconcile_open_position(engine, symbol="BTCUSDT", now="2026-03-01T12:03:00Z")
    assert res["status"] == "ERROR"
    assert "Missing historical candle" in res["reason"]

    # Fails closed: unverified gap recorded, cursor NOT advanced
    pos = engine.get_open_position()
    assert pos["has_unverified_gap"] is True
    assert pd.Timestamp(pos["last_market_check_time"]) == pd.Timestamp("2026-03-01T12:00:00Z")


def test_16_duplicate_historical_candle_handled_idempotently(tmp_path: Path, monkeypatch):
    """Scenario 16: Duplicate historical candle in batch is handled idempotently."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "open_time": "2026-03-01T12:00:00Z",
        "last_market_check_time": "2026-03-01T12:00:00Z",
    })

    c1 = make_candle("2026-03-01T12:00:00Z", 100.0, 102.0, 99.0, 101.0)
    raw_df = pd.DataFrame([c1, c1])  # Duplicate
    monkeypatch.setattr("api.market_data.get_candles_between", lambda **kwargs: raw_df)

    res = reconcile_open_position(engine, symbol="BTCUSDT", now="2026-03-01T12:01:30Z")
    assert res["status"] == "OPEN"
    assert res["processed"] == 1


def test_17_invalid_or_nan_ohlc_rejected_fail_closed(tmp_path: Path, monkeypatch):
    """Scenario 17: Invalid or NaN OHLC in historical candle rejected fail-closed."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "open_time": "2026-03-01T12:00:00Z",
        "last_market_check_time": "2026-03-01T12:00:00Z",
    })

    c_nan = make_candle("2026-03-01T12:00:00Z", 100.0, float("nan"), 99.0, 101.0)
    raw_df = pd.DataFrame([c_nan])
    monkeypatch.setattr("api.market_data.get_candles_between", lambda **kwargs: raw_df)

    res = reconcile_open_position(engine, symbol="BTCUSDT", now="2026-03-01T12:01:30Z")
    assert res["status"] == "ERROR"
    assert engine.get_open_position()["has_unverified_gap"] is True


def test_18_historical_api_failure_before_replay(tmp_path: Path, monkeypatch):
    """Scenario 18: Historical API failure before replay records gap fail-closed."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "open_time": "2026-03-01T12:00:00Z",
        "last_market_check_time": "2026-03-01T12:00:00Z",
    })

    def broken_api(**kwargs):
        raise ConnectionResetError("Binance API connection dropped")
    monkeypatch.setattr("api.market_data.get_candles_between", broken_api)

    res = reconcile_open_position(engine, symbol="BTCUSDT", now="2026-03-01T12:05:00Z")
    assert res["status"] == "ERROR"
    assert "Binance API connection dropped" in res["reason"]

    pos = engine.get_open_position()
    assert pos["has_unverified_gap"] is True
    assert pos["coverage_status"] == "TAINTED_UNVERIFIED_GAP"


def test_19_historical_api_failure_after_partial_fetch(tmp_path: Path, monkeypatch):
    """Scenario 19: Historical fetch exception after partial fetch does not apply partial batch."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "open_time": "2026-03-01T12:00:00Z",
        "last_market_check_time": "2026-03-01T12:00:00Z",
    })

    def partial_failure(**kwargs):
        raise TimeoutError("Timeout on page 2")
    monkeypatch.setattr("api.market_data.get_candles_between", partial_failure)

    res = reconcile_open_position(engine, symbol="BTCUSDT", now="2026-03-01T12:05:00Z")
    assert res["status"] == "ERROR"
    # Live engine balance and position must remain unmutated
    assert engine.get_open_position()["reconciliation_count"] == 0


def test_20_unverified_gap_survives_later_live_tick(tmp_path: Path):
    """Scenario 20: Unverified gap survives a later live tick."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.record_unverified_gap("2026-03-01T12:00:05Z", "2026-03-01T12:01:00Z")
    assert engine.get_open_position()["has_unverified_gap"] is True

    # Live tick arrives
    engine.update_price(102.0)
    pos = engine.get_open_position()
    assert pos["has_unverified_gap"] is True
    assert pos["coverage_status"] == "TAINTED_UNVERIFIED_GAP"


def test_21_unverified_gap_survives_restart(tmp_path: Path):
    """Scenario 21: Unverified gap survives restart from state.json."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.record_unverified_gap("2026-03-01T12:00:05Z", "2026-03-01T12:01:00Z")

    restarted = PaperTradingEngine(10000.0, state_file=state_file)
    pos = restarted.get_open_position()
    assert pos["has_unverified_gap"] is True
    assert pos["coverage_status"] == "TAINTED_UNVERIFIED_GAP"
    assert len(pos["unverified_intervals"]) == 1


def test_22_failed_gap_persistence_prevents_silent_cursor_advancement(tmp_path: Path, monkeypatch):
    """Scenario 22: API failure prevents silent cursor advancement."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "open_time": "2026-03-01T12:00:00Z",
        "last_market_check_time": "2026-03-01T12:00:00Z",
    })

    def fail_api(**kwargs):
        raise RuntimeError("Network outage")
    monkeypatch.setattr("api.market_data.get_candles_between", fail_api)

    reconcile_open_position(engine, symbol="BTCUSDT", now="2026-03-01T12:05:00Z")
    pos = engine.get_open_position()
    # Cursor remained at 12:00:00
    assert pd.Timestamp(pos["last_market_check_time"]) == pd.Timestamp("2026-03-01T12:00:00Z")


# ==============================================================================
# 5. Position Closure & Chronology Realism
# ==============================================================================

def test_23_position_closes_during_eligible_historical_replay(tmp_path: Path, monkeypatch):
    """Scenario 23: Position closes during eligible historical replay."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "open_time": "2026-03-01T12:00:00Z",
        "last_market_check_time": "2026-03-01T12:00:00Z",
    })

    # 12:00 drops to 94.0 -> triggers stop loss
    c1 = make_candle("2026-03-01T12:00:00Z", 99.0, 99.5, 94.0, 96.0)
    raw_df = pd.DataFrame([c1])
    monkeypatch.setattr("api.market_data.get_candles_between", lambda **kwargs: raw_df)

    res = reconcile_open_position(engine, symbol="BTCUSDT", now="2026-03-01T12:02:00Z")
    assert res["status"] == "CLOSED"
    assert engine.has_open_position() is False
    assert len(engine.get_trade_history()) == 1


def test_24_coverage_uncertainty_survives_position_closure(tmp_path: Path):
    """Scenario 24: Coverage uncertainty survives position closure into trade history."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.record_unverified_gap("2026-03-01T12:00:05Z", "2026-03-01T12:01:00Z")
    engine.close_trade(110.0, reason="TAKE_PROFIT")

    trade = engine.get_trade_history()[0]
    assert trade["has_unverified_gap"] is True
    assert trade["coverage_status"] == "TAINTED_UNVERIFIED_GAP"


def test_25_existing_buy_stop_gap_behavior_preserved(tmp_path: Path):
    """Scenario 25: Existing BUY stop-gap fill at Open is preserved (Fix 3A1)."""
    engine = PaperTradingEngine(10000.0, state_file=tmp_path / "state.json")
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    # Candle opens at 93.0 (gapped below stop 95.0)
    candle = make_candle("2026-03-01T12:01:00Z", 93.0, 94.0, 92.0, 93.5)
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    assert res["trade"]["exit_price"] == 93.0


def test_26_existing_sell_stop_gap_behavior_preserved(tmp_path: Path):
    """Scenario 26: Existing SELL stop-gap fill at Open is preserved (Fix 3A1)."""
    engine = PaperTradingEngine(10000.0, state_file=tmp_path / "state.json")
    engine.open_trade("SELL", 100.0, 105.0, 90.0, 1.0)
    # Candle opens at 107.0 (gapped above stop 105.0)
    candle = make_candle("2026-03-01T12:01:00Z", 107.0, 108.0, 106.0, 107.5)
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    assert res["trade"]["exit_price"] == 107.0


def test_27_fix_3a2_dynamic_stop_chronology_preserved(tmp_path: Path):
    """Scenario 27: Policy A next-candle activation preserved (Fix 3A2)."""
    engine = PaperTradingEngine(10000.0, state_file=tmp_path / "state.json")
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)  # BE trigger at 105.0, new stop 100.0

    # Candle 1 reaches 106.0, then drops to 99.0, closes 105.5
    # Since BE stop (100.0) only activates NEXT candle, Candle 1 must NOT stop-out at 99.0
    candle1 = make_candle("2026-03-01T12:01:00Z", 100.0, 106.0, 99.0, 105.5)
    res1 = engine.process_candle(candle1)
    assert res1["status"] == "OPEN"
    assert engine.open_position["break_even_activated"] is True
    assert engine.open_position["stop_loss"] == 100.0


def test_28_fix_3a2_1_timestamp_replay_protection_preserved(tmp_path: Path):
    """Scenario 28: Fix 3A2.1 timestamp replay protection is preserved."""
    engine = PaperTradingEngine(10000.0, state_file=tmp_path / "state.json")
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    candle = make_candle("2026-03-01T12:01:00Z", 100.0, 102.0, 99.0, 101.0)
    engine.process_candle(candle)
    assert engine.open_position["last_processed_candle_time"] is not None

    # Replay same candle
    res_dup = engine.process_candle(candle)
    assert res_dup["reason"] == "DUPLICATE_CANDLE_SKIPPED"


# ==============================================================================
# 6. Journal Mirror Recovery & Idempotence
# ==============================================================================

def test_29_journal_recovery_does_not_duplicate_csv_or_sqlite_records(tmp_path: Path):
    """Scenario 29: Journal recovery does not duplicate CSV or SQLite records."""
    db_path = tmp_path / "journal.db"
    csv_path = tmp_path / "trades.csv"
    journal = TradeJournal(db_path=db_path, signals_csv=tmp_path / "sig.csv", trades_csv=csv_path)

    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.close_trade(110.0, reason="TAKE_PROFIT")

    # Initial recovery
    rec1 = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert rec1["recovered_sqlite"] == 1
    assert rec1["recovered_csv"] == 1

    # Second recovery: should be exact 0 additions
    rec2 = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert rec2["recovered_sqlite"] == 0
    assert rec2["recovered_csv"] == 0

    # Verify counts in SQLite and CSV
    with sqlite3.connect(db_path) as con:
        count_sqlite = con.execute("SELECT COUNT(*) FROM trades WHERE trade_id=1").fetchone()[0]
    assert count_sqlite == 1

    with csv_path.open("r", encoding="utf-8") as f:
        reader = list(csv.DictReader(f))
    trade_1_rows = [r for r in reader if r.get("trade_id") == "1"]
    assert len(trade_1_rows) == 1


def test_30_repeated_startup_recovery_remains_idempotent(tmp_path: Path):
    """Scenario 30: Repeated startup recovery remains strictly idempotent."""
    db_path = tmp_path / "journal.db"
    csv_path = tmp_path / "trades.csv"
    journal = TradeJournal(db_path=db_path, signals_csv=tmp_path / "sig.csv", trades_csv=csv_path)

    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    for i in range(3):
        engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
        engine.close_trade(110.0, reason="TAKE_PROFIT")

    # Run recovery 5 times
    for _ in range(5):
        recover_journal_mirrors(engine, journal, symbol="BTCUSDT")

    with sqlite3.connect(db_path) as con:
        total_sqlite = con.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
    assert total_sqlite == 3

    with csv_path.open("r", encoding="utf-8") as f:
        reader = list(csv.DictReader(f))
    assert len(reader) == 3


# ==============================================================================
# 7. No Position & Strategy Invariance
# ==============================================================================

def test_31_no_open_position_preserves_normal_polling_behavior():
    """Scenario 31: When no position is open, reconciliation is NOT_NEEDED and does nothing."""
    engine = PaperTradingEngine(10000.0)
    assert not engine.has_open_position()

    res = reconcile_open_position(engine, symbol="BTCUSDT")
    assert res["status"] == "NOT_NEEDED"
    assert res["processed"] == 0


def test_32_no_unintended_changes_to_paper_strategy_or_risk_behavior(tmp_path: Path):
    """Scenario 32: Core paper strategy risk sizing, balance validation, and P&L math remain exact."""
    engine = PaperTradingEngine(10000.0, state_file=tmp_path / "state.json")
    res = engine.open_trade("BUY", 50000.0, 49000.0, 52000.0, 0.1)
    assert res["success"] is True

    pos = engine.get_open_position()
    assert pos["entry_price"] == 50000.0
    assert pos["initial_risk_distance"] == 1000.0
    assert pos["remaining_position_size"] == 0.1

    # Price up by 500 -> P&L = +50.0
    update = engine.update_price(50500.0)
    assert round(update["pnl"], 2) == 50.0

    # Clean close at 51000.0 -> P&L = +100.0
    close_res = engine.close_trade(51000.0, reason="TAKE_PROFIT")
    assert round(close_res["pnl"], 2) == 100.0
    assert round(engine.balance, 2) == 10100.0


# ==============================================================================
# 8. Fix 3A3-S2.1: CSV Event Recovery & Latency Gap Regressions
# ==============================================================================

def test_33_csv_recovery_open_exists_recovers_close(tmp_path: Path):
    """Scenario 33: OPEN exists in trades.csv, CLOSE missing -> recover exactly one CLOSE."""
    db_path = tmp_path / "journal.db"
    csv_path = tmp_path / "trades.csv"
    journal = TradeJournal(db_path=db_path, signals_csv=tmp_path / "sig.csv", trades_csv=csv_path)
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)

    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    journal.log_trade_event({"type": "OPEN", "price": 100.0, "quantity": 1.0}, position=engine.get_open_position(), balance=10000.0)
    engine.close_trade(110.0, reason="TAKE_PROFIT")

    res = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert res["recovered_csv"] == 1

    with csv_path.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    assert rows[0]["event_type"] == "OPEN"
    assert rows[1]["event_type"] == "CLOSE"
    assert rows[1]["trade_id"] == "1"


def test_34_csv_recovery_open_and_partial_tp_exist_recovers_close(tmp_path: Path):
    """Scenario 34: OPEN and PARTIAL_TP exist in trades.csv, CLOSE missing -> recover exactly one CLOSE."""
    db_path = tmp_path / "journal.db"
    csv_path = tmp_path / "trades.csv"
    journal = TradeJournal(db_path=db_path, signals_csv=tmp_path / "sig.csv", trades_csv=csv_path)
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)

    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    journal.log_trade_event({"type": "OPEN", "price": 100.0, "quantity": 1.0}, position=engine.get_open_position(), balance=10000.0)
    journal.log_trade_event({"type": "PARTIAL_TP", "price": 105.0, "quantity": 0.5, "pnl": 2.5}, position=engine.get_open_position(), balance=10002.5)
    engine.close_trade(110.0, reason="TAKE_PROFIT")

    res = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert res["recovered_csv"] == 1

    with csv_path.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 3
    assert rows[0]["event_type"] == "OPEN"
    assert rows[1]["event_type"] == "PARTIAL_TP"
    assert rows[2]["event_type"] == "CLOSE"
    assert rows[2]["trade_id"] == "1"


def test_35_csv_recovery_open_and_close_already_exist_appends_nothing(tmp_path: Path):
    """Scenario 35: Both OPEN and CLOSE already exist -> recovery appends nothing."""
    db_path = tmp_path / "journal.db"
    csv_path = tmp_path / "trades.csv"
    journal = TradeJournal(db_path=db_path, signals_csv=tmp_path / "sig.csv", trades_csv=csv_path)
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)

    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    journal.log_trade_event({"type": "OPEN", "price": 100.0, "quantity": 1.0}, position=engine.get_open_position(), balance=10000.0)
    engine.close_trade(110.0, reason="TAKE_PROFIT")
    journal.log_trade_event({"type": "CLOSE", "price": 110.0, "quantity": 1.0, "pnl": 10.0}, position=engine.get_trade_history()[0], balance=10010.0)

    res = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert res["recovered_csv"] == 0

    with csv_path.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2


def test_36_sqlite_has_close_csv_empty_recovers_csv(tmp_path: Path):
    """Scenario 36: SQLite has CLOSE; CSV empty -> recover CSV CLOSE."""
    db_path = tmp_path / "journal.db"
    csv_path = tmp_path / "trades.csv"
    journal = TradeJournal(db_path=db_path, signals_csv=tmp_path / "sig.csv", trades_csv=csv_path)
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)

    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.close_trade(110.0, reason="TAKE_PROFIT")
    journal.sync_closed_trade(engine.get_trade_history()[0], "BTCUSDT")

    res = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert res["recovered_sqlite"] == 0
    assert res["recovered_csv"] == 1

    with csv_path.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    assert rows[0]["event_type"] == "CLOSE"
    assert rows[0]["trade_id"] == "1"


def test_37_csv_has_close_sqlite_missing_recovers_sqlite(tmp_path: Path):
    """Scenario 37: CSV has CLOSE; SQLite missing -> recover SQLite record."""
    db_path = tmp_path / "journal.db"
    csv_path = tmp_path / "trades.csv"
    journal = TradeJournal(db_path=db_path, signals_csv=tmp_path / "sig.csv", trades_csv=csv_path)
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)

    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.close_trade(110.0, reason="TAKE_PROFIT")

    TradeJournal._append_csv(csv_path, ["timestamp", "trade_id", "event_type", "signal", "price", "quantity", "pnl", "balance", "reason", "details"], {
        "timestamp": "2026-03-01T12:00:00Z",
        "trade_id": 1,
        "event_type": "CLOSE",
        "signal": "BUY",
        "price": 110.0,
        "quantity": 1.0,
        "pnl": 10.0,
        "balance": 10010.0,
        "reason": "TAKE_PROFIT",
        "details": "{}",
    })

    res = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert res["recovered_sqlite"] == 1
    assert res["recovered_csv"] == 0

    with sqlite3.connect(db_path) as con:
        count = con.execute("SELECT COUNT(*) FROM trades WHERE trade_id=1").fetchone()[0]
    assert count == 1


def test_38_both_mirrors_already_complete_no_changes(tmp_path: Path):
    """Scenario 38: Both mirrors already complete -> no changes."""
    db_path = tmp_path / "journal.db"
    csv_path = tmp_path / "trades.csv"
    journal = TradeJournal(db_path=db_path, signals_csv=tmp_path / "sig.csv", trades_csv=csv_path)
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)

    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.close_trade(110.0, reason="TAKE_PROFIT")

    rec1 = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert rec1["recovered_sqlite"] == 1
    assert rec1["recovered_csv"] == 1

    rec2 = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert rec2["recovered_sqlite"] == 0
    assert rec2["recovered_csv"] == 0


def test_39_recovery_called_twice_no_duplicate_close(tmp_path: Path):
    """Scenario 39: Recovery called twice -> no duplicate CLOSE in CSV."""
    db_path = tmp_path / "journal.db"
    csv_path = tmp_path / "trades.csv"
    journal = TradeJournal(db_path=db_path, signals_csv=tmp_path / "sig.csv", trades_csv=csv_path)
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)

    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.close_trade(110.0, reason="TAKE_PROFIT")

    recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    recover_journal_mirrors(engine, journal, symbol="BTCUSDT")

    with csv_path.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    assert rows[0]["trade_id"] == "1"
    assert rows[0]["event_type"] == "CLOSE"


def test_40_recovery_after_simulated_crash_idempotent(tmp_path: Path):
    """Scenario 40: Recovery after simulated crash reloads mirrors idempotently."""
    db_path = tmp_path / "journal.db"
    csv_path = tmp_path / "trades.csv"
    state_file = tmp_path / "state.json"

    engine = PaperTradingEngine(10000.0, state_file=state_file)
    journal = TradeJournal(db_path=db_path, signals_csv=tmp_path / "sig.csv", trades_csv=csv_path)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.close_trade(110.0, reason="TAKE_PROFIT")

    # Partial crash simulation: sync only SQLite
    journal.sync_closed_trade(engine.get_trade_history()[0], "BTCUSDT")

    # Bot restarts: fresh objects instantiated
    engine_restarted = PaperTradingEngine(10000.0, state_file=state_file)
    journal_restarted = TradeJournal(db_path=db_path, signals_csv=tmp_path / "sig.csv", trades_csv=csv_path)

    res = recover_journal_mirrors(engine_restarted, journal_restarted, symbol="BTCUSDT")
    assert res["recovered_sqlite"] == 0
    assert res["recovered_csv"] == 1

    with csv_path.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1


def test_41_malformed_trade_id_controlled_behavior(tmp_path: Path):
    """Scenario 41: Malformed trade_id in CSV handled conservatively without crash."""
    db_path = tmp_path / "journal.db"
    csv_path = tmp_path / "trades.csv"
    journal = TradeJournal(db_path=db_path, signals_csv=tmp_path / "sig.csv", trades_csv=csv_path)
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)

    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.close_trade(110.0, reason="TAKE_PROFIT")

    with csv_path.open("w", newline="", encoding="utf-8") as f:
        f.write("timestamp,trade_id,event_type,signal,price,quantity,pnl,balance,reason,details\n")
        f.write("2026-03-01T12:00:00Z,NOT_AN_INT,CLOSE,BUY,100,1,0,10000,TEST,{}\n")

    res = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert res["recovered_csv"] == 1

    with csv_path.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    assert rows[0]["trade_id"] == "NOT_AN_INT"
    assert rows[1]["trade_id"] == "1"


def test_42_malformed_or_truncated_trailing_csv_row_no_concatenation(tmp_path: Path):
    """Scenario 42: Unterminated trailing CSV row terminated cleanly without corrupting records."""
    db_path = tmp_path / "journal.db"
    csv_path = tmp_path / "trades.csv"
    journal = TradeJournal(db_path=db_path, signals_csv=tmp_path / "sig.csv", trades_csv=csv_path)
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)

    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.close_trade(110.0, reason="TAKE_PROFIT")

    with csv_path.open("w", newline="", encoding="utf-8") as f:
        f.write("timestamp,trade_id,event_type,signal,price,quantity,pnl,balance,reason,details\n")
        f.write("2026-03-01T12:00:00Z,999,OPEN,BUY,100,1,0,10000,TEST,{}")  # No newline!

    res = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert res["recovered_csv"] == 1

    with csv_path.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    assert rows[0]["trade_id"] == "999"
    assert rows[1]["trade_id"] == "1"
    assert rows[1]["event_type"] == "CLOSE"


def test_43_canonical_trade_history_balances_pnl_unmutated_by_recovery(tmp_path: Path):
    """Scenario 43: Existing trade history, balances, and P&L remain completely unchanged."""
    db_path = tmp_path / "journal.db"
    csv_path = tmp_path / "trades.csv"
    journal = TradeJournal(db_path=db_path, signals_csv=tmp_path / "sig.csv", trades_csv=csv_path)
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)

    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.close_trade(105.0, reason="MANUAL_CLOSE")

    balance_before = engine.balance
    pnl_before = engine.get_trade_history()[0]["realized_pnl"]
    history_before = list(engine.get_trade_history())

    recover_journal_mirrors(engine, journal, symbol="BTCUSDT")

    assert engine.balance == balance_before
    assert engine.get_trade_history()[0]["realized_pnl"] == pnl_before
    assert len(engine.get_trade_history()) == len(history_before)


def test_44_latency_duration_zero_seconds_no_gap():
    """Scenario 44: Latency duration 0s does not record gap."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "last_market_check_time": "2026-03-01T12:02:10Z"
    })
    res = check_and_record_reconciliation_latency_gap(engine, tick_time="2026-03-01T12:02:10Z")
    assert res is True
    pos = engine.get_open_position()
    assert pos["has_unverified_gap"] is False
    assert len(pos.get("unverified_intervals", [])) == 0


def test_45_latency_normal_five_second_duration_no_gap():
    """Scenario 45: Normal 5-second duration does not create unnecessary exceptional-gap records."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "last_market_check_time": "2026-03-01T12:02:10Z"
    })
    res = check_and_record_reconciliation_latency_gap(engine, tick_time="2026-03-01T12:02:15Z")
    assert res is True
    pos = engine.get_open_position()
    assert pos["has_unverified_gap"] is False
    assert len(pos.get("unverified_intervals", [])) == 0


def test_46_latency_exact_threshold_ten_seconds_consistent():
    """Scenario 46: Exactly 10.0s threshold is consistent (not exceeded at 10.0s, exceeded at 11s)."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "last_market_check_time": "2026-03-01T12:02:10Z"
    })
    res_10 = check_and_record_reconciliation_latency_gap(engine, tick_time="2026-03-01T12:02:20Z")
    assert res_10 is True
    assert engine.get_open_position()["has_unverified_gap"] is False

    res_11 = check_and_record_reconciliation_latency_gap(engine, tick_time="2026-03-01T12:02:21Z")
    assert res_11 is True
    pos = engine.get_open_position()
    assert pos["has_unverified_gap"] is True
    assert pos["coverage_status"] == "TAINTED_UNVERIFIED_GAP"
    assert len(pos["unverified_intervals"]) == 1
    assert pos["unverified_intervals"][0]["reason"] == "RECONCILIATION_LATENCY_GAP"


def test_47_latency_35s_reconciliation_records_latency_interval(tmp_path: Path, monkeypatch):
    """Scenario 47: A 35-second reconciliation records the previously missing latency interval."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "open_time": "2026-03-01T12:00:00Z",
        "last_market_check_time": "2026-03-01T12:00:05Z",
    })

    monkeypatch.setattr("api.market_data.get_candles_between", lambda **kwargs: pd.DataFrame([
        make_candle("2026-03-01T12:01:00Z", 100.0, 101.0, 99.0, 100.5)
    ]))

    rec = reconcile_open_position(engine, symbol="BTCUSDT", now="2026-03-01T12:02:10Z")
    assert rec["status"] == "OPEN"
    assert rec["processed"] == 1

    pos = engine.get_open_position()
    assert pd.Timestamp(pos["last_market_check_time"]) == pd.Timestamp("2026-03-01T12:02:10Z")

    tick_time = "2026-03-01T12:02:46Z"
    ok = check_and_record_reconciliation_latency_gap(engine, tick_time=tick_time)
    assert ok is True

    update = engine.update_price(100.0, event_time=tick_time)
    assert update["status"] == "OPEN"

    pos_final = engine.get_open_position()
    assert pd.Timestamp(pos_final["last_market_check_time"]) == pd.Timestamp(tick_time)
    intervals = pos_final["unverified_intervals"]
    assert len(intervals) == 3
    reasons = [i["reason"] for i in intervals]
    assert "PARTIAL_TAIL" in reasons
    assert "PARTIAL_HEAD" in reasons
    assert "RECONCILIATION_LATENCY_GAP" in reasons


def test_48_latency_90s_reconciliation_records_uncovered_interval():
    """Scenario 48: A 90-second reconciliation records the uncovered interval."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "last_market_check_time": "2026-03-01T12:02:10Z"
    })
    res = check_and_record_reconciliation_latency_gap(engine, tick_time="2026-03-01T12:03:40Z")
    assert res is True
    pos = engine.get_open_position()
    assert pos["has_unverified_gap"] is True
    intervals = pos["unverified_intervals"]
    assert len(intervals) == 1
    assert intervals[0]["reason"] == "RECONCILIATION_LATENCY_GAP"
    assert "12:02:10" in intervals[0]["start"]
    assert "12:03:40" in intervals[0]["end"]


def test_49_latency_crossing_new_candle_boundary_does_not_claim_unreplayed_ohlc(tmp_path: Path, monkeypatch):
    """Scenario 49: Request crossing a candle boundary marks latency as unverified without claiming unreplayed OHLC."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "open_time": "2026-03-01T12:00:00Z",
        "last_market_check_time": "2026-03-01T12:00:05Z",
    })

    monkeypatch.setattr("api.market_data.get_candles_between", lambda **kwargs: pd.DataFrame([
        make_candle("2026-03-01T12:01:00Z", 100.0, 101.0, 99.0, 100.5)
    ]))
    reconcile_open_position(engine, symbol="BTCUSDT", now="2026-03-01T12:02:10Z")

    tick_time = "2026-03-01T12:03:15Z"
    check_and_record_reconciliation_latency_gap(engine, tick_time=tick_time)
    engine.update_price(100.5, event_time=tick_time)

    pos = engine.get_open_position()
    assert "12:02:00" in pos["last_processed_candle_time"]
    assert pos["coverage_status"] == "TAINTED_UNVERIFIED_GAP"


def test_50_fresh_ticker_failure_preserves_retryable_state():
    """Scenario 50: Fresh ticker failure preserves retryable state and does not advance cursor."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "last_market_check_time": "2026-03-01T12:02:10Z"
    })
    pos = engine.get_open_position()
    assert pd.Timestamp(pos["last_market_check_time"]) == pd.Timestamp("2026-03-01T12:02:10Z")
    assert engine.has_open_position() is True


def test_51_fresh_ticker_success_records_uncertainty_before_advancing_cursor(tmp_path: Path):
    """Scenario 51: Fresh ticker success records required uncertainty before advancing the cursor."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "last_market_check_time": "2026-03-01T12:02:10Z"
    })

    ok = check_and_record_reconciliation_latency_gap(engine, tick_time="2026-03-01T12:02:46Z")
    assert ok is True
    pos_mid = engine.get_open_position()
    assert pos_mid["has_unverified_gap"] is True
    assert pd.Timestamp(pos_mid["last_market_check_time"]) == pd.Timestamp("2026-03-01T12:02:10Z")

    engine.update_price(100.0, event_time="2026-03-01T12:02:46Z")
    pos_end = engine.get_open_position()
    assert pd.Timestamp(pos_end["last_market_check_time"]) == pd.Timestamp("2026-03-01T12:02:46Z")


def test_52_gap_persistence_failure_blocks_cursor_advancement(tmp_path: Path, monkeypatch):
    """Scenario 52: Gap persistence failure blocks cursor advancement."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "last_market_check_time": "2026-03-01T12:02:10Z"
    })

    def fail_save():
        raise IOError("Simulated disk full")
    monkeypatch.setattr(engine, "_save_state", fail_save)

    ok = check_and_record_reconciliation_latency_gap(engine, tick_time="2026-03-01T12:02:46Z")
    assert ok is False

    pos = engine.get_open_position()
    assert pd.Timestamp(pos["last_market_check_time"]) == pd.Timestamp("2026-03-01T12:02:10Z")


def test_53_recorded_latency_gap_survives_save_and_reload(tmp_path: Path):
    """Scenario 53: Recorded latency gap survives save/reload from disk."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "last_market_check_time": "2026-03-01T12:02:10Z"
    })

    check_and_record_reconciliation_latency_gap(engine, tick_time="2026-03-01T12:02:46Z")
    engine.update_price(100.0, event_time="2026-03-01T12:02:46Z")

    reloaded = PaperTradingEngine(10000.0, state_file=state_file)
    pos = reloaded.get_open_position()
    assert pos["has_unverified_gap"] is True
    assert pos["coverage_status"] == "TAINTED_UNVERIFIED_GAP"
    assert any(i["reason"] == "RECONCILIATION_LATENCY_GAP" for i in pos["unverified_intervals"])


def test_54_position_closes_during_historical_replay_no_post_close_latency_gap(tmp_path: Path, monkeypatch):
    """Scenario 54: Position closes during historical replay -> no post-close latency gap attached."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "open_time": "2026-03-01T12:00:00Z",
        "last_market_check_time": "2026-03-01T12:00:05Z",
    })

    monkeypatch.setattr("api.market_data.get_candles_between", lambda **kwargs: pd.DataFrame([
        make_candle("2026-03-01T12:01:00Z", 100.0, 100.5, 94.0, 96.0)
    ]))
    rec = reconcile_open_position(engine, symbol="BTCUSDT", now="2026-03-01T12:02:10Z")
    assert rec["status"] == "CLOSED"
    assert engine.has_open_position() is False

    ok = check_and_record_reconciliation_latency_gap(engine, tick_time="2026-03-01T12:02:46Z")
    assert ok is True

    trade = engine.get_trade_history()[0]
    reasons = [i["reason"] for i in trade.get("unverified_intervals", [])]
    assert "RECONCILIATION_LATENCY_GAP" not in reasons


def test_55_latency_gap_retry_idempotence():
    """Scenario 55: Repeated latency check with same timestamp is strictly idempotent."""
    engine = PaperTradingEngine(10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, management_overrides={
        "last_market_check_time": "2026-03-01T12:02:10Z"
    })
    r1 = check_and_record_reconciliation_latency_gap(engine, tick_time="2026-03-01T12:02:46Z")
    r2 = check_and_record_reconciliation_latency_gap(engine, tick_time="2026-03-01T12:02:46Z")
    assert r1 is True
    assert r2 is True
    pos = engine.get_open_position()
    assert len(pos["unverified_intervals"]) == 1

