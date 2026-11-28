"""Cross-process shared market data cache backed by SQLite with WAL mode.

Provides thread- and process-safe caching for Binance klines and tickers across
the trading runner and interactive Telegram assistant. Never stores credentials.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import logging
import math
import os
from pathlib import Path
import sqlite3
import time
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

logger = logging.getLogger("market_cache")

# Default TTLs (seconds) by interval
TIMEFRAME_TTL_SECONDS: Dict[str, float] = {
    "1m": 30.0,
    "3m": 60.0,
    "5m": 60.0,
    "15m": 120.0,
    "30m": 180.0,
    "1h": 300.0,
    "2h": 600.0,
    "4h": 600.0,
    "6h": 900.0,
    "8h": 1200.0,
    "12h": 1800.0,
    "1d": 1800.0,
    "3d": 3600.0,
    "1w": 7200.0,
    "1M": 14400.0,
}
DEFAULT_TICKER_TTL_SECONDS = 10.0


class MarketDataCache:
    """SQLite-backed cross-process cache with WAL mode and busy timeout."""

    def __init__(self, db_path: Optional[Path | str] = None, max_entries: int = 2000):
        if db_path is None:
            from config.settings import DATA_DIR
            db_path = Path(os.getenv("BOT_SHARED_MARKET_DIR", str(DATA_DIR))) / "market_data_cache.sqlite"
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.max_entries = max_entries
        self._init_db()

    @contextmanager
    def _get_connection(self):
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            check_same_thread=False,
            isolation_level=None,  # autocommit mode, transactions handled explicitly
        )
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA busy_timeout = 10000")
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
                    CREATE TABLE IF NOT EXISTS candle_cache (
                        cache_key TEXT PRIMARY KEY,
                        exchange TEXT NOT NULL,
                        symbol TEXT NOT NULL,
                        interval TEXT NOT NULL,
                        limit_count INTEGER NOT NULL,
                        closed_only INTEGER NOT NULL,
                        data_json TEXT NOT NULL,
                        latest_candle_open_ms INTEGER,
                        latest_candle_close_ms INTEGER,
                        retrieved_at REAL NOT NULL,
                        expires_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS ticker_cache (
                        symbol TEXT PRIMARY KEY,
                        price REAL NOT NULL,
                        retrieved_at REAL NOT NULL,
                        expires_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS cache_telemetry (
                        metric TEXT PRIMARY KEY,
                        value INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_candle_expires ON candle_cache(expires_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_ticker_expires ON ticker_cache(expires_at)")
                for metric in ("hits", "misses", "writes", "pruned", "corrupted"):
                    conn.execute("INSERT OR IGNORE INTO cache_telemetry (metric, value) VALUES (?, 0)", (metric,))
        except Exception as exc:
            logger.warning("Failed to initialize market cache DB: %s", exc)

    def _increment_telemetry(self, metric: str) -> None:
        try:
            with self._get_connection() as conn:
                conn.execute(
                    "UPDATE cache_telemetry SET value = value + 1 WHERE metric = ?",
                    (metric,),
                )
        except Exception:
            pass

    def make_candle_key(
        self,
        symbol: str,
        interval: str,
        limit: int,
        closed_only: bool,
        exchange: str = "binance",
    ) -> str:
        return f"{exchange}:spot:{symbol.upper()}:{interval}:{int(limit)}:{1 if closed_only else 0}"

    def get_candles(
        self,
        symbol: str,
        interval: str,
        limit: int,
        closed_only: bool = True,
        max_age_seconds: Optional[float] = None,
        exchange: str = "binance",
    ) -> Optional[pd.DataFrame]:
        """Retrieve cached candle DataFrame if fresh and uncorrupted."""
        key = self.make_candle_key(symbol, interval, limit, closed_only, exchange)
        now = time.time()
        try:
            with self._get_connection() as conn:
                row = conn.execute(
                    """
                    SELECT data_json, retrieved_at, expires_at, latest_candle_close_ms
                    FROM candle_cache WHERE cache_key = ?
                    """,
                    (key,),
                ).fetchone()

            if not row:
                self._increment_telemetry("misses")
                return None

            data_json, retrieved_at, expires_at, latest_close_ms = row
            # Expiry check
            effective_expiry = expires_at
            if max_age_seconds is not None:
                effective_expiry = min(effective_expiry, retrieved_at + max_age_seconds)

            if now > effective_expiry:
                self._increment_telemetry("misses")
                return None

            # For closed candles, verify latest candle close is in past
            if closed_only and latest_close_ms:
                if latest_close_ms > (now * 1000):
                    self._increment_telemetry("misses")
                    return None

            try:
                records = json.loads(data_json)
                if not isinstance(records, list):
                    raise ValueError("Cached payload is not a list")
                df = pd.DataFrame(records)
                if df.empty:
                    self._increment_telemetry("misses")
                    return None
                if "Open Time" in df.columns:
                    df["Open Time"] = pd.to_datetime(df["Open Time"], utc=True)
                if "Close Time" in df.columns:
                    df["Close Time"] = pd.to_datetime(df["Close Time"], utc=True)
                self._increment_telemetry("hits")
                return df
            except Exception as parse_err:
                logger.warning("Corrupted candle cache record for %s: %s", key, parse_err)
                self._increment_telemetry("corrupted")
                self.invalidate_candles(key)
                return None

        except Exception as db_err:
            logger.warning("Error reading market cache for %s: %s", key, db_err)
            self._increment_telemetry("misses")
            return None

    def put_candles(
        self,
        symbol: str,
        interval: str,
        limit: int,
        df: pd.DataFrame,
        closed_only: bool = True,
        ttl_seconds: Optional[float] = None,
        exchange: str = "binance",
    ) -> bool:
        """Store clean candle DataFrame into cache."""
        if df is None or df.empty:
            return False
        key = self.make_candle_key(symbol, interval, limit, closed_only, exchange)
        now = time.time()
        ttl = ttl_seconds if ttl_seconds is not None else TIMEFRAME_TTL_SECONDS.get(interval, 120.0)
        expires_at = now + ttl

        try:
            # Determine latest candle timestamps
            latest_open_ms: Optional[int] = None
            latest_close_ms: Optional[int] = None
            if "Open Time" in df.columns and len(df) > 0:
                ts = df.iloc[-1]["Open Time"]
                latest_open_ms = int(pd.Timestamp(ts).timestamp() * 1000)
            if "Close Time" in df.columns and len(df) > 0:
                ts = df.iloc[-1]["Close Time"]
                if pd.notna(ts):
                    latest_close_ms = int(pd.Timestamp(ts).timestamp() * 1000)

            # Serialize DataFrame to records with ISO format strings for datetimes
            df_serializable = df.copy()
            if "Open Time" in df_serializable.columns:
                df_serializable["Open Time"] = df_serializable["Open Time"].astype(str)
            if "Close Time" in df_serializable.columns:
                df_serializable["Close Time"] = df_serializable["Close Time"].astype(str)
            records = df_serializable.to_dict(orient="records")
            data_json = json.dumps(records)

            for attempt in range(3):
                try:
                    with self._get_connection() as conn:
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO candle_cache (
                                cache_key, exchange, symbol, interval, limit_count,
                                closed_only, data_json, latest_candle_open_ms,
                                latest_candle_close_ms, retrieved_at, expires_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                key,
                                exchange,
                                symbol.upper(),
                                interval,
                                int(limit),
                                1 if closed_only else 0,
                                data_json,
                                latest_open_ms,
                                latest_close_ms,
                                now,
                                expires_at,
                            ),
                        )
                    self._increment_telemetry("writes")
                    self._maybe_prune()
                    return True
                except sqlite3.OperationalError as op_err:
                    if attempt < 2:
                        time.sleep(0.05)
                        continue
                    raise op_err
            return False
        except Exception as exc:
            logger.warning("Failed to cache candles for %s: %s", key, exc)
            return False

    def get_ticker(self, symbol: str, max_age_seconds: Optional[float] = None) -> Optional[float]:
        """Get cached live ticker price if fresh."""
        now = time.time()
        sym = symbol.upper().strip()
        try:
            with self._get_connection() as conn:
                row = conn.execute(
                    "SELECT price, retrieved_at, expires_at FROM ticker_cache WHERE symbol = ?",
                    (sym,),
                ).fetchone()
            if not row:
                self._increment_telemetry("misses")
                return None
            price, retrieved_at, expires_at = row
            if now > expires_at:
                self._increment_telemetry("misses")
                return None
            if max_age_seconds is not None and (now - retrieved_at) > max_age_seconds:
                self._increment_telemetry("misses")
                return None
            if math.isfinite(price) and price > 0:
                self._increment_telemetry("hits")
                return float(price)
            self._increment_telemetry("misses")
            return None
        except Exception:
            self._increment_telemetry("misses")
            return None

    def put_ticker(self, symbol: str, price: float, ttl_seconds: float = DEFAULT_TICKER_TTL_SECONDS) -> bool:
        """Cache live ticker price."""
        if not math.isfinite(price) or price <= 0:
            return False
        now = time.time()
        sym = symbol.upper().strip()
        expires_at = now + ttl_seconds
        try:
            with self._get_connection() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO ticker_cache (symbol, price, retrieved_at, expires_at) VALUES (?, ?, ?, ?)",
                    (sym, float(price), now, expires_at),
                )
            self._increment_telemetry("writes")
            return True
        except Exception:
            return False

    def invalidate_candles(self, cache_key: str) -> None:
        try:
            with self._get_connection() as conn:
                conn.execute("DELETE FROM candle_cache WHERE cache_key = ?", (cache_key,))
        except Exception:
            pass

    def _maybe_prune(self) -> None:
        now = time.time()
        # Random check or opportunistic prune
        if int(now) % 30 == 0:
            self.prune_expired()

    def prune_expired(self) -> int:
        """Remove expired entries to bound cache size."""
        now = time.time()
        pruned_count = 0
        try:
            with self._get_connection() as conn:
                c1 = conn.execute("DELETE FROM candle_cache WHERE expires_at < ?", (now,)).rowcount
                c2 = conn.execute("DELETE FROM ticker_cache WHERE expires_at < ?", (now,)).rowcount
                pruned_count = max(0, c1) + max(0, c2)

                # If still over max entries, remove oldest
                total_candles = conn.execute("SELECT count(*) FROM candle_cache").fetchone()[0]
                if total_candles > self.max_entries:
                    excess = total_candles - self.max_entries
                    conn.execute(
                        "DELETE FROM candle_cache WHERE cache_key IN (SELECT cache_key FROM candle_cache ORDER BY retrieved_at ASC LIMIT ?)",
                        (excess,),
                    )
                    pruned_count += excess

                if pruned_count > 0:
                    conn.execute(
                        "UPDATE cache_telemetry SET value = value + ? WHERE metric = 'pruned'",
                        (pruned_count,),
                    )
        except Exception as exc:
            logger.warning("Error pruning market cache: %s", exc)
        return pruned_count

    def get_telemetry(self) -> Dict[str, int]:
        try:
            with self._get_connection() as conn:
                rows = conn.execute("SELECT metric, value FROM cache_telemetry").fetchall()
                return {r[0]: r[1] for r in rows}
        except Exception:
            return {}

    def clear(self) -> None:
        """Clear all cache tables (for isolated testing)."""
        try:
            with self._get_connection() as conn:
                conn.execute("DELETE FROM candle_cache")
                conn.execute("DELETE FROM ticker_cache")
        except Exception:
            pass


# Global singleton instance
shared_market_cache = MarketDataCache()
