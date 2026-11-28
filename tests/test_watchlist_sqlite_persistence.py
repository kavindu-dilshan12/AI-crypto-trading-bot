"""Deterministic offline tests for SQLite WatchlistStore persistence and capacity.

Verifies:
- Safe insertion, duplicate prevention, and manual unwatch
- Complete persistence across restarts (closing DB and reopening from disk)
- Strict capacity enforcement (50 coins max; rejects 51st with clean error, never evicts)
- Stale tracking, failure counting, and exponential backoff
- Multi-stage confirmation state persistence across restarts
- Cursor offset and alert cooldown persistence
"""
import pytest
import sqlite3
import time

from multi_coin.watchlist import WatchlistStore


def test_watchlist_basic_crud(tmp_path):
    db_file = tmp_path / "watchlist_test.sqlite"
    store = WatchlistStore(db_file, capacity=10)

    # Initially empty
    assert store.symbols() == []
    assert store.count() == 0

    # Add symbols
    assert store.add("BTCUSDT") is True
    assert store.add("ETHUSDT") is True

    # Duplicate addition is no-op and returns False
    assert store.add("BTCUSDT") is False
    assert store.count() == 2
    assert store.symbols() == ["BTCUSDT", "ETHUSDT"]

    # Retrieve entry
    btc_entry = store.get("BTCUSDT")
    assert btc_entry is not None
    assert btc_entry["symbol"] == "BTCUSDT"
    assert btc_entry["status"] == "ACTIVE"

    # Remove symbol
    assert store.remove("BTCUSDT") is True
    assert store.remove("NONEXISTENT") is False
    assert store.symbols() == ["ETHUSDT"]
    assert store.count() == 1


def test_watchlist_restart_persistence(tmp_path):
    db_file = tmp_path / "watchlist_restart.sqlite"

    # Step 1: Initialize store and populate entries
    store1 = WatchlistStore(db_file, capacity=50)
    store1.add("BTCUSDT")
    store1.add("SOLUSDT")
    store1.update_analysis("BTCUSDT", signal="BUY", confidence=82.5, price=95000.0)
    store1.update_confirmation("BTCUSDT", state="RETEST_REACHED", anchor=94500.0, retest_seen=True)
    store1.advance(105)
    store1.record_alert("BTCUSDT:BUY_ALERT", payload="Initial BUY", now=1000.0)

    # Close connection
    store1.db.close()

    # Step 2: Reopen from disk in fresh store instance
    store2 = WatchlistStore(db_file, capacity=50)
    assert store2.symbols() == ["BTCUSDT", "SOLUSDT"]
    assert store2.count() == 2

    btc_restored = store2.get("BTCUSDT")
    assert btc_restored is not None
    assert btc_restored["latest_signal"] == "BUY"
    assert btc_restored["confidence"] == 82.5
    assert btc_restored["price"] == 95000.0
    assert btc_restored["confirmation_state"] == "RETEST_REACHED"
    assert btc_restored["confirmation_anchor"] == 94500.0
    assert btc_restored["retest_seen"] == 1

    # Verify offset and cooldown persisted
    assert store2.offset() == 105
    assert store2.is_alert_in_cooldown("BTCUSDT:BUY_ALERT", cooldown_seconds=300.0, now=1100.0) is True
    assert store2.is_alert_in_cooldown("BTCUSDT:BUY_ALERT", cooldown_seconds=300.0, now=1500.0) is False


def test_watchlist_strict_capacity_limit(tmp_path):
    db_file = tmp_path / "watchlist_cap.sqlite"
    # Capacity set to 5 for test
    store = WatchlistStore(db_file, capacity=5)

    for i in range(5):
        assert store.add(f"COIN{i}USDT") is True

    assert store.count() == 5

    # 6th addition MUST raise ValueError and MUST NOT evict any existing coin
    with pytest.raises(ValueError, match="Watchlist capacity reached"):
        store.add("OVERFLOWUSDT")

    assert store.count() == 5
    assert "OVERFLOWUSDT" not in store.symbols()

    # Free up a slot via unwatch
    store.remove("COIN0USDT")
    assert store.count() == 4

    # Now addition succeeds
    assert store.add("NEWCOINUSDT") is True
    assert store.count() == 5
    assert "NEWCOINUSDT" in store.symbols()


def test_watchlist_failure_tracking_and_backoff(tmp_path):
    db_file = tmp_path / "watchlist_failures.sqlite"
    store = WatchlistStore(db_file, capacity=10, nominal_interval_seconds=300.0)
    store.add("XRPUSDT")

    # Record consecutive failures
    store.record_failure("XRPUSDT", "Network timeout")
    entry1 = store.get("XRPUSDT")
    assert entry1["failure_count"] == 1
    assert entry1["status"] == "ACTIVE"

    store.record_failure("XRPUSDT", "Network timeout")
    store.record_failure("XRPUSDT", "DNS failure")
    entry3 = store.get("XRPUSDT")
    assert entry3["failure_count"] == 3
    assert entry3["status"] == "STALE"
    assert entry3["due"] > time.time()  # Exponential backoff applied

    # Successful analysis recovery resets failure count
    store.update_analysis("XRPUSDT", signal="HOLD", confidence=50.0, price=2.5)
    entry_recovered = store.get("XRPUSDT")
    assert entry_recovered["failure_count"] == 0
    assert entry_recovered["status"] == "ACTIVE"


def test_watchlist_due_scheduling(tmp_path):
    db_file = tmp_path / "watchlist_due.sqlite"
    store = WatchlistStore(db_file, capacity=10, nominal_interval_seconds=100.0)

    now = 1000.0
    store.add("BTCUSDT")
    store.add("ETHUSDT")

    # Update BTC with due at now + 50, ETH with due at now + 150
    store.update_analysis("BTCUSDT", signal="BUY", confidence=70.0, price=100.0, now=now, next_interval=50.0)
    store.update_analysis("ETHUSDT", signal="HOLD", confidence=50.0, price=50.0, now=now, next_interval=150.0)

    # At now = 1040, neither is due
    assert store.due(now=1040.0) is None

    # At now = 1060, BTC is due
    due_res = store.due(now=1060.0)
    assert due_res is not None
    sym, sig, meta = due_res
    assert sym == "BTCUSDT"
    assert sig == "BUY"

    # At now = 1160, both are due, BTC should be first as its due time was earlier (1050 vs 1150)
    due_res2 = store.due(now=1160.0)
    assert due_res2[0] == "BTCUSDT"
