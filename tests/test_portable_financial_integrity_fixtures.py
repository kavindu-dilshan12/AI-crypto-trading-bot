"""
Portable synthetic financial state fixture tests (FIX-02).

Validates:
1. Isolated temporary financial directory creation.
2. Synthetic state, database, and CSV generation with known test records.
3. Before-and-after SHA256 immutability under read-only diagnostic operations.
4. Detection of unauthorized file mutation.
5. Strict separation between private production data and portable synthetic test fixtures.
"""
from pathlib import Path
import hashlib
import json
import sqlite3
import pytest

from paper_trading.engine import PaperTradingEngine
from journal.trade_journal import TradeJournal


def _hash_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest().upper()


def test_synthetic_financial_state_fixture_immutability(tmp_path: Path):
    """Verify that read-only inspection operations never mutate financial state or logs."""
    state_file = tmp_path / "synthetic_state.json"
    journal_db = tmp_path / "synthetic_journal.db"
    trades_csv = tmp_path / "synthetic_trades.csv"

    # Seed synthetic state
    synthetic_state = {
        "balance": 10000.0,
        "initial_balance": 10000.0,
        "open_position": None,
        "trade_counter": 1,
        "trade_history": [
            {
                "trade_id": 1,
                "symbol": "BTCUSDT",
                "signal": "BUY",
                "entry_price": 50000.0,
                "exit_price": 51000.0,
                "position_size": 0.1,
                "realized_pnl": 100.0,
                "status": "CLOSED",
            }
        ],
    }
    state_file.write_text(json.dumps(synthetic_state, indent=2), encoding="utf-8")

    # Initialize schema using journal
    TradeJournal(db_path=journal_db, trades_csv=trades_csv, read_only=False)

    # Seed synthetic csv
    trades_csv.write_text("trade_id,symbol,pnl\n1,BTCUSDT,100.0\n", encoding="utf-8")

    # Record baseline SHA256 hashes
    hash_state_before = _hash_file(state_file)
    hash_db_before = _hash_file(journal_db)
    hash_csv_before = _hash_file(trades_csv)

    # Execute read-only operations using engines
    engine = PaperTradingEngine(
        initial_balance=10000.0,
        state_file=state_file,
        journal_db=journal_db,
        trades_csv=trades_csv,
        read_only=True,
    )
    assert engine.has_open_position() is False
    assert engine.get_balance() == 10000.0
    assert len(engine.get_trade_history()) == 1

    journal = TradeJournal(db_path=journal_db, trades_csv=trades_csv, read_only=True)
    history = journal.closed_trade_summaries(limit=5)
    assert isinstance(history, list)

    # Verify 100% byte-for-byte SHA256 immutability
    assert _hash_file(state_file) == hash_state_before
    assert _hash_file(journal_db) == hash_db_before
    assert _hash_file(trades_csv) == hash_csv_before


def test_synthetic_tamper_detection(tmp_path: Path):
    """Verify that unauthorized mutation to financial state is immediately detected by checksum comparison."""
    state_file = tmp_path / "integrity_check.json"
    state_file.write_text(json.dumps({"balance": 10000.0}), encoding="utf-8")
    
    baseline_hash = _hash_file(state_file)
    
    # Simulate an unauthorized byte tampering
    state_file.write_text(json.dumps({"balance": 10000.01}), encoding="utf-8")
    tampered_hash = _hash_file(state_file)
    
    assert tampered_hash != baseline_hash
