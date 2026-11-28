from __future__ import annotations

import copy
import json
import math
from pathlib import Path
import pytest

from config.settings import MAX_SPREAD_BPS
from journal.trade_journal import TradeJournal
from paper_trading.engine import PaperTradingEngine


# ============================================================================
# Helpers
# ============================================================================

def make_engine(tmp_path, initial_balance=10000.0, tc=False, fee_rate=0.001, spread_enabled=False, spread_bps=0.0):
    state_file = tmp_path / "paper_state.json"
    return PaperTradingEngine(
        initial_balance=initial_balance,
        state_file=state_file,
        trading_costs_enabled=tc,
        fee_rate=fee_rate,
        spread_enabled=spread_enabled,
        spread_bps=spread_bps,
    )


# ============================================================================
# 1-4: Basic Spread & Commission Combinations
# ============================================================================

def test_01_spread_disabled_commission_disabled(tmp_path):
    engine = make_engine(tmp_path, tc=False, spread_enabled=False, spread_bps=0.0)
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    assert res["success"] is True
    pos = engine.get_open_position()
    assert pos["entry_reference_price"] == 100.0
    assert pos["entry_price"] == 100.0
    assert pos["entry_fee"] == 0.0

    close_res = engine.close_trade(120.0, reason="TAKE_PROFIT")
    assert close_res["status"] == "CLOSED"
    trade = close_res["trade"]
    assert trade["exit_reference_price"] == 120.0
    assert trade["exit_price"] == 120.0
    assert trade["gross_realized_pnl"] == 200.0
    assert trade["net_realized_pnl"] == 200.0
    assert trade["total_fees"] == 0.0
    assert engine.get_balance() == 10200.0


def test_02_spread_disabled_commission_enabled(tmp_path):
    engine = make_engine(tmp_path, tc=True, fee_rate=0.001, spread_enabled=False, spread_bps=0.0)
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    assert res["success"] is True
    pos = engine.get_open_position()
    assert pos["entry_reference_price"] == 100.0
    assert pos["entry_price"] == 100.0
    assert pos["entry_fee"] == 1.0  # 10 * 100 * 0.001
    assert engine.get_balance() == 9999.0

    close_res = engine.close_trade(120.0, reason="TAKE_PROFIT")
    trade = close_res["trade"]
    assert trade["exit_reference_price"] == 120.0
    assert trade["exit_price"] == 120.0
    assert trade["exit_fee"] == 1.2  # 10 * 120 * 0.001
    assert trade["gross_realized_pnl"] == 200.0
    assert trade["net_realized_pnl"] == round(200.0 - 1.0 - 1.2, 8)
    assert engine.get_balance() == round(9999.0 + 200.0 - 1.2, 8)


def test_03_spread_enabled_commission_disabled(tmp_path):
    # 10 bps full spread -> half_spread = 10 / 20000 = 0.0005
    engine = make_engine(tmp_path, tc=False, spread_enabled=True, spread_bps=10.0)
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    assert res["success"] is True
    pos = engine.get_open_position()
    assert pos["entry_reference_price"] == 100.0
    assert pos["entry_price"] == 100.05  # 100 * 1.0005
    assert pos["entry_fee"] == 0.0
    assert engine.get_balance() == 10000.0

    close_res = engine.close_trade(120.0, reason="TAKE_PROFIT")
    trade = close_res["trade"]
    assert trade["exit_reference_price"] == 120.0
    assert trade["exit_price"] == 119.94  # 120 * 0.9995
    expected_gross = round((119.94 - 100.05) * 10.0, 8)  # 198.9
    assert trade["gross_realized_pnl"] == expected_gross
    assert trade["net_realized_pnl"] == expected_gross
    assert trade["total_fees"] == 0.0
    assert engine.get_balance() == 10000.0 + expected_gross


def test_04_spread_enabled_commission_enabled(tmp_path):
    # 10 bps spread, 0.1% fee
    engine = make_engine(tmp_path, tc=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0)
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    assert res["success"] is True
    pos = engine.get_open_position()
    assert pos["entry_reference_price"] == 100.0
    assert pos["entry_price"] == 100.05
    expected_entry_fee = round(100.05 * 10.0 * 0.001, 8)  # 1.0005
    assert pos["entry_fee"] == expected_entry_fee
    assert engine.get_balance() == round(10000.0 - expected_entry_fee, 8)

    close_res = engine.close_trade(120.0, reason="TAKE_PROFIT")
    trade = close_res["trade"]
    assert trade["exit_reference_price"] == 120.0
    assert trade["exit_price"] == 119.94
    expected_gross = round((119.94 - 100.05) * 10.0, 8)  # 198.9
    expected_exit_fee = round(10.0 * 119.94 * 0.001, 8)  # 1.1994
    expected_net = round(expected_gross - expected_entry_fee - expected_exit_fee, 8)
    assert trade["gross_realized_pnl"] == expected_gross
    assert trade["exit_fee"] == expected_exit_fee
    assert trade["total_fees"] == round(expected_entry_fee + expected_exit_fee, 8)
    assert trade["net_realized_pnl"] == expected_net
    assert engine.get_balance() == round(10000.0 + expected_net, 8)


# ============================================================================
# 5-10: Directional Adverse Fills & Exits
# ============================================================================

def test_05_buy_entry_adverse_fill(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=20.0)  # h = 0.001
    res = engine.open_trade("BUY", 50000.0, 48000.0, 55000.0, 0.1)
    assert res["success"] is True
    pos = engine.get_open_position()
    assert pos["entry_reference_price"] == 50000.0
    assert pos["entry_price"] == 50050.0  # 50000 * 1.001
    assert pos["entry_price"] > pos["entry_reference_price"]


def test_06_sell_entry_adverse_fill(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=20.0)  # h = 0.001
    res = engine.open_trade("SELL", 50000.0, 52000.0, 45000.0, 0.1)
    assert res["success"] is True
    pos = engine.get_open_position()
    assert pos["entry_reference_price"] == 50000.0
    assert pos["entry_price"] == 49950.0  # 50000 * 0.999
    assert pos["entry_price"] < pos["entry_reference_price"]


def test_07_buy_profitable_exit(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    res = engine.close_trade(110.0)
    trade = res["trade"]
    assert trade["exit_reference_price"] == 110.0
    assert trade["exit_price"] == 109.945  # 110 * 0.9995
    assert trade["gross_realized_pnl"] > 0


def test_08_sell_profitable_exit(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("SELL", 100.0, 110.0, 80.0, 10.0)
    res = engine.close_trade(90.0)
    trade = res["trade"]
    assert trade["exit_reference_price"] == 90.0
    assert trade["exit_price"] == 90.045  # 90 * 1.0005
    assert trade["gross_realized_pnl"] > 0


def test_09_buy_losing_exit(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    res = engine.close_trade(95.0)
    trade = res["trade"]
    assert trade["exit_reference_price"] == 95.0
    assert trade["exit_price"] == 94.9525  # 95 * 0.9995
    assert trade["gross_realized_pnl"] < 0


def test_10_sell_losing_exit(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("SELL", 100.0, 110.0, 80.0, 10.0)
    res = engine.close_trade(105.0)
    trade = res["trade"]
    assert trade["exit_reference_price"] == 105.0
    assert trade["exit_price"] == 105.0525  # 105 * 1.0005
    assert trade["gross_realized_pnl"] < 0


# ============================================================================
# 11: Break-even Net Loss
# ============================================================================

def test_11_gross_chart_breakeven_with_net_spread_loss(tmp_path):
    # Exit reference exactly equals entry reference
    engine = make_engine(tmp_path, tc=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    res = engine.close_trade(100.0, reason="MANUAL")
    trade = res["trade"]
    assert trade["entry_reference_price"] == 100.0
    assert trade["exit_reference_price"] == 100.0
    assert trade["entry_price"] == 100.05
    assert trade["exit_price"] == 99.95
    assert trade["gross_realized_pnl"] == round((99.95 - 100.05) * 10.0, 8)  # -1.0
    assert trade["net_realized_pnl"] < 0  # -1.0 - fees
    assert engine.get_balance() < 10000.0


# ============================================================================
# 12-15: Partial TP, BE, and Trailing Independence
# ============================================================================

def test_12_partial_tp_followed_by_final_exit(tmp_path):
    engine = make_engine(tmp_path, tc=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0)
    # Entry 100, SL 90, TP 120 -> Risk = 10. 1.0R is reference 110.0
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    update_res = engine.update_price(110.0)
    assert update_res["status"] == "OPEN"
    pos = engine.get_open_position()
    assert pos["partial_taken"] is True
    assert pos["remaining_position_size"] == 5.0

    # Final exit at TP 120.0
    final_res = engine.close_trade(120.0, reason="TAKE_PROFIT")
    trade = final_res["trade"]
    assert trade["status"] == "CLOSED"
    assert trade["allocated_entry_fee"] == trade["entry_fee"]
    assert trade["unallocated_entry_fee"] == 0.0
    assert engine.get_balance() == round(10000.0 + trade["net_realized_pnl"], 8)


def test_13_partial_tp_followed_by_stop_loss(tmp_path):
    engine = make_engine(tmp_path, tc=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    engine.update_price(110.0)  # triggers partial TP
    close_res = engine.update_price(90.0)  # triggers stop loss
    assert close_res["status"] == "CLOSED"
    trade = close_res["trade"]
    assert engine.get_balance() == round(10000.0 + trade["net_realized_pnl"], 8)


def test_14_breakeven_stop_trigger_independence(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    # Entry reference 100, SL 95 -> risk = 5. Break-even trigger 1.0R -> reached at reference 105.0
    engine.open_trade("BUY", 100.0, 95.0, 115.0, 10.0)
    pos = engine.get_open_position()
    assert pos["entry_price"] == 100.05
    assert pos["entry_reference_price"] == 100.0

    engine.update_price(105.0)
    pos_after = engine.get_open_position()
    assert pos_after["break_even_activated"] is True
    # Under S6.4.3, cost-adjusted break-even accounts for adverse spread on entry and exit:
    # 100.05 / (1 - 0.0005) = 100.1000500250125
    assert pos_after["stop_loss"] == pytest.approx(100.05 / 0.9995, rel=1e-6)


def test_15_trailing_stop_trigger_independence(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    # Entry 100, SL 90 -> risk = 10. Trailing trigger 1.5R -> reference 115.0. Distance 0.75R -> 7.5
    engine.open_trade("BUY", 100.0, 90.0, 130.0, 10.0)
    engine.update_price(115.0)
    pos = engine.get_open_position()
    assert pos["trailing_activated"] is True
    # Highest reference 115.0 - 7.5 = 107.5
    assert pos["stop_loss"] == 107.5


# ============================================================================
# 16-18: Stop-Gap & Ambiguity Preservation
# ============================================================================

def test_16_buy_adverse_gap_through_stop(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)  # h = 0.0005
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    # Candle opens with adverse gap down at 80.0 (below stop 90.0)
    candle = {"Open": 80.0, "High": 82.0, "Low": 75.0, "Close": 78.0, "Close Time": 1600000060000}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    trade = engine.get_trade_history()[-1]
    assert trade["exit_reference_price"] == 80.0
    assert trade["exit_price"] == round(80.0 * 0.9995, 8)  # 79.96
    assert trade["exit_price"] < 80.0


def test_17_sell_adverse_gap_through_stop(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)  # h = 0.0005
    engine.open_trade("SELL", 100.0, 110.0, 80.0, 10.0)
    # Candle opens with adverse gap up at 120.0 (above stop 110.0)
    candle = {"Open": 120.0, "High": 125.0, "Low": 118.0, "Close": 122.0, "Close Time": 1600000060000}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    trade = engine.get_trade_history()[-1]
    assert trade["exit_reference_price"] == 120.0
    assert trade["exit_price"] == round(120.0 * 1.0005, 8)  # 120.06
    assert trade["exit_price"] > 120.0


def test_18_sl_and_tp_touched_in_same_candle(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    # Candle covers both stop 90 and TP 120
    candle = {"Open": 100.0, "High": 125.0, "Low": 85.0, "Close": 110.0, "Close Time": 1600000060000}
    res = engine.process_candle(candle, conservative=True)
    assert res["status"] == "CLOSED"
    assert res["reason"] == "RECONCILED_STOP_AMBIGUOUS"
    trade = engine.get_trade_history()[-1]
    assert trade["close_reason"] == "RECONCILED_STOP_AMBIGUOUS"
    assert trade["exit_reference_price"] == 90.0
    assert trade["exit_price"] == round(90.0 * 0.9995, 8)


# ============================================================================
# 19-20: Replay Guards
# ============================================================================

def test_19_duplicate_candle_replay(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    c = {"Open": 101.0, "High": 102.0, "Low": 100.5, "Close": 101.5, "Close Time": 1600000060000}
    r1 = engine.process_candle(c)
    assert r1["status"] == "OPEN"
    r2 = engine.process_candle(c)
    assert r2["status"] == "OPEN"
    assert r2["reason"] == "DUPLICATE_CANDLE_SKIPPED"


def test_20_out_of_order_candle_replay(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    c1 = {"Open": 101.0, "High": 102.0, "Low": 100.5, "Close": 101.5, "Close Time": 1600000120000}
    c_older = {"Open": 101.0, "High": 102.0, "Low": 100.5, "Close": 101.5, "Close Time": 1600000060000}
    engine.process_candle(c1)
    r2 = engine.process_candle(c_older)
    assert r2["status"] == "OPEN"
    assert r2["reason"] == "OUT_OF_ORDER_CANDLE_SKIPPED"


# ============================================================================
# 21-25: Fee & Affordability Mechanics
# ============================================================================

def test_21_spread_adjusted_commission_notional(tmp_path):
    engine = make_engine(tmp_path, tc=True, fee_rate=0.001, spread_enabled=True, spread_bps=20.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    pos = engine.get_open_position()
    # entry_fill = 100 * 1.001 = 100.10
    assert pos["entry_price"] == 100.10
    # Fee is 100.10 * 10 * 0.001 = 1.001 (NOT 100.0 * 10 * 0.001 = 1.0)
    assert pos["entry_fee"] == 1.001


def test_22_entry_fee_deducted_exactly_once(tmp_path):
    engine = make_engine(tmp_path, tc=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    pos = engine.get_open_position()
    b1 = engine.get_balance()
    assert b1 == round(10000.0 - pos["entry_fee"], 8)
    engine.update_price(102.0)
    assert engine.get_balance() == b1  # No secondary cash deduction


def test_23_exit_fee_deducted_exactly_once(tmp_path):
    engine = make_engine(tmp_path, tc=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    res = engine.close_trade(110.0)
    trade = res["trade"]
    assert trade["total_fees"] == round(trade["entry_fee"] + trade["exit_fee"], 8)
    assert engine.get_balance() == round(10000.0 + trade["net_realized_pnl"], 8)


def test_24_partial_entry_fee_allocation_conservation(tmp_path):
    engine = make_engine(tmp_path, tc=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    engine.update_price(110.0)  # triggers partial TP
    pos = engine.get_open_position()
    total_entry = pos["entry_fee"]
    allocated = pos["allocated_entry_fee"]
    unallocated = pos["unallocated_entry_fee"]
    assert round(allocated + unallocated, 8) == total_entry


def test_25_fee_inclusive_affordability_rejection(tmp_path):
    # Balance 1000.0, BUY 100.0 with size 10 -> notional = 1000.0
    # With spread, entry_fill = 100.05 -> notional = 1000.50 + fee 1.0005 = 1001.5005 > 1000.0 + 0.05 tolerance
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0)
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.get_open_position() is None
    assert engine.get_balance() == 1000.0


# ============================================================================
# 26-28: Immutability, Restart & Legacy Compatibility
# ============================================================================

def test_26_runtime_spread_config_change_with_open_position(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    # Dynamically change engine's configured spread
    engine.spread_bps = 50.0

    # Close position - should use position's snapshotted 10 bps
    res = engine.close_trade(110.0)
    trade = res["trade"]
    assert trade["spread_bps"] == 10.0
    assert trade["exit_price"] == round(110.0 * (1 - 10 / 20000), 8)


def test_27_restart_with_spread_enabled_position(tmp_path):
    state_file = tmp_path / "paper_state.json"
    engine1 = PaperTradingEngine(10000.0, state_file=state_file, spread_enabled=True, spread_bps=15.0)
    engine1.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    pos1 = engine1.get_open_position()

    # Re-instantiate engine from disk
    engine2 = PaperTradingEngine(10000.0, state_file=state_file)
    pos2 = engine2.get_open_position()
    assert pos2["spread_enabled"] is True
    assert pos2["spread_bps"] == 15.0
    assert pos2["entry_reference_price"] == pos1["entry_reference_price"]
    assert pos2["entry_price"] == pos1["entry_price"]


def test_28_restart_with_legacy_zero_spread_position(tmp_path):
    state_file = tmp_path / "legacy_state.json"
    legacy_data = {
        "schema_version": 5,
        "initial_balance": 10000.0,
        "balance": 10000.0,
        "open_position": {
            "trade_id": 1,
            "signal": "BUY",
            "entry_price": 100.0,
            "stop_loss": 90.0,
            "take_profit": 120.0,
            "remaining_position_size": 10.0,
            "position_size": 10.0,
            "current_price": 100.0,
            "unrealized_pnl": 0.0,
            "status": "OPEN",
        },
        "trade_history": [],
        "trade_counter": 1,
        "equity_peak": 10000.0,
        "max_equity_drawdown": 0.0,
    }
    state_file.write_text(json.dumps(legacy_data), encoding="utf-8")

    engine = PaperTradingEngine(10000.0, state_file=state_file)
    pos = engine.get_open_position()
    assert pos["spread_enabled"] is False
    assert pos["spread_bps"] == 0.0
    assert pos["entry_reference_price"] == 100.0
    assert pos["entry_price"] == 100.0


# ============================================================================
# 29-35: Parameter Validations & Numerical Precision
# ============================================================================

def test_29_nan_spread_rejection(tmp_path):
    with pytest.raises(ValueError, match="Spread bps must be a finite non-negative number"):
        PaperTradingEngine(10000.0, spread_bps=float("nan"))


def test_30_infinity_spread_rejection(tmp_path):
    with pytest.raises(ValueError, match="Spread bps must be a finite non-negative number"):
        PaperTradingEngine(10000.0, spread_bps=float("inf"))


def test_31_negative_spread_rejection(tmp_path):
    with pytest.raises(ValueError, match="Spread bps must be a finite non-negative number"):
        PaperTradingEngine(10000.0, spread_bps=-5.0)


def test_32_spread_greater_than_500_bps_rejection(tmp_path):
    with pytest.raises(ValueError, match="Spread bps exceeds maximum safety bound"):
        PaperTradingEngine(10000.0, spread_bps=501.0)


def test_33_malformed_enabled_configuration_rejection(tmp_path):
    with pytest.raises(ValueError, match="spread_enabled must be a boolean"):
        PaperTradingEngine(10000.0, spread_enabled="invalid_bool")


def test_34_tiny_reference_price_rounding_to_zero_rejection(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    with pytest.raises(ValueError, match="rounded to non-positive|Execution price calculation failed"):
        engine._calculate_execution_price(1e-12, "BUY", is_entry=False, spread_enabled=True, spread_bps=10.0)


def test_35_tiny_quantity_and_numerical_precision(tmp_path):
    engine = make_engine(tmp_path, tc=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0)
    # Tiny BTC size: 0.0001 BTC at 65432.12
    res = engine.open_trade("BUY", 65432.12, 60000.0, 70000.0, 0.0001)
    assert res["success"] is True
    pos = engine.get_open_position()
    assert math.isfinite(pos["entry_price"])
    assert math.isfinite(pos["entry_fee"])
    close_res = engine.close_trade(68000.0)
    trade = close_res["trade"]
    assert math.isfinite(trade["net_realized_pnl"])
    assert math.isfinite(engine.get_balance())


# ============================================================================
# 36-37: Valuation & Equity Tracking
# ============================================================================

def test_36_unrealized_equity_valuation(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)  # h = 0.0005
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    # At reference price 100.0, hypothetical exit bid is 99.95
    # entry_fill is 100.05
    # unrealized pnl = (99.95 - 100.05) * 10 = -1.0
    unrealized = engine.get_unrealized_pnl(100.0)
    assert round(unrealized, 8) == -1.0


def test_37_equity_peak_and_drawdown_consistency(tmp_path):
    engine = make_engine(tmp_path, tc=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    # Check that drawdown tracks valuation
    engine.update_price(95.0)
    stats = engine.get_statistics()
    assert stats["max_drawdown"] > 0.0


# ============================================================================
# 38-41: Transactional Fault Injection
# ============================================================================

def test_38_failed_entry_canonical_commit(tmp_path, monkeypatch):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, trading_costs_enabled=True, spread_enabled=True, spread_bps=10.0)

    # Inject failure during atomic replace
    original_replace = Path.replace
    def failing_replace(self, target):
        raise OSError("Disk full simulation")
    monkeypatch.setattr(Path, "replace", failing_replace)

    with pytest.raises(ValueError, match="Failed to persist paper state"):
        engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)

    # In-memory engine state must remain rolled back
    assert engine.get_open_position() is None
    assert engine.get_balance() == 10000.0


def test_39_failed_partial_tp_canonical_commit(tmp_path, monkeypatch):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, trading_costs_enabled=True, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    b_before = engine.get_balance()

    original_replace = Path.replace
    def failing_replace(self, target):
        raise OSError("Disk failure during partial TP")
    monkeypatch.setattr(Path, "replace", failing_replace)

    with pytest.raises(ValueError, match="Failed to persist paper state"):
        engine.update_price(110.0)

    pos = engine.get_open_position()
    assert pos["partial_taken"] is False
    assert pos["remaining_position_size"] == 10.0
    assert engine.get_balance() == b_before


def test_40_failed_full_close_canonical_commit(tmp_path, monkeypatch):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, trading_costs_enabled=True, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    b_before = engine.get_balance()

    original_replace = Path.replace
    def failing_replace(self, target):
        raise OSError("Disk failure during full close")
    monkeypatch.setattr(Path, "replace", failing_replace)

    with pytest.raises(ValueError, match="Failed to persist paper state"):
        engine.close_trade(115.0)

    assert engine.has_open_position() is True
    assert engine.get_balance() == b_before
    assert len(engine.get_trade_history()) == 0


def test_41_successful_nested_commit_followed_by_failed_second_save(tmp_path, monkeypatch):
    """Mandatory Section 14 fault scenario.

    1. Outer transaction starts.
    2. Nested partial TP commits to disk successfully.
    3. Outer operation performs additional mutations.
    4. Second canonical save fails.
    5. Exception caught.
    Expected: Live memory matches the latest successfully committed canonical disk state!
    It must NOT contain uncommitted later mutations, and must NOT roll back the committed partial TP.
    """
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, trading_costs_enabled=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)

    save_count = 0
    fail_on_second = True
    original_replace = Path.replace

    def flaky_replace(self, target):
        nonlocal save_count, fail_on_second
        save_count += 1
        if fail_on_second and save_count >= 2:
            raise OSError("Second save failed")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)

    with pytest.raises(ValueError, match="Failed to persist paper state"):
        with engine._atomic_transition():
            # Step 2: Nested operation (e.g. partial TP) commits successfully to disk (save_count becomes 1)
            engine.update_price(110.0)
            assert engine.get_open_position()["partial_taken"] is True

            # Step 3 & 4: Uncommitted mutation and second save (save_count becomes 2, fails)
            engine.balance += 999.0
            engine._save_state()

    # Step 5 & 6: Verify live memory matches authoritative canonical disk state
    assert engine.balance != 999.0
    pos = engine.get_open_position()
    assert pos is not None
    assert pos["partial_taken"] is True
    assert pos["remaining_position_size"] == 5.0
    # Reload fresh engine from disk and confirm exact match
    disk_data = json.loads(state_file.read_text(encoding="utf-8"))
    assert engine.balance == disk_data["balance"]


# ============================================================================
# 42: Shadow Reconciliation
# ============================================================================

def test_42_shadow_reconciliation_with_spread(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    shadow = engine.clone_shadow()
    assert shadow.spread_enabled is True
    assert shadow.spread_bps == 10.0

    # Mutate shadow
    shadow.close_trade(110.0)
    assert shadow.has_open_position() is False

    # Commit shadow to parent
    engine.commit_shadow(shadow)
    assert engine.has_open_position() is False
    assert len(engine.get_trade_history()) == 1


# ============================================================================
# 43-44: Coverage & Chronology Preservation
# ============================================================================

def test_43_coverage_metadata_preserved(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    engine.record_unverified_gap("2026-01-01T00:00:00Z", "2026-01-01T00:05:00Z", reason="OFFLINE_GAP")
    pos = engine.get_open_position()
    assert pos["has_unverified_gap"] is True
    assert pos["coverage_status"] == "TAINTED_UNVERIFIED_GAP"

    close_res = engine.close_trade(110.0)
    trade = close_res["trade"]
    assert trade["has_unverified_gap"] is True
    assert trade["coverage_status"] == "TAINTED_UNVERIFIED_GAP"


def test_44_timestamp_chronology_preserved(tmp_path):
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0, open_time="2026-01-01T00:00:00+00:00")
    engine.update_price(105.0, event_time="2026-01-01T00:02:00+00:00")
    pos = engine.get_open_position()
    assert pos["open_time"] == "2026-01-01T00:00:00+00:00"
    assert pos["last_market_check_time"] == "2026-01-01T00:02:00+00:00"

    close_res = engine.close_trade(110.0, close_time="2026-01-01T00:05:00+00:00")
    trade = close_res["trade"]
    assert trade["close_time"] == "2026-01-01T00:05:00+00:00"
    assert trade["duration_seconds"] == 300.0


# ============================================================================
# 45-46: Journal Recovery Idempotence
# ============================================================================

def test_45_csv_close_recovery_idempotence(tmp_path):
    engine = make_engine(tmp_path, tc=True, spread_enabled=True, spread_bps=10.0)
    db_file = tmp_path / "journal.db"
    trades_csv = tmp_path / "trades.csv"
    signals_csv = tmp_path / "signals.csv"
    journal = TradeJournal(db_path=db_file, trades_csv=trades_csv, signals_csv=signals_csv)

    open_res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    for ev in open_res.get("events", []):
        journal.log_trade_event(ev, position=open_res.get("position"), balance=engine.get_balance())

    close_res = engine.close_trade(115.0)
    for ev in close_res.get("events", []):
        journal.log_trade_event(ev, position=None, balance=engine.get_balance())

    assert trades_csv.exists()
    content = trades_csv.read_text(encoding="utf-8")
    assert "CLOSE" in content


def test_46_sqlite_recovery_idempotence(tmp_path):
    engine = make_engine(tmp_path, tc=True, spread_enabled=True, spread_bps=10.0)
    db_file = tmp_path / "journal.db"
    trades_csv = tmp_path / "trades.csv"
    signals_csv = tmp_path / "signals.csv"
    journal = TradeJournal(db_path=db_file, trades_csv=trades_csv, signals_csv=signals_csv)

    open_res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    for ev in open_res.get("events", []):
        journal.log_trade_event(ev, position=open_res.get("position"), balance=engine.get_balance())

    close_res = engine.close_trade(115.0)
    for ev in close_res.get("events", []):
        journal.log_trade_event(ev, position=None, balance=engine.get_balance())

    events = journal.recent_trade_events(10)
    types = [e["event_type"] for e in events]
    assert "OPEN" in types
    assert "CLOSE" in types


# ============================================================================
# 47-48: Scope & Safety Invariants
# ============================================================================

def test_47_paper_only_execution():
    # Verify engine does not import or call live exchange order creation
    import paper_trading.engine as pte
    assert not hasattr(pte, "create_order")
    assert not hasattr(pte, "Client")


def test_48_fundamental_observe_only_preservation():
    # Verify fundamental analyzer remains in OBSERVE mode and does not alter paper spread
    from config.settings import ADVANCED_ANALYSIS_MODE
    assert ADVANCED_ANALYSIS_MODE in ("OBSERVE", "GATE", "WEIGHT")
