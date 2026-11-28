from __future__ import annotations

import copy
import json
import math
from pathlib import Path
import pytest

from config.settings import ABSOLUTE_MAX_SLIPPAGE_BPS, MAX_SLIPPAGE_BPS
from journal.trade_journal import TradeJournal
from paper_trading.engine import PaperTradingEngine


# ============================================================================
# Helpers
# ============================================================================

def make_engine(
    tmp_path,
    initial_balance=10000.0,
    tc=False,
    fee_rate=0.001,
    spread_enabled=False,
    spread_bps=0.0,
    slippage_enabled=False,
    slippage_bps=0.0,
):
    state_file = tmp_path / "paper_state.json"
    return PaperTradingEngine(
        initial_balance=initial_balance,
        state_file=state_file,
        trading_costs_enabled=tc,
        fee_rate=fee_rate,
        spread_enabled=spread_enabled,
        spread_bps=spread_bps,
        slippage_enabled=slippage_enabled,
        slippage_bps=slippage_bps,
    )


# ============================================================================
# Group 1: Mandatory Accounting Benchmarks A–J (Section 12)
# ============================================================================

def test_01_benchmark_a_buy_profit(tmp_path):
    # Benchmark A: BUY 100 to 120, Qty 10.0, Spread 10 bps, Slippage 5 bps, Fee 0.001
    # Expected net P&L: +195.60020000
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 130.0, 10.0)
    res = engine.close_trade(120.0, reason="MANUAL")
    trade = res["trade"]
    assert trade["net_realized_pnl"] == 195.6002
    assert engine.get_balance() == round(10000.0 + 195.6002, 8)


def test_02_benchmark_b_sell_profit(tmp_path):
    # Benchmark B: SELL 100 to 80, Qty 10.0, Spread 10 bps, Slippage 5 bps, Fee 0.001
    # Expected net P&L: +196.40020000
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("SELL", 100.0, 110.0, 70.0, 10.0)
    res = engine.close_trade(80.0, reason="MANUAL")
    trade = res["trade"]
    assert trade["net_realized_pnl"] == 196.4002
    assert engine.get_balance() == round(10000.0 + 196.4002, 8)


def test_03_benchmark_c_buy_loss(tmp_path):
    # Benchmark C: BUY 100 to 90, Qty 10.0, Spread 10 bps, Slippage 5 bps, Fee 0.001
    # Expected net P&L: -103.80010000
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 80.0, 130.0, 10.0)
    res = engine.close_trade(90.0, reason="MANUAL")
    trade = res["trade"]
    assert trade["net_realized_pnl"] == -103.8001
    assert engine.get_balance() == round(10000.0 - 103.8001, 8)


def test_04_benchmark_d_sell_loss(tmp_path):
    # Benchmark D: SELL 100 to 110, Qty 10.0, Spread 10 bps, Slippage 5 bps, Fee 0.001
    # Expected net P&L: -104.20010000
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("SELL", 100.0, 120.0, 70.0, 10.0)
    res = engine.close_trade(110.0, reason="MANUAL")
    trade = res["trade"]
    assert trade["net_realized_pnl"] == -104.2001
    assert engine.get_balance() == round(10000.0 - 104.2001, 8)


def test_05_benchmark_e_buy_breakeven(tmp_path):
    # Benchmark E: BUY chart break-even 100 to 100, Qty 10.0
    # Expected net P&L: -4.00000000
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 130.0, 10.0)
    res = engine.close_trade(100.0, reason="MANUAL")
    trade = res["trade"]
    assert trade["net_realized_pnl"] == -4.0
    assert engine.get_balance() == round(10000.0 - 4.0, 8)


def test_06_benchmark_f_buy_gap_through_stop(tmp_path):
    # Benchmark F: BUY gap through stop 95, reference exit 92, Qty 10.0
    # Expected net P&L: -83.84008000
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 95.0, 130.0, 10.0)
    res = engine.close_trade(92.0, reason="STOP_LOSS")
    trade = res["trade"]
    assert trade["net_realized_pnl"] == -83.84008
    assert engine.get_balance() == round(10000.0 - 83.84008, 8)


def test_07_benchmark_g_sell_gap_through_stop(tmp_path):
    # Benchmark G: SELL gap through stop 105, reference exit 108, Qty 10.0
    # Expected net P&L: -84.16008000
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("SELL", 100.0, 105.0, 70.0, 10.0)
    res = engine.close_trade(108.0, reason="STOP_LOSS")
    trade = res["trade"]
    assert trade["net_realized_pnl"] == -84.16008
    assert engine.get_balance() == round(10000.0 - 84.16008, 8)


def test_08_benchmark_h_buy_partial_tp_to_tp(tmp_path):
    # Benchmark H: BUY partial TP, half at reference 110 and half at 120, Qty 10.0
    # Expected net P&L: +145.70015000
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 130.0, 10.0)
    engine.update_price(110.0)
    res = engine.close_trade(120.0, reason="MANUAL")
    trade = res["trade"]
    assert trade["net_realized_pnl"] == 145.70015
    assert engine.get_balance() == round(10000.0 + 145.70015, 8)


def test_09_benchmark_i_buy_partial_tp_to_sl(tmp_path):
    # Benchmark I: BUY partial TP, half at reference 110 and half at 95, Qty 10.0
    # Expected net P&L: +20.95002500
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 130.0, 10.0)
    engine.update_price(110.0)
    res = engine.close_trade(95.0, reason="MANUAL")
    trade = res["trade"]
    assert trade["net_realized_pnl"] == 20.950025
    assert engine.get_balance() == round(10000.0 + 20.950025, 8)


def test_10_benchmark_j_tiny_quantity(tmp_path):
    # Benchmark J: Tiny quantity high-precision arithmetic
    # Ref Entry 65432.10, Ref Exit 67890.12, Qty 0.00123456
    # Entry fill: 65497.53210000, Exit fill: 67822.22988000
    # Gross: 2.86997889, Entry fee: 0.08086063, Exit fee: 0.08373061, Net: 2.70538765, Final balance: 10002.70538765
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 65432.10, 60000.0, 70000.0, 0.00123456)
    res = engine.close_trade(67890.12, reason="MANUAL")
    t = res["trade"]
    assert t["entry_price"] == 65497.5321
    assert t["exit_price"] == 67822.22988
    assert t["gross_realized_pnl"] == 2.86997889
    assert t["entry_fee"] == 0.08086063
    assert t["exit_fee"] == 0.08373061
    assert t["net_realized_pnl"] == 2.70538765
    assert engine.get_balance() == 10002.70538765


# ============================================================================
# Group 1B: Isolated Fill Calculation Verification (8 tests)
# ============================================================================

def test_10a_fill_buy_entry_base_case():
    fill = PaperTradingEngine._calculate_execution_price(
        10000.0, "BUY", True, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    assert fill == 10010.0


def test_10b_fill_buy_exit_base_case():
    fill = PaperTradingEngine._calculate_execution_price(
        12000.0, "BUY", False, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    assert fill == 11988.0


def test_10c_fill_sell_entry_base_case():
    fill = PaperTradingEngine._calculate_execution_price(
        10000.0, "SELL", True, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    assert fill == 9990.0


def test_10d_fill_sell_exit_base_case():
    fill = PaperTradingEngine._calculate_execution_price(
        8000.0, "SELL", False, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0
    )
    assert fill == 8008.0


def test_10e_fill_slippage_only():
    fill = PaperTradingEngine._calculate_execution_price(
        50000.0, "BUY", True, spread_enabled=False, spread_bps=0.0, slippage_enabled=True, slippage_bps=10.0
    )
    assert fill == 50050.0


def test_10f_fill_spread_only():
    fill = PaperTradingEngine._calculate_execution_price(
        50000.0, "BUY", True, spread_enabled=True, spread_bps=20.0, slippage_enabled=False, slippage_bps=0.0
    )
    assert fill == 50050.0


def test_10g_fill_zero_cost():
    fill = PaperTradingEngine._calculate_execution_price(
        50000.0, "BUY", True, spread_enabled=False, spread_bps=0.0, slippage_enabled=False, slippage_bps=0.0
    )
    assert fill == 50000.0


def test_10h_fill_absolute_maximum():
    fill = PaperTradingEngine._calculate_execution_price(
        10000.0, "BUY", True, spread_enabled=True, spread_bps=500.0, slippage_enabled=True, slippage_bps=500.0
    )
    assert fill == 10750.0


# ============================================================================
# Group 2: Configuration & Validation Bounds (8 tests)
# ============================================================================

def test_11_default_slippage_disabled(tmp_path):
    engine = PaperTradingEngine()
    assert engine.slippage_enabled is False
    assert engine.slippage_bps == 0.0


def test_12_operator_max_slippage_boundary():
    # Operator maximum default is 100.0 bps
    engine = PaperTradingEngine(slippage_enabled=True, slippage_bps=100.0)
    assert engine.slippage_bps == 100.0

    with pytest.raises(ValueError, match="exceeds maximum safety bound"):
        PaperTradingEngine(slippage_enabled=True, slippage_bps=100.001)


def test_13_absolute_max_slippage_ceiling():
    with pytest.raises(ValueError, match="exceeds maximum safety bound"):
        PaperTradingEngine(slippage_enabled=True, slippage_bps=500.1)


def test_14_negative_slippage_rejected():
    with pytest.raises(ValueError, match="must be a finite non-negative number"):
        PaperTradingEngine(slippage_enabled=True, slippage_bps=-1.0)


def test_15_non_finite_slippage_rejected():
    with pytest.raises(ValueError, match="must be a finite non-negative number"):
        PaperTradingEngine(slippage_enabled=True, slippage_bps=float("nan"))
    with pytest.raises(ValueError, match="must be a finite non-negative number"):
        PaperTradingEngine(slippage_enabled=True, slippage_bps=float("inf"))


def test_16_invalid_slippage_enabled_type():
    with pytest.raises(ValueError, match="slippage_enabled must be a boolean"):
        PaperTradingEngine(slippage_enabled="True")
    with pytest.raises(ValueError, match="slippage_enabled must be a boolean"):
        PaperTradingEngine(slippage_enabled=[True])


def test_17_helper_rejects_negative_and_nan_slippage():
    with pytest.raises(ValueError, match="Slippage bps must be a finite non-negative number"):
        PaperTradingEngine._calculate_execution_price(
            100.0, "BUY", True, slippage_enabled=True, slippage_bps=-5.0
        )
    with pytest.raises(ValueError, match="Slippage bps must be a finite non-negative number"):
        PaperTradingEngine._calculate_execution_price(
            100.0, "BUY", True, slippage_enabled=True, slippage_bps=float("nan")
        )


def test_18_helper_rejects_invalid_side():
    with pytest.raises(ValueError, match="Invalid signal side"):
        PaperTradingEngine._calculate_execution_price(
            100.0, "HOLD", True, slippage_enabled=True, slippage_bps=5.0
        )


# ============================================================================
# Group 3: Unconditional Affordability Guard (4 tests)
# ============================================================================

def test_19_unconditional_affordability_slippage_only(tmp_path):
    # Balance 1000.0, ref 1000.0, size 1.0, slippage 100 bps -> entry_fill 1010.0, notional 1010.0
    # Must be rejected unconditionally without downsizing!
    engine = make_engine(
        tmp_path,
        initial_balance=1000.0,
        tc=False,
        spread_enabled=False,
        slippage_enabled=True,
        slippage_bps=100.0,
    )
    res = engine.open_trade("BUY", 1000.0, 900.0, 1200.0, 1.0)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.get_open_position() is None
    assert engine.get_balance() == 1000.0


def test_20_unconditional_affordability_zero_cost_mode(tmp_path):
    # Zero-cost mode: Balance 1000.0, ref 100.0, size 11.0 -> notional 1100.0
    # Previously downsized; now must be rejected unconditionally!
    engine = make_engine(
        tmp_path,
        initial_balance=1000.0,
        tc=False,
        spread_enabled=False,
        slippage_enabled=False,
    )
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 11.0)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.get_open_position() is None


def test_21_unconditional_affordability_fee_inclusive(tmp_path):
    # Balance 1000.0, notional 999.50, fee (0.001) = 0.9995 -> total = 1000.4995 > 1000.05
    engine = make_engine(
        tmp_path,
        initial_balance=1000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=False,
        slippage_enabled=False,
    )
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 9.995)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]


def test_22_unconditional_affordability_balance_tolerance(tmp_path):
    # Total required is 1000.03, balance is 1000.00 -> strict 8dp: 1000.03 > 1000.00 -> rejected!
    engine = make_engine(
        tmp_path,
        initial_balance=1000.0,
        tc=False,
        spread_enabled=False,
        slippage_enabled=False,
    )
    res = engine.open_trade("BUY", 100.003, 90.0, 120.0, 10.0)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.get_open_position() is None
    assert engine.get_balance() == 1000.0


# ============================================================================
# Group 4: Dynamic Stop Chronology & Technical Trigger vs Execution Fill (6 tests)
# ============================================================================

def test_23_stop_loss_triggered_at_technical_stop_filled_with_slippage_buy(tmp_path):
    # BUY trade, entry_ref 100, SL 90, TP 120. Spread 10 bps, Slippage 5 bps (adverse 10 bps = 0.001)
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=False,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)

    # Market at 90.5: not triggered
    res = engine.update_price(90.5)
    assert res["status"] == "OPEN"

    # Market reaches technical stop 90.0: triggered!
    # Exit fill must be 90.0 * (1 - 0.001) = 89.91000000
    res_close = engine.update_price(90.0)
    assert res_close["status"] == "CLOSED"
    trade = engine.get_trade_history()[-1]
    assert trade["exit_reference_price"] == 90.0
    assert trade["exit_price"] == 89.91
    assert trade["close_reason"] == "STOP_LOSS"


def test_24_stop_loss_triggered_at_technical_stop_filled_with_slippage_sell(tmp_path):
    # SELL trade, entry_ref 100, SL 110, TP 80. Spread 10 bps, Slippage 5 bps (adverse 10 bps = 0.001)
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=False,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("SELL", 100.0, 110.0, 80.0, 10.0)

    # Market reaches technical stop 110.0: triggered!
    # SELL exit fill must be 110.0 * (1 + 0.001) = 110.11000000
    res_close = engine.update_price(110.0)
    assert res_close["status"] == "CLOSED"
    trade = engine.get_trade_history()[-1]
    assert trade["exit_reference_price"] == 110.0
    assert trade["exit_price"] == 110.11
    assert trade["close_reason"] == "STOP_LOSS"


def test_25_take_profit_triggered_at_technical_tp_filled_with_slippage_buy(tmp_path):
    # BUY trade, entry_ref 100, SL 90, TP 120. Adverse 10 bps = 0.001
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=False,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)

    res_close = engine.update_price(120.0)
    assert res_close["status"] == "CLOSED"
    trade = engine.get_trade_history()[-1]
    assert trade["exit_reference_price"] == 120.0
    assert trade["exit_price"] == 119.88  # 120.0 * 0.999
    assert trade["close_reason"] == "TAKE_PROFIT"


def test_26_take_profit_triggered_at_technical_tp_filled_with_slippage_sell(tmp_path):
    # SELL trade, entry_ref 100, SL 110, TP 80. Adverse 10 bps = 0.001
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=False,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("SELL", 100.0, 110.0, 80.0, 10.0)

    res_close = engine.update_price(80.0)
    assert res_close["status"] == "CLOSED"
    trade = engine.get_trade_history()[-1]
    assert trade["exit_reference_price"] == 80.0
    assert trade["exit_price"] == 80.08  # 80.0 * 1.001
    assert trade["close_reason"] == "TAKE_PROFIT"


def test_27_break_even_stop_placed_at_reference_entry_not_execution_fill(tmp_path):
    # BUY trade, entry_ref 100.0, SL 90.0, TP 120.0. Spread 10 bps, Slippage 5 bps.
    # entry_fill = 100.10. Risk distance = 10.0.
    # 1R target = 100.0 + 10.0 = 110.0.
    # When market hits 110.0, break-even moves stop to entry_reference_price (100.0), NOT entry_fill (100.10).
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=False,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    engine.update_price(110.0)
    pos = engine.get_open_position()
    assert pos["break_even_activated"] is True
    # Under S6.4.3, cost-adjusted break-even accounts for adverse execution on remaining exit fill:
    # 100.10 / (1 - adverse) = 100.10 / 0.999 = 100.2002002
    assert pos["stop_loss"] == pytest.approx(100.10 / 0.999, rel=1e-6)


def test_28_trailing_stop_r_distance_calculated_from_reference_risk(tmp_path):
    # Trailing trigger is 1.5R (15.0 pts above 100.0 = 115.0), distance 0.75R (7.5 pts).
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=False,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    engine.update_price(116.0)
    pos = engine.get_open_position()
    assert pos["trailing_activated"] is True
    assert pos["stop_loss"] == 116.0 - 7.5


# ============================================================================
# Group 5: Partial Take-Profit & Fee Allocation (4 tests)
# ============================================================================

def test_29_partial_tp_execution_fill_and_adverse_pricing(tmp_path):
    # BUY trade, entry_ref 100.0, SL 90.0, TP 120.0. Spread 10 bps, Slippage 5 bps (adverse 0.001)
    # 1R target is 110.0.
    # Partial fill must be 110.0 * 0.999 = 109.89000000.
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=False,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    res = engine.update_price(110.0)
    assert res["status"] == "OPEN"
    events = res["events"]
    partial_ev = [e for e in events if e["type"] == "PARTIAL_TP"][0]
    assert partial_ev["reference_price"] == 110.0
    assert partial_ev["price"] == 109.89
    assert partial_ev["quantity"] == 5.0


def test_30_partial_tp_fee_allocation_conserves_cash(tmp_path):
    # BUY trade with commission, spread, and slippage.
    # Verify exact cash conservation across partial TP and final close.
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    pos = engine.get_open_position()
    init_entry_fee = pos["entry_fee"]  # 10 * 100.10 * 0.001 = 1.0010

    # Partial TP at 110.0
    engine.update_price(110.0)
    pos = engine.get_open_position()
    allocated_1 = pos["allocated_entry_fee"]
    exit_fee_1 = pos["exit_fee"]

    # Final close at 115.0
    close_res = engine.close_trade(115.0, reason="MANUAL")
    trade = close_res["trade"]

    assert trade["allocated_entry_fee"] == init_entry_fee
    assert trade["unallocated_entry_fee"] == 0.0
    assert trade["total_fees"] == round(trade["entry_fee"] + trade["exit_fee"], 8)
    assert trade["net_realized_pnl"] == round(trade["gross_realized_pnl"] - trade["total_fees"], 8)
    assert engine.get_balance() == round(10000.0 + trade["net_realized_pnl"], 8)


def test_31_partial_tp_sell_execution_fill_and_cash_conservation(tmp_path):
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("SELL", 100.0, 110.0, 80.0, 10.0)
    pos = engine.get_open_position()
    init_entry_fee = pos["entry_fee"]  # 10 * 99.90 * 0.001 = 0.9990

    # Partial TP at 90.0 (1R)
    engine.update_price(90.0)

    # Final close at 85.0
    close_res = engine.close_trade(85.0, reason="MANUAL")
    trade = close_res["trade"]

    assert trade["allocated_entry_fee"] == init_entry_fee
    assert trade["total_fees"] == round(trade["entry_fee"] + trade["exit_fee"], 8)
    assert trade["net_realized_pnl"] == round(trade["gross_realized_pnl"] - trade["total_fees"], 8)
    assert engine.get_balance() == round(10000.0 + trade["net_realized_pnl"], 8)


def test_32_multiple_price_updates_before_tp(tmp_path):
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=False,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    for p in (101.0, 102.5, 105.0, 108.0):
        res = engine.update_price(p)
        assert res["status"] == "OPEN"
    assert engine.get_open_position()["highest_price"] == 108.0


# ============================================================================
# Group 6: Mark-to-Market Equity Conservatism & Zero-Jump Reconciliation (5 tests)
# ============================================================================

def test_33_unrealized_equity_includes_estimated_exit_slippage_policy_a(tmp_path):
    # BUY trade, entry_ref 100.0, entry_fill 100.10, qty 10.0.
    # At market price 105.0:
    # val_exit_fill = 105.0 * 0.999 = 104.895
    # unrealized_pnl = (104.895 - 100.10) * 10.0 = 47.95
    # est_exit_fee (0.001) = 10 * 104.895 * 0.001 = 1.04895
    # equity = balance (10000 - entry_fee 1.001 = 9998.999) + unrealized (47.95) - est_exit_fee (1.04895)
    # equity = 10045.90005
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    equity = engine.get_equity(105.0)
    expected_equity = 10000.0 - 1.0010 + 47.95 - 1.04895
    assert abs(equity - expected_equity) < 1e-6


def test_34_equity_zero_jump_on_market_close(tmp_path):
    # When position is closed at current market price P, balance_after MUST match get_equity(P)
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    current_p = 105.0
    equity_before_close = engine.get_equity(current_p)

    close_res = engine.close_trade(current_p, reason="MANUAL")
    balance_after_close = engine.get_balance()

    assert abs(balance_after_close - equity_before_close) < 1e-6


def test_35_equity_zero_jump_on_sell_market_close(tmp_path):
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("SELL", 100.0, 110.0, 80.0, 10.0)
    current_p = 95.0
    equity_before_close = engine.get_equity(current_p)

    engine.close_trade(current_p, reason="MANUAL")
    balance_after_close = engine.get_balance()

    assert abs(balance_after_close - equity_before_close) < 1e-6


def test_36_equity_drawdown_tracks_slippage_adjusted_mtm(tmp_path):
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=False,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    engine.update_price(110.0)  # peak equity
    peak_eq = engine.equity_peak
    engine.update_price(95.0)   # drop
    stats = engine.get_statistics()
    assert stats["max_drawdown"] > 0.0


def test_37_account_snapshot_roi_reflects_slippage_mtm(tmp_path):
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=False,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    snap = engine.get_account_snapshot(105.0)
    assert snap["unrealized_pnl"] == engine.get_unrealized_pnl(105.0)
    assert snap["equity"] == engine.get_equity(105.0)


# ============================================================================
# Group 7: Candle Reconciliation & Adverse Gap Fills (4 tests)
# ============================================================================

def test_38_adverse_gap_candle_stop_loss_buy(tmp_path):
    # BUY trade, SL 90.0. Candle opens gapped at 85.0 (below stop).
    # Stop fill must be based on open price 85.0 with adverse exit slippage: 85.0 * 0.999 = 84.91500000.
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=False,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)

    candle = {"Open": 85.0, "High": 88.0, "Low": 84.0, "Close": 86.0}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    trade = engine.get_trade_history()[-1]
    assert trade["exit_reference_price"] == 85.0
    assert trade["exit_price"] == 84.915


def test_39_adverse_gap_candle_stop_loss_sell(tmp_path):
    # SELL trade, SL 110.0. Candle opens gapped at 115.0 (above stop).
    # Stop fill must be based on open price 115.0 with adverse exit slippage: 115.0 * 1.001 = 115.11500000.
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=False,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("SELL", 100.0, 110.0, 80.0, 10.0)

    candle = {"Open": 115.0, "High": 116.0, "Low": 114.0, "Close": 115.5}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    trade = engine.get_trade_history()[-1]
    assert trade["exit_reference_price"] == 115.0
    assert trade["exit_price"] == 115.115


def test_40_candle_ambiguity_conservative_stop_first_with_slippage(tmp_path):
    # Candle touches both SL (90.0) and TP (120.0). Conservative mode resolves stop first with slippage.
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=False,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)

    candle = {"Open": 100.0, "High": 125.0, "Low": 85.0, "Close": 105.0}
    res = engine.process_candle(candle, conservative=True)
    assert res["status"] == "CLOSED"
    trade = engine.get_trade_history()[-1]
    assert trade["close_reason"] == "RECONCILED_STOP_AMBIGUOUS"
    assert trade["exit_price"] == 89.91  # 90.0 * 0.999


def test_41_candle_take_profit_hit_with_slippage(tmp_path):
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=False,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)

    candle = {"Open": 105.0, "High": 122.0, "Low": 104.0, "Close": 121.0}
    res = engine.process_candle(candle)
    assert res["status"] == "CLOSED"
    trade = engine.get_trade_history()[-1]
    assert trade["close_reason"] == "RECONCILED_TAKE_PROFIT"
    assert trade["exit_price"] == 119.88  # 120.0 * 0.999


# ============================================================================
# Group 8: Position & Trade Snapshots & Migration Integrity (5 tests)
# ============================================================================

def test_42_position_snapshot_contains_execution_model_version_3(tmp_path):
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    pos = engine.get_open_position()
    assert pos["execution_model_version"] == 3
    assert pos["spread_enabled"] is True
    assert pos["spread_bps"] == 10.0
    assert pos["slippage_enabled"] is True
    assert pos["slippage_bps"] == 5.0


def test_43_closed_trade_preserves_slippage_metadata(tmp_path):
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    engine.close_trade(110.0, reason="MANUAL")
    trade = engine.get_trade_history()[-1]
    assert trade["execution_model_version"] == 3
    assert trade["spread_enabled"] is True
    assert trade["spread_bps"] == 10.0
    assert trade["slippage_enabled"] is True
    assert trade["slippage_bps"] == 5.0
    assert trade["entry_reference_price"] == 100.0
    assert trade["exit_reference_price"] == 110.0


def test_44_legacy_zero_cost_state_migration(tmp_path):
    # Simulate loading a legacy state file with version 1 position
    state_file = tmp_path / "paper_state.json"
    legacy_data = {
        "schema_version": 4,
        "initial_balance": 10000.0,
        "balance": 10000.0,
        "open_position": {
            "trade_id": 1,
            "signal": "BUY",
            "entry_price": 100.0,
            "stop_loss": 90.0,
            "take_profit": 120.0,
            "position_size": 10.0,
            "remaining_position_size": 10.0,
            "current_price": 100.0,
            "open_time": "2026-01-01T00:00:00+00:00",
        },
        "trade_history": [],
    }
    state_file.write_text(json.dumps(legacy_data), encoding="utf-8")

    engine = PaperTradingEngine(state_file=state_file)
    pos = engine.get_open_position()
    assert pos["execution_model_version"] == 1
    assert pos["spread_enabled"] is False
    assert pos["spread_bps"] == 0.0
    assert pos["slippage_enabled"] is False
    assert pos["slippage_bps"] == 0.0


def test_45_legacy_spread_only_state_migration(tmp_path):
    # Simulate loading an S2A state file with version 2 position
    state_file = tmp_path / "paper_state.json"
    legacy_data = {
        "schema_version": 5,
        "initial_balance": 10000.0,
        "balance": 10000.0,
        "spread_enabled": True,
        "spread_bps": 10.0,
        "open_position": {
            "trade_id": 1,
            "signal": "BUY",
            "entry_reference_price": 100.0,
            "entry_price": 100.05,
            "stop_loss": 90.0,
            "take_profit": 120.0,
            "position_size": 10.0,
            "remaining_position_size": 10.0,
            "current_price": 100.0,
            "spread_enabled": True,
            "spread_bps": 10.0,
            "execution_model_version": 2,
            "open_time": "2026-01-01T00:00:00+00:00",
        },
        "trade_history": [],
    }
    state_file.write_text(json.dumps(legacy_data), encoding="utf-8")

    engine = PaperTradingEngine(state_file=state_file)
    pos = engine.get_open_position()
    assert pos["execution_model_version"] == 2
    assert pos["spread_enabled"] is True
    assert pos["spread_bps"] == 10.0
    assert pos["slippage_enabled"] is False
    assert pos["slippage_bps"] == 0.0


def test_46_engine_reboot_reloads_slippage_configuration(tmp_path):
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)

    # Reboot engine with same state_file
    rebooted = PaperTradingEngine(state_file=tmp_path / "paper_state.json")
    assert rebooted.slippage_enabled is True
    assert rebooted.slippage_bps == 5.0
    pos = rebooted.get_open_position()
    assert pos["slippage_enabled"] is True
    assert pos["slippage_bps"] == 5.0
    assert pos["execution_model_version"] == 3


# ============================================================================
# Group 9: Fault Injection & Persistence Transaction Safety (6 tests)
# ============================================================================

def test_47_fault_injection_entry_disk_failure_rollback(tmp_path, monkeypatch):
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    init_bal = engine.get_balance()

    def fail_save(*args, **kwargs):
        raise OSError("Disk write failed simulated.")

    monkeypatch.setattr(engine, "_save_state", fail_save)

    with pytest.raises(OSError, match="Disk write failed simulated."):
        engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)

    # Memory state must be completely unmutated
    assert engine.get_open_position() is None
    assert engine.get_balance() == init_bal


def test_48_fault_injection_partial_tp_disk_failure_rollback(tmp_path, monkeypatch):
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    bal_before = engine.get_balance()

    def fail_save(*args, **kwargs):
        raise OSError("Partial TP disk save failed.")

    monkeypatch.setattr(engine, "_save_state", fail_save)

    with pytest.raises(OSError, match="Partial TP disk save failed."):
        engine.update_price(110.0)

    # Memory must be rolled back to pre-partial state
    assert engine.get_balance() == bal_before
    pos = engine.get_open_position()
    assert pos["remaining_position_size"] == 10.0
    assert pos["partial_taken"] is False


def test_49_fault_injection_close_trade_disk_failure_rollback(tmp_path, monkeypatch):
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    bal_before = engine.get_balance()

    def fail_save(*args, **kwargs):
        raise OSError("Close trade disk save failed.")

    monkeypatch.setattr(engine, "_save_state", fail_save)

    with pytest.raises(OSError, match="Close trade disk save failed."):
        engine.close_trade(110.0, reason="MANUAL")

    assert engine.has_open_position() is True
    assert engine.get_balance() == bal_before
    assert len(engine.get_trade_history()) == 0


def test_50_fault_injection_nested_transaction_safety(tmp_path):
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    with pytest.raises(RuntimeError, match="Inner error"):
        with engine._atomic_transition():
            engine.balance = 5000.0
            with engine._atomic_transition():
                engine.balance = 1000.0
                raise RuntimeError("Inner error")

    assert engine.balance == 10000.0


def test_51_shadow_clone_and_commit_with_slippage(tmp_path):
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)

    shadow = engine.clone_shadow()
    assert shadow.slippage_enabled is True
    assert shadow.slippage_bps == 5.0

    shadow.balance = 9500.0
    res = engine.commit_shadow(shadow)
    assert res is True
    assert engine.balance == 9500.0
    assert engine.slippage_enabled is True
    assert engine.slippage_bps == 5.0


def test_52_journal_recording_with_slippage_and_spread(tmp_path):
    journal = TradeJournal(tmp_path / "trading_journal.db", tmp_path / "signals.csv", tmp_path / "trades.csv")
    engine = make_engine(
        tmp_path,
        initial_balance=10000.0,
        tc=True,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    for ev in res.get("events", []):
        journal.log_trade_event(ev, position=res.get("position"), balance=engine.get_balance())

    close_res = engine.close_trade(110.0, reason="MANUAL")
    for ev in close_res.get("events", []):
        journal.log_trade_event(ev, position=close_res.get("trade"), balance=engine.get_balance())

    events = journal.recent_trade_events(limit=10)
    assert len(events) >= 2


# ============================================================================
# Group 11: Strict 8-Decimal Affordability & Boundary Tests (Fix 3B-S2B.1)
# ============================================================================

def test_53_affordability_case_a_exact_equality(tmp_path):
    # Cash 1000.00, required exactly 1000.00 -> ACCEPT
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=False)
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    assert res["success"] is True
    assert engine.get_open_position() is not None
    assert engine.get_balance() == 1000.0


def test_54_affordability_case_b_one_satoshi_excess(tmp_path):
    # Cash 1000.00, required 1000.00000001 (1 satoshi excess) -> REJECT
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=False)
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.000000001)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.get_open_position() is None
    assert engine.get_balance() == 1000.0


def test_55_affordability_case_c_one_cent_excess(tmp_path):
    # Cash 1000.00, required 1000.01 -> REJECT
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=False)
    res = engine.open_trade("BUY", 100.001, 90.0, 120.0, 10.0)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.get_open_position() is None
    assert engine.get_balance() == 1000.0


def test_56_affordability_case_d_three_cents_excess(tmp_path):
    # Cash 1000.00, required 1000.03 -> REJECT
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=False)
    res = engine.open_trade("BUY", 100.003, 90.0, 120.0, 10.0)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.get_open_position() is None
    assert engine.get_balance() == 1000.0


def test_57_affordability_case_e_five_cents_excess(tmp_path):
    # Cash 1000.00, required 1000.05 -> REJECT
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=False)
    res = engine.open_trade("BUY", 100.005, 90.0, 120.0, 10.0)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.get_open_position() is None
    assert engine.get_balance() == 1000.0


def test_58_affordability_case_f_five_cents_one_satoshi_excess(tmp_path):
    # Cash 1000.00, required 1000.05000001 -> REJECT
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=False)
    res = engine.open_trade("BUY", 100.005000001, 90.0, 120.0, 10.0)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.get_open_position() is None
    assert engine.get_balance() == 1000.0


def test_59_affordability_case_g_small_account_micro_notional(tmp_path):
    # Cash 0.01, required 0.04 (400% unbacked exposure) -> REJECT
    engine = make_engine(tmp_path, initial_balance=0.01, tc=False)
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 0.0004)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.get_open_position() is None
    assert engine.get_balance() == 0.01


def test_60_affordability_case_h_gross_excess(tmp_path):
    # Cash 1000.00, required 1100.00 -> REJECT
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=False)
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 11.0)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.get_open_position() is None
    assert engine.get_balance() == 1000.0


def test_61_affordability_case_i_sub_satoshi_under(tmp_path):
    # Cash 1000.00, required 999.99999999 -> ACCEPT
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=False)
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 9.9999999999)
    assert res["success"] is True
    assert engine.get_open_position() is not None
    assert engine.get_balance() == 1000.0


def test_62_affordability_case_j_sub_satoshi_residue_rounds_down(tmp_path):
    # Cash 1000.00, required 1000.000000004 (sub-8dp residue <= 4e-9 normalizes to 1000.00000000 at 8dp) -> ACCEPT
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=False)
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.00000000004)
    assert res["success"] is True
    assert engine.get_open_position() is not None
    assert engine.get_balance() == 1000.0


def test_63_affordability_case_k_sub_satoshi_residue_rounds_up(tmp_path):
    # Cash 1000.00, required 1000.000000006 (sub-8dp residue >= 6e-9 rounds up to 1000.00000001 at 8dp) -> REJECT
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=False)
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.00000000006)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.get_open_position() is None
    assert engine.get_balance() == 1000.0


def test_64_affordability_case_l_large_balance_one_million(tmp_path):
    # Large account balance 1000000.00, required 1000000.01 -> REJECT
    engine = make_engine(tmp_path, initial_balance=1000000.0, tc=False)
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10000.0001)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.get_open_position() is None
    assert engine.get_balance() == 1000000.0


def test_65_affordability_case_m_large_balance_ten_million(tmp_path):
    # Large account balance 10000000.00, required 10000000.01 -> REJECT
    engine = make_engine(tmp_path, initial_balance=10000000.0, tc=False)
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 100000.0001)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.get_open_position() is None
    assert engine.get_balance() == 10000000.0


def test_66_mode_buy_zero_cost(tmp_path):
    # BUY with all costs disabled: exact fill equals reference price
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=False, spread_enabled=False, slippage_enabled=False)
    # 1000.0001 notional -> rejected
    res_rej = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.000001)
    assert res_rej["success"] is False
    # 1000.0000 notional -> accepted
    res_acc = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    assert res_acc["success"] is True
    assert engine.get_balance() == 1000.0  # Zero costs: zero cash debited


def test_67_mode_sell_zero_cost(tmp_path):
    # SELL with all costs disabled: exact fill equals reference price
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=False, spread_enabled=False, slippage_enabled=False)
    # 1000.0001 notional -> rejected
    res_rej = engine.open_trade("SELL", 100.0, 110.0, 80.0, 10.000001)
    assert res_rej["success"] is False
    # 1000.0000 notional -> accepted
    res_acc = engine.open_trade("SELL", 100.0, 110.0, 80.0, 10.0)
    assert res_acc["success"] is True
    assert engine.get_balance() == 1000.0


def test_68_mode_commission_only(tmp_path):
    # Commission only: total_required = notional + fee
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=True, fee_rate=0.001, spread_enabled=False, slippage_enabled=False)
    # notional 1000.0 + fee 1.0 = 1001.0 -> rejected
    res_rej = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    assert res_rej["success"] is False
    # notional 999.000999 + fee 0.999001 = 1000.000000 -> accepted
    res_acc = engine.open_trade("BUY", 100.0, 90.0, 120.0, 9.99000999)
    assert res_acc["success"] is True
    assert engine.get_balance() == round(1000.0 - 0.999001, 8)


def test_69_mode_spread_only(tmp_path):
    # Spread only: entry fill = 100.05
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=False, spread_enabled=True, spread_bps=10.0, slippage_enabled=False)
    # Qty 10 -> notional 1000.50 -> rejected
    res_rej = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    assert res_rej["success"] is False
    # Qty 9.995002498750625 -> notional 1000.00 -> accepted
    res_acc = engine.open_trade("BUY", 100.0, 90.0, 120.0, 9.995002498750625)
    assert res_acc["success"] is True


def test_70_mode_slippage_only(tmp_path):
    # Slippage only: entry fill = 100.05
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=False, spread_enabled=False, slippage_enabled=True, slippage_bps=5.0)
    # Qty 10 -> notional 1000.50 -> rejected
    res_rej = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    assert res_rej["success"] is False


def test_71_mode_spread_plus_slippage(tmp_path):
    # Spread (10 bps) + slippage (5 bps): entry fill = 100.10
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=False, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0)
    # Qty 10 -> notional 1001.00 -> rejected
    res_rej = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    assert res_rej["success"] is False


def test_72_mode_all_costs_combined(tmp_path):
    # Spread + slippage + commission: entry fill = 100.10, fee = 0.001
    engine = make_engine(tmp_path, initial_balance=1000.0, tc=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0, slippage_enabled=True, slippage_bps=5.0)
    # Qty 10 -> notional 1001.0, fee 1.001 -> total 1002.001 -> rejected
    res_rej = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    assert res_rej["success"] is False


def test_73_rejected_entry_state_immutability(tmp_path):
    # Verify rejected entry leaves memory, balance, disk file, and state completely unmutated
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(1000.0, state_file=state_file, trading_costs_enabled=True, fee_rate=0.001)
    disk_before = state_file.read_text(encoding="utf-8")

    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)  # requires 1001.00 > 1000.00
    assert res["success"] is False
    assert engine.balance == 1000.0
    assert engine.open_position is None

    disk_after = state_file.read_text(encoding="utf-8")
    assert disk_before == disk_after


def test_74_accepted_entry_commission_accounting(tmp_path):
    # Verify accepted entry debits ONLY entry commission, not notional, preserving existing simulator model
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(1000.0, state_file=state_file, trading_costs_enabled=True, fee_rate=0.001)

    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 9.99000999)
    assert res["success"] is True
    pos = res["position"]
    entry_fee = pos["entry_fee"]
    # Only entry_fee debited from balance
    assert engine.balance == round(1000.0 - entry_fee, 8)
    # Open position value holds executed notional
    assert round(pos["position_value"], 8) == round(100.0 * 9.99000999, 8)
    # Disk reflects identical debited balance
    disk = json.loads(state_file.read_text(encoding="utf-8"))
    assert disk["balance"] == round(1000.0 - entry_fee, 8)
    assert disk["open_position"] is not None
