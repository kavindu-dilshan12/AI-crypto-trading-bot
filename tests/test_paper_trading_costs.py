"""Tests for Phase 3 Fix 3B-S1: Controlled Commission Accounting Implementation.

Covers 35 deterministic test cases:
1. Zero-cost mode reproduces the 303-test baseline behavior.
2. BUY winning trade with entry and exit fees.
3. BUY losing trade with fees.
4. SELL winning trade with fees.
5. SELL losing trade with fees.
6. Entry fee debited exactly once.
7. Entry rejection charges no fee.
8. Fee-inclusive affordability check.
9. Full exit commission.
10. Partial TP exit commission.
11. Partial TP followed by full TP.
12. Partial TP followed by stop loss.
13. Partial TP followed by break-even stop.
14. Partial TP followed by trailing stop.
15. Entry fee allocation sums exactly to original entry fee.
16. No double debit of allocated entry fees.
17. Balance conservation after completed trade.
18. Gross break-even produces net loss with nonzero fees.
19. Fee policy snapshot survives configuration changes.
20. Legacy open position retains compatible accounting.
21. Legacy closed trade is not retroactively changed.
22. NaN, Infinity, negative, and malformed fee config rejected.
23. Tiny quantity and rounding boundaries.
24. Equity and drawdown after entry fee.
25. Duplicate candle does not double-charge fees.
26. Shadow replay and failed canonical commit.
27. Restart after successful canonical commit.
28. CSV CLOSE recovery with fee metadata.
29. SQLite recovery with fee metadata.
30. Journal recovery does not double-charge fees.
31. Stop-loss adverse gap fill preserved.
32. Dynamic-stop chronology preserved.
33. Timestamp replay safety preserved.
34. Coverage metadata preserved.
35. No changes to fundamental OBSERVE-only behavior.
"""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import pytest

from journal.trade_journal import TradeJournal
from main import recover_journal_mirrors
from paper_trading.engine import PaperTradingEngine


@pytest.fixture
def tmp_dir(tmp_path: Path) -> Path:
    return tmp_path


def _make_engine(tmp_path: Path, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001) -> PaperTradingEngine:
    state_file = tmp_path / "paper_state.json"
    return PaperTradingEngine(
        initial_balance=initial_balance,
        state_file=state_file,
        trading_costs_enabled=trading_costs_enabled,
        fee_rate=fee_rate,
    )


# 1. Zero-cost mode reproduces baseline behavior
def test_01_zero_cost_mode_preserves_baseline(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=False, fee_rate=0.001)
    res = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    assert res["success"] is True
    assert engine.get_balance() == 10000.0  # No entry fee debited

    # Close at 110 (TP)
    close_res = engine.close_trade(110.0, reason="TAKE_PROFIT")
    assert close_res["status"] == "CLOSED"
    trade = close_res["trade"]
    assert trade["entry_fee"] == 0.0
    assert trade["exit_fee"] == 0.0
    assert trade["total_fees"] == 0.0
    assert trade["gross_realized_pnl"] == 100.0
    assert trade["net_realized_pnl"] == 100.0
    assert trade["realized_pnl"] == 100.0
    assert engine.get_balance() == 10100.0


# 2. BUY winning trade with entry and exit fees
def test_02_buy_winning_trade_with_fees(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    # Entry: 100, size: 10 -> notional = 1000, entry_fee = 1000 * 0.001 = 1.0
    res = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    assert res["success"] is True
    assert engine.get_balance() == 9999.0

    # Exit at 110: remaining = 10 -> notional = 1100, exit_fee = 1100 * 0.001 = 1.10
    # Gross P&L = (110 - 100) * 10 = +100.0
    # Cash balance after exit = 9999.0 + 100.0 - 1.10 = 10097.90
    # Total fees = 1.0 + 1.10 = 2.10
    # Net P&L = 100.0 - 2.10 = +97.90
    close_res = engine.close_trade(110.0, reason="TAKE_PROFIT")
    trade = close_res["trade"]
    assert trade["gross_realized_pnl"] == 100.0
    assert trade["entry_fee"] == 1.0
    assert trade["exit_fee"] == 1.10
    assert trade["total_fees"] == 2.10
    assert trade["net_realized_pnl"] == 97.90
    assert engine.get_balance() == 10097.90
    assert round(engine.get_balance() - 10000.0, 8) == trade["net_realized_pnl"]


# 3. BUY losing trade with fees
def test_03_buy_losing_trade_with_fees(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    assert engine.get_balance() == 9999.0

    # Exit at 95 (SL): notional = 950, exit_fee = 950 * 0.001 = 0.95
    # Gross P&L = (95 - 100) * 10 = -50.0
    # Cash balance after exit = 9999.0 - 50.0 - 0.95 = 9948.05
    # Total fees = 1.0 + 0.95 = 1.95
    # Net P&L = -50.0 - 1.95 = -51.95
    close_res = engine.close_trade(95.0, reason="STOP_LOSS")
    trade = close_res["trade"]
    assert trade["gross_realized_pnl"] == -50.0
    assert trade["entry_fee"] == 1.0
    assert trade["exit_fee"] == 0.95
    assert trade["total_fees"] == 1.95
    assert trade["net_realized_pnl"] == -51.95
    assert engine.get_balance() == 9948.05
    assert round(engine.get_balance() - 10000.0, 8) == trade["net_realized_pnl"]


# 4. SELL winning trade with fees
def test_04_sell_winning_trade_with_fees(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    # SELL: entry 100, size 10, TP 90, SL 105
    res = engine.open_trade("SELL", 100.0, 105.0, 90.0, 10.0)
    assert res["success"] is True
    assert engine.get_balance() == 9999.0

    # Exit at 90 (TP): notional = 900, exit_fee = 900 * 0.001 = 0.90
    # Gross P&L = (100 - 90) * 10 = +100.0
    # Cash balance after exit = 9999.0 + 100.0 - 0.90 = 10098.10
    # Net P&L = 100.0 - 1.0 - 0.90 = +98.10
    close_res = engine.close_trade(90.0, reason="TAKE_PROFIT")
    trade = close_res["trade"]
    assert trade["gross_realized_pnl"] == 100.0
    assert trade["entry_fee"] == 1.0
    assert trade["exit_fee"] == 0.90
    assert trade["total_fees"] == 1.90
    assert trade["net_realized_pnl"] == 98.10
    assert engine.get_balance() == 10098.10
    assert round(engine.get_balance() - 10000.0, 8) == trade["net_realized_pnl"]


# 5. SELL losing trade with fees
def test_05_sell_losing_trade_with_fees(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("SELL", 100.0, 105.0, 90.0, 10.0)
    assert engine.get_balance() == 9999.0

    # Exit at 105 (SL): notional = 1050, exit_fee = 1050 * 0.001 = 1.05
    # Gross P&L = (100 - 105) * 10 = -50.0
    # Cash balance after exit = 9999.0 - 50.0 - 1.05 = 9947.95
    # Net P&L = -50.0 - 1.0 - 1.05 = -52.05
    close_res = engine.close_trade(105.0, reason="STOP_LOSS")
    trade = close_res["trade"]
    assert trade["gross_realized_pnl"] == -50.0
    assert trade["entry_fee"] == 1.0
    assert trade["exit_fee"] == 1.05
    assert trade["total_fees"] == 2.05
    assert trade["net_realized_pnl"] == -52.05
    assert engine.get_balance() == 9947.95
    assert round(engine.get_balance() - 10000.0, 8) == trade["net_realized_pnl"]


# 6. Entry fee debited exactly once
def test_06_entry_fee_debited_exactly_once(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    assert engine.get_balance() == 9999.0

    # Multiple update_price calls
    engine.update_price(101.0)
    assert engine.get_balance() == 9999.0
    engine.update_price(102.0)
    assert engine.get_balance() == 9999.0
    engine.update_price(103.0)
    assert engine.get_balance() == 9999.0


# 7. Entry rejection charges no fee
def test_07_entry_rejection_charges_no_fee(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    # Invalid SL/TP geometry for BUY (SL > Entry)
    res = engine.open_trade("BUY", 100.0, 105.0, 110.0, 10.0)
    assert res["success"] is False
    assert engine.get_balance() == 10000.0
    assert not engine.has_open_position()


# 8. Fee-inclusive affordability check
def test_08_fee_inclusive_affordability_check(tmp_dir: Path):
    # Available balance = 1000.0
    engine = _make_engine(tmp_dir, initial_balance=1000.0, trading_costs_enabled=True, fee_rate=0.001)
    # Requested notional: 100 * 10 = 1000. Entry fee = 1.0. Total required = 1001.0 > 1000.0
    res = engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.get_balance() == 1000.0


# 9. Full exit commission
def test_09_full_exit_commission(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=5000.0, trading_costs_enabled=True, fee_rate=0.002)
    engine.open_trade("BUY", 200.0, 190.0, 220.0, 5.0)
    # Entry fee: 5 * 200 * 0.002 = 2.0. Balance = 4998.0
    assert engine.get_balance() == 4998.0
    close_res = engine.close_trade(210.0, reason="MANUAL")
    trade = close_res["trade"]
    # Exit fee: 5 * 210 * 0.002 = 2.10
    assert trade["exit_fee"] == 2.10
    assert trade["total_fees"] == 4.10
    assert engine.get_balance() == 4998.0 + 50.0 - 2.10


# 10. Partial TP exit commission
def test_10_partial_tp_exit_commission(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    # BUY entry 100, SL 90, TP 120, size 10. Risk = 10. 1R = 110.
    res = engine.open_trade(
        "BUY", 100.0, 90.0, 120.0, 10.0,
        partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5,
    )
    assert res["success"] is True
    assert engine.get_balance() == 9999.0

    # Move price to 110 to trigger partial TP
    upd = engine.update_price(110.0)
    assert any(e.get("type") == "PARTIAL_TP" for e in upd["events"])
    pos = engine.get_open_position()
    assert pos["partial_taken"] is True
    assert pos["remaining_position_size"] == 5.0
    # Closed 5 BTC at 110. Gross P&L = 5 * 10 = +50.0
    # Exit fee = 5 * 110 * 0.001 = 0.55
    # Balance = 9999.0 + 50.0 - 0.55 = 10048.45
    assert engine.get_balance() == 10048.45
    assert pos["exit_fee"] == 0.55
    assert pos["allocated_entry_fee"] == 0.50
    assert pos["unallocated_entry_fee"] == 0.50


# 11. Partial TP followed by full TP
def test_11_partial_tp_followed_by_full_tp(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5)
    engine.update_price(110.0)  # Partial TP at 110
    close_res = engine.update_price(120.0)  # Full TP at 120
    assert close_res["status"] == "CLOSED"
    trade = close_res["trade"]

    # Leg 1: 5 * 110 * 0.001 = 0.55 fee, alloc entry = 0.50
    # Leg 2: 5 * 120 * 0.001 = 0.60 fee, alloc entry = 0.50
    assert trade["entry_fee"] == 1.0
    assert trade["exit_fee"] == 1.15
    assert trade["total_fees"] == 2.15
    assert trade["gross_realized_pnl"] == 150.0  # 50 + 100
    assert trade["net_realized_pnl"] == 147.85
    assert engine.get_balance() == 10147.85
    assert round(engine.get_balance() - 10000.0, 8) == trade["net_realized_pnl"]


# 12. Partial TP followed by stop loss
def test_12_partial_tp_followed_by_stop_loss(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5, break_even_enabled=False)
    engine.update_price(110.0)  # Partial TP: bal 10048.45
    close_res = engine.update_price(90.0)  # SL at 90
    assert close_res["status"] == "CLOSED"
    trade = close_res["trade"]

    # Leg 2 exit fee: 5 * 90 * 0.001 = 0.45
    # Gross P&L leg 2: 5 * (90 - 100) = -50.0
    # Balance = 10048.45 - 50.0 - 0.45 = 9998.0
    assert trade["exit_fee"] == 0.55 + 0.45
    assert trade["total_fees"] == 1.0 + 1.0
    assert trade["gross_realized_pnl"] == 0.0
    assert trade["net_realized_pnl"] == -2.0
    assert engine.get_balance() == 9998.0
    assert round(engine.get_balance() - 10000.0, 8) == trade["net_realized_pnl"]


# 13. Partial TP followed by break-even stop
def test_13_partial_tp_followed_by_break_even_stop(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    # BE trigger at 1.0R, offset 0.0 -> stop moves to entry (100.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5, break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0)
    engine.update_price(110.0)  # triggers partial TP and moves stop to 100.0
    pos = engine.get_open_position()
    assert pos["break_even_activated"] is True
    stop = pos["stop_loss"]
    assert abs(stop - 100.1/0.999) < 1e-8
    close_res = engine.update_price(stop)
    assert close_res["status"] == "CLOSED"
    trade = close_res["trade"]
    assert abs(trade["net_realized_pnl"] - 48.95) < 1e-6
    assert abs(engine.get_balance() - 10048.95) < 1e-6


# 14. Partial TP followed by trailing stop
def test_14_partial_tp_followed_by_trailing_stop(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    # Trailing trigger 1.5R = 115.0, distance 0.5R = 5.0 -> stop at 110.0
    engine.open_trade(
        "BUY", 100.0, 90.0, 130.0, 10.0,
        partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5,
        trailing_stop_enabled=True, trailing_trigger_r=1.5, trailing_distance_r=0.5,
    )
    engine.update_price(110.0)  # Partial TP
    engine.update_price(115.0)  # Trailing stop activated to 110.0
    pos = engine.get_open_position()
    assert pos["trailing_activated"] is True
    assert pos["stop_loss"] == 110.0

    # Price falls to 110.0
    close_res = engine.update_price(110.0)
    assert close_res["status"] == "CLOSED"
    trade = close_res["trade"]
    assert trade["gross_realized_pnl"] == 100.0  # 50 + 50
    assert trade["exit_fee"] == 0.55 + 0.55
    assert round(engine.get_balance() - 10000.0, 8) == trade["net_realized_pnl"]


# 15. Entry fee allocation sums exactly to original entry fee
def test_15_entry_fee_allocation_sums_exactly(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    # Non-round size: 3.33333333 BTC
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 3.33333333, partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.33)
    pos = engine.get_open_position()
    orig_entry_fee = pos["entry_fee"]

    engine.update_price(110.0)  # Partial TP
    close_res = engine.close_trade(115.0, reason="MANUAL")
    trade = close_res["trade"]

    assert trade["entry_fee"] == orig_entry_fee
    assert trade["unallocated_entry_fee"] == 0.0
    assert trade["allocated_entry_fee"] == orig_entry_fee


# 16. No double debit of allocated entry fees
def test_16_no_double_debit_of_allocated_entry_fees(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    # Entry fee: 1.0 -> balance 9999.0
    bal_before_exit = engine.get_balance()
    assert bal_before_exit == 9999.0

    # Exit at 100.0 (gross P&L = 0)
    # Exit fee = 10 * 100 * 0.001 = 1.0
    # If allocated entry fee were double debited, balance would become 9999 - 1.0 - 1.0 = 9997.0
    # Correct balance MUST be 9999 - 1.0 = 9998.0
    engine.close_trade(100.0, reason="MANUAL")
    assert engine.get_balance() == 9998.0


# 17. Balance conservation after completed trade
def test_17_balance_conservation_after_completed_trade(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    start_bal = engine.get_balance()

    # Trade 1: BUY
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 5.0)
    engine.close_trade(105.0)

    # Trade 2: SELL
    engine.open_trade("SELL", 105.0, 110.0, 95.0, 4.0)
    engine.close_trade(100.0)

    trades = engine.get_trade_history()
    assert len(trades) == 2

    total_gross = sum(t["gross_realized_pnl"] for t in trades)
    total_fees = sum(t["total_fees"] for t in trades)
    total_net = sum(t["net_realized_pnl"] for t in trades)

    final_bal = engine.get_balance()
    balance_delta = round(final_bal - start_bal, 8)

    assert balance_delta == round(total_gross - total_fees, 8)
    assert balance_delta == round(total_net, 8)


# 18. Gross break-even produces net loss with nonzero fees
def test_18_gross_breakeven_produces_net_loss(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    engine.close_trade(100.0, reason="MANUAL")

    stats = engine.get_statistics()
    assert stats["total_trades"] == 1
    assert stats["wins"] == 0
    assert stats["losses"] == 1
    assert stats["breakevens"] == 0
    assert stats["win_rate"] == 0.0
    assert stats["total_gross_pnl"] == 0.0
    assert stats["total_fees"] == 2.0
    assert stats["total_net_pnl"] == -2.0


# 19. Fee policy snapshot survives configuration changes
def test_19_fee_policy_snapshot_survives_config_change(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)

    # Change engine configuration post-entry
    engine.trading_costs_enabled = False
    engine.fee_rate = 0.05

    # Exit should still execute under the position's snapshotted rate (0.001, costs enabled)
    close_res = engine.close_trade(110.0, reason="TAKE_PROFIT")
    trade = close_res["trade"]
    assert trade["trading_costs_enabled"] is True
    assert trade["commission_rate"] == 0.001
    assert trade["exit_fee"] == 1.10
    assert trade["total_fees"] == 2.10


# 20. Legacy open position retains compatible accounting
def test_20_legacy_open_position_retains_compatible_accounting(tmp_dir: Path):
    state_file = tmp_dir / "paper_state.json"
    # Legacy open position without fee keys
    legacy_state = {
        "schema_version": 5,
        "initial_balance": 10000.0,
        "balance": 10000.0,
        "open_position": {
            "trade_id": 1, "signal": "BUY", "entry_price": 100.0, "stop_loss": 95.0, "take_profit": 110.0,
            "position_size": 10.0, "remaining_position_size": 10.0, "original_position_size": 10.0,
            "initial_risk_distance": 5.0, "current_price": 100.0,
        },
        "trade_history": [],
        "trade_counter": 1,
        "equity_peak": 10000.0,
        "max_equity_drawdown": 0.0,
    }
    state_file.write_text(json.dumps(legacy_state), encoding="utf-8")

    engine = PaperTradingEngine(state_file=state_file, trading_costs_enabled=True, fee_rate=0.001)
    pos = engine.get_open_position()
    assert pos["trading_costs_enabled"] is False
    assert pos["commission_policy"] == "LEGACY_ZERO_COST"
    assert pos["entry_fee"] == 0.0

    close_res = engine.close_trade(110.0)
    trade = close_res["trade"]
    assert trade["entry_fee"] == 0.0
    assert trade["exit_fee"] == 0.0
    assert trade["total_fees"] == 0.0
    assert trade["net_realized_pnl"] == 100.0


# 21. Legacy closed trade is not retroactively changed
def test_21_legacy_closed_trade_not_retroactively_changed(tmp_dir: Path):
    state_file = tmp_dir / "paper_state.json"
    legacy_state = {
        "schema_version": 5,
        "initial_balance": 10000.0,
        "balance": 10100.0,
        "open_position": None,
        "trade_history": [{
            "trade_id": 1, "signal": "BUY", "entry_price": 100.0, "exit_price": 110.0,
            "realized_pnl": 100.0, "status": "CLOSED",
        }],
        "trade_counter": 1,
        "equity_peak": 10100.0,
        "max_equity_drawdown": 0.0,
    }
    state_file.write_text(json.dumps(legacy_state), encoding="utf-8")

    engine = PaperTradingEngine(state_file=state_file, trading_costs_enabled=True, fee_rate=0.001)
    trades = engine.get_trade_history()
    assert len(trades) == 1
    t = trades[0]
    assert t["realized_pnl"] == 100.0
    assert t["gross_realized_pnl"] == 100.0
    assert t["net_realized_pnl"] == 100.0
    assert t["total_fees"] == 0.0


# 22. NaN, Infinity, negative, and malformed fee config rejected
def test_22_nan_inf_negative_fee_config_rejected(tmp_dir: Path):
    for bad_fee in (float("nan"), float("inf"), float("-inf"), -0.001, 0.06, "invalid", None):
        if bad_fee is None:
            continue
        with pytest.raises(ValueError):
            PaperTradingEngine(state_file=tmp_dir / "state.json", fee_rate=bad_fee)


# 23. Tiny quantity and rounding boundaries
def test_23_tiny_quantity_and_rounding_boundaries(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    # Tiny size 0.00001 BTC at 50,000 USDT -> notional 0.50 USDT
    res = engine.open_trade("BUY", 50000.0, 48000.0, 55000.0, 0.00001)
    assert res["success"] is True
    # Entry fee: 0.50 * 0.001 = 0.0005 USDT
    pos = engine.get_open_position()
    assert pos["entry_fee"] == 0.0005

    close_res = engine.close_trade(52000.0)
    trade = close_res["trade"]
    assert math.isfinite(trade["net_realized_pnl"])
    assert round(engine.get_balance() - 10000.0, 8) == trade["net_realized_pnl"]


# 24. Equity and drawdown after entry fee
def test_24_equity_and_drawdown_after_entry_fee(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    # Entry fee: 1.0 debited. Balance = 9999.0
    # Mark-to-market equity includes est exit fee: 10 * 100 * 0.001 = 1.0
    # Equity = 9999.0 + 0 - 1.0 = 9998.0
    eq = engine.get_equity()
    assert eq == 9998.0
    snap = engine.get_account_snapshot()
    assert snap["equity"] == 9998.0


# 25. Duplicate candle does not double-charge fees
def test_25_duplicate_candle_does_not_double_charge(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, partial_tp_enabled=True, partial_tp_r=1.0, partial_close_fraction=0.5)
    candle = {"Open": 105.0, "High": 112.0, "Low": 104.0, "Close": 108.0, "Close Time": "2026-03-01T12:00:00Z"}

    res1 = engine.process_candle(candle)
    assert any(e.get("type") == "PARTIAL_TP" for e in res1["events"])
    bal_after_first = engine.get_balance()

    # Replay exact same candle
    res2 = engine.process_candle(candle)
    assert res2["reason"] == "DUPLICATE_CANDLE_SKIPPED"
    assert engine.get_balance() == bal_after_first


# 26. Shadow replay and failed canonical commit
def test_26_shadow_replay_and_failed_canonical_commit(tmp_dir: Path, monkeypatch):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    live_bal_before = engine.get_balance()

    shadow = engine.clone_shadow()
    shadow.close_trade(105.0)

    # Simulate atomic replace failure
    def fake_replace(self, target):
        raise OSError("Disk write error")

    monkeypatch.setattr(Path, "replace", fake_replace)

    with pytest.raises(RuntimeError):
        engine.commit_shadow(shadow)

    # In-memory live balance remains untouched
    assert engine.get_balance() == live_bal_before
    assert engine.has_open_position()


# 27. Restart after successful canonical commit
def test_27_restart_after_successful_canonical_commit(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    shadow = engine.clone_shadow()
    shadow.close_trade(110.0)
    assert engine.commit_shadow(shadow) is True

    # Fresh engine loading persisted state
    reloaded = PaperTradingEngine(state_file=tmp_dir / "paper_state.json")
    assert reloaded.get_balance() == engine.get_balance()
    assert len(reloaded.get_trade_history()) == 1
    t = reloaded.get_trade_history()[0]
    assert t["total_fees"] == 2.10
    assert t["net_realized_pnl"] == 97.90


# 28. CSV CLOSE recovery with fee metadata
def test_28_csv_close_recovery_with_fee_metadata(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    engine.close_trade(110.0)

    journal_db = tmp_dir / "journal.db"
    trades_csv = tmp_dir / "trades.csv"
    journal = TradeJournal(db_path=journal_db, trades_csv=trades_csv)

    # Empty CSV initially
    trades_csv.write_text("timestamp,trade_id,event_type,signal,price,quantity,pnl,balance,reason,details\n", encoding="utf-8")

    rec = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert rec["recovered_csv"] == 1

    with trades_csv.open("r", encoding="utf-8") as f:
        reader = list(csv.DictReader(f))
        assert len(reader) == 1
        row = reader[0]
        assert row["event_type"] == "CLOSE"
        details = json.loads(row["details"])
        assert details["total_fees"] == 2.10
        assert details["net_pnl"] == 97.90


# 29. SQLite recovery with fee metadata
def test_29_sqlite_recovery_with_fee_metadata(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    engine.close_trade(110.0)

    journal_db = tmp_dir / "journal.db"
    trades_csv = tmp_dir / "trades.csv"
    journal = TradeJournal(db_path=journal_db, trades_csv=trades_csv)

    rec = recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    assert rec["recovered_sqlite"] == 1

    summaries = journal.closed_trade_summaries()
    assert len(summaries) == 1
    s = summaries[0]
    assert s["gross_pnl"] == 100.0
    assert s["net_pnl"] == 97.90
    assert s["entry_fee"] == 1.0
    assert s["exit_fee"] == 1.10
    assert s["total_fees"] == 2.10


# 30. Journal recovery does not double-charge fees
def test_30_journal_recovery_does_not_double_charge_fees(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)
    engine.close_trade(110.0)
    bal_before = engine.get_balance()

    journal = TradeJournal(db_path=tmp_dir / "journal.db", trades_csv=tmp_dir / "trades.csv")
    recover_journal_mirrors(engine, journal, symbol="BTCUSDT")
    recover_journal_mirrors(engine, journal, symbol="BTCUSDT")

    assert engine.get_balance() == bal_before


# 31. Stop-loss adverse gap fill preserved
def test_31_stop_loss_adverse_gap_fill_preserved(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 10.0)

    # Adverse gap candle: Open at 90.0 (below SL of 95.0)
    candle = {"Open": 90.0, "High": 92.0, "Low": 88.0, "Close": 89.0, "Close Time": "2026-03-01T12:00:00Z"}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    trade = res["trade"]
    # Filled at 90.0 (open gap price), not SL level 95.0
    assert trade["exit_price"] == 90.0
    assert trade["gross_realized_pnl"] == -100.0
    # Exit fee: 10 * 90 * 0.001 = 0.90
    assert trade["exit_fee"] == 0.90
    assert trade["total_fees"] == 1.90
    assert trade["net_realized_pnl"] == -101.90
    assert round(engine.get_balance() - 10000.0, 8) == trade["net_realized_pnl"]


# 32. Dynamic-stop chronology preserved
def test_32_dynamic_stop_chronology_preserved(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    # BE trigger 1.0R = 110.0
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, break_even_enabled=True, break_even_trigger_r=1.0, break_even_offset_r=0.0)
    # Candle 1: reaches 112 (triggers BE candidacy), Low is 95. Stop must NOT be hit intrabar on continuation
    candle1 = {"Open": 102.0, "High": 112.0, "Low": 95.0, "Close": 108.0, "Close Time": "2026-03-01T12:00:00Z"}
    res1 = engine.process_candle(candle1)
    assert res1["status"] == "OPEN"
    assert engine.has_open_position()


# 33. Timestamp replay safety preserved
def test_33_timestamp_replay_safety_preserved(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    candle1 = {"Open": 101.0, "High": 103.0, "Low": 100.0, "Close": 102.0, "Close Time": "2026-03-01T12:05:00Z"}
    engine.process_candle(candle1)

    # Older candle (12:00:00Z < 12:05:00Z)
    candle_old = {"Open": 101.0, "High": 103.0, "Low": 100.0, "Close": 102.0, "Close Time": "2026-03-01T12:00:00Z"}
    res = engine.process_candle(candle_old)
    assert res["reason"] == "OUT_OF_ORDER_CANDLE_SKIPPED"


# 34. Coverage metadata preserved
def test_34_coverage_metadata_preserved(tmp_dir: Path):
    engine = _make_engine(tmp_dir, initial_balance=10000.0, trading_costs_enabled=True, fee_rate=0.001)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    engine.record_unverified_gap("2026-03-01T12:00:00Z", "2026-03-01T12:05:00Z", "TEST_GAP")
    pos = engine.get_open_position()
    assert pos["has_unverified_gap"] is True
    assert pos["coverage_status"] == "TAINTED_UNVERIFIED_GAP"

    close_res = engine.close_trade(110.0)
    trade = close_res["trade"]
    assert trade["has_unverified_gap"] is True
    assert trade["coverage_status"] == "TAINTED_UNVERIFIED_GAP"
    assert trade["total_fees"] == 2.10


# 35. No changes to fundamental OBSERVE-only behavior
def test_35_no_changes_to_fundamental_observe_only(tmp_dir: Path):
    from fundamental.engine import FundamentalEngine
    f_engine = FundamentalEngine(db_path=tmp_dir / "costs_journal.db")
    # Fundamental engine remains strictly observe-only
    cached = f_engine.get_cached()
    assert isinstance(cached, dict)
    # Does not have any trading execution or balance mutation methods
    assert not hasattr(f_engine, "open_trade")
    assert not hasattr(f_engine, "close_trade")
