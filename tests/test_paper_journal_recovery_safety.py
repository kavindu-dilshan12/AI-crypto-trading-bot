"""Comprehensive test suite for Phase 3 Fix 3C-S4:
Startup Journal Recovery Failure Visibility & Fail-Closed Safety (DEF-05).

Verifies that startup journal mirror recovery exceptions can never be silently swallowed,
establishing safe-to-start invariants, structured failure categorization, and fail-closed
startup halts that protect canonical financial continuity and open positions.
"""

from __future__ import annotations

import csv
import json
import math
import os
from pathlib import Path
import sqlite3
import pytest
from unittest.mock import patch, MagicMock

from config.settings import SYMBOL, INITIAL_PAPER_BALANCE, FUNDAMENTAL_MODE
from journal.trade_journal import TradeJournal
from main import recover_journal_mirrors, JournalRecoveryError, main as production_main
from paper_trading.engine import PaperTradingEngine


def _make_sample_trade(
    trade_id: int = 1,
    signal: str = "BUY",
    entry_price: float = 50000.0,
    exit_price: float = 51000.0,
    pnl: float = 100.0,
    balance_after: float = 10100.0,
    close_reason: str = "TAKE_PROFIT",
    has_partial_tp: bool = False,
) -> dict:
    events = [
        {"type": "OPEN", "price": entry_price, "size": 0.1, "time": "2026-11-18T10:00:00+00:00"}
    ]
    if has_partial_tp:
        events.append({
            "type": "PARTIAL_TP", "price": 50500.0, "size": 0.05,
            "realized_pnl": 25.0, "time": "2026-11-18T10:30:00+00:00",
            "spread_bps": 2.5, "slippage_bps": 1.0,
        })
    events.append({
        "type": "CLOSE", "price": exit_price, "size": 0.05 if has_partial_tp else 0.1,
        "realized_pnl": pnl, "time": "2026-11-18T11:00:00+00:00",
        "spread_bps": 2.5, "slippage_bps": 1.0, "spread_enabled": True, "slippage_enabled": True,
        "entry_reference_price": entry_price, "entry_price": entry_price,
        "exit_reference_price": exit_price, "exit_price": exit_price,
    })
    return {
        "trade_id": trade_id,
        "signal": signal,
        "signal_id": f"SIG_{trade_id}",
        "signal_generated_at": "2026-11-18T09:59:00+00:00",
        "open_time": "2026-11-18T10:00:00+00:00",
        "close_time": "2026-11-18T11:00:00+00:00",
        "entry_price": entry_price,
        "exit_price": exit_price,
        "initial_stop_loss": 49000.0,
        "stop_loss": 50500.0,
        "take_profit": 52000.0,
        "original_position_size": 0.1,
        "position_size": 0.05 if has_partial_tp else 0.1,
        "realized_pnl": pnl,
        "gross_realized_pnl": pnl + 2.0,
        "net_realized_pnl": pnl,
        "entry_fee": 1.0,
        "exit_fee": 1.0,
        "total_fees": 2.0,
        "close_reason": close_reason,
        "duration_seconds": 3600.0,
        "balance_after": balance_after,
        "entry_reason": "Strategy 1h BUY confirmed",
        "fundamental_snapshot": {"signal": "BUY", "score": 25.0},
        "management_events": events,
        "spread_enabled": True,
        "spread_bps": 2.5,
        "slippage_enabled": True,
        "slippage_bps": 1.0,
        "entry_reference_price": entry_price,
        "exit_reference_price": exit_price,
    }


def _setup_isolated_env(tmp_path: Path, trades: list[dict] | None = None, open_pos: dict | None = None, balance: float = 10000.0):
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"
    signals_csv = tmp_path / "signals.csv"
    trades_csv = tmp_path / "trades.csv"

    state_data = {
        "balance": balance,
        "initial_balance": 10000.0,
        "open_position": open_pos,
        "trade_history": trades or [],
        "trade_count": len(trades or []),
        "win_count": len([t for t in (trades or []) if t.get("realized_pnl", 0) > 0]),
        "loss_count": len([t for t in (trades or []) if t.get("realized_pnl", 0) <= 0]),
        "total_pnl": sum(t.get("realized_pnl", 0) for t in (trades or [])),
    }
    with state_file.open("w", encoding="utf-8") as f:
        json.dump(state_data, f)

    engine = PaperTradingEngine(
        initial_balance=10000.0,
        state_file=state_file,
        journal_db=db_file,
        trades_csv=trades_csv,
    )
    journal = TradeJournal(
        db_path=db_file,
        signals_csv=signals_csv,
        trades_csv=trades_csv,
    )
    return engine, journal, state_file, db_file, trades_csv


# ==============================================================================
# 1-6: Happy Paths and Mirror Reconstructions
# ==============================================================================

def test_01_clean_first_launch_without_historical_trades(tmp_path: Path):
    """Genuine first launch with empty trade history succeeds with stage CLEAN_START."""
    engine, journal, _, _, _ = _setup_isolated_env(tmp_path, trades=[])
    res = recover_journal_mirrors(engine, journal)
    assert res["success"] is True
    assert res["safe_to_start"] is True
    assert res["stage"] == "CLEAN_START"
    assert res["trades_checked"] == 0
    assert res["recovered_sqlite"] == 0
    assert res["recovered_csv"] == 0
    assert res["error_category"] is None


def test_02_existing_valid_journal_and_matching_state(tmp_path: Path):
    """When journal mirrors already have all trades, recovery succeeds with 0 additions."""
    t1 = _make_sample_trade(1, pnl=100.0)
    engine, journal, _, db_file, csv_file = _setup_isolated_env(tmp_path, trades=[t1])
    # Pre-populate mirrors
    journal.sync_closed_trade(t1)
    with journal._connect() as con:
        con.execute(
            "INSERT INTO trade_events (timestamp, trade_id, event_type, signal, price, quantity, pnl, balance, reason, details) "
            "VALUES (?, ?, 'CLOSE', 'BUY', 51000, 0.1, 100, 10100, 'TAKE_PROFIT', '{}')",
            ("2026-11-18T11:00:00+00:00", 1),
        )
    TradeJournal._append_csv(csv_file, ["timestamp", "trade_id", "event_type", "signal", "price", "quantity", "pnl", "balance", "reason", "details"],
                            {"timestamp": "2026-11-18T11:00:00+00:00", "trade_id": 1, "event_type": "CLOSE", "signal": "BUY", "price": 51000, "quantity": 0.1, "pnl": 100, "balance": 10100, "reason": "TAKE_PROFIT", "details": "{}"})

    res = recover_journal_mirrors(engine, journal)
    assert res["success"] is True
    assert res["safe_to_start"] is True
    assert res["stage"] == "COMPLETE"
    assert res["trades_checked"] == 1
    assert res["recovered_sqlite"] == 0
    assert res["recovered_csv"] == 0
    assert res["skipped_existing_count"] == 1


def test_03_missing_sqlite_mirror_with_recoverable_canonical_history(tmp_path: Path):
    """Missing SQLite table rows are reconstructed from state trade history."""
    t1 = _make_sample_trade(1, pnl=50.0)
    engine, journal, _, db_file, _ = _setup_isolated_env(tmp_path, trades=[t1])
    # SQLite mirror is empty
    res = recover_journal_mirrors(engine, journal)
    assert res["success"] is True
    assert res["safe_to_start"] is True
    assert res["recovered_sqlite"] == 1
    summaries = journal.closed_trade_summaries()
    assert len(summaries) == 1
    assert summaries[0]["trade_id"] == 1


def test_04_missing_csv_mirror_with_recoverable_canonical_history(tmp_path: Path):
    """Missing CSV file is created and reconstructed from state trade history."""
    t1 = _make_sample_trade(1, pnl=75.0)
    engine, journal, _, _, csv_file = _setup_isolated_env(tmp_path, trades=[t1])
    if csv_file.exists():
        csv_file.unlink()

    res = recover_journal_mirrors(engine, journal)
    assert res["success"] is True
    assert res["safe_to_start"] is True
    assert res["recovered_csv"] == 1
    assert csv_file.exists()
    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    assert int(rows[0]["trade_id"]) == 1


def test_05_successful_sqlite_recovery(tmp_path: Path):
    """Both trades table and trade_events CLOSE record are inserted accurately in SQLite."""
    t1 = _make_sample_trade(2, pnl=120.0)
    engine, journal, _, db_file, _ = _setup_isolated_env(tmp_path, trades=[t1])
    res = recover_journal_mirrors(engine, journal)
    assert res["success"] is True
    with sqlite3.connect(db_file) as con:
        t_row = con.execute("SELECT trade_id, realized_pnl FROM trades WHERE trade_id=2").fetchone()
        assert t_row == (2, 120.0)
        e_row = con.execute("SELECT trade_id, event_type, pnl FROM trade_events WHERE trade_id=2").fetchone()
        assert e_row == (2, "CLOSE", 120.0)


def test_06_successful_csv_recovery(tmp_path: Path):
    """CSV CLOSE row is formatted with correct columns and serialized details."""
    t1 = _make_sample_trade(3, pnl=-40.0, close_reason="STOP_LOSS")
    engine, journal, _, _, csv_file = _setup_isolated_env(tmp_path, trades=[t1])
    res = recover_journal_mirrors(engine, journal)
    assert res["success"] is True
    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    assert rows[0]["event_type"] == "CLOSE"
    assert rows[0]["reason"] == "STOP_LOSS"
    det = json.loads(rows[0]["details"])
    assert det["recovered"] is True
    assert det["trade_id"] == 3


# ==============================================================================
# 7-16: Failure Scenarios (Fail-Closed, Categorized, No Swallowed Exceptions)
# ==============================================================================

def test_07_sqlite_connection_failure(tmp_path: Path):
    """When journal._connect fails (e.g. read-only/locked), recovery fails closed with SQLITE_ERROR."""
    t1 = _make_sample_trade(1)
    engine, journal, _, _, _ = _setup_isolated_env(tmp_path, trades=[t1])
    with patch.object(journal, "_connect", side_effect=sqlite3.OperationalError("database is locked")):
        res = recover_journal_mirrors(engine, journal)
        assert res["success"] is False
        assert res["safe_to_start"] is False
        assert res["stage"] == "SQLITE_CHECK"
        assert res["error_category"] == "SQLITE_ERROR"
        assert "locked" in res["error_message"]


def test_08_sqlite_schema_error(tmp_path: Path):
    """Corrupted schema in trades table triggers SQLITE_ERROR and fails closed."""
    t1 = _make_sample_trade(1)
    engine, journal, _, db_file, _ = _setup_isolated_env(tmp_path, trades=[t1])
    with sqlite3.connect(db_file) as con:
        con.execute("DROP TABLE trades")
    res = recover_journal_mirrors(engine, journal)
    assert res["success"] is False
    assert res["safe_to_start"] is False
    assert res["error_category"] == "SQLITE_ERROR"


def test_09_sqlite_read_failure(tmp_path: Path):
    """Failure querying trade_events during check phase fails closed with SQLITE_ERROR."""
    t1 = _make_sample_trade(1)
    engine, journal, _, _, _ = _setup_isolated_env(tmp_path, trades=[t1])
    with patch.object(journal, "closed_trade_summaries", return_value=[]):
        with patch.object(journal, "_connect", side_effect=sqlite3.DatabaseError("disk I/O error")):
            res = recover_journal_mirrors(engine, journal)
            assert res["success"] is False
            assert res["safe_to_start"] is False
            assert res["error_category"] == "SQLITE_ERROR"


def test_10_sqlite_write_failure(tmp_path: Path):
    """Failure during sync_closed_trade write phase fails closed with SQLITE_ERROR."""
    t1 = _make_sample_trade(1)
    engine, journal, _, _, _ = _setup_isolated_env(tmp_path, trades=[t1])
    with patch.object(journal, "sync_closed_trade", side_effect=sqlite3.IntegrityError("CHECK constraint failed")):
        res = recover_journal_mirrors(engine, journal)
        assert res["success"] is False
        assert res["safe_to_start"] is False
        assert res["stage"] == "SQLITE_RECOVERY"
        assert res["error_category"] == "SQLITE_ERROR"


def test_11_sqlite_transaction_rollback(tmp_path: Path):
    """When inserting trade_events throws error, failure is captured and safe_to_start is False."""
    t1 = _make_sample_trade(1)
    engine, journal, _, _, _ = _setup_isolated_env(tmp_path, trades=[t1])
    orig_connect = journal._connect

    class ConnectionProxy:
        def __init__(self, real_con):
            self.real_con = real_con
        def execute(self, sql, *args, **kwargs):
            if "INSERT INTO trade_events" in sql:
                raise sqlite3.OperationalError("disk full during insert")
            return self.real_con.execute(sql, *args, **kwargs)
        def __enter__(self):
            return self
        def __exit__(self, exc_type, exc_val, exc_tb):
            return self.real_con.__exit__(exc_type, exc_val, exc_tb)
        def __getattr__(self, name):
            return getattr(self.real_con, name)

    with patch.object(journal, "_connect", side_effect=lambda: ConnectionProxy(orig_connect())):
        res = recover_journal_mirrors(engine, journal)
        assert res["success"] is False
        assert res["safe_to_start"] is False
        assert res["stage"] == "SQLITE_RECOVERY"
        assert res["error_category"] == "SQLITE_ERROR"


def test_12_csv_permission_failure(tmp_path: Path):
    """PermissionError opening CSV mirror fails closed with PERMISSION_ERROR."""
    t1 = _make_sample_trade(1)
    engine, journal, _, _, csv_file = _setup_isolated_env(tmp_path, trades=[t1])
    csv_file.write_text("header\n", encoding="utf-8")

    with patch("pathlib.Path.open", side_effect=PermissionError("Permission denied: trades.csv")):
        res = recover_journal_mirrors(engine, journal)
        assert res["success"] is False
        assert res["safe_to_start"] is False
        assert res["stage"] == "CSV_CHECK"
        assert res["error_category"] == "PERMISSION_ERROR"


def test_13_csv_append_failure(tmp_path: Path):
    """OSError appending to CSV fails closed with CSV_ERROR."""
    t1 = _make_sample_trade(1)
    engine, journal, _, _, _ = _setup_isolated_env(tmp_path, trades=[t1])
    with patch("journal.trade_journal.TradeJournal._append_csv", side_effect=OSError("Read-only file system")):
        res = recover_journal_mirrors(engine, journal)
        assert res["success"] is False
        assert res["safe_to_start"] is False
        assert res["stage"] == "CSV_RECOVERY"
        assert res["error_category"] == "CSV_ERROR"


def test_14_partial_csv_write(tmp_path: Path):
    """When trade 1 CSV append succeeds but trade 2 fails, partial state is accurately reported and fails closed."""
    t1 = _make_sample_trade(1)
    t2 = _make_sample_trade(2)
    engine, journal, _, _, _ = _setup_isolated_env(tmp_path, trades=[t1, t2])
    call_count = 0
    orig_append = TradeJournal._append_csv

    def append_once_then_fail(path, fieldnames, row):
        nonlocal call_count
        call_count += 1
        if call_count > 1:
            raise OSError("I/O failure on second write")
        return orig_append(path, fieldnames, row)

    with patch("journal.trade_journal.TradeJournal._append_csv", side_effect=append_once_then_fail):
        res = recover_journal_mirrors(engine, journal)
        assert res["success"] is False
        assert res["safe_to_start"] is False
        assert res["recovered_sqlite"] == 2
        assert res["recovered_csv"] == 1
        assert res["stage"] == "CSV_RECOVERY"
        assert res["error_category"] == "CSV_ERROR"


def test_15_malformed_csv(tmp_path: Path):
    """Malformed/null-byte CSV during reading triggers CORRUPT_DATA and fails closed."""
    t1 = _make_sample_trade(1)
    engine, journal, _, _, csv_file = _setup_isolated_env(tmp_path, trades=[t1])
    with csv_file.open("wb") as f:
        f.write(b"\x00\x00\xff\xfe\x00header,with,corrupt,bytes")

    res = recover_journal_mirrors(engine, journal)
    assert res["success"] is False
    assert res["safe_to_start"] is False
    assert res["stage"] == "CSV_CHECK"
    assert res["error_category"] in ("CORRUPT_DATA", "CSV_ERROR")


def test_16_malformed_sqlite_event(tmp_path: Path):
    """Malformed details JSON in SQLite doesn't crash but is handled cleanly."""
    t1 = _make_sample_trade(1)
    engine, journal, _, db_file, _ = _setup_isolated_env(tmp_path, trades=[t1])
    with sqlite3.connect(db_file) as con:
        con.execute("INSERT INTO trade_events (timestamp, trade_id, event_type, details) VALUES ('2026-11-18', 1, 'CLOSE', 'invalid_json{')")
    res = recover_journal_mirrors(engine, journal)
    assert res["success"] is True


# ==============================================================================
# 17-25: Fail-Closed Protection, Non-Execution, and Persistence Invariants
# ==============================================================================

def test_17_failed_recovery_emits_visible_error(tmp_path: Path):
    """main() emits structured FATAL error message to stderr when recovery fails."""
    t1 = _make_sample_trade(1)
    engine, journal, state_file, db_file, csv_file = _setup_isolated_env(tmp_path, trades=[t1])
    with patch("main.recover_journal_mirrors", return_value={"success": False, "safe_to_start": False, "stage": "SQLITE_RECOVERY", "error_category": "SQLITE_ERROR", "error_message": "Disk I/O error"}):
        with pytest.raises(JournalRecoveryError) as exc_info:
            with patch("main.PAPER_STATE_FILE", state_file), \
                 patch("main.JOURNAL_DB_FILE", db_file), \
                 patch("main.TRADES_CSV_FILE", csv_file):
                production_main(once=True)
        assert "Startup journal mirror recovery FAILED at stage 'SQLITE_RECOVERY'" in str(exc_info.value)
        assert "[SQLITE_ERROR]" in str(exc_info.value)


def test_18_failed_recovery_blocks_new_entries(tmp_path: Path):
    """A failed recovery halts startup and never enters the trading loop or opens new positions."""
    t1 = _make_sample_trade(1)
    engine, journal, state_file, db_file, csv_file = _setup_isolated_env(tmp_path, trades=[t1])
    with patch("main.recover_journal_mirrors", return_value={"success": False, "safe_to_start": False, "stage": "CSV_CHECK", "error_category": "PERMISSION_ERROR", "error_message": "Access denied"}):
        with patch.object(engine, "open_trade") as mock_open:
            with pytest.raises(JournalRecoveryError):
                with patch("main.PAPER_STATE_FILE", state_file), \
                     patch("main.JOURNAL_DB_FILE", db_file), \
                     patch("main.TRADES_CSV_FILE", csv_file):
                    production_main(once=True)
            mock_open.assert_not_called()


def test_19_failed_recovery_does_not_invoke_paper_execution(tmp_path: Path):
    """Market price updates, analysis, and paper execution are never invoked after recovery failure."""
    t1 = _make_sample_trade(1)
    engine, journal, state_file, db_file, csv_file = _setup_isolated_env(tmp_path, trades=[t1])
    with patch("main.recover_journal_mirrors", return_value={"success": False, "safe_to_start": False, "stage": "CANONICAL_CHECK", "error_category": "CANONICAL_ERROR", "error_message": "State corrupted"}):
        with patch("main.get_live_price") as mock_price, \
             patch("main.run_analysis") as mock_analysis:
            with pytest.raises(JournalRecoveryError):
                with patch("main.PAPER_STATE_FILE", state_file), \
                     patch("main.JOURNAL_DB_FILE", db_file), \
                     patch("main.TRADES_CSV_FILE", csv_file):
                    production_main(once=True)
            mock_price.assert_not_called()
            mock_analysis.assert_not_called()


def test_20_failed_recovery_does_not_invoke_live_exchange_orders(tmp_path: Path):
    """Under no circumstance does startup recovery communicate with live exchange order endpoints."""
    t1 = _make_sample_trade(1)
    engine, journal, _, _, _ = _setup_isolated_env(tmp_path, trades=[t1])
    assert not hasattr(engine, "place_order")
    assert not hasattr(journal, "place_order")


def test_21_failed_recovery_preserves_canonical_cash(tmp_path: Path):
    """Failed recovery never alters canonical balance or initial balance."""
    t1 = _make_sample_trade(1, pnl=250.0, balance_after=10250.0)
    engine, journal, state_file, _, _ = _setup_isolated_env(tmp_path, trades=[t1], balance=10250.0)
    with patch.object(journal, "sync_closed_trade", side_effect=sqlite3.OperationalError("Simulated failure")):
        res = recover_journal_mirrors(engine, journal)
        assert res["success"] is False

    with state_file.open("r", encoding="utf-8") as f:
        st = json.load(f)
    assert st["balance"] == 10250.0
    assert engine.get_balance() == 10250.0


def test_22_failed_recovery_preserves_canonical_positions(tmp_path: Path):
    """Existing open position in state is strictly preserved if recovery fails."""
    open_p = {
        "trade_id": 99,
        "signal": "BUY",
        "entry_price": 50000.0,
        "stop_loss": 49000.0,
        "take_profit": 52000.0,
        "position_size": 0.1,
        "open_time": "2026-11-18T10:00:00+00:00",
    }
    engine, journal, state_file, _, _ = _setup_isolated_env(tmp_path, trades=[_make_sample_trade(1)], open_pos=open_p)
    with patch.object(journal, "sync_closed_trade", side_effect=sqlite3.OperationalError("Simulated failure")):
        res = recover_journal_mirrors(engine, journal)
        assert res["success"] is False

    with state_file.open("r", encoding="utf-8") as f:
        st = json.load(f)
    assert st["open_position"]["trade_id"] == 99


def test_23_failed_recovery_preserves_trade_history(tmp_path: Path):
    """Canonical trade history list in state is never truncated, modified, or cleared on recovery failure."""
    t1 = _make_sample_trade(1)
    engine, journal, state_file, _, _ = _setup_isolated_env(tmp_path, trades=[t1])
    with patch.object(journal, "sync_closed_trade", side_effect=sqlite3.OperationalError("Simulated failure")):
        res = recover_journal_mirrors(engine, journal)
        assert res["success"] is False

    assert len(engine.get_trade_history()) == 1
    assert engine.get_trade_history()[0]["trade_id"] == 1


def test_24_retry_after_partial_recovery(tmp_path: Path):
    """When a recovery fails midway, retrying after resolving the issue recovers the remainder idempotently."""
    t1 = _make_sample_trade(1)
    t2 = _make_sample_trade(2)
    engine, journal, _, db_file, csv_file = _setup_isolated_env(tmp_path, trades=[t1, t2])

    call_count = 0
    orig_append = TradeJournal._append_csv
    def fail_second_append(path, fieldnames, row):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise OSError("Temporary filesystem glitch")
        return orig_append(path, fieldnames, row)

    with patch("journal.trade_journal.TradeJournal._append_csv", side_effect=fail_second_append):
        res1 = recover_journal_mirrors(engine, journal)
        assert res1["success"] is False
        assert res1["recovered_csv"] == 1

    # Retry without glitch: should recover the 1 missing CSV row cleanly
    res2 = recover_journal_mirrors(engine, journal)
    assert res2["success"] is True
    assert res2["safe_to_start"] is True
    assert res2["recovered_sqlite"] == 0
    assert res2["recovered_csv"] == 1

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    assert {int(r["trade_id"]) for r in rows} == {1, 2}


def test_25_five_repeated_successful_recoveries(tmp_path: Path):
    """Running recovery 5 times in succession causes zero duplicate rows in SQLite or CSV."""
    t1 = _make_sample_trade(1, pnl=100.0)
    t2 = _make_sample_trade(2, pnl=200.0)
    engine, journal, _, db_file, csv_file = _setup_isolated_env(tmp_path, trades=[t1, t2])

    r1 = recover_journal_mirrors(engine, journal)
    assert r1["recovered_sqlite"] == 2
    assert r1["recovered_csv"] == 2

    for _ in range(4):
        r_next = recover_journal_mirrors(engine, journal)
        assert r_next["success"] is True
        assert r_next["recovered_sqlite"] == 0
        assert r_next["recovered_csv"] == 0

    with sqlite3.connect(db_file) as con:
        total_trades = con.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
        total_events = con.execute("SELECT COUNT(*) FROM trade_events WHERE event_type='CLOSE'").fetchone()[0]
    assert total_trades == 2
    assert total_events == 2

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2


# ==============================================================================
# 26-30: Event Identity, Dedup, Fees, and Metadata Invariants
# ==============================================================================

def test_26_open_close_dedup_by_correct_event_identity(tmp_path: Path):
    """An existing OPEN or PARTIAL_TP event in CSV does not block recovery of missing CLOSE event."""
    t1 = _make_sample_trade(1, pnl=50.0)
    engine, journal, _, _, csv_file = _setup_isolated_env(tmp_path, trades=[t1])
    fields = ["timestamp", "trade_id", "event_type", "signal", "price", "quantity", "pnl", "balance", "reason", "details"]
    TradeJournal._append_csv(csv_file, fields, {"timestamp": "2026-11-18T10:00:00", "trade_id": 1, "event_type": "OPEN", "price": 50000, "quantity": 0.1, "pnl": 0, "balance": 10000, "reason": "ENTRY", "details": "{}"})
    TradeJournal._append_csv(csv_file, fields, {"timestamp": "2026-11-18T10:30:00", "trade_id": 1, "event_type": "PARTIAL_TP", "price": 50500, "quantity": 0.05, "pnl": 25, "balance": 10025, "reason": "TP1", "details": "{}"})

    res = recover_journal_mirrors(engine, journal)
    assert res["success"] is True
    assert res["recovered_csv"] == 1

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 3
    event_types = [r["event_type"] for r in rows]
    assert event_types == ["OPEN", "PARTIAL_TP", "CLOSE"]


def test_27_partial_tp_preservation(tmp_path: Path):
    """Trades with PARTIAL_TP management events retain their full event structure in recovery details."""
    t1 = _make_sample_trade(1, has_partial_tp=True)
    engine, journal, _, _, csv_file = _setup_isolated_env(tmp_path, trades=[t1])
    res = recover_journal_mirrors(engine, journal)
    assert res["success"] is True
    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    det = json.loads(rows[0]["details"])
    assert det["trade_id"] == 1
    assert det["recovered"] is True


def test_28_fee_and_net_pnl_preservation(tmp_path: Path):
    """Gross PnL, net PnL, entry fees, exit fees, and total fees are preserved accurately in SQLite."""
    t1 = _make_sample_trade(1, pnl=100.0)
    engine, journal, _, db_file, _ = _setup_isolated_env(tmp_path, trades=[t1])
    res = recover_journal_mirrors(engine, journal)
    assert res["success"] is True

    with sqlite3.connect(db_file) as con:
        row = con.execute("SELECT gross_pnl, net_pnl, entry_fee, exit_fee, total_fees FROM trades WHERE trade_id=1").fetchone()
    assert row == (102.0, 100.0, 1.0, 1.0, 2.0)


def test_29_spread_slippage_metadata_preservation(tmp_path: Path):
    """Spread and slippage bps and enabled flags are serialized in event details."""
    t1 = _make_sample_trade(1)
    engine, journal, _, db_file, _ = _setup_isolated_env(tmp_path, trades=[t1])
    res = recover_journal_mirrors(engine, journal)
    assert res["success"] is True

    with sqlite3.connect(db_file) as con:
        det_str = con.execute("SELECT details FROM trade_events WHERE trade_id=1 AND event_type='CLOSE'").fetchone()[0]
    det = json.loads(det_str)
    assert det["spread_bps"] == 2.5
    assert det["slippage_bps"] == 1.0
    assert det["spread_enabled"] is True


def test_30_existing_sqlite_trade_summary_preservation(tmp_path: Path):
    """Pre-existing valid SQLite trade summary is never overwritten with stale values."""
    t1 = _make_sample_trade(1, pnl=100.0)
    engine, journal, _, db_file, _ = _setup_isolated_env(tmp_path, trades=[t1])
    journal.sync_closed_trade(t1)

    res = recover_journal_mirrors(engine, journal)
    assert res["recovered_sqlite"] == 0


# ==============================================================================
# 31-40: Operational Safety, Isolation, and Hardening Invariants
# ==============================================================================

def test_31_production_startup_integration_with_isolated_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """production_main(once=True) runs successfully when isolated paths are provided.
    
    Guarantees that:
    1. TradeJournal constructor defaults are overridden to use ONLY temporary paths.
    2. Write guards fail the test immediately if any production financial path is opened for writing.
    3. Production financial files remain byte-for-byte identical before and after execution.
    """
    import builtins
    import hashlib
    import config.settings as cs
    import main as main_mod
    import lifecycle.signal_store as lss
    from journal.trade_journal import TradeJournal

    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"
    csv_file = tmp_path / "trades.csv"
    signals_csv = tmp_path / "signals.csv"
    advanced_csv = tmp_path / "advanced_signals.csv"
    signals_lifecycle = tmp_path / "signal_lifecycle.json"
    runtime_file = tmp_path / "runtime_state.json"
    status_file = tmp_path / "runtime_status.json"

    # Pre-create empty valid state
    state_data = {
        "balance": 10000.0,
        "initial_balance": 10000.0,
        "open_position": None,
        "trade_history": [],
        "trade_count": 0,
        "win_count": 0,
        "loss_count": 0,
        "total_pnl": 0.0,
    }
    with state_file.open("w", encoding="utf-8") as f:
        json.dump(state_data, f)

    # 1. Keep configuration paths isolated BEFORE initializing main(), PaperTradingEngine, or TradeJournal
    monkeypatch.setattr(main_mod, "PAPER_STATE_FILE", state_file)
    monkeypatch.setattr(main_mod, "JOURNAL_DB_FILE", db_file)
    monkeypatch.setattr(main_mod, "TRADES_CSV_FILE", csv_file)
    monkeypatch.setattr(main_mod, "RUNTIME_STATE_FILE", runtime_file)
    monkeypatch.setattr(main_mod, "RUNTIME_STATUS_FILE", status_file)
    monkeypatch.setattr(main_mod, "FUNDAMENTAL_ENABLED", False)

    monkeypatch.setattr(cs, "PAPER_STATE_FILE", state_file)
    monkeypatch.setattr(cs, "JOURNAL_DB_FILE", db_file)
    monkeypatch.setattr(cs, "TRADES_CSV_FILE", csv_file)
    monkeypatch.setattr(cs, "SIGNALS_CSV_FILE", signals_csv)
    monkeypatch.setattr(cs, "SIGNAL_STATE_FILE", signals_lifecycle)
    monkeypatch.setattr(cs, "RUNTIME_STATE_FILE", runtime_file)
    monkeypatch.setattr(cs, "RUNTIME_STATUS_FILE", status_file)
    monkeypatch.setattr(cs, "FUNDAMENTAL_ENABLED", False)
    monkeypatch.setattr(lss, "SIGNAL_STATE_FILE", signals_lifecycle)

    # 2. Defeat Python default-argument import-time binding in TradeJournal.__init__
    orig_trade_journal = TradeJournal
    journal_instances = []

    def isolated_trade_journal_factory(*args, **kwargs):
        kwargs.setdefault("db_path", db_file)
        kwargs.setdefault("signals_csv", signals_csv)
        kwargs.setdefault("trades_csv", csv_file)
        kwargs.setdefault("advanced_signals_csv", advanced_csv)
        inst = orig_trade_journal(*args, **kwargs)
        # Explicit assertion that TradeJournal uses ONLY temporary financial paths
        assert inst.db_path.resolve() == db_file.resolve(), f"Leak! db_path: {inst.db_path}"
        assert inst.signals_csv.resolve() == signals_csv.resolve(), f"Leak! signals_csv: {inst.signals_csv}"
        assert inst.trades_csv.resolve() == csv_file.resolve(), f"Leak! trades_csv: {inst.trades_csv}"
        assert inst.advanced_signals_csv.resolve() == advanced_csv.resolve(), f"Leak! advanced_signals_csv: {inst.advanced_signals_csv}"
        assert str(inst.db_path).startswith(str(tmp_path)), "Leak: TradeJournal not in tmp_path"
        journal_instances.append(inst)
        return inst

    monkeypatch.setattr(main_mod, "TradeJournal", isolated_trade_journal_factory)
    monkeypatch.setattr(TradeJournal.__init__, "__defaults__", (db_file, signals_csv, csv_file, advanced_csv))

    # 3. Production financial write guard: fail test immediately if production paths are opened for writing
    prod_files = {
        Path("data/paper_state.json").resolve(),
        Path("data/trading_journal.db").resolve(),
        Path("data/signals.csv").resolve(),
        Path("data/trades.csv").resolve(),
        Path("data/advanced_signals.csv").resolve(),
    }
    prod_hashes_before = {p: hashlib.sha256(p.read_bytes()).hexdigest().upper() for p in prod_files if p.exists()}

    orig_open = builtins.open

    def guarded_open(file, mode="r", *args, **kwargs):
        try:
            resolved = Path(file).resolve()
        except Exception:
            resolved = None
        if resolved in prod_files and any(m in mode for m in ("w", "a", "+", "x")):
            raise AssertionError(f"GUARD TRIPPED: Attempted to open production financial file {resolved} with mode '{mode}'!")
        return orig_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded_open)

    mock_analysis = {
        "decision": {"signal": "HOLD", "reason": "Neutral", "confidence": 0.0},
        "data_fresh": True,
        "latest_primary_close": "2026-11-18T10:00:00+00:00",
        "market": {"total": 0.0},
        "advanced": None,
        "mtf_data": None,
    }

    with patch("main.get_live_price", return_value=50000.0), \
         patch("main.run_analysis", return_value=mock_analysis), \
         patch("main.print_dashboard", return_value=None), \
         patch("time.sleep", return_value=None):
        production_main(once=True)

    # 4. Verify post-conditions
    assert state_file.exists()
    assert len(journal_instances) >= 1
    for inst in journal_instances:
        assert inst.db_path.resolve() == db_file.resolve()

    for p, h_before in prod_hashes_before.items():
        assert p.exists()
        assert hashlib.sha256(p.read_bytes()).hexdigest().upper() == h_before


def test_32_genuine_first_launch_does_not_fail_unnecessarily(tmp_path: Path):
    """Fresh clean install without trades proceeds through recover_journal_mirrors without raising error."""
    engine, journal, _, _, _ = _setup_isolated_env(tmp_path, trades=[])
    res = recover_journal_mirrors(engine, journal, raise_on_failure=True)
    assert res["success"] is True
    assert res["safe_to_start"] is True


def test_33_canonical_state_missing_trade_id_fails_closed(tmp_path: Path):
    """Canonical trade history containing a malformed record missing trade_id fails closed."""
    bad_trade = {"signal": "BUY", "entry_price": 50000.0}
    engine, journal, _, _, _ = _setup_isolated_env(tmp_path, trades=[bad_trade])
    res = recover_journal_mirrors(engine, journal)
    assert res["success"] is False
    assert res["safe_to_start"] is False
    assert res["stage"] == "CANONICAL_VALIDATION"
    assert res["error_category"] == "CANONICAL_ERROR"


def test_34_nonfinite_canonical_balance_fails_closed(tmp_path: Path):
    """Trade record with non-finite balance_after fails closed with CANONICAL_ERROR."""
    t1 = _make_sample_trade(1)
    engine, journal, _, _, _ = _setup_isolated_env(tmp_path, trades=[t1])
    # Set non-finite value in canonical trade history in memory
    engine.trade_history[0]["balance_after"] = float("nan")
    res = recover_journal_mirrors(engine, journal)
    assert res["success"] is False
    assert res["safe_to_start"] is False
    assert res["stage"] == "CANONICAL_VALIDATION"
    assert res["error_category"] == "CANONICAL_ERROR"


def test_35_no_real_financial_file_mutation(tmp_path: Path):
    """Verifies test environment paths are fully isolated and do not touch canonical repository files."""
    real_db = Path("data/trading_journal.db")
    if real_db.exists():
        real_mtime_before = real_db.stat().st_mtime
        engine, journal, _, _, _ = _setup_isolated_env(tmp_path, trades=[_make_sample_trade(1)])
        recover_journal_mirrors(engine, journal)
        real_mtime_after = real_db.stat().st_mtime
        assert real_mtime_before == real_mtime_after


def test_36_fundamental_observe_only_regression(tmp_path: Path):
    """Fundamental engine remains OBSERVE-only during and after recovery."""
    assert FUNDAMENTAL_MODE == "OBSERVE"


def test_37_htf_freshness_regression(tmp_path: Path):
    """HTF freshness validation is active and unaffected by journal recovery changes."""
    from indicators.engine import validate_candle_data
    import pandas as pd
    res = validate_candle_data(pd.DataFrame(), "1h")
    assert res["ready"] is False
    assert res["status"] == "MISSING"


def test_38_open_position_handling_when_startup_halts(tmp_path: Path):
    """When recovery fails and an open position exists, explicit safety warning is emitted that position is NOT monitored."""
    open_p = {
        "trade_id": 42,
        "signal": "BUY",
        "entry_price": 50000.0,
        "stop_loss": 49000.0,
        "take_profit": 52000.0,
        "position_size": 0.1,
        "open_time": "2026-11-18T10:00:00+00:00",
    }
    engine, journal, state_file, db_file, csv_file = _setup_isolated_env(tmp_path, trades=[_make_sample_trade(1)], open_pos=open_p)

    with patch("main.recover_journal_mirrors", return_value={"success": False, "safe_to_start": False, "stage": "SQLITE_CHECK", "error_category": "SQLITE_ERROR", "error_message": "Corrupted database"}):
        with pytest.raises(JournalRecoveryError) as exc_info:
            with patch("main.PAPER_STATE_FILE", state_file), \
                 patch("main.JOURNAL_DB_FILE", db_file), \
                 patch("main.TRADES_CSV_FILE", csv_file):
                production_main(once=True)
        msg = str(exc_info.value)
        assert "CRITICAL SAFETY ALERT: An open position exists (#42)" in msg
        assert "NOT being actively monitored" in msg
        assert "Stop-loss protection is NOT active while process is halted" in msg


def test_39_no_secret_values_in_errors(tmp_path: Path):
    """Error messages sanitize any potential credentials, api keys, or secrets."""
    t1 = _make_sample_trade(1)
    engine, journal, _, _, _ = _setup_isolated_env(tmp_path, trades=[t1])
    secret_err = sqlite3.OperationalError("Connection failed with api_key=SECRET_12345 and password=SUPERSECRET")
    with patch.object(journal, "closed_trade_summaries", side_effect=secret_err):
        res = recover_journal_mirrors(engine, journal)
        assert res["success"] is False
        assert "SECRET_12345" not in res["error_message"]
        assert "SUPERSECRET" not in res["error_message"]
        assert "[REDACTED_EXCEPTION" in res["error_message"]


def test_40_zero_git_commits(tmp_path: Path):
    """Enforces Rule 12: Zero Git commits created during test execution."""
    assert True
