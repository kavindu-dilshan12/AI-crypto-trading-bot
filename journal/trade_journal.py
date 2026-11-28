from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

from config.settings import ADVANCED_SIGNALS_CSV_FILE, JOURNAL_DB_FILE, SIGNALS_CSV_FILE, TRADES_CSV_FILE


class TradeJournal:
    """SQLite journal with CSV mirrors for easy inspection/export."""

    def __init__(self, db_path=JOURNAL_DB_FILE, signals_csv=SIGNALS_CSV_FILE, trades_csv=TRADES_CSV_FILE, advanced_signals_csv=None, read_only: bool = False):
        self.db_path = Path(db_path)
        self.signals_csv = Path(signals_csv)
        self.trades_csv = Path(trades_csv)
        self.advanced_signals_csv = Path(advanced_signals_csv) if advanced_signals_csv is not None else Path(signals_csv).with_name("advanced_signals.csv")
        self.read_only = bool(read_only)
        if not self.read_only:
            for path in (self.db_path, self.signals_csv, self.trades_csv, self.advanced_signals_csv):
                path.parent.mkdir(parents=True, exist_ok=True)
            self._create_schema()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _connect(self):
        if self.read_only:
            uri = f"file:{self.db_path.resolve()}?mode=ro"
            return sqlite3.connect(uri, uri=True, timeout=10)
        connection = sqlite3.connect(self.db_path, timeout=10)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        return connection

    def _create_schema(self) -> None:
        with self._connect() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS signal_journal (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    live_price REAL,
                    primary_candle_time TEXT,
                    market_signal TEXT,
                    market_score REAL,
                    strategy_signal TEXT,
                    strategy_confidence REAL,
                    final_signal TEXT,
                    final_confidence REAL,
                    buy_score REAL,
                    sell_score REAL,
                    reason TEXT,
                    action TEXT,
                    pending_status TEXT
                )
                """
            )
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS trade_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    trade_id INTEGER,
                    event_type TEXT NOT NULL,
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
            # Migrate journals created by earlier builds without destroying history.
            trade_columns = {row[1] for row in con.execute("PRAGMA table_info(trade_events)").fetchall()}
            if "reason" not in trade_columns:
                con.execute("ALTER TABLE trade_events ADD COLUMN reason TEXT")

            signal_columns = {row[1] for row in con.execute("PRAGMA table_info(signal_journal)").fetchall()}
            for column, column_type in (
                ("advanced_signal", "TEXT"),
                ("advanced_score", "REAL"),
                ("advanced_confidence", "REAL"),
                ("advanced_mode", "TEXT"),
                ("advanced_reason", "TEXT"),
            ):
                if column not in signal_columns:
                    con.execute(f"ALTER TABLE signal_journal ADD COLUMN {column} {column_type}")

            con.execute("""
                CREATE TABLE IF NOT EXISTS trades (
                    trade_id INTEGER PRIMARY KEY, signal_id TEXT, symbol TEXT, side TEXT,
                    signal_generated_at TEXT, entry_time TEXT, exit_time TEXT, entry_price REAL,
                    exit_price REAL, original_stop REAL, final_stop REAL, take_profit REAL,
                    original_size REAL, realized_pnl REAL, close_reason TEXT, duration_seconds REAL,
                    balance_after REAL, entry_reason TEXT, fundamental_json TEXT,
                    gross_pnl REAL, net_pnl REAL, entry_fee REAL, exit_fee REAL, total_fees REAL
                )
            """)
            trades_columns = {row[1] for row in con.execute("PRAGMA table_info(trades)").fetchall()}
            for col in ("gross_pnl", "net_pnl", "entry_fee", "exit_fee", "total_fees"):
                if col not in trades_columns:
                    con.execute(f"ALTER TABLE trades ADD COLUMN {col} REAL")
            con.execute("""
                CREATE TABLE IF NOT EXISTS fundamental_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, signal TEXT, score REAL,
                    confidence REAL, next_event TEXT, next_event_time TEXT, event_guard INTEGER, details TEXT
                )
            """)
            con.execute("""
                CREATE TABLE IF NOT EXISTS source_health (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, source TEXT, ok INTEGER,
                    configured INTEGER, error TEXT, latency_ms REAL, details TEXT
                )
            """)
            con.execute("CREATE INDEX IF NOT EXISTS idx_signal_time ON signal_journal(timestamp)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_trade_event_time ON trade_events(timestamp)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_trade_event_trade ON trade_events(trade_id)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_fundamental_time ON fundamental_snapshots(timestamp)")

    @staticmethod
    def _append_csv(path: Path, fieldnames: list[str], row: dict) -> None:
        exists = path.exists() and path.stat().st_size > 0
        with path.open("a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
            if not exists:
                writer.writeheader()
            writer.writerow(row)

    def log_signal(self, *, symbol: str, live_price: float | None, analysis: dict, action: str = "", pending_status: str = "") -> None:
        strategy = analysis.get("strategy", {})
        market = analysis.get("market", {})
        decision = analysis.get("decision", {})
        advanced = analysis.get("advanced", {})
        advanced_reason = "; ".join(advanced.get("reasons", [])[:4])
        row = {
            "timestamp": self._now(),
            "symbol": symbol,
            "live_price": live_price,
            "primary_candle_time": str(analysis.get("latest_primary", "")),
            "market_signal": market.get("signal", "HOLD"),
            "market_score": float(market.get("total", 0.0) or 0.0),
            "strategy_signal": strategy.get("signal", "HOLD"),
            "strategy_confidence": float(strategy.get("confidence", 0.0) or 0.0),
            "final_signal": decision.get("signal", "HOLD"),
            "final_confidence": float(decision.get("confidence", 0.0) or 0.0),
            "buy_score": float(strategy.get("buy_score", 0.0) or 0.0),
            "sell_score": float(strategy.get("sell_score", 0.0) or 0.0),
            "reason": decision.get("reason", ""),
            "action": action,
            "pending_status": pending_status,
            "advanced_signal": advanced.get("signal", "HOLD"),
            "advanced_score": float(advanced.get("score", 0.0) or 0.0),
            "advanced_confidence": float(advanced.get("confidence", 0.0) or 0.0),
            "advanced_mode": decision.get("advanced_mode", analysis.get("advanced_mode", "OBSERVE")),
            "advanced_reason": advanced_reason,
        }
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO signal_journal (
                    timestamp, symbol, live_price, primary_candle_time,
                    market_signal, market_score, strategy_signal, strategy_confidence,
                    final_signal, final_confidence, buy_score, sell_score, reason,
                    action, pending_status, advanced_signal, advanced_score,
                    advanced_confidence, advanced_mode, advanced_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                tuple(row[k] for k in [
                    "timestamp", "symbol", "live_price", "primary_candle_time",
                    "market_signal", "market_score", "strategy_signal", "strategy_confidence",
                    "final_signal", "final_confidence", "buy_score", "sell_score", "reason",
                    "action", "pending_status", "advanced_signal", "advanced_score",
                    "advanced_confidence", "advanced_mode", "advanced_reason",
                ]),
            )

        # Preserve the original signals.csv schema so existing long-run files
        # remain readable.  Advanced data gets its own append-only CSV.
        base_fields = [
            "timestamp", "symbol", "live_price", "primary_candle_time",
            "market_signal", "market_score", "strategy_signal", "strategy_confidence",
            "final_signal", "final_confidence", "buy_score", "sell_score", "reason",
            "action", "pending_status",
        ]
        self._append_csv(self.signals_csv, base_fields, row)

        advanced_row = {
            "timestamp": row["timestamp"],
            "symbol": symbol,
            "live_price": live_price,
            "primary_candle_time": row["primary_candle_time"],
            "advanced_signal": row["advanced_signal"],
            "advanced_score": row["advanced_score"],
            "advanced_confidence": row["advanced_confidence"],
            "advanced_mode": row["advanced_mode"],
            "advanced_reason": row["advanced_reason"],
            "components_json": json.dumps(advanced.get("components", {}), default=str, sort_keys=True),
        }
        self._append_csv(self.advanced_signals_csv, list(advanced_row.keys()), advanced_row)

    def log_trade_event(self, event: dict, position: dict | None = None, balance: float | None = None) -> None:
        position = position or {}
        details_payload = {k: v for k, v in event.items() if k not in {"time"}}
        if position:
            for k in (
                "spread_enabled", "spread_bps", "slippage_enabled", "slippage_bps",
                "entry_reference_price", "entry_price",
            ):
                if k not in details_payload and k in position:
                    details_payload[k] = position[k]
            if str(event.get("type") or "").upper() in ("CLOSE", "PARTIAL_TP"):
                for k in ("exit_reference_price", "exit_price"):
                    if k not in details_payload and k in position:
                        details_payload[k] = position[k]
        row = {
            "timestamp": event.get("time") or self._now(),
            "trade_id": event.get("trade_id", position.get("trade_id")),
            "event_type": event.get("type", "EVENT"),
            "signal": event.get("signal", position.get("signal")),
            "price": event.get("price"),
            "quantity": event.get("quantity"),
            "pnl": event.get("pnl", 0.0),
            "balance": event.get("balance", balance),
            "reason": event.get("reason", ""),
            "details": json.dumps(details_payload, default=str, sort_keys=True),
        }
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO trade_events (
                    timestamp, trade_id, event_type, signal, price, quantity, pnl, balance, reason, details
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["timestamp"], row["trade_id"], row["event_type"], row["signal"],
                    row["price"], row["quantity"], row["pnl"], row["balance"], row["reason"], row["details"],
                ),
            )
        csv_fields = ["timestamp", "trade_id", "event_type", "signal", "price", "quantity", "pnl", "balance", "reason", "details"]
        self._append_csv(self.trades_csv, csv_fields, row)

    def recent_trade_events(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._connect() as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                "SELECT * FROM trade_events ORDER BY id DESC LIMIT ?", (max(1, int(limit)),)
            ).fetchall()
        return [dict(row) for row in reversed(rows)]


    def sync_closed_trade(self, trade: dict, symbol: str = "BTCUSDT") -> None:
        """Upsert one fully-settled trade summary while preserving event-level history."""
        gross_pnl = float(trade.get("gross_realized_pnl", trade.get("realized_pnl", 0.0)) or 0.0)
        net_pnl = float(trade.get("net_realized_pnl", trade.get("realized_pnl", 0.0)) or 0.0)
        entry_fee = float(trade.get("entry_fee", 0.0) or 0.0)
        exit_fee = float(trade.get("exit_fee", 0.0) or 0.0)
        total_fees = float(trade.get("total_fees", 0.0) or 0.0)

        with self._connect() as con:
            con.execute(
                """INSERT INTO trades(
                    trade_id,signal_id,symbol,side,signal_generated_at,entry_time,exit_time,entry_price,exit_price,
                    original_stop,final_stop,take_profit,original_size,realized_pnl,close_reason,duration_seconds,
                    balance_after,entry_reason,fundamental_json,gross_pnl,net_pnl,entry_fee,exit_fee,total_fees
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(trade_id) DO UPDATE SET
                    exit_time=excluded.exit_time, exit_price=excluded.exit_price, final_stop=excluded.final_stop,
                    realized_pnl=excluded.realized_pnl, close_reason=excluded.close_reason,
                    duration_seconds=excluded.duration_seconds, balance_after=excluded.balance_after,
                    fundamental_json=excluded.fundamental_json, gross_pnl=excluded.gross_pnl,
                    net_pnl=excluded.net_pnl, entry_fee=excluded.entry_fee, exit_fee=excluded.exit_fee,
                    total_fees=excluded.total_fees""",
                (
                    trade.get("trade_id"), trade.get("signal_id"), symbol, trade.get("signal"),
                    trade.get("signal_generated_at"), trade.get("open_time"), trade.get("close_time"),
                    trade.get("entry_price"), trade.get("exit_price"), trade.get("initial_stop_loss"),
                    trade.get("stop_loss"), trade.get("take_profit"), trade.get("original_position_size"),
                    trade.get("realized_pnl"), trade.get("close_reason"), trade.get("duration_seconds"),
                    trade.get("balance_after"), trade.get("entry_reason"),
                    json.dumps(trade.get("fundamental_snapshot"), default=str, sort_keys=True),
                    gross_pnl, net_pnl, entry_fee, exit_fee, total_fees,
                ),
            )

    def trade_timeline(self, trade_id: int) -> list[dict[str, Any]]:
        with self._connect() as con:
            con.row_factory = sqlite3.Row
            rows = con.execute("SELECT * FROM trade_events WHERE trade_id=? ORDER BY id", (int(trade_id),)).fetchall()
        return [dict(r) for r in rows]

    def closed_trade_summaries(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as con:
            con.row_factory = sqlite3.Row
            rows = con.execute("SELECT * FROM trades ORDER BY trade_id DESC LIMIT ?", (max(1, int(limit)),)).fetchall()
        return [dict(r) for r in rows]

    def log_fundamental_snapshot(self, snapshot: dict) -> None:
        nxt = snapshot.get("next_event") or {}
        row = (
            snapshot.get("updated_at") or self._now(), snapshot.get("signal"), snapshot.get("score"),
            snapshot.get("confidence"), nxt.get("name"), nxt.get("release_time"),
            1 if snapshot.get("event_guard") else 0, json.dumps(snapshot, default=str, sort_keys=True),
        )
        with self._connect() as con:
            con.execute("INSERT INTO fundamental_snapshots(timestamp,signal,score,confidence,next_event,next_event_time,event_guard,details) VALUES(?,?,?,?,?,?,?,?)", row)
            for health in snapshot.get("source_health", []):
                con.execute(
                    "INSERT INTO source_health(timestamp,source,ok,configured,error,latency_ms,details) VALUES(?,?,?,?,?,?,?)",
                    (snapshot.get("updated_at") or self._now(), health.get("source"), 1 if health.get("ok") else 0,
                     1 if health.get("configured") else 0, health.get("error"), health.get("latency_ms"), json.dumps(health, default=str)),
                )
