"""Cross-process Binance API rate-limit and request weight coordinator.

Backed by SQLite with WAL mode to provide cooperative request budgeting,
priority tiers, and synchronized backoff across the trading runner,
interactive Telegram assistant, and background watchlist workers.
Conservatively budgeted to ensure the co-located legacy S6.4.1 PAPER engine
has abundant headroom on the shared public IP.
"""
from __future__ import annotations

from contextlib import contextmanager
from enum import IntEnum
import logging
from pathlib import Path
import os
import sqlite3
import time
from typing import Dict, Optional, Tuple

logger = logging.getLogger("rate_limiter")


class RequestPriority(IntEnum):
    """Hierarchical request priorities. Lower integer = higher priority."""

    POSITION_MONITORING = 1  # Stop-loss, take-profit, position risk management
    RECONCILIATION = 2       # Startup recovery, crash reconciliation, gap detection
    TRADING_SCANNER = 3      # 3-coin automatic scanner (BTC, ETH, SOL)
    USER_ANALYSIS = 4        # Interactive user on-demand analysis requests
    WATCHLIST_MONITORING = 5 # Background watchlist periodic monitoring
    NONESSENTIAL = 6         # Auxiliary macro/fundamental or statistics lookups


class SharedRateLimitCoordinator:
    """SQLite-backed cooperative cross-process rate limiter."""

    def __init__(
        self,
        db_path: Optional[Path | str] = None,
        max_weight_per_minute: int = 600,  # 50% of Binance 1200 IP limit to protect legacy bot
        reserved_ratio: float = 0.30,      # 30% reserved for Priority 1 & 2
    ):
        if db_path is None:
            from config.settings import DATA_DIR
            db_path = Path(os.getenv("BOT_SHARED_MARKET_DIR", str(DATA_DIR))) / "api_rate_limiter.sqlite"
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.max_weight_per_minute = max_weight_per_minute
        self.reserved_weight = int(max_weight_per_minute * reserved_ratio)
        self._init_db()

    @contextmanager
    def _get_connection(self):
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=5.0,
            check_same_thread=False,
            isolation_level=None,
        )
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        try:
            yield conn
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _init_db(self) -> None:
        try:
            with self._get_connection() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS request_budget (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp REAL NOT NULL,
                        weight INTEGER NOT NULL,
                        priority INTEGER NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS global_backoff (
                        id INTEGER PRIMARY KEY CHECK(id = 1),
                        backoff_until REAL NOT NULL DEFAULT 0.0,
                        failure_category TEXT,
                        retry_after REAL,
                        updated_at REAL NOT NULL DEFAULT 0.0
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS rate_limit_telemetry (
                        metric TEXT PRIMARY KEY,
                        value INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_budget_ts ON request_budget(timestamp)")
                conn.execute("INSERT OR IGNORE INTO global_backoff (id, backoff_until, updated_at) VALUES (1, 0.0, 0.0)")
                for m in ("allowed", "rejected", "backoff_blocked", "429_events", "418_events", "weight_spent"):
                    conn.execute("INSERT OR IGNORE INTO rate_limit_telemetry (metric, value) VALUES (?, 0)", (m,))
        except Exception as exc:
            logger.warning("Failed to initialize rate limiter DB: %s", exc)

    def _increment_telemetry(self, metric: str, amount: int = 1) -> None:
        try:
            with self._get_connection() as conn:
                conn.execute(
                    "UPDATE rate_limit_telemetry SET value = value + ? WHERE metric = ?",
                    (amount, metric),
                )
        except Exception:
            pass

    def check_backoff(self) -> Tuple[bool, float, Optional[str]]:
        """Check if global cross-process backoff is active."""
        now = time.time()
        try:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT backoff_until, failure_category FROM global_backoff WHERE id = 1"
                ).fetchone()
            if row and row[0] > now:
                remaining = row[0] - now
                return True, remaining, row[1]
            return False, 0.0, None
        except Exception:
            return False, 0.0, None

    def acquire(
        self,
        weight: int = 1,
        priority: RequestPriority | int = RequestPriority.USER_ANALYSIS,
        timeout: float = 2.0,
    ) -> bool:
        """Attempt to acquire request weight under priority hierarchy."""
        start_time = time.time()
        p_val = int(priority)
        w_val = max(1, int(weight))

        while True:
            now = time.time()
            if (now - start_time) > timeout:
                if p_val <= int(RequestPriority.POSITION_MONITORING):
                    logger.warning("Emergency acquisition for critical position monitoring on timeout")
                    return True
                self._increment_telemetry("rejected")
                return False

            # Check global backoff
            in_backoff, remaining, cat = self.check_backoff()
            if in_backoff:
                # Priority 1 (Position Monitoring) may attempt to proceed if remaining is very short,
                # but standard practice is to wait or respect backoff
                if p_val > int(RequestPriority.POSITION_MONITORING) or remaining > 2.0:
                    self._increment_telemetry("backoff_blocked")
                    if (now + remaining - start_time) <= timeout:
                        time.sleep(min(remaining, 0.2))
                        continue
                    return False

            try:
                with self._get_connection() as conn:
                    # Clean up entries older than 60 seconds
                    cutoff = now - 60.0
                    conn.execute("DELETE FROM request_budget WHERE timestamp < ?", (cutoff,))

                    # Compute used weight in last 60 seconds
                    row = conn.execute("SELECT sum(weight) FROM request_budget").fetchone()
                    used_weight = row[0] if (row and row[0] is not None) else 0

                    # Check available capacity
                    available = self.max_weight_per_minute - used_weight

                    # If lower priority (> POSITION_MONITORING & RECONCILIATION), reserve capacity
                    if p_val > int(RequestPriority.RECONCILIATION):
                        usable_budget = max(0, available - self.reserved_weight)
                    else:
                        usable_budget = available

                    if usable_budget >= w_val:
                        # Record request
                        conn.execute(
                            "INSERT INTO request_budget (timestamp, weight, priority) VALUES (?, ?, ?)",
                            (now, w_val, p_val),
                        )
                        self._increment_telemetry("allowed")
                        self._increment_telemetry("weight_spent", w_val)
                        return True

            except sqlite3.OperationalError as op_err:
                # Lock contention; position monitoring fails open after 250ms to prevent risk delays
                if p_val <= int(RequestPriority.POSITION_MONITORING) and (time.time() - start_time) > 0.25:
                    logger.warning("Position monitoring bypassing rate limiter lock contention after 250ms")
                    return True
                time.sleep(0.02)
                continue
            except Exception as exc:
                logger.warning("Rate limiter acquisition error: %s", exc)
                return True  # Fail open in unexpected error to avoid freezing position management

            time.sleep(0.05)

    def report_response_headers(self, headers: Dict[str, Any]) -> None:
        """Inspect Binance rate-limit headers (e.g. x-mbx-used-weight-1m)."""
        if not headers:
            return
        used_header = headers.get("x-mbx-used-weight-1m") or headers.get("X-MBX-USED-WEIGHT-1M")
        if used_header:
            try:
                used_val = int(used_header)
                if used_val > (self.max_weight_per_minute * 1.5):
                    logger.warning("Exchange reports high IP weight usage: %d", used_val)
            except (ValueError, TypeError):
                pass

    def report_failure(
        self,
        category: str,
        retry_after: Optional[float] = None,
        status_code: Optional[int] = None,
    ) -> None:
        """Trigger global cross-process backoff on rate-limit or ban events."""
        now = time.time()
        backoff_seconds = 10.0
        if status_code == 429 or "429" in str(category):
            backoff_seconds = float(retry_after) if (retry_after and retry_after > 0) else 30.0
            self._increment_telemetry("429_events")
        elif status_code == 418 or "418" in str(category):
            backoff_seconds = float(retry_after) if (retry_after and retry_after > 0) else 120.0
            self._increment_telemetry("418_events")
        elif retry_after and retry_after > 0:
            backoff_seconds = float(retry_after)

        backoff_until = now + backoff_seconds
        try:
            with self._get_connection() as conn:
                conn.execute(
                    """
                    UPDATE global_backoff
                    SET backoff_until = max(backoff_until, ?),
                        failure_category = ?,
                        retry_after = ?,
                        updated_at = ?
                    WHERE id = 1
                    """,
                    (backoff_until, str(category), retry_after, now),
                )
            logger.warning(
                "Global API rate limiter activated backoff for %.1fs (reason: %s)",
                backoff_seconds,
                category,
            )
        except Exception as exc:
            logger.warning("Failed to record global backoff: %s", exc)

    def get_budget_status(self) -> Dict[str, Any]:
        now = time.time()
        try:
            with self._get_connection() as conn:
                cutoff = now - 60.0
                row = conn.execute("SELECT sum(weight) FROM request_budget WHERE timestamp >= ?", (cutoff,)).fetchone()
                used = row[0] if (row and row[0] is not None) else 0
                b_row = conn.execute("SELECT backoff_until, failure_category FROM global_backoff WHERE id = 1").fetchone()
            backoff_active = bool(b_row and b_row[0] > now)
            backoff_sec = max(0.0, b_row[0] - now) if backoff_active else 0.0
            return {
                "max_weight_per_minute": self.max_weight_per_minute,
                "used_weight_last_60s": used,
                "available_weight": max(0, self.max_weight_per_minute - used),
                "reserved_for_positions": self.reserved_weight,
                "backoff_active": backoff_active,
                "backoff_remaining_seconds": backoff_sec,
                "backoff_category": b_row[1] if b_row else None,
            }
        except Exception:
            return {"max_weight_per_minute": self.max_weight_per_minute, "used_weight_last_60s": 0}

    def get_telemetry(self) -> Dict[str, int]:
        try:
            with self._get_connection() as conn:
                rows = conn.execute("SELECT metric, value FROM rate_limit_telemetry").fetchall()
                return {r[0]: r[1] for r in rows}
        except Exception:
            return {}

    def clear(self) -> None:
        """Clear state (for isolated unit tests)."""
        try:
            with self._get_connection() as conn:
                conn.execute("DELETE FROM request_budget")
                conn.execute("UPDATE global_backoff SET backoff_until = 0.0, failure_category = NULL, retry_after = NULL")
        except Exception:
            pass


# Global singleton instance
shared_rate_limiter = SharedRateLimitCoordinator()
