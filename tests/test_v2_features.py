from __future__ import annotations

from pathlib import Path

import pandas as pd

from backtesting.simulator import BacktestSettings, open_position, process_position_bar
from bot.analysis import create_pending_entry, evaluate_pending_entry
from indicators.engine import calculate_all
from journal.trade_journal import TradeJournal
from paper_trading.engine import PaperTradingEngine
from validation.paper_validation import evaluate_paper_performance


def _open_buy(paper: PaperTradingEngine):
    return paper.open_trade(
        signal="BUY",
        entry_price=100.0,
        stop_loss=98.0,
        take_profit=104.0,
        position_size=10.0,
        confidence=90.0,
        risk_reward=2.0,
    )


def _open_sell(paper: PaperTradingEngine):
    return paper.open_trade(
        signal="SELL",
        entry_price=100.0,
        stop_loss=102.0,
        take_profit=96.0,
        position_size=10.0,
        confidence=90.0,
        risk_reward=2.0,
    )


def test_dashboard_account_equity_tracks_unrealized_pnl():
    paper = PaperTradingEngine(10000)
    assert _open_buy(paper)["success"]
    paper.update_price(101.0)
    account = paper.get_account_snapshot()
    assert account["balance"] == 10000.0
    assert account["unrealized_pnl"] == 10.0
    assert account["equity"] == 10010.0


def test_buy_partial_tp_and_break_even_activate_at_one_r():
    paper = PaperTradingEngine(10000)
    _open_buy(paper)
    result = paper.update_price(102.0)
    position = result["position"]
    types = [e["type"] for e in result["events"]]
    assert "PARTIAL_TP" in types
    assert "BREAK_EVEN" in types
    assert position["partial_taken"] is True
    assert position["remaining_position_size"] == 5.0
    assert position["stop_loss"] == 100.0
    assert paper.get_balance() == 10010.0


def test_sell_partial_tp_and_break_even_are_direction_correct():
    paper = PaperTradingEngine(10000)
    _open_sell(paper)
    result = paper.update_price(98.0)
    position = result["position"]
    assert position["partial_taken"] is True
    assert position["remaining_position_size"] == 5.0
    assert position["stop_loss"] == 100.0
    assert paper.get_balance() == 10010.0


def test_trailing_stop_only_moves_in_profit_protecting_direction_buy():
    paper = PaperTradingEngine(10000)
    _open_buy(paper)
    result = paper.update_price(103.2)  # 1.6R
    p = result["position"]
    assert p["trailing_activated"] is True
    first_stop = p["stop_loss"]
    assert first_stop > 100.0
    result = paper.update_price(103.6)
    assert result["position"]["stop_loss"] >= first_stop


def test_trailing_stop_only_moves_in_profit_protecting_direction_sell():
    paper = PaperTradingEngine(10000)
    _open_sell(paper)
    result = paper.update_price(96.8)  # 1.6R
    p = result["position"]
    assert p["trailing_activated"] is True
    first_stop = p["stop_loss"]
    assert first_stop < 100.0
    result = paper.update_price(96.4)
    assert result["position"]["stop_loss"] <= first_stop


def test_partial_then_final_tp_records_single_closed_trade_total_pnl():
    paper = PaperTradingEngine(10000)
    _open_buy(paper)
    result = paper.update_price(104.0)
    assert result["status"] == "CLOSED"
    assert len(paper.get_trade_history()) == 1
    # Half size exits at +1R (+10), remaining half at +2R (+20).
    assert round(result["pnl"], 8) == 30.0
    assert paper.get_balance() == 10030.0


def test_legacy_state_migrates_without_losing_open_trade(tmp_path: Path):
    state = tmp_path / "paper.json"
    state.write_text(
        '{"initial_balance":10000,"balance":10000,"trade_counter":1,"trade_history":[],"open_position":'
        '{"trade_id":1,"signal":"SELL","entry_price":100,"stop_loss":102,"take_profit":96,'
        '"position_size":10,"current_price":99,"unrealized_pnl":10,"status":"OPEN"}}',
        encoding="utf-8",
    )
    paper = PaperTradingEngine(10000, state)
    p = paper.get_open_position()
    assert p["signal"] == "SELL"
    assert p["original_position_size"] == 10.0
    assert p["remaining_position_size"] == 10.0
    assert p["initial_risk_distance"] == 2.0


def test_pending_entry_requires_retest_then_confirmation_buy():
    pending = create_pending_entry("BUY", 90, {"close": 100.0, "atr": 2.0}, 1.0)
    # Price far above anchor is not chased and has not retested.
    first = evaluate_pending_entry(pending, 101.2, mtf_data=None)
    assert first["action"] == "WAIT"
    assert first["pending"]["retest_seen"] is False
    # Retest near anchor.
    second = evaluate_pending_entry(first["pending"], 100.0, mtf_data=None)
    assert second["action"] == "WAIT"
    assert second["pending"]["retest_seen"] is True
    # Confirm at +0.05 ATR.
    third = evaluate_pending_entry(second["pending"], 100.11, mtf_data=None)
    assert third["action"] == "ENTER"


def test_pending_entry_requires_retest_then_confirmation_sell():
    pending = create_pending_entry("SELL", 90, {"close": 100.0, "atr": 2.0}, 1.0)
    first = evaluate_pending_entry(pending, 98.8, mtf_data=None)
    assert first["action"] == "WAIT"
    assert first["pending"]["retest_seen"] is False
    second = evaluate_pending_entry(first["pending"], 100.0, mtf_data=None)
    assert second["pending"]["retest_seen"] is True
    third = evaluate_pending_entry(second["pending"], 99.89, mtf_data=None)
    assert third["action"] == "ENTER"


def test_pending_entry_invalidates_opposite_move():
    pending = create_pending_entry("BUY", 90, {"close": 100.0, "atr": 2.0}, 1.0)
    result = evaluate_pending_entry(pending, 98.4, mtf_data=None)
    assert result["action"] == "CANCEL"


def test_indicator_engine_is_causal_for_existing_rows():
    rows = []
    price = 100.0
    for i in range(80):
        price += 0.2 if i % 3 else -0.05
        rows.append({"Open": price - 0.1, "High": price + 0.5, "Low": price - 0.5, "Close": price, "Volume": 1000 + i})
    df = pd.DataFrame(rows)
    full = calculate_all(df)
    prefix = calculate_all(df.iloc[:60].copy())
    for column in ["EMA20", "EMA50", "RSI", "MACD", "MACD_SIGNAL", "ATR", "ADX", "BBM", "OBV"]:
        a = full.iloc[59][column]
        b = prefix.iloc[59][column]
        if pd.isna(a) and pd.isna(b):
            continue
        assert abs(float(a) - float(b)) < 1e-9


def test_journal_writes_sqlite_and_csv(tmp_path: Path):
    journal = TradeJournal(tmp_path / "j.db", tmp_path / "signals.csv", tmp_path / "trades.csv")
    analysis = {
        "latest_primary": "2026-01-01T00:00:00+00:00",
        "market": {"signal": "SELL", "total": -100},
        "strategy": {"signal": "SELL", "confidence": 85, "buy_score": 10, "sell_score": 100},
        "decision": {"signal": "SELL", "confidence": 82, "reason": "agree"},
    }
    journal.log_signal(symbol="BTCUSDT", live_price=100, analysis=analysis, action="TEST", pending_status="WAIT")
    journal.log_trade_event({"type": "OPEN", "trade_id": 1, "price": 100, "quantity": 1, "pnl": 0}, {"signal": "SELL"}, 10000)
    assert (tmp_path / "j.db").exists()
    assert (tmp_path / "signals.csv").read_text(encoding="utf-8").count("\n") >= 2
    assert (tmp_path / "trades.csv").read_text(encoding="utf-8").count("\n") >= 2


def test_validation_not_ready_with_zero_trades():
    paper = PaperTradingEngine(10000)
    report = evaluate_paper_performance(paper)
    assert report["ready"] is False
    assert report["trades_remaining"] > 0


def test_backtest_same_bar_stop_wins_over_profit_target():
    settings = BacktestSettings(
        risk_percent=2.0,
        reward_multiple=2.0,
        min_confidence=0.0,
        partial_tp_enabled=True,
        break_even_enabled=True,
        trailing_stop_enabled=True,
    )
    position = open_position(10000, "BUY", 100.0, pd.Timestamp("2026-01-01", tz="UTC"), settings, 90)
    # This bar touches both 98 stop and 104 TP. Conservative rule must stop first.
    bar = pd.Series({"Open": 100.0, "High": 105.0, "Low": 97.0, "Close": 104.0})
    result = process_position_bar(position, bar, pd.Timestamp("2026-01-01 00:05", tz="UTC"), 10000, settings)
    assert result["status"] == "CLOSED"
    assert result["trade"]["close_reason"] == "STOP_LOSS"
    assert result["trade"]["profit"] < 0


def test_live_equity_drawdown_includes_open_position_loss():
    paper = PaperTradingEngine(10000)
    opened = paper.open_trade(
        signal="BUY",
        entry_price=100.0,
        stop_loss=98.0,
        take_profit=104.0,
        position_size=100.0,
        confidence=90.0,
        risk_reward=2.0,
    )
    assert opened["success"]
    result = paper.update_price(99.0)
    assert result["status"] == "OPEN"
    stats = paper.get_statistics()
    assert stats["equity"] == 9900.0
    assert abs(stats["max_drawdown"] - 1.0) < 1e-9


def test_runtime_tracker_does_not_credit_offline_gap(tmp_path: Path):
    from validation.runtime_tracker import RuntimeTracker

    tracker = RuntimeTracker(tmp_path / "runtime.json", max_heartbeat_credit_seconds=120)
    first = tracker.heartbeat(1000.0)
    assert first["active_seconds"] == 0.0
    second = tracker.heartbeat(1010.0)
    assert second["active_seconds"] == 10.0
    # A long offline gap starts a new session but must not be counted as active time.
    third = tracker.heartbeat(2000.0)
    assert third["active_seconds"] == 10.0
    assert third["session_count"] == 2


def test_backtest_snapshot_excludes_candle_until_it_is_closed():
    from backtesting.engine import _closed_before

    df = pd.DataFrame(
        [
            {"Open Time": pd.Timestamp("2026-01-01 10:00", tz="UTC"), "Close": 100.0},
            {"Open Time": pd.Timestamp("2026-01-01 11:00", tz="UTC"), "Close": 101.0},
        ]
    )
    at_1059 = _closed_before(df, "1h", pd.Timestamp("2026-01-01 10:59:59", tz="UTC"))
    at_1100 = _closed_before(df, "1h", pd.Timestamp("2026-01-01 11:00:00", tz="UTC"))
    assert at_1059.empty
    assert len(at_1100) == 1
    assert at_1100.iloc[0]["Close"] == 100.0


def test_trade_journal_stores_reason_in_sqlite_and_csv(tmp_path: Path):
    import sqlite3

    db = tmp_path / "journal.db"
    csv_path = tmp_path / "trades.csv"
    journal = TradeJournal(db, tmp_path / "signals.csv", csv_path)
    journal.log_trade_event(
        {"type": "CLOSE", "trade_id": 7, "price": 95.0, "quantity": 1.0, "pnl": 5.0, "reason": "TAKE_PROFIT"},
        {"signal": "SELL"},
        10005.0,
    )
    with sqlite3.connect(db) as con:
        reason = con.execute("SELECT reason FROM trade_events WHERE trade_id=7").fetchone()[0]
    assert reason == "TAKE_PROFIT"
    assert "TAKE_PROFIT" in csv_path.read_text(encoding="utf-8")
