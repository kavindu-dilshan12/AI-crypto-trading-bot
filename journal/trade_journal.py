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

    def __init__(self, db_path=JOURNAL_DB_FILE, signals_csv=SIGNALS_CSV_FILE, trades_csv=TRADES_CSV_FILE, advanced_signals_csv=None):
        self.db_path = Path(db_path)
        self.signals_csv = Path(signals_csv)
        self.trades_csv = Path(trades_csv)
        self.advanced_signals_csv = Path(advanced_signals_csv) if advanced_signals_csv is not None else Path(signals_csv).with_name("advanced_signals.csv")
        for path in (self.db_path, self.signals_csv, self.trades_csv, self.advanced_signals_csv):
            path.parent.mkdir(parents=True, exist_ok=True)
        self._create_schema()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _connect(self):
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

            con.execute("CREATE INDEX IF NOT EXISTS idx_signal_time ON signal_journal(timestamp)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_trade_event_time ON trade_events(timestamp)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_trade_event_trade ON trade_events(trade_id)")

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
            "details": json.dumps({k: v for k, v in event.items() if k not in {"time"}}, default=str, sort_keys=True),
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
