"""Persistent SQLite-backed Personal Watchlist and dependency-free symbol parser.

Provides thread- and process-safe storage for user-requested Binance spot pairs.
Watchlist coins are strictly for market intelligence and monitoring; they NEVER
enter the automatic trading execution universe.
"""
from __future__ import annotations

import logging
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("watchlist")

_SYMBOL = re.compile(r"^[A-Z0-9]{2,16}USDT$")


def parse_symbols(raw: str) -> tuple[str, ...]:
    """Dependency-free watchlist parsing for CLI and runner initialization."""
    symbols = tuple(x.strip().upper() for x in raw.split(",") if x.strip())
    if not symbols or len(symbols) > 8 or len(symbols) != len(set(symbols)):
        raise ValueError("Provide 1–8 distinct comma-separated USDT symbols.")
    if any(not _SYMBOL.fullmatch(s) for s in symbols):
        raise ValueError("Only Binance-style USDT symbols are supported (e.g. BTCUSDT).")
    return symbols


class WatchlistStore:
    """Robust SQLite-backed watchlist with capacity enforcement and state persistence."""

    def __init__(
        self,
        path: Path | str,
        capacity: int = 50,
        nominal_interval_seconds: float = 300.0,
    ):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.capacity = max(1, int(capacity))
        self.nominal_interval = float(nominal_interval_seconds)
        self._db: Optional[sqlite3.Connection] = None
        self.db = self._get_connection()
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        if self._db is not None:
            try:
                self._db.execute("SELECT 1")
                return self._db
            except sqlite3.ProgrammingError:
                self._db = None
        self._db = sqlite3.connect(
            str(self.path),
            timeout=5.0,
            check_same_thread=False,
            isolation_level=None,
        )
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = NORMAL")
        self._db.execute("PRAGMA busy_timeout = 5000")
        self.db = self._db
        return self._db

    def close(self) -> None:
        if hasattr(self, "_db") and self._db is not None:
            try:
                self._db.close()
            except Exception:
                pass
            self._db = None
            self.db = None

    def __del__(self) -> None:
        self.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def _init_db(self) -> None:
        try:
            with self._get_connection() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS watch (
                        symbol TEXT PRIMARY KEY,
                        added_at REAL NOT NULL,
                        last_analyzed_at REAL NOT NULL DEFAULT 0.0,
                        latest_signal TEXT NOT NULL DEFAULT 'HOLD',
                        confidence REAL NOT NULL DEFAULT 0.0,
                        price REAL NOT NULL DEFAULT 0.0,
                        confirmation_state TEXT NOT NULL DEFAULT 'NONE',
                        confirmation_anchor REAL NOT NULL DEFAULT 0.0,
                        retest_seen INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'ACTIVE',
                        failure_count INTEGER NOT NULL DEFAULT 0,
                        due REAL NOT NULL DEFAULT 0.0
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS cursor (
                        id INTEGER PRIMARY KEY CHECK(id = 1),
                        offset INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS alert_cooldowns (
                        key TEXT PRIMARY KEY,
                        last_alerted_at REAL NOT NULL,
                        last_payload TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS config (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_watch_due ON watch(due, symbol)")
                conn.execute("INSERT OR IGNORE INTO cursor (id, offset) VALUES (1, 0)")
                conn.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('autotrade_enabled', '0')")
        except Exception as exc:
            logger.warning("Failed to initialize watchlist DB: %s", exc)

    def symbols(self) -> List[str]:
        """Return list of all watched symbols sorted alphabetically."""
        try:
            with self._get_connection() as conn:
                rows = conn.execute("SELECT symbol FROM watch ORDER BY symbol ASC").fetchall()
                return [r[0] for r in rows]
        except Exception:
            return []

    def active_symbols(self) -> List[str]:
        """Return list of watched symbols with status = 'ACTIVE'."""
        try:
            with self._get_connection() as conn:
                rows = conn.execute("SELECT symbol FROM watch WHERE status = 'ACTIVE' ORDER BY symbol ASC").fetchall()
                return [r[0] for r in rows]
        except Exception:
            return []

    def paused_symbols(self) -> List[str]:
        """Return list of watched symbols with status = 'PAUSED'."""
        try:
            with self._get_connection() as conn:
                rows = conn.execute("SELECT symbol FROM watch WHERE status = 'PAUSED' ORDER BY symbol ASC").fetchall()
                return [r[0] for r in rows]
        except Exception:
            return []

    def pause(self, symbol: str) -> bool:
        """Pause a watched symbol so it is excluded from dynamic trade entry."""
        sym = str(symbol).strip().upper()
        try:
            with self._get_connection() as conn:
                cur = conn.execute("UPDATE watch SET status = 'PAUSED' WHERE symbol = ?", (sym,))
                return cur.rowcount > 0
        except Exception:
            return False

    def resume(self, symbol: str) -> bool:
        """Resume a paused watched symbol for dynamic trade entry."""
        sym = str(symbol).strip().upper()
        try:
            with self._get_connection() as conn:
                cur = conn.execute("UPDATE watch SET status = 'ACTIVE' WHERE symbol = ?", (sym,))
                return cur.rowcount > 0
        except Exception:
            return False

    def is_paused(self, symbol: str) -> bool:
        """Check whether a watched symbol is paused."""
        sym = str(symbol).strip().upper()
        try:
            with self._get_connection() as conn:
                row = conn.execute("SELECT status FROM watch WHERE symbol = ?", (sym,)).fetchone()
                return bool(row and row[0] == "PAUSED")
        except Exception:
            return False

    def get_autotrade_enabled(self) -> bool:
        """Return whether automatic dynamic watchlist PAPER trading is enabled."""
        try:
            with self._get_connection() as conn:
                row = conn.execute("SELECT value FROM config WHERE key = 'autotrade_enabled'").fetchone()
                return bool(row and row[0] in ("1", "true", "TRUE", "yes", "YES"))
        except Exception:
            return False

    def set_autotrade_enabled(self, enabled: bool) -> None:
        """Persist automatic dynamic watchlist PAPER trading posture."""
        val = "1" if enabled else "0"
        with self._get_connection() as conn:
            conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('autotrade_enabled', ?)", (val,))

    def count(self) -> int:
        try:
            with self._get_connection() as conn:
                row = conn.execute("SELECT count(*) FROM watch").fetchone()
                return row[0] if row else 0
        except Exception:
            return 0

    def add(self, symbol: str) -> bool:
        """Add symbol to persistent watchlist with strict capacity check.

        Never silently replaces or evicts existing coins when full.
        """
        sym = str(symbol).strip().upper()
        if not sym:
            raise ValueError("Invalid empty symbol.")

        now = time.time()
        with self._get_connection() as conn:
            # Check if already present
            existing = conn.execute("SELECT symbol FROM watch WHERE symbol = ?", (sym,)).fetchone()
            if existing:
                return False  # Already present, no-op

            total = conn.execute("SELECT count(*) FROM watch").fetchone()[0]
            if total >= self.capacity:
                raise ValueError(
                    f"Watchlist capacity reached ({self.capacity} coins). "
                    f"Remove a coin using /unwatch <coin> before adding {sym}."
                )

            conn.execute(
                """
                INSERT INTO watch (
                    symbol, added_at, last_analyzed_at, latest_signal,
                    confidence, price, confirmation_state, confirmation_anchor,
                    retest_seen, status, failure_count, due
                ) VALUES (?, ?, 0.0, 'HOLD', 0.0, 0.0, 'NONE', 0.0, 0, 'ACTIVE', 0, ?)
                """,
                (sym, now, now),
            )
            return True

    def remove(self, symbol: str) -> bool:
        """Remove a coin from the persistent watchlist."""
        sym = str(symbol).strip().upper()
        with self._get_connection() as conn:
            cur = conn.execute("DELETE FROM watch WHERE symbol = ?", (sym,))
            return cur.rowcount > 0

    def get(self, symbol: str) -> Optional[Dict[str, Any]]:
        """Retrieve complete state for a watched symbol."""
        sym = str(symbol).strip().upper()
        with self._get_connection() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM watch WHERE symbol = ?", (sym,)).fetchone()
            return dict(row) if row else None

    def list_all(self) -> List[Dict[str, Any]]:
        """Retrieve all watched coins with complete tracking fields."""
        with self._get_connection() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM watch ORDER BY symbol ASC").fetchall()
            return [dict(r) for r in rows]

    def update_analysis(
        self,
        symbol: str,
        signal: str,
        confidence: float,
        price: float,
        now: Optional[float] = None,
        next_interval: Optional[float] = None,
        interval: Optional[float] = None,
    ) -> None:
        """Update analysis results and schedule next monitoring cycle."""
        sym = str(symbol).strip().upper()
        current_time = time.time() if now is None else float(now)
        step_interval = interval if interval is not None else (next_interval if next_interval is not None else self.nominal_interval)
        due_time = current_time + float(step_interval)

        with self._get_connection() as conn:
            conn.execute(
                """
                UPDATE watch
                SET last_analyzed_at = ?,
                    latest_signal = ?,
                    confidence = ?,
                    price = ?,
                    status = 'ACTIVE',
                    failure_count = 0,
                    due = ?
                WHERE symbol = ?
                """,
                (current_time, str(signal).upper(), float(confidence), float(price), due_time, sym),
            )

    def update_confirmation(
        self,
        symbol: str,
        state: str,
        anchor: Optional[float] = None,
        retest_seen: Optional[bool] = None,
    ) -> None:
        """Persist entry confirmation and retest lifecycle state across restarts."""
        sym = str(symbol).strip().upper()
        with self._get_connection() as conn:
            if anchor is not None and retest_seen is not None:
                conn.execute(
                    """
                    UPDATE watch
                    SET confirmation_state = ?,
                        confirmation_anchor = ?,
                        retest_seen = ?
                    WHERE symbol = ?
                    """,
                    (str(state).upper(), float(anchor), 1 if retest_seen else 0, sym),
                )
            elif anchor is not None:
                conn.execute(
                    "UPDATE watch SET confirmation_state = ?, confirmation_anchor = ? WHERE symbol = ?",
                    (str(state).upper(), float(anchor), sym),
                )
            elif retest_seen is not None:
                conn.execute(
                    "UPDATE watch SET confirmation_state = ?, retest_seen = ? WHERE symbol = ?",
                    (str(state).upper(), 1 if retest_seen else 0, sym),
                )
            else:
                conn.execute(
                    "UPDATE watch SET confirmation_state = ? WHERE symbol = ?",
                    (str(state).upper(), sym),
                )

    def record_failure(self, symbol: str, error_msg: Optional[str] = None) -> None:
        """Track consecutive monitoring failures and schedule exponential backoff."""
        sym = str(symbol).strip().upper()
        now = time.time()
        with self._get_connection() as conn:
            row = conn.execute("SELECT failure_count FROM watch WHERE symbol = ?", (sym,)).fetchone()
            fails = (row[0] + 1) if row else 1
            backoff = min(1800.0, self.nominal_interval * (1.5 ** min(6, fails)))
            due_time = now + backoff
            status = "STALE" if fails >= 3 else "ACTIVE"
            conn.execute(
                "UPDATE watch SET failure_count = ?, status = ?, due = ? WHERE symbol = ?",
                (fails, status, due_time, sym),
            )

    def due(self, now: Optional[float] = None) -> Optional[Tuple[str, str, Dict[str, Any]]]:
        """Fetch the symbol that is most overdue for monitoring."""
        current_time = time.time() if now is None else float(now)
        with self._get_connection() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM watch WHERE due <= ? ORDER BY due ASC, symbol ASC LIMIT 1",
                (current_time,),
            ).fetchone()
            if not row:
                return None
            data = dict(row)
            return (data["symbol"], data["latest_signal"], data)

    def offset(self) -> int:
        """Telegram long-polling offset cursor."""
        try:
            with self._get_connection() as conn:
                row = conn.execute("SELECT offset FROM cursor WHERE id = 1").fetchone()
                return int(row[0]) if row else 0
        except Exception:
            return 0

    def advance(self, offset: int) -> None:
        """Advance Telegram update offset cursor."""
        with self._get_connection() as conn:
            conn.execute("INSERT OR REPLACE INTO cursor (id, offset) VALUES (1, ?)", (int(offset),))

    def is_alert_in_cooldown(
        self,
        key: str,
        cooldown_seconds: float = 300.0,
        now: Optional[float] = None,
    ) -> bool:
        """Check if an alert for key was sent within cooldown_seconds."""
        current_time = time.time() if now is None else float(now)
        try:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT last_alerted_at FROM alert_cooldowns WHERE key = ?",
                    (str(key),),
                ).fetchone()
            if row and (current_time - float(row[0])) < cooldown_seconds:
                return True
            return False
        except Exception:
            return False

    def record_alert(
        self,
        key: str,
        payload: str = "",
        now: Optional[float] = None,
    ) -> None:
        """Record timestamp of a successfully delivered or queued alert."""
        current_time = time.time() if now is None else float(now)
        try:
            with self._get_connection() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO alert_cooldowns (key, last_alerted_at, last_payload)
                    VALUES (?, ?, ?)
                    """,
                    (str(key), current_time, str(payload)[:500]),
                )
        except Exception:
            pass

    def clear(self) -> None:
        """Clear all watchlist tables (for isolated unit tests)."""
        with self._get_connection() as conn:
            conn.execute("DELETE FROM watch")
            conn.execute("DELETE FROM alert_cooldowns")
            conn.execute("UPDATE cursor SET offset = 0 WHERE id = 1")
            conn.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('autotrade_enabled', '0')")


# Backwards compatibility alias
Watchlist = WatchlistStore
