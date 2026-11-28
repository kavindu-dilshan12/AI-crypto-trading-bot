"""
tests/conftest.py - Isolated test suite fixtures.

Preserves historical test suites that explicitly test synthetic SELL mechanics
while keeping the production default strictly False (Spot Long + Cash only).
Enforces zero write access to canonical production files across the entire test suite.
"""
import builtins
import hashlib
import os
from pathlib import Path
import sqlite3

import pytest
from paper_trading.engine import PaperTradingEngine

CANONICAL_PROD_FILES = {
    Path("data/paper_state.json").resolve(),
    Path("data/trading_journal.db").resolve(),
    Path("data/signals.csv").resolve(),
    Path("data/trades.csv").resolve(),
}


@pytest.fixture(autouse=True)
def guard_canonical_financial_files(monkeypatch):
    """Guards canonical production financial files against write access during any test."""
    real_open = builtins.open
    def guarded_open(file, *args, **kwargs):
        mode = args[0] if args else kwargs.get("mode", "r")
        if any(m in mode for m in ("w", "a", "+", "x")):
            try:
                resolved = Path(file).resolve()
                if resolved in CANONICAL_PROD_FILES:
                    raise PermissionError(f"CANONICAL_PATH_WRITE_ATTEMPT_BLOCKED: {resolved} cannot be opened in write mode ({mode}) during tests.")
            except (ValueError, TypeError):
                pass
        return real_open(file, *args, **kwargs)
    monkeypatch.setattr(builtins, "open", guarded_open)

    real_os_replace = os.replace
    def guarded_os_replace(src, dst):
        try:
            resolved_dst = Path(dst).resolve()
            if resolved_dst in CANONICAL_PROD_FILES:
                raise PermissionError(f"CANONICAL_PATH_REPLACE_BLOCKED: {resolved_dst} cannot be overwritten via os.replace during tests.")
        except (ValueError, TypeError):
            pass
        return real_os_replace(src, dst)
    monkeypatch.setattr(os, "replace", guarded_os_replace)

    real_os_rename = os.rename
    def guarded_os_rename(src, dst):
        try:
            resolved_dst = Path(dst).resolve()
            if resolved_dst in CANONICAL_PROD_FILES:
                raise PermissionError(f"CANONICAL_PATH_RENAME_BLOCKED: {resolved_dst} cannot be overwritten via os.rename during tests.")
        except (ValueError, TypeError):
            pass
        return real_os_rename(src, dst)
    monkeypatch.setattr(os, "rename", guarded_os_rename)

    real_os_remove = os.remove
    def guarded_os_remove(path, *args, **kwargs):
        try:
            resolved = Path(path).resolve()
            if resolved in CANONICAL_PROD_FILES:
                raise PermissionError(f"CANONICAL_PATH_REMOVE_BLOCKED: {resolved} cannot be removed during tests.")
        except (ValueError, TypeError):
            pass
        return real_os_remove(path, *args, **kwargs)
    monkeypatch.setattr(os, "remove", guarded_os_remove)
    monkeypatch.setattr(os, "unlink", guarded_os_remove)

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

    hashes_before = {
        p: hashlib.sha256(p.read_bytes()).hexdigest().upper()
        for p in CANONICAL_PROD_FILES if p.exists()
    }

    yield

    for p, initial_hash in hashes_before.items():
        assert p.exists(), f"Canonical file was deleted during test: {p}"
        current_hash = hashlib.sha256(p.read_bytes()).hexdigest().upper()
        assert current_hash == initial_hash, f"CRITICAL: Canonical file mutated during test: {p}"
    assert not Path("data/trading_journal.db-wal").exists(), "Canonical WAL file created during test"
    assert not Path("data/trading_journal.db-shm").exists(), "Canonical SHM file created during test"


@pytest.fixture(autouse=True)
def preserve_historical_sell_tests(request, monkeypatch):
    """
    Auto-use fixture that preserves historical execution tests that verify
    synthetic short trade mechanics, while allowing test_synthetic_sell_policy.py
    and test_00a_short_blocked_by_default to test the production default (False).
    """
    node_name = request.node.nodeid
    if "test_synthetic_sell_policy" in node_name or "test_00a_short_blocked_by_default" in node_name:
        return
    monkeypatch.setattr(PaperTradingEngine, "DEFAULT_ALLOW_SYNTHETIC_SELL", True)


