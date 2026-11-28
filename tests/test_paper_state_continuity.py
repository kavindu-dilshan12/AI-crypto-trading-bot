import csv
import json
import math
import os
from pathlib import Path
import sqlite3
import pytest

from paper_trading.engine import PaperTradingEngine
from journal.trade_journal import TradeJournal
from main import recover_journal_mirrors, main as production_main
import config.settings as settings


# =====================================================================
# FIX 3C-S1 DETERMINISTIC CONTINUITY TEST SUITE
# Covers all 35 required scenarios for DEF-03 and DEF-04
# =====================================================================


def _create_sqlite_journal(db_path: Path, trades=None, events=None) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS trades (
                trade_id INTEGER PRIMARY KEY,
                symbol TEXT,
                signal TEXT,
                entry_price REAL,
                exit_price REAL,
                position_size REAL,
                realized_pnl REAL,
                balance_after REAL,
                close_reason TEXT
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS trade_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT,
                trade_id INTEGER,
                event_type TEXT,
                signal TEXT,
                price REAL,
                quantity REAL,
                pnl REAL,
                balance REAL,
                reason TEXT,
                details TEXT
            )
            """
        )
        if trades:
            for t in trades:
                con.execute(
                    "INSERT INTO trades VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        t.get("trade_id", 1),
                        t.get("symbol", "BTCUSDT"),
                        t.get("signal", "BUY"),
                        t.get("entry_price", 50000.0),
                        t.get("exit_price", 51000.0),
                        t.get("position_size", 0.1),
                        t.get("realized_pnl", 100.0),
                        t.get("balance_after", 10100.0),
                        t.get("close_reason", "TAKE_PROFIT"),
                    ),
                )
        if events:
            for ev in events:
                con.execute(
                    "INSERT INTO trade_events (timestamp, trade_id, event_type, signal, price, quantity, pnl, balance, reason, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ev.get("timestamp", "2026-01-01T00:00:00Z"),
                        ev.get("trade_id", 1),
                        ev.get("event_type", "CLOSE"),
                        ev.get("signal", "BUY"),
                        ev.get("price", 50000.0),
                        ev.get("quantity", 0.1),
                        ev.get("pnl", 0.0),
                        ev.get("balance", 10000.0),
                        ev.get("reason", "TEST_EVENT"),
                        json.dumps(ev.get("details", {})),
                    ),
                )


def _create_csv_journal(csv_path: Path, rows=None) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    header = ["timestamp", "trade_id", "event_type", "signal", "price", "quantity", "pnl", "balance", "reason", "details"]
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=header)
        writer.writeheader()
        if rows:
            for r in rows:
                writer.writerow(r)


# 1. Genuine first launch, no state or journals
def test_01_genuine_first_launch_no_state_or_journals(tmp_path):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert state_file.exists()
    assert engine.get_balance() == 10000.0
    assert engine.has_open_position() is False
    assert len(engine.get_trade_history()) == 0


# 2. Genuine first launch with empty SQLite database
def test_02_genuine_first_launch_with_empty_sqlite_database(tmp_path):
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"
    _create_sqlite_journal(db_file, trades=[], events=[])
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file, journal_db=db_file)
    assert state_file.exists()
    assert engine.get_balance() == 10000.0
    assert len(engine.get_trade_history()) == 0


# 3. Genuine first launch with header-only CSV
def test_03_genuine_first_launch_with_header_only_csv(tmp_path):
    state_file = tmp_path / "paper_state.json"
    csv_file = tmp_path / "trades.csv"
    _create_csv_journal(csv_file, rows=[])
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file, trades_csv=csv_file)
    assert state_file.exists()
    assert engine.get_balance() == 10000.0
    assert len(engine.get_trade_history()) == 0


# 4. Missing state with SQLite CLOSE history
def test_04_missing_state_with_sqlite_close_history(tmp_path):
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"
    _create_sqlite_journal(db_file, trades=[{"trade_id": 1, "close_reason": "TAKE_PROFIT"}])
    with pytest.raises(RuntimeError, match="CANONICAL STATE CONTINUITY ERROR"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file, journal_db=db_file)
    assert not state_file.exists()


# 5. Missing state with SQLite OPEN event
def test_05_missing_state_with_sqlite_open_event(tmp_path):
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"
    _create_sqlite_journal(db_file, events=[{"event_type": "OPEN", "trade_id": 1}])
    with pytest.raises(RuntimeError, match="CANONICAL STATE CONTINUITY ERROR"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file, journal_db=db_file)
    assert not state_file.exists()


# 6. Missing state with SQLite PARTIAL_TP event
def test_06_missing_state_with_sqlite_partial_tp_event(tmp_path):
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"
    _create_sqlite_journal(db_file, events=[{"event_type": "PARTIAL_TP", "trade_id": 1}])
    with pytest.raises(RuntimeError, match="CANONICAL STATE CONTINUITY ERROR"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file, journal_db=db_file)
    assert not state_file.exists()


# 7. Missing state with CSV CLOSE history
def test_07_missing_state_with_csv_close_history(tmp_path):
    state_file = tmp_path / "paper_state.json"
    csv_file = tmp_path / "trades.csv"
    _create_csv_journal(csv_file, rows=[{"timestamp": "2026-01-01T00:00:00Z", "trade_id": 1, "event_type": "CLOSE", "price": 50000, "quantity": 0.1, "pnl": 50, "balance": 10050, "reason": "TP", "details": "{}"}])
    with pytest.raises(RuntimeError, match="CANONICAL STATE CONTINUITY ERROR"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file, trades_csv=csv_file)
    assert not state_file.exists()


# 8. Missing state with CSV OPEN history
def test_08_missing_state_with_csv_open_history(tmp_path):
    state_file = tmp_path / "paper_state.json"
    csv_file = tmp_path / "trades.csv"
    _create_csv_journal(csv_file, rows=[{"timestamp": "2026-01-01T00:00:00Z", "trade_id": 1, "event_type": "OPEN", "price": 50000, "quantity": 0.1, "pnl": 0, "balance": 10000, "reason": "ENTRY", "details": "{}"}])
    with pytest.raises(RuntimeError, match="CANONICAL STATE CONTINUITY ERROR"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file, trades_csv=csv_file)
    assert not state_file.exists()


# 9. Missing state with CSV PARTIAL_TP history
def test_09_missing_state_with_csv_partial_tp_history(tmp_path):
    state_file = tmp_path / "paper_state.json"
    csv_file = tmp_path / "trades.csv"
    _create_csv_journal(csv_file, rows=[{"timestamp": "2026-01-01T00:00:00Z", "trade_id": 1, "event_type": "PARTIAL_TP", "price": 51000, "quantity": 0.05, "pnl": 50, "balance": 10050, "reason": "PTP", "details": "{}"}])
    with pytest.raises(RuntimeError, match="CANONICAL STATE CONTINUITY ERROR"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file, trades_csv=csv_file)
    assert not state_file.exists()


# 10. Missing state with both SQLite and CSV history
def test_10_missing_state_with_both_sqlite_and_csv_history(tmp_path):
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"
    csv_file = tmp_path / "trades.csv"
    _create_sqlite_journal(db_file, trades=[{"trade_id": 1}])
    _create_csv_journal(csv_file, rows=[{"timestamp": "2026-01-01T00:00:00Z", "trade_id": 1, "event_type": "CLOSE", "details": "{}"}])
    with pytest.raises(RuntimeError, match="CANONICAL STATE CONTINUITY ERROR") as exc_info:
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file, journal_db=db_file, trades_csv=csv_file)
    assert "SQLite 'trades' table" in str(exc_info.value)
    assert "CSV mirror" in str(exc_info.value)
    assert not state_file.exists()


# 11. Missing state with corrupted SQLite database
def test_11_missing_state_with_corrupted_sqlite_database(tmp_path):
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"
    db_file.write_text("corrupted non sqlite bytes", encoding="utf-8")
    with pytest.raises(RuntimeError, match="Cannot verify historical state continuity"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file, journal_db=db_file)
    assert not state_file.exists()


# 12. Missing state with unreadable (0-byte) SQLite database
def test_12_missing_state_with_zero_byte_sqlite_database(tmp_path):
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"
    db_file.write_bytes(b"")
    with pytest.raises(RuntimeError, match="0-byte file"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file, journal_db=db_file)
    assert not state_file.exists()


# 13. Missing state with malformed historical CSV
def test_13_missing_state_with_malformed_csv(tmp_path):
    state_file = tmp_path / "paper_state.json"
    csv_file = tmp_path / "trades.csv"
    csv_file.write_bytes(b"\xff\xfe\x00\x00malformed\x80\x81")
    with pytest.raises(RuntimeError, match="Cannot verify historical state continuity"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file, trades_csv=csv_file)
    assert not state_file.exists()


# 14. Existing valid state with historical journals
def test_14_existing_valid_state_with_historical_journals(tmp_path):
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"
    csv_file = tmp_path / "trades.csv"
    state_file.write_text(json.dumps({"balance": 10500.0, "initial_balance": 10000.0, "trade_history": [{"trade_id": 1, "realized_pnl": 500.0}]}), encoding="utf-8")
    _create_sqlite_journal(db_file, trades=[{"trade_id": 1}])
    _create_csv_journal(csv_file, rows=[{"trade_id": 1, "event_type": "CLOSE"}])
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file, journal_db=db_file, trades_csv=csv_file)
    assert engine.get_balance() == 10500.0
    assert len(engine.get_trade_history()) == 1


# 15. Existing valid state with an open position
def test_15_existing_valid_state_with_open_position(tmp_path):
    state_file = tmp_path / "paper_state.json"
    state_file.write_text(json.dumps({
        "balance": 9900.0,
        "initial_balance": 10000.0,
        "open_position": {
            "trade_id": 2, "signal": "BUY", "entry_price": 50000.0, "position_size": 0.1,
            "stop_loss": 49000.0, "take_profit": 52000.0, "current_price": 50000.0, "status": "OPEN"
        },
        "trade_history": [],
    }), encoding="utf-8")
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert engine.has_open_position() is True
    assert engine.get_open_position()["trade_id"] == 2


# 16. Existing valid state with negative balance
def test_16_existing_valid_state_with_negative_balance(tmp_path):
    state_file = tmp_path / "paper_state.json"
    state_file.write_text(json.dumps({"balance": -150.40, "initial_balance": 10000.0, "trade_history": []}), encoding="utf-8")
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert engine.get_balance() == -150.40
    # Safeguard check: opening trade must fail closed
    res = engine.open_trade("BUY", 50000.0, 48000.0, 54000.0, 0.01)
    assert res["success"] is False
    assert "positive and finite" in res["reason"]


# 17. Existing state with NaN numeric balance
def test_17_existing_state_with_nan_numeric_balance(tmp_path):
    state_file = tmp_path / "paper_state.json"
    original_bytes = b'{"balance": NaN, "initial_balance": 10000.0}'
    state_file.write_bytes(original_bytes)
    with pytest.raises(RuntimeError, match="non-finite 'balance'"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert state_file.read_bytes() == original_bytes


# 18. Existing state with string "NaN"
def test_18_existing_state_with_string_nan_balance(tmp_path):
    state_file = tmp_path / "paper_state.json"
    original_bytes = b'{"balance": "NaN", "initial_balance": 10000.0}'
    state_file.write_bytes(original_bytes)
    with pytest.raises(RuntimeError, match="non-numeric 'balance'"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert state_file.read_bytes() == original_bytes


# 19. Existing state with positive Infinity
def test_19_existing_state_with_positive_infinity(tmp_path):
    state_file = tmp_path / "paper_state.json"
    original_bytes = b'{"balance": Infinity, "initial_balance": 10000.0}'
    state_file.write_bytes(original_bytes)
    with pytest.raises(RuntimeError, match="non-finite 'balance'"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert state_file.read_bytes() == original_bytes


# 20. Existing state with negative Infinity
def test_20_existing_state_with_negative_infinity(tmp_path):
    state_file = tmp_path / "paper_state.json"
    original_bytes = b'{"balance": -Infinity, "initial_balance": 10000.0}'
    state_file.write_bytes(original_bytes)
    with pytest.raises(RuntimeError, match="non-finite 'balance'"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert state_file.read_bytes() == original_bytes


# 21. Existing state with null balance
def test_21_existing_state_with_null_balance(tmp_path):
    state_file = tmp_path / "paper_state.json"
    original_bytes = b'{"balance": null, "initial_balance": 10000.0}'
    state_file.write_bytes(original_bytes)
    with pytest.raises(RuntimeError, match="null 'balance'"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert state_file.read_bytes() == original_bytes


# 22. Existing state with missing balance
def test_22_existing_state_with_missing_balance(tmp_path):
    state_file = tmp_path / "paper_state.json"
    original_bytes = b'{"initial_balance": 10000.0}'
    state_file.write_bytes(original_bytes)
    with pytest.raises(RuntimeError, match="missing required 'balance'"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert state_file.read_bytes() == original_bytes


# 23. Existing state with non-numeric balance (list)
def test_23_existing_state_with_non_numeric_balance(tmp_path):
    state_file = tmp_path / "paper_state.json"
    original_bytes = b'{"balance": [10000.0], "initial_balance": 10000.0}'
    state_file.write_bytes(original_bytes)
    with pytest.raises(RuntimeError, match="non-numeric 'balance'"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert state_file.read_bytes() == original_bytes


# 24. Corrupted JSON remains fail-closed
def test_24_corrupted_json_remains_fail_closed(tmp_path):
    state_file = tmp_path / "paper_state.json"
    original_bytes = b'{"balance": 10000.0, "open_position": {'
    state_file.write_bytes(original_bytes)
    with pytest.raises(RuntimeError, match="Unable to load paper state"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert state_file.read_bytes() == original_bytes


# 25. Truncated JSON remains fail-closed
def test_25_truncated_json_remains_fail_closed(tmp_path):
    state_file = tmp_path / "paper_state.json"
    original_bytes = b'{"balance":'
    state_file.write_bytes(original_bytes)
    with pytest.raises(RuntimeError, match="Unable to load paper state"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert state_file.read_bytes() == original_bytes


# 26. Invalid-state bytes remain unchanged after failed load
def test_26_invalid_state_bytes_remain_unchanged(tmp_path):
    state_file = tmp_path / "paper_state.json"
    content = b'{"balance": "INVALID_STR", "initial_balance": 10000.0}'
    state_file.write_bytes(content)
    with pytest.raises(RuntimeError):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert state_file.read_bytes() == content


# 27. Existing SQLite/CSV bytes remain unchanged after failed startup
def test_27_existing_journals_unchanged_after_failed_startup(tmp_path):
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"
    csv_file = tmp_path / "trades.csv"
    _create_sqlite_journal(db_file, trades=[{"trade_id": 1, "realized_pnl": 200.0}])
    _create_csv_journal(csv_file, rows=[{"trade_id": 1, "event_type": "CLOSE"}])
    db_bytes_before = db_file.read_bytes()
    csv_bytes_before = csv_file.read_bytes()
    with pytest.raises(RuntimeError, match="CANONICAL STATE CONTINUITY ERROR"):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file, journal_db=db_file, trades_csv=csv_file)
    assert db_file.read_bytes() == db_bytes_before
    assert csv_file.read_bytes() == csv_bytes_before


# 28. No phantom trade events after rejected startup
def test_28_no_phantom_trade_events_after_rejected_startup(tmp_path):
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"
    _create_sqlite_journal(db_file, trades=[{"trade_id": 1}])
    with pytest.raises(RuntimeError):
        PaperTradingEngine(initial_balance=10000.0, state_file=state_file, journal_db=db_file)
    with sqlite3.connect(db_file) as con:
        count = con.execute("SELECT COUNT(*) FROM trade_events").fetchone()[0]
        assert count == 0


# 29. No automatic balance reset after process restart
def test_29_no_automatic_balance_reset_after_restart(tmp_path):
    state_file = tmp_path / "paper_state.json"
    state_file.write_text(json.dumps({"balance": 8750.25, "initial_balance": 10000.0, "trade_history": []}), encoding="utf-8")
    eng1 = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert eng1.get_balance() == 8750.25
    eng2 = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert eng2.get_balance() == 8750.25


# 30. Normal valid-state journal recovery remains idempotent
def test_30_normal_valid_state_journal_recovery_idempotent(tmp_path):
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"
    csv_file = tmp_path / "trades.csv"
    state_file.write_text(json.dumps({
        "balance": 10100.0,
        "initial_balance": 10000.0,
        "trade_history": [{
            "trade_id": 1, "signal": "BUY", "entry_price": 50000.0, "exit_price": 51000.0,
            "position_size": 0.1, "realized_pnl": 100.0, "balance_after": 10100.0, "close_reason": "TP"
        }]
    }), encoding="utf-8")
    eng = PaperTradingEngine(initial_balance=10000.0, state_file=state_file, journal_db=db_file, trades_csv=csv_file)
    journal = TradeJournal(db_path=db_file, trades_csv=csv_file)
    rec1 = recover_journal_mirrors(eng, journal, symbol="BTCUSDT")
    assert rec1["recovered_sqlite"] == 1
    assert rec1["recovered_csv"] == 1
    rec2 = recover_journal_mirrors(eng, journal, symbol="BTCUSDT")
    assert rec2["recovered_sqlite"] == 0
    assert rec2["recovered_csv"] == 0


# 31. Legacy valid schema remains compatible
def test_31_legacy_valid_schema_compatible(tmp_path):
    state_file = tmp_path / "paper_state.json"
    # Legacy state without friction / coverage metadata
    legacy_json = {
        "balance": 10050.0,
        "initial_balance": 10000.0,
        "trade_history": [{"trade_id": 1, "realized_pnl": 50.0, "entry_price": 50000.0, "exit_price": 50500.0}],
    }
    state_file.write_text(json.dumps(legacy_json), encoding="utf-8")
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    assert engine.get_balance() == 10050.0
    history = engine.get_trade_history()
    assert history[0]["coverage_fidelity"] == "LEGACY_UNKNOWN"
    assert history[0]["commission_policy"] == "LEGACY_ZERO_COST"


# 32. state_file=None test behavior remains compatible
def test_32_state_file_none_behavior_compatible():
    engine = PaperTradingEngine(initial_balance=5000.0, state_file=None)
    assert engine.get_balance() == 5000.0
    res = engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    assert res["success"] is True
    assert engine.has_open_position() is True


# 33. Existing strict affordability remains unchanged
def test_33_existing_strict_affordability_unchanged(tmp_path):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(
        initial_balance=100.0,
        state_file=state_file,
        trading_costs_enabled=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=10.0,
    )
    # 1.0 @ 100 requires 100.2501 > 100.0 -> must be rejected
    res = engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]


# 34. Existing commission/spread/slippage accounting remains unchanged
def test_34_existing_commission_spread_slippage_accounting_unchanged(tmp_path):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(
        initial_balance=10000.0,
        state_file=state_file,
        trading_costs_enabled=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=10.0,
    )
    res_open = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    assert res_open["success"] is True
    # Entry fill with 15 bps adverse = 100.15, notional = 1001.50, fee = 1.0015
    assert engine.open_position["entry_price"] == 100.15
    assert engine.open_position["entry_fee"] == 1.0015
    assert engine.get_balance() == 10000.0 - 1.0015


# 35. Production startup integration exercises continuity guard
def test_35_production_startup_integration_fails_closed_on_missing_state(tmp_path, monkeypatch):
    test_data = tmp_path / "data"
    test_data.mkdir()
    state_file = test_data / "paper_state.json"
    db_file = test_data / "trading_journal.db"
    csv_file = test_data / "trades.csv"

    # Pre-populate journal mirrors with existing trade history
    _create_sqlite_journal(db_file, trades=[{"trade_id": 42, "realized_pnl": 350.0}])

    import main
    monkeypatch.setattr(main, "PAPER_STATE_FILE", state_file)
    monkeypatch.setattr(main, "JOURNAL_DB_FILE", db_file)
    monkeypatch.setattr(main, "TRADES_CSV_FILE", csv_file)
    monkeypatch.setattr(settings, "PAPER_STATE_FILE", state_file)
    monkeypatch.setattr(settings, "JOURNAL_DB_FILE", db_file)
    monkeypatch.setattr(settings, "TRADES_CSV_FILE", csv_file)

    # Calling production_main(once=True) must fail closed with RuntimeError
    with pytest.raises(RuntimeError, match="CANONICAL STATE CONTINUITY ERROR"):
        production_main(once=True)

    # Assert state file was NOT silently created
    assert not state_file.exists()
