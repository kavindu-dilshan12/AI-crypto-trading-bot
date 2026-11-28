"""
Phase 3 Fix 3B-S2B.3: Journal Execution Metadata Completeness Test Suite.

Deterministic validation of execution-policy metadata propagation and persistence
across SQLite trade_events.details and CSV trades.csv details JSON.
"""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import sqlite3
import pytest

from journal.trade_journal import TradeJournal
from main import recover_journal_mirrors
from paper_trading.engine import PaperTradingEngine


def _make_engine_and_journal(
    tmp_path: Path,
    initial_balance: float = 10000.0,
    trading_costs_enabled: bool = True,
    fee_rate: float = 0.001,
    spread_enabled: bool = True,
    spread_bps: float = 10.0,
    slippage_enabled: bool = True,
    slippage_bps: float = 5.0,
) -> tuple[PaperTradingEngine, TradeJournal, Path, Path, Path]:
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "journal.db"
    csv_file = tmp_path / "trades.csv"
    engine = PaperTradingEngine(
        initial_balance=initial_balance,
        state_file=state_file,
        trading_costs_enabled=trading_costs_enabled,
        fee_rate=fee_rate,
        spread_enabled=spread_enabled,
        spread_bps=spread_bps,
        slippage_enabled=slippage_enabled,
        slippage_bps=slippage_bps,
    )
    journal = TradeJournal(db_path=db_file, trades_csv=csv_file)
    return engine, journal, state_file, db_file, csv_file


# ------------------------------------------------------------------------------
# 1. BUY OPEN metadata to CSV
# ------------------------------------------------------------------------------
def test_01_buy_open_metadata_to_csv(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    res = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    assert res["success"] is True
    for ev in res["events"]:
        journal.log_trade_event(ev, position=res["position"], balance=engine.get_balance())

    assert csv_file.exists()
    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    row = rows[0]
    assert row["event_type"] == "OPEN"
    assert row["signal"] == "BUY"
    assert float(row["price"]) == pytest.approx(100.10, rel=1e-6)

    details = json.loads(row["details"])
    assert details["spread_enabled"] is True
    assert details["spread_bps"] == 10.0
    assert details["slippage_enabled"] is True
    assert details["slippage_bps"] == 5.0
    assert details["entry_reference_price"] == 100.0
    assert details["entry_price"] == pytest.approx(100.10, rel=1e-6)
    assert details["entry_fee"] == pytest.approx(1.001, rel=1e-6)


# ------------------------------------------------------------------------------
# 2. BUY OPEN metadata to SQLite
# ------------------------------------------------------------------------------
def test_02_buy_open_metadata_to_sqlite(tmp_path: Path):
    engine, journal, _, db_file, _ = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    res = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    for ev in res["events"]:
        journal.log_trade_event(ev, position=res["position"], balance=engine.get_balance())

    events = journal.recent_trade_events(limit=5)
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == "OPEN"
    details = json.loads(ev["details"])
    assert details["spread_enabled"] is True
    assert details["spread_bps"] == 10.0
    assert details["slippage_enabled"] is True
    assert details["slippage_bps"] == 5.0
    assert details["entry_reference_price"] == 100.0
    assert details["entry_price"] == pytest.approx(100.10, rel=1e-6)


# ------------------------------------------------------------------------------
# 3. SELL OPEN metadata to CSV
# ------------------------------------------------------------------------------
def test_03_sell_open_metadata_to_csv(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    res = engine.open_trade("SELL", 100.0, 105.0, 90.0, 10.0)
    assert res["success"] is True
    for ev in res["events"]:
        journal.log_trade_event(ev, position=res["position"], balance=engine.get_balance())

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    row = rows[0]
    assert row["event_type"] == "OPEN"
    assert row["signal"] == "SELL"
    # SELL entry fills lower than reference: 100 * (1 - 0.0010) = 99.90
    assert float(row["price"]) == pytest.approx(99.90, rel=1e-6)

    details = json.loads(row["details"])
    assert details["spread_enabled"] is True
    assert details["spread_bps"] == 10.0
    assert details["slippage_enabled"] is True
    assert details["slippage_bps"] == 5.0
    assert details["entry_reference_price"] == 100.0
    assert details["entry_price"] == pytest.approx(99.90, rel=1e-6)


# ------------------------------------------------------------------------------
# 4. SELL OPEN metadata to SQLite
# ------------------------------------------------------------------------------
def test_04_sell_open_metadata_to_sqlite(tmp_path: Path):
    engine, journal, _, db_file, _ = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    res = engine.open_trade("SELL", 100.0, 105.0, 90.0, 10.0)
    for ev in res["events"]:
        journal.log_trade_event(ev, position=res["position"], balance=engine.get_balance())

    events = journal.recent_trade_events(limit=5)
    assert len(events) == 1
    details = json.loads(events[0]["details"])
    assert details["entry_reference_price"] == 100.0
    assert details["entry_price"] == pytest.approx(99.90, rel=1e-6)
    assert details["spread_enabled"] is True
    assert details["slippage_enabled"] is True


# ------------------------------------------------------------------------------
# 5. BUY CLOSE policy snapshot
# ------------------------------------------------------------------------------
def test_05_buy_close_policy_snapshot(tmp_path: Path):
    engine, journal, _, db_file, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    res_open = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    for ev in res_open["events"]:
        journal.log_trade_event(ev, position=res_open["position"], balance=engine.get_balance())

    res_close = engine.close_trade(110.0, reason="TAKE_PROFIT")
    for ev in res_close["events"]:
        journal.log_trade_event(ev, position=res_close["trade"], balance=engine.get_balance())
    journal.sync_closed_trade(res_close["trade"])

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    close_row = rows[1]
    assert close_row["event_type"] == "CLOSE"
    details = json.loads(close_row["details"])

    assert details["spread_enabled"] is True
    assert details["spread_bps"] == 10.0
    assert details["slippage_enabled"] is True
    assert details["slippage_bps"] == 5.0
    assert details["entry_reference_price"] == 100.0
    assert details["entry_price"] == pytest.approx(100.10, rel=1e-6)
    assert details["exit_reference_price"] == 110.0
    # BUY exit fills lower: 110 * (1 - 0.0010) = 109.89
    assert details["exit_price"] == pytest.approx(109.89, rel=1e-6)


# ------------------------------------------------------------------------------
# 6. SELL CLOSE policy snapshot
# ------------------------------------------------------------------------------
def test_06_sell_close_policy_snapshot(tmp_path: Path):
    engine, journal, _, db_file, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    res_open = engine.open_trade("SELL", 100.0, 105.0, 90.0, 10.0)
    for ev in res_open["events"]:
        journal.log_trade_event(ev, position=res_open["position"], balance=engine.get_balance())

    res_close = engine.close_trade(90.0, reason="TAKE_PROFIT")
    for ev in res_close["events"]:
        journal.log_trade_event(ev, position=res_close["trade"], balance=engine.get_balance())

    events = journal.recent_trade_events(limit=5)
    close_ev = next(e for e in events if e["event_type"] == "CLOSE")
    details = json.loads(close_ev["details"])
    assert details["spread_enabled"] is True
    assert details["slippage_enabled"] is True
    assert details["entry_reference_price"] == 100.0
    assert details["entry_price"] == pytest.approx(99.90, rel=1e-6)
    assert details["exit_reference_price"] == 90.0
    # SELL exit fills higher: 90 * (1 + 0.0010) = 90.09
    assert details["exit_price"] == pytest.approx(90.09, rel=1e-6)


# ------------------------------------------------------------------------------
# 7. Entry reference versus entry fill
# ------------------------------------------------------------------------------
def test_07_entry_reference_vs_entry_fill(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=20.0, slippage_enabled=True, slippage_bps=10.0
    )
    res = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    for ev in res["events"]:
        journal.log_trade_event(ev, position=res["position"], balance=engine.get_balance())

    with csv_file.open("r", encoding="utf-8") as f:
        row = list(csv.DictReader(f))[0]
    details = json.loads(row["details"])
    # 20 bps spread / 2 + 10 bps slippage = 20 bps = 0.0020 adverse
    # entry_fill = 100.20, entry_ref = 100.00
    assert details["entry_reference_price"] == 100.0
    assert details["entry_price"] == pytest.approx(100.20, rel=1e-6)
    assert details["entry_price"] > details["entry_reference_price"]


# ------------------------------------------------------------------------------
# 8. Exit reference versus exit fill
# ------------------------------------------------------------------------------
def test_08_exit_reference_vs_exit_fill(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=20.0, slippage_enabled=True, slippage_bps=10.0
    )
    res_open = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    for ev in res_open["events"]:
        journal.log_trade_event(ev, position=res_open["position"], balance=engine.get_balance())

    res_close = engine.close_trade(110.0, reason="TAKE_PROFIT")
    for ev in res_close["events"]:
        journal.log_trade_event(ev, position=res_close["trade"], balance=engine.get_balance())

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    details = json.loads(rows[1]["details"])
    # BUY exit fill is adverse (lower): 110 * (1 - 0.0020) = 109.78
    assert details["exit_reference_price"] == 110.0
    assert details["exit_price"] == pytest.approx(109.78, rel=1e-6)
    assert details["exit_price"] < details["exit_reference_price"]


# ------------------------------------------------------------------------------
# 9. Spread-only position
# ------------------------------------------------------------------------------
def test_09_spread_only_position(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=False, slippage_bps=0.0
    )
    res_open = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    for ev in res_open["events"]:
        journal.log_trade_event(ev, position=res_open["position"], balance=engine.get_balance())
    res_close = engine.close_trade(110.0)
    for ev in res_close["events"]:
        journal.log_trade_event(ev, position=res_close["trade"], balance=engine.get_balance())

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    open_details = json.loads(rows[0]["details"])
    close_details = json.loads(rows[1]["details"])

    assert open_details["spread_enabled"] is True
    assert open_details["spread_bps"] == 10.0
    assert open_details["slippage_enabled"] is False
    assert open_details["slippage_bps"] == 0.0

    assert close_details["spread_enabled"] is True
    assert close_details["spread_bps"] == 10.0
    assert close_details["slippage_enabled"] is False
    assert close_details["slippage_bps"] == 0.0


# ------------------------------------------------------------------------------
# 10. Slippage-only position
# ------------------------------------------------------------------------------
def test_10_slippage_only_position(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=False, spread_bps=0.0, slippage_enabled=True, slippage_bps=15.0
    )
    res_open = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    for ev in res_open["events"]:
        journal.log_trade_event(ev, position=res_open["position"], balance=engine.get_balance())
    res_close = engine.close_trade(110.0)
    for ev in res_close["events"]:
        journal.log_trade_event(ev, position=res_close["trade"], balance=engine.get_balance())

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    close_details = json.loads(rows[1]["details"])

    assert close_details["spread_enabled"] is False
    assert close_details["spread_bps"] == 0.0
    assert close_details["slippage_enabled"] is True
    assert close_details["slippage_bps"] == 15.0


# ------------------------------------------------------------------------------
# 11. Combined spread, slippage, commission
# ------------------------------------------------------------------------------
def test_11_combined_spread_slippage_commission(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, trading_costs_enabled=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    res_open = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    for ev in res_open["events"]:
        journal.log_trade_event(ev, position=res_open["position"], balance=engine.get_balance())
    res_close = engine.close_trade(110.0)
    for ev in res_close["events"]:
        journal.log_trade_event(ev, position=res_close["trade"], balance=engine.get_balance())

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    close_details = json.loads(rows[1]["details"])

    assert close_details["spread_enabled"] is True
    assert close_details["slippage_enabled"] is True
    assert close_details["entry_fee"] > 0
    assert close_details["exit_fee"] > 0
    assert close_details["total_fees"] > 0
    assert close_details["gross_pnl"] > close_details["net_pnl"]


# ------------------------------------------------------------------------------
# 12. Zero-cost position
# ------------------------------------------------------------------------------
def test_12_zero_cost_position(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, trading_costs_enabled=False, fee_rate=0.0, spread_enabled=False, spread_bps=0.0, slippage_enabled=False, slippage_bps=0.0
    )
    res_open = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    for ev in res_open["events"]:
        journal.log_trade_event(ev, position=res_open["position"], balance=engine.get_balance())
    res_close = engine.close_trade(110.0)
    for ev in res_close["events"]:
        journal.log_trade_event(ev, position=res_close["trade"], balance=engine.get_balance())

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    close_details = json.loads(rows[1]["details"])

    assert close_details["spread_enabled"] is False
    assert close_details["slippage_enabled"] is False
    assert close_details["entry_price"] == close_details["entry_reference_price"] == 100.0
    assert close_details["exit_price"] == close_details["exit_reference_price"] == 110.0
    assert close_details["total_fees"] == 0.0
    assert close_details["gross_pnl"] == close_details["net_pnl"] == 100.0


# ------------------------------------------------------------------------------
# 13. Legacy position with no slippage
# ------------------------------------------------------------------------------
def test_13_legacy_position_with_no_slippage(tmp_path: Path):
    state_file = tmp_path / "paper_state.json"
    legacy_state = {
        "schema_version": 5,
        "initial_balance": 10000.0,
        "balance": 10000.0,
        "trade_counter": 1,
        "equity_peak": 10000.0,
        "max_equity_drawdown": 0.0,
        "open_position": None,
        "trade_history": [
            {
                "trade_id": 1,
                "signal": "BUY",
                "entry_price": 100.0,
                "exit_price": 110.0,
                "position_size": 10.0,
                "original_position_size": 10.0,
                "realized_pnl": 100.0,
                "balance_after": 10100.0,
                "close_reason": "TAKE_PROFIT",
            }
        ],
    }
    state_file.write_text(json.dumps(legacy_state), encoding="utf-8")

    engine = PaperTradingEngine(10000.0, state_file=state_file)
    hist = engine.get_trade_history()
    assert len(hist) == 1
    t = hist[0]
    # Loaded legacy trade preserves false for spread/slippage
    assert t["spread_enabled"] is False
    assert t["spread_bps"] == 0.0
    assert t["slippage_enabled"] is False
    assert t["slippage_bps"] == 0.0
    assert t["entry_reference_price"] == 100.0
    assert t["exit_reference_price"] == 110.0


# ------------------------------------------------------------------------------
# 14. Position opened before runtime policy change (Critical Position Snapshot)
# ------------------------------------------------------------------------------
def test_14_position_opened_before_runtime_policy_change(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    res_open = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    for ev in res_open["events"]:
        journal.log_trade_event(ev, position=res_open["position"], balance=engine.get_balance())

    # Runtime configuration changes drastically!
    engine.spread_bps = 50.0
    engine.slippage_bps = 25.0
    engine.spread_enabled = False

    # Position is closed later: MUST use original snapshot (10 bps spread, 5 bps slippage)
    res_close = engine.close_trade(110.0)
    for ev in res_close["events"]:
        journal.log_trade_event(ev, position=res_close["trade"], balance=engine.get_balance())

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    close_details = json.loads(rows[1]["details"])

    # Must preserve the original snapshot!
    assert close_details["spread_enabled"] is True
    assert close_details["spread_bps"] == 10.0
    assert close_details["slippage_enabled"] is True
    assert close_details["slippage_bps"] == 5.0
    # Exit price calculation used original snapshotted 10 bps spread + 5 bps slippage = 10 bps total adverse
    # 110 * (1 - 0.0010) = 109.89, NOT runtime 50/25 values!
    assert close_details["exit_price"] == pytest.approx(109.89, rel=1e-6)


# ------------------------------------------------------------------------------
# 15. Partial TP leg metadata
# ------------------------------------------------------------------------------
def test_15_partial_tp_leg_metadata(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    # 1.0R = 5.0 move -> favorable price 105.0 triggers 1.0R partial TP
    res_open = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0, partial_tp_enabled=True, partial_tp_r=1.0)
    for ev in res_open["events"]:
        journal.log_trade_event(ev, position=res_open["position"], balance=engine.get_balance())

    events = engine._apply_profit_management(105.0)
    assert len(events) >= 1
    ptp_ev = next(e for e in events if e["type"] == "PARTIAL_TP")
    journal.log_trade_event(ptp_ev, position=engine.get_open_position(), balance=engine.get_balance())

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    row = rows[1]
    assert row["event_type"] == "PARTIAL_TP"
    details = json.loads(row["details"])

    assert details["spread_enabled"] is True
    assert details["spread_bps"] == 10.0
    assert details["slippage_enabled"] is True
    assert details["slippage_bps"] == 5.0
    assert details["entry_reference_price"] == 100.0
    assert details["entry_price"] == pytest.approx(100.10, rel=1e-6)
    assert details["exit_reference_price"] == 105.0
    # 105 * (1 - 0.0010) = 104.895
    assert details["exit_price"] == pytest.approx(104.895, rel=1e-6)
    assert details["entry_fee_allocated"] > 0
    assert details["exit_fee"] > 0
    assert details["total_fees"] > 0


# ------------------------------------------------------------------------------
# 16. Partial TP followed by final TP
# ------------------------------------------------------------------------------
def test_16_partial_tp_followed_by_final_tp(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    res_open = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0, partial_tp_enabled=True, partial_tp_r=1.0)
    for ev in res_open["events"]:
        journal.log_trade_event(ev, position=res_open["position"], balance=engine.get_balance())

    # Partial TP trigger
    mg_evs = engine._apply_profit_management(105.0)
    for ev in mg_evs:
        journal.log_trade_event(ev, position=engine.get_open_position(), balance=engine.get_balance())

    # Final close at 110.0
    res_close = engine.close_trade(110.0, reason="TAKE_PROFIT")
    for ev in res_close["events"]:
        journal.log_trade_event(ev, position=res_close["trade"], balance=engine.get_balance())

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    # We should have OPEN, PARTIAL_TP (plus optionally BREAK_EVEN), and CLOSE
    types = [r["event_type"] for r in rows]
    assert "OPEN" in types
    assert "PARTIAL_TP" in types
    assert "CLOSE" in types

    close_row = next(r for r in rows if r["event_type"] == "CLOSE")
    details = json.loads(close_row["details"])
    assert details["spread_enabled"] is True
    assert details["slippage_enabled"] is True
    assert details["entry_reference_price"] == 100.0
    assert details["exit_reference_price"] == 110.0


# ------------------------------------------------------------------------------
# 17. Partial TP followed by stop loss
# ------------------------------------------------------------------------------
def test_17_partial_tp_followed_by_stop_loss(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    res_open = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0, partial_tp_enabled=True, partial_tp_r=1.0)
    for ev in res_open["events"]:
        journal.log_trade_event(ev, position=res_open["position"], balance=engine.get_balance())

    mg_evs = engine._apply_profit_management(105.0)
    for ev in mg_evs:
        journal.log_trade_event(ev, position=engine.get_open_position(), balance=engine.get_balance())

    # Reverse to hit stop-loss at 95.0
    res_close = engine.close_trade(95.0, reason="STOP_LOSS")
    for ev in res_close["events"]:
        journal.log_trade_event(ev, position=res_close["trade"], balance=engine.get_balance())

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    close_row = next(r for r in rows if r["event_type"] == "CLOSE")
    details = json.loads(close_row["details"])
    assert details["spread_enabled"] is True
    assert details["slippage_enabled"] is True
    assert details["exit_reference_price"] == 95.0


# ------------------------------------------------------------------------------
# 18. Adverse BUY gap close metadata
# ------------------------------------------------------------------------------
def test_18_adverse_buy_gap_close_metadata(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)

    # Adverse gap candle: Open at 90.0 (below SL 95.0)
    candle = {"Open": 90.0, "High": 92.0, "Low": 88.0, "Close": 89.0, "Close Time": "2026-03-01T12:00:00Z"}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    for ev in res["events"]:
        journal.log_trade_event(ev, position=res["trade"], balance=engine.get_balance())

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    close_row = next(r for r in rows if r["event_type"] == "CLOSE")
    details = json.loads(close_row["details"])
    assert details["spread_enabled"] is True
    assert details["slippage_enabled"] is True
    # Reference price was gapped open price 90.0
    assert details["exit_reference_price"] == 90.0
    # Filled adversely below 90.0: 90 * (1 - 0.0010) = 89.91
    assert details["exit_price"] == pytest.approx(89.91, rel=1e-6)


# ------------------------------------------------------------------------------
# 19. Adverse SELL gap close metadata
# ------------------------------------------------------------------------------
def test_19_adverse_sell_gap_close_metadata(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    engine.open_trade("SELL", 100.0, 105.0, 90.0, 10.0)

    # Adverse gap candle for SELL: Open at 110.0 (above SL 105.0)
    candle = {"Open": 110.0, "High": 112.0, "Low": 109.0, "Close": 111.0, "Close Time": "2026-03-01T12:00:00Z"}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    for ev in res["events"]:
        journal.log_trade_event(ev, position=res["trade"], balance=engine.get_balance())

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    close_row = next(r for r in rows if r["event_type"] == "CLOSE")
    details = json.loads(close_row["details"])
    assert details["spread_enabled"] is True
    assert details["slippage_enabled"] is True
    assert details["exit_reference_price"] == 110.0
    # Filled adversely above 110.0: 110 * (1 + 0.0010) = 110.11
    assert details["exit_price"] == pytest.approx(110.11, rel=1e-6)


# ------------------------------------------------------------------------------
# 20. CSV details JSON retains exactly 10 outer columns
# ------------------------------------------------------------------------------
def test_20_csv_details_json_retains_exactly_10_outer_columns(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    res_open = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    for ev in res_open["events"]:
        journal.log_trade_event(ev, position=res_open["position"], balance=engine.get_balance())
    res_close = engine.close_trade(110.0)
    for ev in res_close["events"]:
        journal.log_trade_event(ev, position=res_close["trade"], balance=engine.get_balance())

    expected_cols = ["timestamp", "trade_id", "event_type", "signal", "price", "quantity", "pnl", "balance", "reason", "details"]
    with csv_file.open("r", encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader)
        assert header == expected_cols
        assert len(header) == 10
        for line_num, row in enumerate(reader, start=2):
            assert len(row) == 10, f"Line {line_num} does not have exactly 10 columns"
            # Verify details is valid JSON
            parsed = json.loads(row[9])
            assert isinstance(parsed, dict)


# ------------------------------------------------------------------------------
# 21. SQLite trade_events details JSON contains required fields
# ------------------------------------------------------------------------------
def test_21_sqlite_trade_events_details_json_contains_required_fields(tmp_path: Path):
    engine, journal, _, db_file, _ = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    res_open = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    for ev in res_open["events"]:
        journal.log_trade_event(ev, position=res_open["position"], balance=engine.get_balance())
    res_close = engine.close_trade(110.0)
    for ev in res_close["events"]:
        journal.log_trade_event(ev, position=res_close["trade"], balance=engine.get_balance())

    with sqlite3.connect(db_file) as con:
        rows = con.execute("SELECT event_type, details FROM trade_events ORDER BY id").fetchall()
    assert len(rows) == 2

    # OPEN event details
    open_details = json.loads(rows[0][1])
    for req in ("spread_enabled", "spread_bps", "slippage_enabled", "slippage_bps", "entry_reference_price", "entry_price", "entry_fee"):
        assert req in open_details, f"Missing {req} in OPEN details"

    # CLOSE event details
    close_details = json.loads(rows[1][1])
    for req in (
        "spread_enabled", "spread_bps", "slippage_enabled", "slippage_bps",
        "entry_reference_price", "entry_price", "exit_reference_price", "exit_price",
        "entry_fee", "exit_fee", "total_fees", "gross_pnl", "net_pnl"
    ):
        assert req in close_details, f"Missing {req} in CLOSE details"


# ------------------------------------------------------------------------------
# 22. SQLite trades summary remains compatible
# ------------------------------------------------------------------------------
def test_22_sqlite_trades_summary_remains_compatible(tmp_path: Path):
    engine, journal, _, db_file, _ = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    res_close = engine.close_trade(110.0)
    journal.sync_closed_trade(res_close["trade"])

    summaries = journal.closed_trade_summaries(limit=5)
    assert len(summaries) == 1
    s = summaries[0]
    assert s["trade_id"] == 1
    assert s["side"] == "BUY"
    assert s["entry_price"] == pytest.approx(100.10, rel=1e-6)
    assert s["exit_price"] == pytest.approx(109.89, rel=1e-6)
    assert s["gross_pnl"] == pytest.approx(97.90, rel=1e-6)
    assert s["entry_fee"] == pytest.approx(1.001, rel=1e-6)
    assert s["exit_fee"] == pytest.approx(1.0989, rel=1e-6)
    assert s["total_fees"] == pytest.approx(2.0999, rel=1e-6)


# ------------------------------------------------------------------------------
# 23. Recovery from missing CSV CLOSE
# ------------------------------------------------------------------------------
def test_23_recovery_from_missing_csv_close(tmp_path: Path):
    engine, journal, state_file, db_file, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    engine.close_trade(110.0)

    # Empty CSV (missing CLOSE)
    csv_file.write_text("timestamp,trade_id,event_type,signal,price,quantity,pnl,balance,reason,details\n", encoding="utf-8")

    rec = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert rec["recovered_csv"] == 1

    with csv_file.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    row = rows[0]
    assert row["event_type"] == "CLOSE"
    details = json.loads(row["details"])
    assert details["recovered"] is True
    assert details["spread_enabled"] is True
    assert details["spread_bps"] == 10.0
    assert details["slippage_enabled"] is True
    assert details["slippage_bps"] == 5.0
    assert details["entry_reference_price"] == 100.0
    assert details["exit_reference_price"] == 110.0


# ------------------------------------------------------------------------------
# 24. Recovery from missing SQLite CLOSE
# ------------------------------------------------------------------------------
def test_24_recovery_from_missing_sqlite_close(tmp_path: Path):
    engine, journal, state_file, db_file, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    engine.close_trade(110.0)

    # Database is empty
    rec = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert rec["recovered_sqlite"] == 1

    summaries = journal.closed_trade_summaries(limit=5)
    assert len(summaries) == 1
    assert summaries[0]["trade_id"] == 1

    # Check that SQLite trade_events also recovered the CLOSE event with metadata
    with sqlite3.connect(db_file) as con:
        ev_rows = con.execute("SELECT details FROM trade_events WHERE trade_id=1 AND event_type='CLOSE'").fetchall()
    assert len(ev_rows) == 1
    details = json.loads(ev_rows[0][0])
    assert details["recovered"] is True
    assert details["spread_enabled"] is True
    assert details["slippage_enabled"] is True
    assert details["entry_reference_price"] == 100.0


# ------------------------------------------------------------------------------
# 25. Repeated recovery produces no duplicates
# ------------------------------------------------------------------------------
def test_25_repeated_recovery_produces_no_duplicates(tmp_path: Path):
    engine, journal, state_file, db_file, csv_file = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    for _ in range(3):
        engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
        engine.close_trade(110.0)

    # Initial recovery
    rec1 = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert rec1["recovered_sqlite"] == 3
    assert rec1["recovered_csv"] == 3

    # Repeat recovery 4 more times
    for _ in range(4):
        rec_subsequent = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
        assert rec_subsequent["recovered_sqlite"] == 0
        assert rec_subsequent["recovered_csv"] == 0

    with sqlite3.connect(db_file) as con:
        sqlite_count = con.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
        event_close_count = con.execute("SELECT COUNT(*) FROM trade_events WHERE event_type='CLOSE'").fetchone()[0]
    assert sqlite_count == 3
    assert event_close_count == 3

    with csv_file.open("r", encoding="utf-8") as f:
        csv_rows = list(csv.DictReader(f))
    assert len(csv_rows) == 3


# ------------------------------------------------------------------------------
# 26. Postcommit journal failure preserves canonical cash
# ------------------------------------------------------------------------------
def test_26_postcommit_journal_failure_preserves_canonical_cash(tmp_path: Path):
    engine, journal, state_file, _, _ = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    res_open = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    bal_after_open = engine.get_balance()

    # Simulate journal failure on read-only / corrupt path
    corrupt_journal = TradeJournal(db_path=tmp_path / "nonexistent_dir" / "bad.db", trades_csv=tmp_path / "nonexistent_dir" / "bad.csv")
    try:
        corrupt_journal.log_trade_event(res_open["events"][0])
    except Exception:
        pass

    # Engine cash must not be mutated or rolled back by journal failure
    assert engine.get_balance() == bal_after_open
    assert engine.has_open_position()


# ------------------------------------------------------------------------------
# 27. Precommit engine failure produces no phantom journal event
# ------------------------------------------------------------------------------
def test_27_precommit_engine_failure_produces_no_phantom_journal_event(tmp_path: Path):
    engine, journal, _, _, csv_file = _make_engine_and_journal(
        tmp_path, initial_balance=50.0  # Not enough to open 10 units at $100
    )
    res = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    assert res["success"] is False

    # No events should be returned
    assert res.get("events") is None or len(res.get("events", [])) == 0
    # Nothing logged to journal
    events = journal.recent_trade_events()
    assert len(events) == 0


# ------------------------------------------------------------------------------
# 28. Invalid or nonfinite metadata fails safely
# ------------------------------------------------------------------------------
def test_28_invalid_or_nonfinite_metadata_fails_safely(tmp_path: Path):
    engine, journal, _, _, _ = _make_engine_and_journal(tmp_path)

    # Reference price nonfinite
    with pytest.raises(ValueError, match="Reference price"):
        engine._calculate_execution_price(reference_price=float("nan"), signal="BUY", is_entry=True)

    with pytest.raises(ValueError, match="Reference price"):
        engine._calculate_execution_price(reference_price=float("inf"), signal="BUY", is_entry=True)

    # Negative spread
    with pytest.raises(ValueError, match="Spread bps"):
        engine._calculate_execution_price(reference_price=100.0, signal="BUY", is_entry=True, spread_enabled=True, spread_bps=-5.0)

    # Negative slippage
    with pytest.raises(ValueError, match="Slippage bps"):
        engine._calculate_execution_price(reference_price=100.0, signal="BUY", is_entry=True, slippage_enabled=True, slippage_bps=-1.0)


# ------------------------------------------------------------------------------
# 29. Legacy missing policy metadata is not replaced with current settings
# ------------------------------------------------------------------------------
def test_29_legacy_missing_policy_metadata_is_not_replaced_with_current_settings(tmp_path: Path):
    state_file = tmp_path / "paper_state.json"
    legacy_state = {
        "schema_version": 5,
        "initial_balance": 10000.0,
        "balance": 10000.0,
        "trade_counter": 1,
        "equity_peak": 10000.0,
        "max_equity_drawdown": 0.0,
        "open_position": None,
        "trade_history": [
            {
                "trade_id": 99,
                "signal": "BUY",
                "entry_price": 50.0,
                "exit_price": 55.0,
                "position_size": 10.0,
                "original_position_size": 10.0,
                "realized_pnl": 50.0,
                "balance_after": 10050.0,
                "close_reason": "MANUAL_CLOSE",
            }
        ],
    }
    state_file.write_text(json.dumps(legacy_state), encoding="utf-8")

    # Current engine runs with 40 bps spread, 20 bps slippage
    engine = PaperTradingEngine(
        10000.0, state_file=state_file, spread_enabled=True, spread_bps=40.0, slippage_enabled=True, slippage_bps=20.0
    )
    journal = TradeJournal(db_path=tmp_path / "journal.db", trades_csv=tmp_path / "trades.csv")

    recover_journal_mirrors(engine, journal, symbol="BTCUSDT")

    with (tmp_path / "trades.csv").open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    details = json.loads(rows[0]["details"])

    # Legacy trade must NOT be populated with current runtime 40/20 bps!
    assert details.get("spread_bps") != 40.0
    assert details.get("slippage_bps") != 20.0


# ------------------------------------------------------------------------------
# 30. Fundamental engine remains OBSERVE-only
# ------------------------------------------------------------------------------
def test_30_fundamental_engine_remains_observe_only(tmp_path: Path):
    from fundamental.engine import FundamentalEngine

    fe = FundamentalEngine(db_path=tmp_path / "metadata_journal.db")
    snap = fe.last_snapshot
    assert isinstance(snap, dict)
    assert "signal" in snap
    assert "score" in snap

    # Fundamental snapshot does NOT mutate paper engine execution policy
    engine, journal, _, _, _ = _make_engine_and_journal(
        tmp_path, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    res = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0, fundamental_snapshot=snap)
    pos = engine.get_open_position()
    assert pos["fundamental_snapshot"] == snap
    # Execution price and policies remain strictly deterministic technical economics
    assert pos["spread_bps"] == 10.0
    assert pos["slippage_bps"] == 5.0
    assert pos["entry_price"] == pytest.approx(100.10, rel=1e-6)

