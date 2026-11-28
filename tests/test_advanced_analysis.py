from __future__ import annotations

from datetime import timedelta
import pandas as pd

from advanced_analysis.common import confirmed_swings
from advanced_analysis.engine import analyze as advanced_analyze, apply_to_decision
from advanced_analysis.order_flow import analyze as order_flow_analyze
from indicators.engine import calculate_all


def _df(closes: list[float], volume: float = 1000.0) -> pd.DataFrame:
    rows = []
    for i, close in enumerate(closes):
        open_price = closes[i - 1] if i else close - 0.2
        high = max(open_price, close) + 0.6
        low = min(open_price, close) - 0.6
        rows.append(
            {
                "Open Time": pd.Timestamp("2026-01-01", tz="UTC") + timedelta(hours=i),
                "Open": open_price,
                "High": high,
                "Low": low,
                "Close": close,
                "Volume": volume + i,
            }
        )
    return calculate_all(pd.DataFrame(rows))


def test_confirmed_swings_never_use_unconfirmed_last_right_bars():
    # The final candle is an extreme high, but right=2 means it cannot yet be a
    # confirmed pivot in the current closed-candle snapshot.
    df = pd.DataFrame(
        {
            "Open Time": pd.date_range("2026-01-01", periods=9, freq="h", tz="UTC"),
            "Open": [1] * 9,
            "High": [2, 3, 5, 3, 2, 3, 4, 5, 20],
            "Low": [0, 0, 0, 0, 0, 0, 0, 0, 0],
            "Close": [1] * 9,
            "Volume": [100] * 9,
        }
    )
    swings = confirmed_swings(df, left=2, right=2)
    assert all(s["index"] <= len(df) - 3 for s in swings)
    assert not any(abs(s["price"] - 20.0) < 1e-9 for s in swings)


def test_observe_mode_never_changes_trade_decision():
    decision = {"signal": "SELL", "confidence": 88.0, "reason": "base agrees"}
    advanced = {"signal": "BUY", "confidence": 99.0, "score": 90.0}
    out = apply_to_decision(decision, advanced, mode="OBSERVE")
    assert out["signal"] == "SELL"
    assert out["confidence"] == 88.0


def test_gate_mode_blocks_strong_opposite_confluence_but_never_flips_side():
    decision = {"signal": "SELL", "confidence": 88.0, "reason": "base agrees"}
    advanced = {"signal": "BUY", "confidence": 90.0, "score": 80.0}
    out = apply_to_decision(decision, advanced, mode="GATE", block_opposite_confidence=65)
    assert out["signal"] == "HOLD"
    assert "blocked SELL" in out["reason"]


def test_weight_mode_can_only_adjust_confidence_not_direction():
    decision = {"signal": "BUY", "confidence": 80.0, "reason": "base"}
    advanced = {"signal": "BUY", "confidence": 75.0, "score": 60.0}
    out = apply_to_decision(decision, advanced, mode="WEIGHT", confirm_bonus_max=8.0)
    assert out["signal"] == "BUY"
    assert 80.0 < out["confidence"] <= 88.0


def test_order_flow_is_explicitly_marked_as_proxy():
    df = _df([100 + i * 0.2 for i in range(40)])
    result = order_flow_analyze(df)
    assert result["proxy"] is True
    assert -100 <= result["score"] <= 100


def test_advanced_engine_returns_all_requested_analysis_families():
    base = [100 + (i * 0.12) + (1.8 if i % 12 < 6 else -1.8) for i in range(220)]
    data = {
        "4h": _df(base),
        "1h": _df(base),
        "15m": _df(base),
        "5m": _df(base),
    }
    result = advanced_analyze(data)
    expected = {
        "structure_4h", "structure_1h", "liquidity_1h", "liquidity_15m",
        "fibonacci_1h", "fvg_15m", "order_flow_5m", "elliott_1h",
    }
    assert expected.issubset(result["components"].keys())
    assert result["signal"] in {"BUY", "SELL", "HOLD"}
    assert -100 <= result["score"] <= 100


def test_journal_migrates_old_signal_schema_and_keeps_base_csv_shape(tmp_path):
    import sqlite3
    from journal.trade_journal import TradeJournal

    db = tmp_path / "old.db"
    with sqlite3.connect(db) as con:
        con.execute(
            """
            CREATE TABLE signal_journal (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL, symbol TEXT NOT NULL, live_price REAL,
                primary_candle_time TEXT, market_signal TEXT, market_score REAL,
                strategy_signal TEXT, strategy_confidence REAL, final_signal TEXT,
                final_confidence REAL, buy_score REAL, sell_score REAL, reason TEXT,
                action TEXT, pending_status TEXT
            )
            """
        )
    signals_csv = tmp_path / "signals.csv"
    signals_csv.write_text(
        "timestamp,symbol,live_price,primary_candle_time,market_signal,market_score,strategy_signal,strategy_confidence,final_signal,final_confidence,buy_score,sell_score,reason,action,pending_status\n",
        encoding="utf-8",
    )
    journal = TradeJournal(db, signals_csv, tmp_path / "trades.csv")
    analysis = {
        "latest_primary": "2026-01-01T00:00:00+00:00",
        "market": {"signal": "SELL", "total": -100},
        "strategy": {"signal": "SELL", "confidence": 88, "buy_score": 1, "sell_score": 9},
        "decision": {"signal": "SELL", "confidence": 86, "reason": "base", "advanced_mode": "OBSERVE"},
        "advanced": {"signal": "SELL", "score": -42, "confidence": 60, "reasons": ["liquidity sweep"], "components": {}},
    }
    journal.log_signal(symbol="BTCUSDT", live_price=100, analysis=analysis)
    with sqlite3.connect(db) as con:
        columns = {row[1] for row in con.execute("PRAGMA table_info(signal_journal)")}
        row = con.execute("SELECT advanced_signal, advanced_score FROM signal_journal ORDER BY id DESC LIMIT 1").fetchone()
    assert {"advanced_signal", "advanced_score", "advanced_confidence", "advanced_mode", "advanced_reason"}.issubset(columns)
    assert row == ("SELL", -42.0)
    assert (tmp_path / "advanced_signals.csv").exists()
    # Existing base CSV remains a 15-column file rather than being silently
    # reinterpreted with a different header mid-run.
    last_line = signals_csv.read_text(encoding="utf-8").strip().splitlines()[-1]
    assert len(last_line.split(",")) == 15
