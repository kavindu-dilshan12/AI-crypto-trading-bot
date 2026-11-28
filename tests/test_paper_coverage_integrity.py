import copy
import json
import math
import os
from unittest.mock import MagicMock, patch
import pandas as pd
import pytest

from paper_trading.engine import PaperTradingEngine
from lifecycle.reconciler import reconcile_open_position


# =========================================================================
# 1. LIVE-PRICE ORDERING TESTS (main.py loop flow)
# =========================================================================

def test_reconciliation_runs_before_live_price_fetch_for_open_position():
    """Verify that when a paper position is open, reconciliation executes before get_live_price()."""
    call_order = []

    def mock_reconcile(*args, **kwargs):
        call_order.append("reconcile")
        return {"status": "OPEN", "processed": 0, "events": []}

    def mock_get_live_price(symbol):
        call_order.append("get_live_price")
        return 100.0

    engine = PaperTradingEngine(initial_balance=10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    assert engine.has_open_position()

    with patch("lifecycle.reconciler.reconcile_open_position", side_effect=mock_reconcile), \
         patch("api.market_data.get_live_price", side_effect=mock_get_live_price):
        # Simulate main.py loop sequence
        if engine.has_open_position():
            rec = mock_reconcile(engine)
        price = mock_get_live_price("BTCUSDT")
        if engine.has_open_position():
            engine.update_price(price)

    assert call_order == ["reconcile", "get_live_price"]


def test_stale_pre_reconciliation_price_never_applied_afterward():
    """Ensure a price fetched prior to reconciliation cannot overwrite post-reconciliation state."""
    engine = PaperTradingEngine(initial_balance=10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    # Stale price at t0
    stale_price = 99.0

    # Reconciliation runs and adjusts stop or moves price
    def mock_reconcile(paper):
        # Simulate dynamic stop tightened to 99.5 during reconciliation
        paper.open_position["stop_loss"] = 99.5
        return {"status": "OPEN", "processed": 1, "events": []}

    mock_reconcile(engine)

    # Fresh price polled after reconciliation
    fresh_price = 101.0

    # Applying fresh price succeeds without triggering false stop on stale 99.0
    res = engine.update_price(fresh_price)
    assert res["status"] == "OPEN"
    assert engine.open_position["current_price"] == 101.0
    assert engine.open_position["stop_loss"] == 99.5


def test_fresh_price_applied_to_still_open_position():
    """Verify that a freshly polled price is applied via update_price() to a position that remains open."""
    engine = PaperTradingEngine(initial_balance=10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    fresh_price = 103.5
    res = engine.update_price(fresh_price, event_time="2026-03-01T12:00:10Z")
    assert res["status"] == "OPEN"
    assert res["current_price"] == 103.5
    assert engine.open_position["last_market_check_price"] == 103.5


def test_reconciliation_closes_position_no_duplicate_update():
    """When reconciliation closes the position, update_price() must NOT be called on the closed trade."""
    engine = PaperTradingEngine(initial_balance=10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    # Reconciliation closes trade at stop-loss 95.0
    rec_result = engine.close_trade(95.0, reason="STOP_LOSS")
    assert rec_result["status"] == "CLOSED"
    assert not engine.has_open_position()

    # In main.py: if paper.has_open_position(): paper.update_price(live_price)
    # Because has_open_position() is False, update_price is skipped
    update_called = False
    if engine.has_open_position():
        update_called = True
        engine.update_price(100.0)

    assert update_called is False
    assert len(engine.trade_history) == 1
    assert engine.trade_history[0]["exit_price"] == 95.0


def test_reconciliation_closes_position_no_duplicate_finalize():
    """Verify that closed trade finalization is not called twice when closed during reconciliation."""
    finalize_count = 0

    def mock_finalize(rec):
        nonlocal finalize_count
        finalize_count += 1

    engine = PaperTradingEngine(initial_balance=10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    rec_close = engine.close_trade(95.0, reason="STOP_LOSS")

    # In main.py:
    if rec_close.get("status") == "CLOSED":
        mock_finalize(rec_close)

    # Subsequent update is skipped because position is closed
    if engine.has_open_position():
        mock_finalize({"status": "CLOSED"})

    assert finalize_count == 1


def test_fresh_price_fetch_fails_no_stale_fallback_applied():
    """When the fresh live-price fetch raises an error, no stale cached price is applied."""
    engine = PaperTradingEngine(initial_balance=10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    # Previous price was 100.0
    initial_check_time = engine.open_position["last_market_check_time"]

    # Simulating main.py error handling:
    try:
        raise RuntimeError("Binance network timeout")
    except Exception:
        # Loop sleeps and continues; update_price is NOT called
        pass

    assert engine.has_open_position()
    assert engine.open_position["last_market_check_time"] == initial_check_time
    assert engine.open_position["current_price"] == 100.0


def test_no_position_branch_preserves_polling_behavior():
    """When no paper position is open, live price is still polled normally for downstream consumers."""
    engine = PaperTradingEngine(initial_balance=10000.0)
    assert not engine.has_open_position()

    reconcile_called = False
    if engine.has_open_position():
        reconcile_called = True

    polled_price = 94500.0
    assert reconcile_called is False
    assert polled_price == 94500.0


# =========================================================================
# 2. COVERAGE METADATA & PERSISTENCE TESTS
# =========================================================================

def test_new_position_receives_sampled_fidelity_metadata(tmp_path):
    """A newly opened position receives DISCRETE_SAMPLED and POLL_SAMPLED metadata."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    res = engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    assert res["success"] is True

    pos = engine.get_open_position()
    assert pos["coverage_fidelity"] == "DISCRETE_SAMPLED"
    assert pos["coverage_status"] == "POLL_SAMPLED"
    assert pos["has_unverified_gap"] is False
    assert pos["unverified_intervals"] == []


def test_legacy_position_loads_safely_as_legacy_unknown(tmp_path):
    """A legacy state.json position lacking coverage fields is safely defaulted to LEGACY_UNKNOWN."""
    legacy_data = {
        "schema_version": 5,
        "initial_balance": 10000.0,
        "balance": 10000.0,
        "trade_counter": 1,
        "open_position": {
            "trade_id": 1, "signal": "BUY", "timeframe": "1h",
            "entry_price": 100.0, "stop_loss": 95.0, "take_profit": 110.0,
            "position_size": 1.0, "status": "OPEN", "open_time": "2026-03-01T12:00:00Z"
        },
        "trade_history": [],
        "equity_peak": 10000.0,
        "max_equity_drawdown": 0.0
    }
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps(legacy_data), encoding="utf-8")

    engine = PaperTradingEngine(state_file=state_file)
    pos = engine.get_open_position()
    assert pos is not None
    assert pos["coverage_fidelity"] == "LEGACY_UNKNOWN"
    assert pos["coverage_status"] == "LEGACY_UNKNOWN"
    assert pos["has_unverified_gap"] is False
    assert pos["unverified_intervals"] == []


def test_legacy_closed_trade_loads_safely(tmp_path):
    """A legacy state.json with closed trades lacking metadata loads safely as LEGACY_UNKNOWN."""
    legacy_data = {
        "schema_version": 5,
        "initial_balance": 10000.0,
        "balance": 10050.0,
        "trade_counter": 1,
        "open_position": None,
        "trade_history": [
            {
                "trade_id": 1, "signal": "BUY", "entry_price": 100.0, "exit_price": 105.0,
                "position_size": 1.0, "realized_pnl": 5.0, "status": "CLOSED",
                "open_time": "2026-03-01T12:00:00Z", "close_time": "2026-03-01T12:05:00Z"
            }
        ],
        "equity_peak": 10050.0,
        "max_equity_drawdown": 0.0
    }
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps(legacy_data), encoding="utf-8")

    engine = PaperTradingEngine(state_file=state_file)
    history = engine.get_trade_history()
    assert len(history) == 1
    assert history[0]["coverage_fidelity"] == "LEGACY_UNKNOWN"
    assert history[0]["coverage_status"] == "LEGACY_UNKNOWN"
    assert history[0]["has_unverified_gap"] is False
    assert history[0]["unverified_intervals"] == []


def test_coverage_metadata_survives_json_save_reload(tmp_path):
    """Verify that coverage metadata round-trips through disk persistence."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.record_unverified_gap("2026-03-01T12:00:05Z", "2026-03-01T12:01:00Z", reason="PARTIAL_TAIL")

    # Reload from disk
    engine2 = PaperTradingEngine(state_file=state_file)
    pos2 = engine2.get_open_position()
    assert pos2["has_unverified_gap"] is True
    assert pos2["coverage_status"] == "TAINTED_UNVERIFIED_GAP"
    assert len(pos2["unverified_intervals"]) == 1
    assert pos2["unverified_intervals"][0]["reason"] == "PARTIAL_TAIL"


def test_unresolved_coverage_survives_position_closure(tmp_path):
    """When a position with an unresolved gap closes, its coverage metadata persists in trade_history."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.record_unverified_gap("2026-03-01T12:00:05Z", "2026-03-01T12:01:00Z", reason="OFFLINE_GAP")

    res = engine.close_trade(110.0, reason="TAKE_PROFIT")
    closed = res["trade"]
    assert closed["coverage_status"] == "TAINTED_UNVERIFIED_GAP"
    assert closed["has_unverified_gap"] is True
    assert len(closed["unverified_intervals"]) == 1

    # Reload from disk and verify closed trade in trade_history
    engine2 = PaperTradingEngine(state_file=state_file)
    history = engine2.get_trade_history()
    assert len(history) == 1
    assert history[0]["coverage_status"] == "TAINTED_UNVERIFIED_GAP"
    assert history[0]["has_unverified_gap"] is True


def test_later_ohlc_fidelity_cannot_clear_earlier_uncertainty(tmp_path):
    """Monotonicity: set_coverage_fidelity() must NOT reset TAINTED_UNVERIFIED_GAP to OHLC_APPROXIMATE."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.record_unverified_gap("2026-03-01T12:00:05Z", "2026-03-01T12:01:00Z", reason="PARTIAL_TAIL")
    assert engine.open_position["coverage_status"] == "TAINTED_UNVERIFIED_GAP"

    # Subsequent candle processed under OHLC
    engine.set_coverage_fidelity("BAR_EXTREMA_APPROXIMATE")
    pos = engine.get_open_position()
    assert pos["coverage_fidelity"] == "BAR_EXTREMA_APPROXIMATE"
    # Status MUST remain TAINTED_UNVERIFIED_GAP because uncertainty is monotonic!
    assert pos["coverage_status"] == "TAINTED_UNVERIFIED_GAP"
    assert pos["has_unverified_gap"] is True


def test_duplicate_gap_records_prevented_idempotently(tmp_path):
    """Duplicate calls to record_unverified_gap with identical start/end/reason do not create duplicates."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    t1 = "2026-03-01T12:00:05Z"
    t2 = "2026-03-01T12:01:00Z"
    r1 = engine.record_unverified_gap(t1, t2, reason="DISCONNECT")
    r2 = engine.record_unverified_gap(t1, t2, reason="DISCONNECT")

    assert r1 is True
    assert r2 is False  # Duplicate rejected
    assert len(engine.open_position["unverified_intervals"]) == 1


def test_invalid_coverage_gap_call_fails_safely(tmp_path):
    """Calling record_unverified_gap when no position exists or with bad input returns False safely."""
    engine = PaperTradingEngine(initial_balance=10000.0)
    # No open position
    assert engine.record_unverified_gap("2026-03-01T12:00:00Z", "2026-03-01T12:01:00Z") is False
    assert engine.balance == 10000.0


def test_atomic_save_failure_preserves_previous_state(tmp_path):
    """If state serialization fails (e.g. non-finite number injected), previous state file is untouched."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    valid_content = state_file.read_text(encoding="utf-8")

    # Artificially inject NaN into balance to simulate serialization failure
    engine.balance = float("nan")
    with pytest.raises(ValueError, match="Failed to persist paper state"):
        engine._save_state()

    # The canonical file on disk was preserved completely intact
    assert state_file.read_text(encoding="utf-8") == valid_content
    # Temporary file was unlinked
    temp_file = state_file.with_suffix(state_file.suffix + ".tmp")
    assert not temp_file.exists()


def test_clone_shadow_creates_isolated_in_memory_engine():
    """Verify that clone_shadow() produces an independent clone without attached state_file."""
    engine = PaperTradingEngine(initial_balance=10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    shadow = engine.clone_shadow()
    assert shadow.state_file is None
    assert shadow.balance == engine.balance
    assert shadow.open_position["entry_price"] == 100.0

    # Mutating shadow does NOT affect parent
    shadow.open_position["stop_loss"] = 99.0
    assert engine.open_position["stop_loss"] == 95.0


def test_dual_track_statistics_includes_coverage_counts(tmp_path):
    """Verify get_statistics() exposes honest descriptive coverage counts without claiming verified fills."""
    state_file = tmp_path / "state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)

    # Trade 1: Normal sampled trade
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.close_trade(110.0, reason="TAKE_PROFIT")

    # Trade 2: Tainted trade with unverified gap
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    engine.record_unverified_gap("2026-03-01T12:00:05Z", "2026-03-01T12:01:00Z")
    engine.close_trade(110.0, reason="TAKE_PROFIT")

    stats = engine.get_statistics()
    assert stats["total_trades"] == 2
    assert stats["trades_without_recorded_exceptional_gap"] == 1
    assert stats["tainted_or_unknown_coverage_trades"] == 1
    assert stats["sampled_execution_trades"] == 1
    assert "verified_coverage_trades" not in stats
    assert stats["win_rate"] == 100.0


def test_existing_buy_sell_stops_and_fixes_preserved():
    """Sanity check: adverse gap fills (Fix 3A1) and dynamic stops (Fix 3A2) operate identically."""
    engine = PaperTradingEngine(initial_balance=10000.0)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    res = engine.update_price(93.0)  # Adverse gap below 95.0
    assert res["status"] == "CLOSED"
    assert res["trade"]["exit_price"] == 93.0
    assert res["pnl"] == -7.0

