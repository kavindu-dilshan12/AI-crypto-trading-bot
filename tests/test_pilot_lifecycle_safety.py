"""
tests/test_pilot_lifecycle_safety.py
====================================
Comprehensive, deterministic unit tests for Fix 3C-S6:
- Part A: Read-only --once diagnostic mode.
- Part B: Supervised pilot mode (entry window, cutoff, expiry, overtime).
- Part C: Safe shutdown and CTRL+C unmonitored position warnings.
- Part D: Safe operator emergency paper close with full mirror sync and recovery.
- Part E: Live-order negative tests (verifying private exchange order endpoints are unreachable).
- Part F: 20 mandatory invariants.
"""

from __future__ import annotations

import builtins
import gc
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from unittest.mock import patch, MagicMock

import pytest

from config.settings import INITIAL_PAPER_BALANCE, SYMBOL
from main import (
    main as production_main,
    emergency_paper_close,
    recover_journal_mirrors,
    JournalRecoveryError,
)
from paper_trading.engine import PaperTradingEngine
from journal.trade_journal import TradeJournal


# ==============================================================================
# TEST ISOLATION FIXTURES & HELPERS
# ==============================================================================

CANONICAL_PROD_FILES = {
    Path("data/paper_state.json").resolve(),
    Path("data/trading_journal.db").resolve(),
    Path("data/signals.csv").resolve(),
    Path("data/trades.csv").resolve(),
}


@pytest.fixture(autouse=True)
def isolated_pilot_test_env(monkeypatch, tmp_path):
    """Auto-use fixture ensuring zero external network calls, zero time.sleep delay, and complete path isolation."""
    # Network, sleep, and fundamental stubs
    monkeypatch.setattr("main.FUNDAMENTAL_ENABLED", False)
    monkeypatch.setattr("config.settings.FUNDAMENTAL_ENABLED", False)
    monkeypatch.setattr("main.reconcile_open_position", lambda *a, **kw: {"status": "NOT_NEEDED", "processed": 0, "events": []})
    monkeypatch.setattr("main.get_live_price", lambda *a, **kw: 80000.0)
    monkeypatch.setattr("time.sleep", lambda *a, **kw: None)

    # Isolated file paths under tmp_path
    iso_state = tmp_path / "paper_state.json"
    iso_db = tmp_path / "trading_journal.db"
    iso_trades_csv = tmp_path / "trades.csv"
    iso_signals_csv = tmp_path / "signals.csv"
    iso_adv_signals_csv = tmp_path / "advanced_signals.csv"
    iso_sig_state = tmp_path / "signal_state.json"
    iso_val_runtime = tmp_path / "validation_runtime.json"
    iso_rstate = tmp_path / "runtime_state.json"
    iso_rstatus = tmp_path / "runtime_status.json"
    iso_fund_cache = tmp_path / "fundamental_cache.json"

    # Patch config.settings
    monkeypatch.setattr("config.settings.PAPER_STATE_FILE", iso_state)
    monkeypatch.setattr("config.settings.JOURNAL_DB_FILE", iso_db)
    monkeypatch.setattr("config.settings.TRADES_CSV_FILE", iso_trades_csv)
    monkeypatch.setattr("config.settings.SIGNALS_CSV_FILE", iso_signals_csv)
    monkeypatch.setattr("config.settings.ADVANCED_SIGNALS_CSV_FILE", iso_adv_signals_csv)
    monkeypatch.setattr("config.settings.SIGNAL_STATE_FILE", iso_sig_state)
    monkeypatch.setattr("config.settings.VALIDATION_RUNTIME_FILE", iso_val_runtime)
    monkeypatch.setattr("config.settings.RUNTIME_STATE_FILE", iso_rstate)
    monkeypatch.setattr("config.settings.RUNTIME_STATUS_FILE", iso_rstatus)
    monkeypatch.setattr("config.settings.FUNDAMENTAL_CACHE_FILE", iso_fund_cache)

    # Patch main module bindings
    monkeypatch.setattr("main.PAPER_STATE_FILE", iso_state)
    monkeypatch.setattr("main.JOURNAL_DB_FILE", iso_db)
    monkeypatch.setattr("main.TRADES_CSV_FILE", iso_trades_csv)
    monkeypatch.setattr("main.SIGNAL_STATE_FILE", iso_sig_state)
    monkeypatch.setattr("main.VALIDATION_RUNTIME_FILE", iso_val_runtime)
    monkeypatch.setattr("main.RUNTIME_STATE_FILE", iso_rstate)
    monkeypatch.setattr("main.RUNTIME_STATUS_FILE", iso_rstatus)

    # Patch submodules
    monkeypatch.setattr("journal.trade_journal.JOURNAL_DB_FILE", iso_db)
    monkeypatch.setattr("journal.trade_journal.TRADES_CSV_FILE", iso_trades_csv)
    monkeypatch.setattr("journal.trade_journal.SIGNALS_CSV_FILE", iso_signals_csv)
    monkeypatch.setattr("journal.trade_journal.ADVANCED_SIGNALS_CSV_FILE", iso_adv_signals_csv)
    monkeypatch.setattr("lifecycle.signal_store.SIGNAL_STATE_FILE", iso_sig_state)
    monkeypatch.setattr("validation.runtime_tracker.VALIDATION_RUNTIME_FILE", iso_val_runtime)
    monkeypatch.setattr("validation.paper_validation.PAPER_STATE_FILE", iso_state)
    monkeypatch.setattr("paper_trading.engine.PAPER_STATE_FILE", iso_state)
    monkeypatch.setattr("paper_trading.engine.JOURNAL_DB_FILE", iso_db)
    monkeypatch.setattr("paper_trading.engine.TRADES_CSV_FILE", iso_trades_csv)
    monkeypatch.setattr("fundamental.history.JOURNAL_DB_FILE", iso_db)
    monkeypatch.setattr("fundamental.engine.FUNDAMENTAL_CACHE_FILE", iso_fund_cache)

    # Guard against accidental write access to canonical paths
    real_open = builtins.open
    def guarded_open(file, *args, **kwargs):
        mode = args[0] if args else kwargs.get("mode", "r")
        if any(m in mode for m in ("w", "a", "+", "x")):
            try:
                resolved = Path(file).resolve()
                if resolved in CANONICAL_PROD_FILES or any(resolved == p for p in CANONICAL_PROD_FILES):
                    raise PermissionError(f"CANONICAL_PATH_WRITE_ATTEMPT_BLOCKED: {resolved} cannot be opened in write mode ({mode}) during tests.")
            except (ValueError, TypeError):
                pass
        return real_open(file, *args, **kwargs)
    monkeypatch.setattr(builtins, "open", guarded_open)

    real_sqlite_connect = sqlite3.connect
    def guarded_sqlite_connect(database, *args, **kwargs):
        try:
            db_path_str = str(database)
            if not db_path_str.startswith(":memory:"):
                clean_path = db_path_str.replace("file:", "").split("?")[0]
                resolved = Path(clean_path).resolve()
                if resolved == Path("data/trading_journal.db").resolve():
                    uri = kwargs.get("uri", False)
                    if not (uri and "mode=ro" in db_path_str):
                        raise PermissionError(f"CANONICAL_DB_WRITE_ATTEMPT_BLOCKED: {resolved} cannot be opened in read-write mode during tests.")
        except (ValueError, TypeError):
            pass
        return real_sqlite_connect(database, *args, **kwargs)
    monkeypatch.setattr(sqlite3, "connect", guarded_sqlite_connect)

    # Snapshot canonical file hashes before each test
    canon_hashes_before = {
        p: hashlib.sha256(p.read_bytes()).hexdigest().upper()
        for p in CANONICAL_PROD_FILES if p.exists()
    }

    yield

    # Enforce strict post-test canonical immutability invariants
    for p, initial_hash in canon_hashes_before.items():
        assert p.exists(), f"Canonical file was deleted during test: {p}"
        current_hash = hashlib.sha256(p.read_bytes()).hexdigest().upper()
        assert current_hash == initial_hash, f"CRITICAL: Canonical file mutated during test: {p}"
    assert not Path("data/trading_journal.db-wal").exists(), "Canonical WAL file created during test"
    assert not Path("data/trading_journal.db-shm").exists(), "Canonical SHM file created during test"
    assert not Path("data/trades.csv").exists(), "Canonical trades.csv created during test"


def _setup_isolated_env(tmp_path: Path, open_position: dict | None = None, trades: list | None = None, balance: float = 10000.0):
    tmp_path.mkdir(parents=True, exist_ok=True)
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"
    csv_file = tmp_path / "trades.csv"
    signals_file = tmp_path / "signals.csv"
    rstate_file = tmp_path / "runtime.json"
    rstatus_file = tmp_path / "runtime_status.json"
    sig_state_file = tmp_path / "signal_state.json"
    lock_file = tmp_path / "pilot_session.lock"

    state_data = {
        "balance": float(balance),
        "initial_balance": float(balance),
        "open_position": open_position,
        "trade_history": trades or [],
        "equity_peak": float(balance),
        "max_drawdown": 0.0,
        "max_equity_drawdown": 0.0,
        "trading_costs_enabled": True,
        "fee_rate": 0.001,
        "spread_enabled": True,
        "spread_bps": 10.0,
        "slippage_enabled": True,
        "slippage_bps": 5.0,
    }
    state_file.write_text(json.dumps(state_data, indent=2), encoding="utf-8")

    engine = PaperTradingEngine(
        initial_balance=balance,
        state_file=state_file,
        journal_db=db_file,
        trades_csv=csv_file,
        allow_synthetic_sell=False,
    )
    journal = TradeJournal(db_path=db_file, trades_csv=csv_file, signals_csv=signals_file)

    # Settle SQLite WAL/checkpoint state during temporary fixture setup, before byte snapshot.
    # Run checkpoint operations ONLY on tmp_path test databases, NEVER on canonical databases.
    assert tmp_path in db_file.parents or tmp_path == db_file.parent, "Checkpoint attempted outside tmp_path"
    gc.collect()
    with sqlite3.connect(str(db_file)) as con:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    gc.collect()

    return {
        "engine": engine,
        "journal": journal,
        "state_file": state_file,
        "db_file": db_file,
        "csv_file": csv_file,
        "signals_file": signals_file,
        "rstate_file": rstate_file,
        "rstatus_file": rstatus_file,
        "sig_state_file": sig_state_file,
        "lock_file": lock_file,
    }


def _make_sample_position(trade_id: int = 1, signal: str = "BUY", entry_price: float = 80000.0, size: float = 0.1):
    return {
        "trade_id": trade_id,
        "symbol": "BTCUSDT",
        "signal": signal,
        "entry_price": entry_price,
        "entry_reference_price": entry_price,
        "current_price": entry_price,
        "stop_loss": entry_price * 0.98,
        "take_profit": entry_price * 1.04,
        "position_size": size,
        "remaining_position_size": size,
        "original_position_size": size,
        "open_time": "2026-11-19T10:00:00+00:00",
        "unrealized_pnl": 0.0,
        "realized_pnl": 0.0,
        "gross_realized_pnl": 0.0,
        "net_realized_pnl": 0.0,
        "entry_fee": round(entry_price * size * 0.001, 8),
        "exit_fee": 0.0,
        "total_fees": round(entry_price * size * 0.001, 8),
        "unallocated_entry_fee": round(entry_price * size * 0.001, 8),
        "allocated_entry_fee": 0.0,
        "spread_enabled": True,
        "spread_bps": 10.0,
        "slippage_enabled": True,
        "slippage_bps": 5.0,
        "commission_rate": 0.001,
        "trading_costs_enabled": True,
    }


# ==============================================================================
# PART F: 20 MANDATORY TESTS
# ==============================================================================

def test_01_once_never_opens_position(tmp_path: Path):
    """1. --once never opens a position even when an entry signal is fully confirmed."""
    env = _setup_isolated_env(tmp_path, open_position=None)

    mock_analysis = {
        "decision": {"signal": "BUY", "reason": "Confirmed Bullish", "confidence": 95.0},
        "data_fresh": True,
        "latest_primary_close": "2026-11-19T10:00:00+00:00",
        "market": {"total": 85.0},
        "advanced": None,
        "mtf_data": None,
    }

    with patch("main.get_live_price", return_value=80000.0), \
         patch("main.run_analysis", return_value=mock_analysis), \
         patch("main.print_dashboard", return_value=None), \
         patch("main.PAPER_STATE_FILE", env["state_file"]), \
         patch("main.JOURNAL_DB_FILE", env["db_file"]), \
         patch("main.TRADES_CSV_FILE", env["csv_file"]), \
         patch("main.RUNTIME_STATE_FILE", env["rstate_file"]), \
         patch("main.RUNTIME_STATUS_FILE", env["rstatus_file"]):
        production_main(once=True)

    # State file must remain flat
    data = json.loads(env["state_file"].read_text(encoding="utf-8"))
    assert data["open_position"] is None
    assert len(data["trade_history"]) == 0


def test_02_once_leaves_canonical_financial_files_unchanged(tmp_path: Path):
    """2. --once leaves every canonical financial file byte-for-byte unchanged."""
    env = _setup_isolated_env(tmp_path)
    prod_hashes_before = {p: hashlib.sha256(p.read_bytes()).hexdigest().upper() for p in CANONICAL_PROD_FILES if p.exists()}

    mock_analysis = {
        "decision": {"signal": "BUY", "reason": "Setup", "confidence": 90.0},
        "data_fresh": True,
        "latest_primary_close": "2026-11-19T10:00:00+00:00",
        "market": {"total": 80.0},
        "advanced": None,
        "mtf_data": None,
    }

    with patch("main.get_live_price", return_value=80000.0), \
         patch("main.run_analysis", return_value=mock_analysis), \
         patch("main.print_dashboard", return_value=None), \
         patch("main.PAPER_STATE_FILE", env["state_file"]), \
         patch("main.JOURNAL_DB_FILE", env["db_file"]), \
         patch("main.TRADES_CSV_FILE", env["csv_file"]), \
         patch("main.RUNTIME_STATE_FILE", env["rstate_file"]), \
         patch("main.RUNTIME_STATUS_FILE", env["rstatus_file"]):
        production_main(once=True)

    for p, h_before in prod_hashes_before.items():
        assert hashlib.sha256(p.read_bytes()).hexdigest().upper() == h_before


def test_03_existing_position_diagnostic_warning(tmp_path: Path, capsys):
    """3. --once displays a prominent warning if an existing open position is detected."""
    pos = _make_sample_position(trade_id=42)
    env = _setup_isolated_env(tmp_path, open_position=pos)

    mock_analysis = {
        "decision": {"signal": "HOLD", "reason": "Neutral", "confidence": 0.0},
        "data_fresh": True,
        "latest_primary_close": "2026-11-19T10:00:00+00:00",
        "market": {"total": 0.0},
        "advanced": None,
        "mtf_data": None,
    }

    with patch("main.get_live_price", return_value=80000.0), \
         patch("main.run_analysis", return_value=mock_analysis), \
         patch("main.print_dashboard", return_value=None), \
         patch("main.PAPER_STATE_FILE", env["state_file"]), \
         patch("main.JOURNAL_DB_FILE", env["db_file"]), \
         patch("main.TRADES_CSV_FILE", env["csv_file"]), \
         patch("main.RUNTIME_STATE_FILE", env["rstate_file"]), \
         patch("main.RUNTIME_STATUS_FILE", env["rstatus_file"]):
        production_main(once=True)

    captured = capsys.readouterr().out
    assert "CRITICAL DIAGNOSTIC WARNING: A PAPER POSITION (#42) IS CURRENTLY OPEN ON DISK!" in captured
    assert "NO ACTIVE SL/TP OR TRAILING MONITORING CONTINUES AFTER THIS PROCESS EXITS!" in captured


def test_04_pilot_no_entry_after_cutoff(tmp_path: Path):
    """4. In pilot mode, no new entries are allowed after the entry cutoff."""
    env = _setup_isolated_env(tmp_path)

    mock_analysis = {
        "decision": {"signal": "BUY", "reason": "Bullish", "confidence": 90.0},
        "data_fresh": True,
        "latest_primary_close": "2026-11-19T10:00:00+00:00",
        "market": {"total": 80.0},
        "advanced": None,
        "mtf_data": None,
    }

    # Pilot 120m duration, 90m cutoff. Simulate elapsed time = 95m (5700s)
    with patch("main.get_live_price", return_value=80000.0), \
         patch("main.run_analysis", return_value=mock_analysis), \
         patch("main.print_dashboard", return_value=None), \
         patch("time.monotonic", side_effect=[0.0, 5700.0, 5701.0, 5702.0, 5703.0]), \
         patch("main.PAPER_STATE_FILE", env["state_file"]), \
         patch("main.JOURNAL_DB_FILE", env["db_file"]), \
         patch("main.TRADES_CSV_FILE", env["csv_file"]), \
         patch("main.RUNTIME_STATE_FILE", env["rstate_file"]), \
         patch("main.RUNTIME_STATUS_FILE", env["rstatus_file"]):
        production_main(pilot=True, pilot_duration=120.0, entry_cutoff=90.0, max_cycles=1)

    data = json.loads(env["state_file"].read_text(encoding="utf-8"))
    assert data["open_position"] is None


def test_05_pilot_pending_cancelled_at_cutoff(tmp_path: Path):
    """5. An active pending entry is cancelled safely when entry cutoff is reached."""
    env = _setup_isolated_env(tmp_path)
    # Pre-populate a pending entry in runtime.json
    pending = {
        "signal": "BUY",
        "anchor": 80000.0,
        "created_at": 1000.0,
        "confidence": 90.0,
        "status": "PENDING_CONFIRMATION",
    }
    env["rstate_file"].write_text(json.dumps({"pending": pending}), encoding="utf-8")

    mock_analysis = {
        "decision": {"signal": "BUY", "reason": "Bullish", "confidence": 90.0},
        "data_fresh": True,
        "latest_primary_close": "2026-11-19T10:00:00+00:00",
        "market": {"total": 80.0},
        "advanced": None,
        "mtf_data": None,
    }

    # Simulate elapsed time = 91m (cutoff reached)
    with patch("main.get_live_price", return_value=80000.0), \
         patch("main.run_analysis", return_value=mock_analysis), \
         patch("main.print_dashboard", return_value=None), \
         patch("time.monotonic", side_effect=[0.0, 5500.0, 5501.0, 5502.0, 5503.0]), \
         patch("main.PAPER_STATE_FILE", env["state_file"]), \
         patch("main.JOURNAL_DB_FILE", env["db_file"]), \
         patch("main.TRADES_CSV_FILE", env["csv_file"]), \
         patch("main.RUNTIME_STATE_FILE", env["rstate_file"]), \
         patch("main.RUNTIME_STATUS_FILE", env["rstatus_file"]):
        production_main(pilot=True, pilot_duration=120.0, entry_cutoff=90.0, max_cycles=1)

    # Runtime state must have cleared the pending entry
    saved = json.loads(env["rstate_file"].read_text(encoding="utf-8"))
    assert saved.get("pending") is None


def test_06_pilot_clean_flat_shutdown(tmp_path: Path, capsys):
    """6. When pilot duration expires and account is flat, shutdown is clean."""
    env = _setup_isolated_env(tmp_path)

    # Simulate elapsed time = 121m (7260s) >= duration 120m
    with patch("main.get_live_price", return_value=80000.0), \
         patch("time.monotonic", side_effect=[0.0, 7260.0, 7261.0]), \
         patch("main.PAPER_STATE_FILE", env["state_file"]), \
         patch("main.JOURNAL_DB_FILE", env["db_file"]), \
         patch("main.TRADES_CSV_FILE", env["csv_file"]), \
         patch("main.RUNTIME_STATE_FILE", env["rstate_file"]), \
         patch("main.RUNTIME_STATUS_FILE", env["rstatus_file"]):
        production_main(pilot=True, pilot_duration=120.0, entry_cutoff=90.0, operator_console=_QuietConsole())

    captured = capsys.readouterr().out
    assert "Supervised pilot session duration elapsed with flat account. Clean shutdown complete." in captured
    assert env["lock_file"].exists()  # Persistent OS lockfile; no stale-PID deletion.


def test_07_pilot_overtime_monitoring_with_open_position(tmp_path: Path, capsys):
    """7. When pilot expires with open position, the process enters overtime and does NOT terminate."""
    pos = _make_sample_position(trade_id=7)
    env = _setup_isolated_env(tmp_path, open_position=pos)

    mock_analysis = {
        "decision": {"signal": "HOLD", "reason": "Neutral", "confidence": 0.0},
        "data_fresh": True,
        "latest_primary_close": "2026-11-19T10:00:00+00:00",
        "market": {"total": 0.0},
        "advanced": None,
        "mtf_data": None,
    }

    # Simulate elapsed time = 125m (7500s) > duration 120m, but run only 1 cycle
    with patch("main.get_live_price", return_value=80000.0), \
         patch("main.run_analysis", return_value=mock_analysis), \
         patch("main.print_dashboard", return_value=None), \
         patch("time.monotonic", side_effect=[0.0, 7500.0, 7501.0, 7502.0, 7503.0]), \
         patch("main.PAPER_STATE_FILE", env["state_file"]), \
         patch("main.JOURNAL_DB_FILE", env["db_file"]), \
         patch("main.TRADES_CSV_FILE", env["csv_file"]), \
         patch("main.RUNTIME_STATE_FILE", env["rstate_file"]), \
         patch("main.RUNTIME_STATUS_FILE", env["rstatus_file"]):
        production_main(pilot=True, pilot_duration=120.0, entry_cutoff=90.0, max_cycles=1)

    # Position must still be open
    data = json.loads(env["state_file"].read_text(encoding="utf-8"))
    assert data["open_position"] is not None
    assert data["open_position"]["trade_id"] == 7


def test_08_open_position_ctrl_c_warning(tmp_path: Path, capsys):
    """8. Interrupting (CTRL+C) while position is open emits a prominent unmonitored alert."""
    pos = _make_sample_position(trade_id=99)
    env = _setup_isolated_env(tmp_path, open_position=pos)

    # Raise KeyboardInterrupt on first get_live_price call
    with patch("main.get_live_price", side_effect=KeyboardInterrupt), \
         patch("main.PAPER_STATE_FILE", env["state_file"]), \
         patch("main.JOURNAL_DB_FILE", env["db_file"]), \
         patch("main.TRADES_CSV_FILE", env["csv_file"]), \
         patch("main.RUNTIME_STATE_FILE", env["rstate_file"]), \
         patch("main.RUNTIME_STATUS_FILE", env["rstatus_file"]):
        production_main()

    captured = capsys.readouterr().out
    assert "CRITICAL OPERATIONAL ALERT: BOT HALTED WHILE POSITION #99 IS STILL OPEN!" in captured
    assert "Local stop-loss and take-profit monitoring is NO LONGER ACTIVE" in captured


def test_09_cli_mode_validation():
    """9. Conflicting or invalid CLI timing arguments are rejected cleanly."""
    with pytest.raises(ValueError, match="Conflicting modes: --once and --pilot cannot be combined"):
        production_main(once=True, pilot=True)

    with pytest.raises(ValueError, match="Pilot duration must be positive"):
        production_main(pilot=True, pilot_duration=0.0)

    with pytest.raises(ValueError, match="Entry cutoff must be positive"):
        production_main(pilot=True, pilot_duration=120.0, entry_cutoff=-5.0)

    with pytest.raises(ValueError, match="must be strictly less than pilot duration"):
        production_main(pilot=True, pilot_duration=90.0, entry_cutoff=90.0)

    with pytest.raises(ValueError, match="must be non-negative and <= entry cutoff"):
        production_main(pilot=True, pilot_duration=120.0, entry_cutoff=90.0, min_runway=95.0)


def test_10_restart_recovery_safety(tmp_path: Path):
    """10. Fail-closed recovery blocks startup if trade mirror recovery fails."""
    env = _setup_isolated_env(tmp_path)
    with patch("main.recover_journal_mirrors", return_value={"success": False, "safe_to_start": False, "stage": "SQLITE_CHECK", "error_category": "CORRUPT_DATA", "error_message": "Corrupted database"}):
        with pytest.raises(JournalRecoveryError):
            production_main(paper_state_file=env["state_file"], journal_db_file=env["db_file"], trades_csv_file=env["csv_file"])


def test_11_emergency_close_fresh_price_requirement(tmp_path: Path):
    """11. Emergency paper close requires a valid price and confirmation."""
    pos = _make_sample_position(trade_id=10)
    env = _setup_isolated_env(tmp_path, open_position=pos)

    # Calling without confirm fails
    unconfirmed = emergency_paper_close(paper_state_file=env["state_file"], journal_db_file=env["db_file"], confirm=False)
    assert unconfirmed["success"] is False
    assert unconfirmed["reason"] == "CONFIRMATION_REQUIRED"

    # Calling with valid price and confirm succeeds
    res = emergency_paper_close(
        paper_state_file=env["state_file"],
        journal_db_file=env["db_file"],
        trades_csv_file=env["csv_file"],
        runtime_state_file=env["rstate_file"],
        runtime_status_file=env["rstatus_file"],
        confirm=True,
        live_price=82000.0,
    )
    assert res["success"] is True
    assert res["reason"] == "EMERGENCY_CLOSED"

    # State file must now have closed position
    data = json.loads(env["state_file"].read_text(encoding="utf-8"))
    assert data["open_position"] is None
    assert len(data["trade_history"]) == 1
    assert data["trade_history"][0]["close_reason"] == "OPERATOR_EMERGENCY_CLOSE"


def test_12_emergency_close_rejection_of_stale_or_nonfinite_price(tmp_path: Path):
    """12. Emergency close rejects negative, zero, nonfinite, or stale prices."""
    pos = _make_sample_position(trade_id=11)
    env = _setup_isolated_env(tmp_path, open_position=pos)

    # Negative price
    res_neg = emergency_paper_close(paper_state_file=env["state_file"], journal_db_file=env["db_file"], confirm=True, live_price=-100.0)
    assert res_neg["success"] is False
    assert res_neg["reason"] == "INVALID_PRICE"

    # NaN / Inf price
    res_nan = emergency_paper_close(paper_state_file=env["state_file"], journal_db_file=env["db_file"], confirm=True, live_price=float("nan"))
    assert res_nan["success"] is False
    assert res_nan["reason"] == "INVALID_PRICE"

    # Slow fetcher (> 5s)
    def slow_fetcher(sym):
        return 80000.0

    with patch("time.monotonic", side_effect=[0.0, 6.0]):
        res_stale = emergency_paper_close(paper_state_file=env["state_file"], journal_db_file=env["db_file"], confirm=True, price_fetcher=slow_fetcher)
        assert res_stale["success"] is False
        assert res_stale["reason"] == "STALE_PRICE"


def test_13_emergency_close_duplicate_prevention(tmp_path: Path):
    """13. Attempting to emergency close when no position is open returns NO_OPEN_POSITION."""
    env = _setup_isolated_env(tmp_path, open_position=None)
    res = emergency_paper_close(paper_state_file=env["state_file"], journal_db_file=env["db_file"], confirm=True, live_price=80000.0)
    assert res["success"] is False
    assert res["reason"] == "NO_OPEN_POSITION"


def test_14_emergency_close_concurrent_process_race_prevention(tmp_path: Path):
    """A genuine OS lock held by another process blocks the emergency close."""
    pos = _make_sample_position(trade_id=14)
    env = _setup_isolated_env(tmp_path, open_position=pos)
    competing_proc = _spawn_lock_holder(env["lock_file"])
    try:
        res = emergency_paper_close(
            paper_state_file=env["state_file"], journal_db_file=env["db_file"],
            trades_csv_file=env["csv_file"], confirm=True,
            live_price=80000.0, lock_file=env["lock_file"],
        )
        assert res["success"] is False
        assert res["reason"] == "CONCURRENT_PROCESS_ACTIVE"
        assert env["engine"].has_open_position()
    finally:
        _stop_lock_holder(competing_proc)


def test_15_emergency_close_injected_failure_mirror_sync(tmp_path: Path):
    """15. If SQLite sync fails during emergency close, paper_state.json is saved and recovery repairs it."""
    pos = _make_sample_position(trade_id=15)
    env = _setup_isolated_env(tmp_path, open_position=pos)

    # Inject failure into journal.sync_closed_trade
    with patch("journal.trade_journal.TradeJournal.sync_closed_trade", side_effect=Exception("Disk full")):
        res = emergency_paper_close(
            paper_state_file=env["state_file"],
            journal_db_file=env["db_file"],
            trades_csv_file=env["csv_file"],
            confirm=True,
            live_price=80000.0,
        )
    assert res["success"] is True

    # State file has the closed trade
    data = json.loads(env["state_file"].read_text(encoding="utf-8"))
    assert data["open_position"] is None
    assert len(data["trade_history"]) == 1

    # On subsequent startup, recover_journal_mirrors successfully recovers it
    engine = PaperTradingEngine(10000.0, state_file=env["state_file"], journal_db=env["db_file"], trades_csv=env["csv_file"])
    journal = TradeJournal(db_path=env["db_file"], trades_csv=env["csv_file"])
    recovery = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert recovery["success"] is True
    assert recovery["recovered_sqlite"] == 1


def test_16_policy_a_preservation(tmp_path: Path):
    """16. Policy A: Synthetic SELL entries remain blocked under pilot mode."""
    env = _setup_isolated_env(tmp_path)

    mock_analysis = {
        "decision": {"signal": "SELL", "reason": "Bearish setup", "confidence": 92.0},
        "data_fresh": True,
        "latest_primary_close": "2026-11-19T10:00:00+00:00",
        "market": {"total": -80.0},
        "advanced": None,
        "mtf_data": None,
    }

    with patch("main.get_live_price", return_value=80000.0), \
         patch("main.run_analysis", return_value=mock_analysis), \
         patch("main.print_dashboard", return_value=None), \
         patch("main.PAPER_STATE_FILE", env["state_file"]), \
         patch("main.JOURNAL_DB_FILE", env["db_file"]), \
         patch("main.TRADES_CSV_FILE", env["csv_file"]), \
         patch("main.RUNTIME_STATE_FILE", env["rstate_file"]), \
         patch("main.RUNTIME_STATUS_FILE", env["rstatus_file"]):
        production_main(pilot=True, max_cycles=1)

    data = json.loads(env["state_file"].read_text(encoding="utf-8"))
    assert data["open_position"] is None


def test_17_fundamental_observe_only_preservation(tmp_path: Path):
    """17. Fundamental analysis remains strictly OBSERVE-only under pilot mode."""
    env = _setup_isolated_env(tmp_path)

    # In main.py, fundamental_mode is strictly OBSERVE
    from config.settings import FUNDAMENTAL_MODE
    assert FUNDAMENTAL_MODE == "OBSERVE"


def test_18_live_order_methods_never_called(tmp_path: Path):
    """18. Live exchange order endpoints are provably unreachable and never called."""
    pos = _make_sample_position(trade_id=18)
    env = _setup_isolated_env(tmp_path, open_position=pos)

    # Patch all exchange order methods with explosive exceptions
    explosive_error = RuntimeError("FORBIDDEN_LIVE_ORDER_CALLED")
    # Binance client is intentionally lazy and not installed in this offline
    # environment. Production code must never import/call it during paper close.
    with patch("execution.order_manager.market_buy", side_effect=explosive_error), \
         patch("execution.order_manager.market_sell", side_effect=explosive_error), \
         patch("execution.executor.execute", side_effect=explosive_error):

        # Execute emergency paper close
        res = emergency_paper_close(
            paper_state_file=env["state_file"],
            journal_db_file=env["db_file"],
            trades_csv_file=env["csv_file"],
            confirm=True,
            live_price=80000.0,
        )
        assert res["success"] is True


def test_19_existing_buy_sell_lifecycle_preservation(tmp_path: Path):
    """19. Existing BUY and legacy SELL positions are managed identically through stops and targets."""
    # BUY position reaches Take Profit
    buy_pos = _make_sample_position(trade_id=19, signal="BUY", entry_price=80000.0)
    buy_pos["take_profit"] = 85000.0
    env_buy = _setup_isolated_env(tmp_path / "buy", open_position=buy_pos)

    update = env_buy["engine"].update_price(85500.0)
    assert update["status"] == "CLOSED"
    assert update["reason"] == "TAKE_PROFIT"

    # Legacy SELL position reaches Stop Loss
    sell_pos = _make_sample_position(trade_id=20, signal="SELL", entry_price=80000.0)
    sell_pos["stop_loss"] = 82000.0
    env_sell = _setup_isolated_env(tmp_path / "sell", open_position=sell_pos)

    update_sell = env_sell["engine"].update_price(82500.0)
    assert update_sell["status"] == "CLOSED"
    assert update_sell["reason"] == "STOP_LOSS"


def test_20_canonical_financial_isolation(tmp_path: Path):
    """Sanitized source package contains no canonical financial artifacts, OR
    in a retained-database project workspace, canonical financial files are verified
    strictly unmutated and write-protected with zero WAL/SHM sidecars.

    Never update the owner-accepted database baseline from a test run.
    """
    canonical_state = Path("data/paper_state.json")
    canonical_db = Path("data/trading_journal.db")
    canonical_signals = Path("data/signals.csv")
    canonical_trades = Path("data/trades.csv")
    canonical_wal = Path("data/trading_journal.db-wal")
    canonical_shm = Path("data/trading_journal.db-shm")

    # In all environments, WAL, SHM and trades.csv must NEVER exist on canonical paths
    assert not canonical_wal.exists(), "Canonical SQLite WAL file must remain absent"
    assert not canonical_shm.exists(), "Canonical SQLite SHM file must remain absent"
    assert not canonical_trades.exists(), "Canonical trades.csv must remain absent"

    has_canonical = any(p.exists() for p in (canonical_state, canonical_db, canonical_signals))
    if not has_canonical:
        assert not any(p.exists() for p in CANONICAL_PROD_FILES), (
            "Source-only test workspace must not include canonical financial files"
        )
    else:
        # Retained historical workspace: verify existence, exact baseline hashes, and protection
        assert canonical_state.exists(), "Canonical paper_state.json must exist in retained workspace"
        assert canonical_db.exists(), "Canonical trading_journal.db must exist in retained workspace"
        assert canonical_signals.exists(), "Canonical signals.csv must exist in retained workspace"

        state_hash = hashlib.sha256(canonical_state.read_bytes()).hexdigest().upper()
        assert state_hash == "FA12CC7CDE2E727726B3C283C7D8A37F75850B719641EC6A33190D19C3CB2A3D", (
            f"paper_state.json hash mutated: {state_hash}"
        )

        signals_hash = hashlib.sha256(canonical_signals.read_bytes()).hexdigest().upper()
        assert signals_hash == "D73D3794D2CAC9CBEF6946A73A1E9B60E000EB9B931968BDB691AD4038A8B2AE", (
            f"signals.csv hash mutated: {signals_hash}"
        )

        db_hash = hashlib.sha256(canonical_db.read_bytes()).hexdigest().upper()
        accepted_baselines = {
            "08EFCB04744C3B4130DFB0A8744EDB3FF098D59B41FDB9A8504D2F7F6243CFBD",  # Pre-incident accepted
            "A95489EFD6166B5B69ACF2BD33F2A6AC3FE4C4A30B7FFCA79AC79D35D48D2A2C",  # Incident-era retained
        }
        assert db_hash in accepted_baselines, (
            f"Canonical trading_journal.db hash unverified or corrupted: {db_hash}"
        )


# ==============================================================================
# FIX 3C-S6.1: DIAGNOSTIC SAFETY AND TEST ISOLATION HARDENING TESTS
# ==============================================================================

def test_21_canonical_paths_write_protection(tmp_path: Path):
    """21. Attempting to open any canonical production financial file in write mode raises PermissionError."""
    for canon_file in CANONICAL_PROD_FILES:
        with pytest.raises(PermissionError, match="CANONICAL_PATH_WRITE_ATTEMPT_BLOCKED"):
            with open(canon_file, "w") as f:
                f.write("illegal write attempt")

    with pytest.raises(PermissionError, match="CANONICAL_DB_WRITE_ATTEMPT_BLOCKED"):
        sqlite3.connect(Path("data/trading_journal.db").resolve())


def test_22_once_fails_closed_on_dashboard_rendering_exception(tmp_path: Path, capsys):
    """22. --once terminates fail-closed with non-zero exit status on dashboard rendering exception."""
    env = _setup_isolated_env(tmp_path)
    mock_analysis = {
        "decision": {"signal": "HOLD", "reason": "Neutral", "confidence": 0.0},
        "data_fresh": True,
        "latest_primary_close": "2026-11-19T10:00:00+00:00",
        "market": {"total": 0.0},
        "advanced": None,
        "mtf_data": None,
    }

    with patch("main.get_live_price", return_value=80000.0), \
         patch("main.run_analysis", return_value=mock_analysis), \
         patch("main.print_dashboard", side_effect=KeyError("simulated dashboard key missing")), \
         patch("main.PAPER_STATE_FILE", env["state_file"]), \
         patch("main.JOURNAL_DB_FILE", env["db_file"]), \
         patch("main.TRADES_CSV_FILE", env["csv_file"]), \
         patch("main.RUNTIME_STATE_FILE", env["rstate_file"]), \
         patch("main.RUNTIME_STATUS_FILE", env["rstatus_file"]):
        with pytest.raises(SystemExit) as exc_info:
            production_main(once=True)
        assert exc_info.value.code == 1

    captured = capsys.readouterr()
    assert "FATAL: Diagnostic run encountered unhandled error: 'simulated dashboard key missing'" in captured.err


def test_23_once_fails_closed_on_market_price_exception(tmp_path: Path, capsys):
    """23. --once terminates fail-closed with non-zero exit status on market data price fetch exception."""
    env = _setup_isolated_env(tmp_path)

    with patch("main.get_live_price", side_effect=ConnectionError("simulated upstream network timeout")), \
         patch("main.PAPER_STATE_FILE", env["state_file"]), \
         patch("main.JOURNAL_DB_FILE", env["db_file"]), \
         patch("main.TRADES_CSV_FILE", env["csv_file"]), \
         patch("main.RUNTIME_STATE_FILE", env["rstate_file"]), \
         patch("main.RUNTIME_STATUS_FILE", env["rstatus_file"]):
        with pytest.raises(SystemExit) as exc_info:
            production_main(once=True)
        assert exc_info.value.code == 1

    captured = capsys.readouterr()
    assert "FATAL: Diagnostic run failed fetching market price: simulated upstream network timeout" in captured.err


def test_24_once_fails_closed_on_market_analysis_exception(tmp_path: Path, capsys):
    """24. --once terminates fail-closed with non-zero exit status on market analysis exception."""
    env = _setup_isolated_env(tmp_path)

    with patch("main.get_live_price", return_value=80000.0), \
         patch("main.run_analysis", side_effect=RuntimeError("simulated indicators pipeline crash")), \
         patch("main.PAPER_STATE_FILE", env["state_file"]), \
         patch("main.JOURNAL_DB_FILE", env["db_file"]), \
         patch("main.TRADES_CSV_FILE", env["csv_file"]), \
         patch("main.RUNTIME_STATE_FILE", env["rstate_file"]), \
         patch("main.RUNTIME_STATUS_FILE", env["rstatus_file"]):
        with pytest.raises(SystemExit) as exc_info:
            production_main(once=True)
        assert exc_info.value.code == 1

    captured = capsys.readouterr()
    assert "FATAL: Diagnostic market analysis failed: simulated indicators pipeline crash" in captured.err


def test_25_once_does_not_retry_on_exception(tmp_path: Path):
    """25. --once executes exactly one attempt and terminates immediately without looping or retrying."""
    env = _setup_isolated_env(tmp_path)
    price_fetch_attempts = 0

    def failing_price_fetch(sym):
        nonlocal price_fetch_attempts
        price_fetch_attempts += 1
        raise ConnectionResetError("simulated socket drop")

    with patch("main.get_live_price", side_effect=failing_price_fetch), \
         patch("main.PAPER_STATE_FILE", env["state_file"]), \
         patch("main.JOURNAL_DB_FILE", env["db_file"]), \
         patch("main.TRADES_CSV_FILE", env["csv_file"]), \
         patch("main.RUNTIME_STATE_FILE", env["rstate_file"]), \
         patch("main.RUNTIME_STATUS_FILE", env["rstatus_file"]):
        with pytest.raises(SystemExit) as exc_info:
            production_main(once=True)
        assert exc_info.value.code == 1

    assert price_fetch_attempts == 1


def test_26_once_with_existing_position_zero_financial_writes(tmp_path: Path, capsys):
    """26. --once with an existing position performs zero financial writes and skips reconciliation & price update."""
    pos = _make_sample_position(trade_id=77, signal="BUY", entry_price=80000.0)
    env = _setup_isolated_env(tmp_path, open_position=pos)

    # Capture initial byte contents and sidecar sizes of all test environment files
    initial_bytes = {
        env["state_file"]: env["state_file"].read_bytes(),
        env["db_file"]: env["db_file"].read_bytes(),
        env["csv_file"]: env["csv_file"].read_bytes() if env["csv_file"].exists() else b"",
    }
    wal_file = Path(str(env["db_file"]) + "-wal")
    shm_file = Path(str(env["db_file"]) + "-shm")
    wal_size_before = wal_file.stat().st_size if wal_file.exists() else 0
    shm_size_before = shm_file.stat().st_size if shm_file.exists() else 0

    mock_analysis = {
        "decision": {"signal": "HOLD", "reason": "Neutral", "confidence": 0.0},
        "data_fresh": True,
        "latest_primary_close": "2026-11-19T10:00:00+00:00",
        "market": {"total": 0.0},
        "advanced": None,
        "mtf_data": None,
    }

    reconcile_spy = MagicMock(return_value={"status": "NOT_NEEDED", "processed": 0, "events": []})
    update_price_spy = MagicMock()

    with patch("main.get_live_price", return_value=85000.0), \
         patch("main.run_analysis", return_value=mock_analysis), \
         patch("main.print_dashboard", return_value=None), \
         patch("main.reconcile_open_position", reconcile_spy), \
         patch.object(PaperTradingEngine, "update_price", update_price_spy), \
         patch("main.PAPER_STATE_FILE", env["state_file"]), \
         patch("main.JOURNAL_DB_FILE", env["db_file"]), \
         patch("main.TRADES_CSV_FILE", env["csv_file"]), \
         patch("main.RUNTIME_STATE_FILE", env["rstate_file"]), \
         patch("main.RUNTIME_STATUS_FILE", env["rstatus_file"]):
        production_main(once=True)

    # Reconcile and update_price must NOT have been called in --once mode
    assert reconcile_spy.call_count == 0
    assert update_price_spy.call_count == 0

    # Environment files must remain byte-for-byte identical
    assert env["state_file"].read_bytes() == initial_bytes[env["state_file"]]
    assert env["db_file"].read_bytes() == initial_bytes[env["db_file"]]
    if initial_bytes[env["csv_file"]]:
        assert env["csv_file"].read_bytes() == initial_bytes[env["csv_file"]]
    else:
        assert not env["csv_file"].exists()

    # Zero financial writes to WAL and SHM sidecars
    wal_size_after = wal_file.stat().st_size if wal_file.exists() else 0
    shm_size_after = shm_file.stat().st_size if shm_file.exists() else 0
    assert wal_size_after == wal_size_before == 0, f"WAL size grew during --once: {wal_size_after}"
    assert shm_size_after == shm_size_before, f"SHM size changed during --once: before={shm_size_before}, after={shm_size_after}"

    # Diagnostic warning must have been output
    captured = capsys.readouterr().out
    assert "CRITICAL DIAGNOSTIC WARNING: A PAPER POSITION (#77) IS CURRENTLY OPEN ON DISK!" in captured
    assert "NO ACTIVE SL/TP OR TRAILING MONITORING CONTINUES AFTER THIS PROCESS EXITS!" in captured


def test_27_emergency_close_duplicate_close_prevention_and_idempotency(tmp_path: Path):
    """27. Emergency close is idempotent: subsequent calls return NO_OPEN_POSITION without corrupting state."""
    pos = _make_sample_position(trade_id=88)
    env = _setup_isolated_env(tmp_path, open_position=pos)

    # First call successfully emergency closes
    res1 = emergency_paper_close(
        paper_state_file=env["state_file"],
        journal_db_file=env["db_file"],
        trades_csv_file=env["csv_file"],
        confirm=True,
        live_price=81000.0,
    )
    assert res1["success"] is True
    assert res1["reason"] == "EMERGENCY_CLOSED"

    # Second call returns NO_OPEN_POSITION
    res2 = emergency_paper_close(
        paper_state_file=env["state_file"],
        journal_db_file=env["db_file"],
        trades_csv_file=env["csv_file"],
        confirm=True,
        live_price=81000.0,
    )
    assert res2["success"] is False
    assert res2["reason"] == "NO_OPEN_POSITION"

    # Third call returns NO_OPEN_POSITION
    res3 = emergency_paper_close(
        paper_state_file=env["state_file"],
        journal_db_file=env["db_file"],
        trades_csv_file=env["csv_file"],
        confirm=True,
        live_price=81000.0,
    )
    assert res3["success"] is False
    assert res3["reason"] == "NO_OPEN_POSITION"

    # Verify state: trade history has exactly 1 trade
    data = json.loads(env["state_file"].read_text(encoding="utf-8"))
    assert data["open_position"] is None
    assert len(data["trade_history"]) == 1
    assert data["trade_history"][0]["trade_id"] == 88


def test_28_emergency_close_interrupted_mirror_sync_recovery(tmp_path: Path):
    """28. If SQLite sync fails during emergency close, startup recovery safely recovers the closed trade."""
    pos = _make_sample_position(trade_id=91)
    env = _setup_isolated_env(tmp_path, open_position=pos)

    # Injected SQLite failure
    with patch("journal.trade_journal.TradeJournal.sync_closed_trade", side_effect=sqlite3.OperationalError("disk I/O error")):
        res = emergency_paper_close(
            paper_state_file=env["state_file"],
            journal_db_file=env["db_file"],
            trades_csv_file=env["csv_file"],
            confirm=True,
            live_price=80000.0,
        )
    assert res["success"] is True

    # State file has the closed trade on disk
    data = json.loads(env["state_file"].read_text(encoding="utf-8"))
    assert data["open_position"] is None
    assert len(data["trade_history"]) == 1

    # Startup recovery recovers the mirror
    engine = PaperTradingEngine(10000.0, state_file=env["state_file"], journal_db=env["db_file"], trades_csv=env["csv_file"])
    journal = TradeJournal(db_path=env["db_file"], trades_csv=env["csv_file"])
    recovery = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert recovery["success"] is True
    assert recovery["recovered_sqlite"] == 1




# ==============================================================================
# FIX 3C-S6.2: ATOMIC LOCKING & MIRROR SYNC SAFETY TESTS
# ==============================================================================

from main import (
    _acquire_session_lock,
    _release_session_lock,
    _steal_stale_lock,
    _is_pid_alive,
)


class _QuietConsole:
    enabled = True

    def poll(self):
        return None


def _spawn_lock_holder(lock_file: Path):
    """Hold the real OS lock in an independent process until parent releases."""
    script = """import sys
from pathlib import Path
from main import _acquire_session_lock, _release_session_lock
p = Path(sys.argv[1])
if not _acquire_session_lock(p):
    print('FAILED', flush=True)
    sys.exit(3)
print('LOCKED', flush=True)
sys.stdin.readline()
_release_session_lock(p)
"""
    proc = subprocess.Popen(
        [sys.executable, '-u', '-c', script, str(lock_file)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=str(Path(__file__).resolve().parents[1]),
        creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0),
    )
    status = proc.stdout.readline().decode().strip()
    if status != 'LOCKED':
        proc.kill()
        out, err = proc.communicate(timeout=5)
        raise AssertionError(f'Lock-holder subprocess failed: {status}; {err[:300]!r}')
    return proc


def _stop_lock_holder(proc):
    try:
        if proc.poll() is None:
            proc.stdin.write(b'release\n')
            proc.stdin.flush()
        proc.communicate(timeout=5)
    except Exception:
        proc.kill()
        proc.communicate(timeout=5)


def test_29_atomic_lock_acquisition_first_caller_wins(tmp_path: Path):
    lock_file = tmp_path / 'session.lock'
    assert _acquire_session_lock(lock_file)
    assert not _acquire_session_lock(lock_file)
    assert _release_session_lock(lock_file)
    assert lock_file.exists()  # Never unlink OS lockfile.
    assert _acquire_session_lock(lock_file)
    assert _release_session_lock(lock_file)


def test_30_release_lock_only_if_owned(tmp_path: Path):
    lock_file = tmp_path / 'session.lock'
    lock_file.write_text('{"pid": 999999999}', encoding='utf-8')
    assert _release_session_lock(lock_file) is False
    assert lock_file.exists()
    # Stale PID metadata cannot block OS lock acquisition.
    assert _acquire_session_lock(lock_file)
    assert _release_session_lock(lock_file)


def test_31_release_lock_owned_by_self(tmp_path: Path):
    lock_file = tmp_path / 'session.lock'
    assert _acquire_session_lock(lock_file)
    assert _release_session_lock(lock_file)
    assert lock_file.exists()
    assert _acquire_session_lock(lock_file)
    assert _release_session_lock(lock_file)


def test_32_steal_stale_lock_dead_pid(tmp_path: Path):
    lock_file = tmp_path / 'session.lock'
    lock_file.write_text('{"pid": 999999998}', encoding='utf-8')
    assert _steal_stale_lock(lock_file)
    assert _release_session_lock(lock_file)


def test_33_steal_stale_lock_live_pid_blocked(tmp_path: Path):
    lock_file = tmp_path / 'session.lock'
    proc = _spawn_lock_holder(lock_file)
    try:
        assert not _steal_stale_lock(lock_file)
    finally:
        _stop_lock_holder(proc)
    assert _acquire_session_lock(lock_file)
    assert _release_session_lock(lock_file)


def test_34_simultaneous_lock_acquisition_subprocess_race(tmp_path: Path):
    """Two independent OS processes contend while winner holds lock."""
    lock_file = tmp_path / 'race.lock'
    script = """import sys
from pathlib import Path
from main import _acquire_session_lock, _release_session_lock
p = Path(sys.argv[1])
print('READY', flush=True)
sys.stdin.readline()
ok = _acquire_session_lock(p)
print('WIN' if ok else 'LOSE', flush=True)
if ok:
    sys.stdin.readline()
    _release_session_lock(p)
"""
    ps = [subprocess.Popen(
        [sys.executable, '-u', '-c', script, str(lock_file)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=str(Path(__file__).resolve().parents[1]),
        creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0),
    ) for _ in range(2)]
    try:
        assert [p.stdout.readline().decode().strip() for p in ps] == ['READY', 'READY']
        for proc in ps:
            proc.stdin.write(b'go\n')
            proc.stdin.flush()
        results = [proc.stdout.readline().decode().strip() for proc in ps]
        assert sorted(results) == ['LOSE', 'WIN']
    finally:
        for proc in ps:
            if proc.poll() is None:
                try:
                    proc.stdin.write(b'release\n')
                    proc.stdin.flush()
                except (BrokenPipeError, OSError):
                    pass
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate(timeout=5)


def test_35_emergency_close_blocked_by_pilot_active(tmp_path: Path):
    pos = _make_sample_position(trade_id=35)
    env = _setup_isolated_env(tmp_path, open_position=pos)
    proc = _spawn_lock_holder(env['lock_file'])
    try:
        res = emergency_paper_close(
            paper_state_file=env['state_file'], journal_db_file=env['db_file'],
            trades_csv_file=env['csv_file'], confirm=True,
            live_price=80000.0, lock_file=env['lock_file'],
        )
        assert not res['success']
        assert res['reason'] == 'CONCURRENT_PROCESS_ACTIVE'
        assert res['pilot_active']
        assert 'CLOSE <trade_id> CONFIRM' in res['message']
        assert json.loads(env['state_file'].read_text())['open_position'] is not None
    finally:
        _stop_lock_holder(proc)


def test_36_emergency_close_acquires_and_releases_lock(tmp_path: Path):
    env = _setup_isolated_env(tmp_path, open_position=_make_sample_position(trade_id=36))
    res = emergency_paper_close(
        paper_state_file=env['state_file'], journal_db_file=env['db_file'],
        trades_csv_file=env['csv_file'], confirm=True,
        live_price=80000.0, lock_file=env['lock_file'],
    )
    assert res['success'] and res['reason'] == 'EMERGENCY_CLOSED'
    assert _acquire_session_lock(env['lock_file'])
    assert _release_session_lock(env['lock_file'])


def test_37_emergency_close_lock_released_on_exception(tmp_path: Path, capsys):
    env = _setup_isolated_env(tmp_path, open_position=_make_sample_position(trade_id=37))
    with patch.object(PaperTradingEngine, 'close_trade', side_effect=RuntimeError('unexpected engine failure')):
        with pytest.raises(RuntimeError, match='unexpected engine failure'):
            emergency_paper_close(
                paper_state_file=env['state_file'], journal_db_file=env['db_file'],
                trades_csv_file=env['csv_file'], confirm=True,
                live_price=80000.0, lock_file=env['lock_file'],
            )
    assert _acquire_session_lock(env['lock_file'])
    assert _release_session_lock(env['lock_file'])


def test_38_mirror_sync_failure_returns_partial_sync(tmp_path: Path, capsys):
    """38. When SQLite sync fails, status=PARTIAL_SYNC, mirrors_synced=False, and operator warning is printed to stderr."""
    pos = _make_sample_position(trade_id=38)
    env = _setup_isolated_env(tmp_path, open_position=pos)

    with patch("journal.trade_journal.TradeJournal.sync_closed_trade", side_effect=Exception("simulated disk full")):
        res = emergency_paper_close(
            paper_state_file=env["state_file"],
            journal_db_file=env["db_file"],
            trades_csv_file=env["csv_file"],
            confirm=True,
            live_price=81000.0,
            lock_file=env["lock_file"],
        )

    assert res["success"] is True
    assert res["status"] == "PARTIAL_SYNC"
    assert res["reason"] == "PARTIAL_SYNC"
    assert res["partial_sync"] is True
    assert res["mirrors_synced"] is False
    assert res["recovery_required"] is True
    assert len(res["sync_errors"]) >= 1
    assert "SQLite" in res["sync_errors"][0]
    assert "trade #38" in res["sync_errors"][0]

    # Prominent operator warning on stderr
    captured = capsys.readouterr()
    assert "PARTIAL SYNC" in captured.err
    assert "RECOVERY REQUIRED" in captured.err
    assert "paper_state.json (authoritative)" in captured.err


def test_39_json_authoritative_after_sync_failure(tmp_path: Path):
    """39. After PARTIAL_SYNC, paper_state.json reflects the closed trade (JSON is authoritative)."""
    pos = _make_sample_position(trade_id=39)
    env = _setup_isolated_env(tmp_path, open_position=pos)

    with patch("journal.trade_journal.TradeJournal.sync_closed_trade", side_effect=Exception("disk full")):
        res = emergency_paper_close(
            paper_state_file=env["state_file"],
            journal_db_file=env["db_file"],
            trades_csv_file=env["csv_file"],
            confirm=True,
            live_price=82000.0,
            lock_file=env["lock_file"],
        )
    assert res["reason"] == "PARTIAL_SYNC"

    # JSON state must show position closed
    data = json.loads(env["state_file"].read_text(encoding="utf-8"))
    assert data["open_position"] is None
    assert len(data["trade_history"]) == 1
    assert data["trade_history"][0]["trade_id"] == 39
    assert data["trade_history"][0]["close_reason"] == "OPERATOR_EMERGENCY_CLOSE"

    # Lock released
    assert env["lock_file"].exists()  # Persistent lockfile is safe; OS lock was released.


def test_40_recovery_after_partial_sync_idempotent(tmp_path: Path):
    """40. After PARTIAL_SYNC, recover_journal_mirrors on next startup recovers exactly once (idempotent)."""
    pos = _make_sample_position(trade_id=40)
    env = _setup_isolated_env(tmp_path, open_position=pos)

    # Trigger a partial sync
    with patch("journal.trade_journal.TradeJournal.sync_closed_trade", side_effect=Exception("disk error")):
        res = emergency_paper_close(
            paper_state_file=env["state_file"],
            journal_db_file=env["db_file"],
            trades_csv_file=env["csv_file"],
            confirm=True,
            live_price=80000.0,
            lock_file=env["lock_file"],
        )
    assert res["reason"] == "PARTIAL_SYNC"

    # First recovery: succeeds and repairs SQLite
    engine = PaperTradingEngine(10000.0, state_file=env["state_file"], journal_db=env["db_file"], trades_csv=env["csv_file"])
    journal = TradeJournal(db_path=env["db_file"], trades_csv=env["csv_file"])
    recovery1 = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert recovery1["success"] is True
    assert recovery1["recovered_sqlite"] == 1

    # Second recovery: idempotent — no double write
    engine2 = PaperTradingEngine(10000.0, state_file=env["state_file"], journal_db=env["db_file"], trades_csv=env["csv_file"])
    journal2 = TradeJournal(db_path=env["db_file"], trades_csv=env["csv_file"])
    recovery2 = recover_journal_mirrors(engine2, journal2, symbol="BTCUSDT")
    assert recovery2["success"] is True
    assert recovery2["recovered_sqlite"] == 0  # Already synced — no duplicate write

# ==============================================================================
# FIX 3C-S6.3: OS-HELD LOCKS, LOCAL PILOT CLOSE, CLI EXIT CODES
# ==============================================================================

class _ScriptedConsole:
    enabled = True

    def __init__(self, *commands):
        self._commands = list(commands)

    def poll(self):
        return self._commands.pop(0) if self._commands else None


def test_41_inprocess_pilot_emergency_close(tmp_path: Path):
    """Local operator closes under pilot's existing lock; no competing writer."""
    env = _setup_isolated_env(tmp_path, open_position=_make_sample_position(trade_id=41))
    with patch('main.get_live_price', return_value=80000.0):
        production_main(
            pilot=True, max_cycles=1, operator_console=_ScriptedConsole('CLOSE 41 CONFIRM'),
            paper_state_file=env['state_file'], journal_db_file=env['db_file'],
            trades_csv_file=env['csv_file'], runtime_state_file=env['rstate_file'],
            runtime_status_file=env['rstatus_file'], signal_state_file=env['sig_state_file'],
        )
    state = json.loads(env['state_file'].read_text())
    assert state['open_position'] is None
    assert len(state['trade_history']) == 1
    assert state['trade_history'][0]['close_reason'] == 'OPERATOR_EMERGENCY_CLOSE'
    assert _acquire_session_lock(env['lock_file'])
    assert _release_session_lock(env['lock_file'])


def test_42_inprocess_close_wrong_trade_id_rejected(tmp_path: Path):
    env = _setup_isolated_env(tmp_path, open_position=_make_sample_position(trade_id=42))
    mock_analysis = {
        'decision': {'signal': 'HOLD', 'reason': 'Neutral', 'confidence': 0.0},
        'data_fresh': True, 'latest_primary_close': '2026-11-19T10:00:00+00:00',
        'market': {'total': 0.0}, 'advanced': None, 'mtf_data': None,
    }
    with patch('main.get_live_price', return_value=80000.0), \
         patch('main.run_analysis', return_value=mock_analysis), \
         patch('main.print_dashboard', return_value=None):
        production_main(
            pilot=True, max_cycles=1, operator_console=_ScriptedConsole('CLOSE 99 CONFIRM'),
            paper_state_file=env['state_file'], journal_db_file=env['db_file'],
            trades_csv_file=env['csv_file'], runtime_state_file=env['rstate_file'],
            runtime_status_file=env['rstatus_file'], signal_state_file=env['sig_state_file'],
        )
    assert json.loads(env['state_file'].read_text())['open_position'] is not None


def test_43_cli_partial_sync_distinct_exit_code(capsys):
    from main import _report_emergency_close_cli_result
    res = {'success': True, 'status': 'PARTIAL_SYNC', 'partial_sync': True,
           'trade': {'trade_id': 43}, 'pnl': 0.0}
    assert _report_emergency_close_cli_result(res) == 2
    captured = capsys.readouterr()
    assert 'RECOVERY REQUIRED' in captured.err
    assert 'synchronized' not in captured.out


def test_44_cli_full_success_exit_code(capsys):
    from main import _report_emergency_close_cli_result
    res = {'success': True, 'status': 'COMPLETED', 'partial_sync': False,
           'trade': {'trade_id': 44, 'exit_price': 80000}, 'pnl': 1.0}
    assert _report_emergency_close_cli_result(res) == 0
    assert 'synchronized' in capsys.readouterr().out


def test_45_cli_rejected_exit_code(capsys):
    from main import _report_emergency_close_cli_result
    assert _report_emergency_close_cli_result({'success': False, 'reason': 'LOCK_UNAVAILABLE'}) == 1
    assert 'REJECTED' in capsys.readouterr().err


def test_46_process_crash_releases_os_lock(tmp_path: Path):
    lock_file = tmp_path / 'crash.lock'
    script = """import os, sys
from pathlib import Path
from main import _acquire_session_lock
ok = _acquire_session_lock(Path(sys.argv[1]))
print('LOCKED' if ok else 'FAILED', flush=True)
os._exit(0 if ok else 3)
"""
    proc = subprocess.Popen(
        [sys.executable, '-u', '-c', script, str(lock_file)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=str(Path(__file__).resolve().parents[1]),
        creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0),
    )
    out, err = proc.communicate(timeout=25)
    assert proc.returncode == 0, err
    assert out.strip() == b'LOCKED'
    assert _acquire_session_lock(lock_file)
    assert _release_session_lock(lock_file)


def test_47_unowned_release_does_not_steal(tmp_path: Path):
    lock_file = tmp_path / 'other.lock'
    proc = _spawn_lock_holder(lock_file)
    try:
        assert not _release_session_lock(lock_file)
        assert not _acquire_session_lock(lock_file)
    finally:
        _stop_lock_holder(proc)


def test_48_journal_constructor_failure_returns_partial_sync(tmp_path: Path, capsys):
    env = _setup_isolated_env(tmp_path, open_position=_make_sample_position(trade_id=48))
    with patch('main.TradeJournal', side_effect=sqlite3.OperationalError('disk unavailable')):
        result = emergency_paper_close(
            paper_state_file=env['state_file'], journal_db_file=env['db_file'],
            trades_csv_file=env['csv_file'], signal_state_file=env['sig_state_file'],
            runtime_state_file=env['rstate_file'], runtime_status_file=env['rstatus_file'],
            confirm=True, live_price=80000.0,
        )
    assert result['success'] and result['partial_sync']
    assert result['recovery_required']
    assert 'Journal initialization failed' in capsys.readouterr().err
    assert json.loads(env['state_file'].read_text())['open_position'] is None


def test_49_pilot_requires_interactive_console(tmp_path: Path):
    class DisabledConsole:
        enabled = False
    with pytest.raises(RuntimeError, match='interactive local terminal'):
        production_main(pilot=True, operator_console=DisabledConsole())


def test_50_two_process_emergency_close_no_duplicate(tmp_path: Path):
    env = _setup_isolated_env(tmp_path, open_position=_make_sample_position(trade_id=50))
    script = """import json, sys
from pathlib import Path
from main import emergency_paper_close
print('READY', flush=True)
sys.stdin.readline()
p = Path(sys.argv[1])
r = emergency_paper_close(
    paper_state_file=p/'paper_state.json', journal_db_file=p/'trading_journal.db',
    trades_csv_file=p/'trades.csv', runtime_state_file=p/'runtime.json',
    runtime_status_file=p/'runtime_status.json', signal_state_file=p/'signal_state.json',
    confirm=True, live_price=80000.0, lock_file=p/'pilot_session.lock')
print(json.dumps({'success':r['success'],'reason':r['reason']}), flush=True)
"""
    procs = [subprocess.Popen(
        [sys.executable, '-u', '-c', script, str(tmp_path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=str(Path(__file__).resolve().parents[1]),
        creationflags=getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0),
    ) for _ in range(2)]
    try:
        assert [p.stdout.readline().decode().strip() for p in procs] == ['READY','READY']
        for proc in procs:
            proc.stdin.write(b'go\n')
            proc.stdin.flush()
        results = [json.loads(proc.stdout.readline().decode()) for proc in procs]
        assert sum(r['success'] for r in results) == 1, results
        assert len(json.loads(env['state_file'].read_text())['trade_history']) == 1
        with sqlite3.connect(env['db_file']) as con:
            assert con.execute('SELECT COUNT(*) FROM trades WHERE trade_id=50').fetchone()[0] == 1
    finally:
        for proc in procs:
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate(timeout=5)
