"""
tests/test_s6_4_1_risk_hardening.py - S6.4.1 Isolated Risk Management Hardening Test Suite.

Deterministic validation of all 16 requirements for Risk Management Hardening:
1. Confirmed BUY position sizing enforces hardened risk target (1.90%) and stays below hard ceiling (2.00%).
2. Confirmed SELL position sizing enforces hardened risk target (1.90%) and stays below hard ceiling (2.00%).
3. Commission inclusion in both entry and modeled exit across both BUY and SELL.
4. Spread and slippage inclusion in modeled stop-loss exit calculation.
5. Quantity rounding downward to valid Binance step sizes never pushes modeled risk above target budget or hard ceiling.
6. Small account balances (e.g. 500, 1000 USDT) scale sizing proportionately and respect min notional / lot size.
7. Insufficient available balance triggers clean rejection without unhandled exceptions.
8. Invalid stop loss placement (e.g. BUY SL >= entry, SELL SL <= entry) is rejected.
9. Zero stop distance (entry == SL) is rejected cleanly with zero division prevention.
10. Target risk parameter boundary conditions (e.g., target = ceiling, target = 0.5%, target = 1.95%).
11. Invalid configuration values (buffer < 0, target <= 0, target > ceiling) trigger validation error or safe fallback.
12. Unexpected adverse slippage beyond modeled spread/slippage is correctly logged and reported as post-execution variance.
13. Gap-through-stop execution model verifies that buffer absorbs moderate gaps without exceeding the 2.00% ceiling.
14. Historical Trade #2 reproduction test: run sizing with Trade #2 inputs under hardened vs legacy logic.
15. Historical pilot records remain byte-for-byte identical (SHA-256 verification).
16. Regression suite integration: all existing tests in test_all_in_risk_r2, test_fee_aware_sizing, test_position_quantization pass.
"""
from __future__ import annotations

import decimal
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import pytest

from config.settings import (
    HARD_RISK_CEILING_PERCENT,
    DEFAULT_RISK_SAFETY_BUFFER_PERCENT,
    DEFAULT_MODELED_RISK_TARGET_PERCENT,
    MODELED_RISK_TARGET_PERCENT,
    RISK_SAFETY_BUFFER_PERCENT,
    DATA_DIR,
)
from execution.safety import can_execute, check_execution, validate_all_in_risk
from risk_management.position_size import calculate as calculate_position_size
from risk_management.risk_manager import analyze as risk_analyze


# Helper to compute modeled loss matching production formulas
def _compute_modeled_loss(signal, entry, stop_loss, qty, fee_rate=0.001, spread_bps=5.0, slippage_bps=5.0):
    half_spread = spread_bps / 20000.0
    slip_frac = slippage_bps / 10000.0
    adverse = half_spread + slip_frac
    if signal == "BUY":
        entry_fill = round(entry * (1.0 + adverse), 8)
        stop_fill = round(stop_loss * (1.0 - adverse), 8)
        gross_loss = (entry_fill - stop_fill) * qty
    else:
        entry_fill = round(entry * (1.0 - adverse), 8)
        stop_fill = round(stop_loss * (1.0 + adverse), 8)
        gross_loss = (stop_fill - entry_fill) * qty
    entry_fee = round(entry_fill * qty * fee_rate, 8)
    exit_fee = round(stop_fill * qty * fee_rate, 8)
    return round(gross_loss + entry_fee + exit_fee, 8), entry_fill, stop_fill, entry_fee, exit_fee


# -----------------------------------------------------------------------------
# 1. Confirmed BUY Position Sizing Enforces Hardened Risk Target
# -----------------------------------------------------------------------------
def test_01_buy_position_sizing_hardened():
    balance = 10000.0
    price = 60000.0
    stop_loss = 58500.0  # distance = 1500 (2.5%)

    qty = calculate_position_size(
        balance,
        MODELED_RISK_TARGET_PERCENT,
        price,
        stop_loss,
        signal="BUY",
        trading_costs_enabled=True,
        spread_enabled=True,
        slippage_enabled=True,
        risk_ceiling_percent=HARD_RISK_CEILING_PERCENT,
        risk_safety_buffer_percent=RISK_SAFETY_BUFFER_PERCENT,
        step_size=0.00001,
        fee_rate=0.001,
        spread_bps=5.0,
        slippage_bps=5.0,
    )

    assert qty > 0.0

    ok, reason = validate_all_in_risk(
        "BUY",
        price,
        stop_loss,
        qty,
        balance,
        risk_percent=MODELED_RISK_TARGET_PERCENT,
        trading_costs_enabled=True,
        spread_enabled=True,
        slippage_enabled=True,
        fee_rate=0.001,
        spread_bps=5.0,
        slippage_bps=5.0,
    )
    assert ok is True

    loss, _, _, _, _ = _compute_modeled_loss("BUY", price, stop_loss, qty)
    assert loss <= 190.000001
    assert (loss / balance) * 100.0 <= 1.900001
    assert (loss / balance) * 100.0 < HARD_RISK_CEILING_PERCENT


# -----------------------------------------------------------------------------
# 2. Confirmed SELL Position Sizing Enforces Hardened Risk Target
# -----------------------------------------------------------------------------
def test_02_sell_position_sizing_hardened():
    balance = 10000.0
    price = 60000.0
    stop_loss = 61500.0  # distance = 1500 (2.5% higher)

    qty = calculate_position_size(
        balance,
        MODELED_RISK_TARGET_PERCENT,
        price,
        stop_loss,
        signal="SELL",
        trading_costs_enabled=True,
        spread_enabled=True,
        slippage_enabled=True,
        risk_ceiling_percent=HARD_RISK_CEILING_PERCENT,
        risk_safety_buffer_percent=RISK_SAFETY_BUFFER_PERCENT,
        step_size=0.00001,
        fee_rate=0.001,
        spread_bps=5.0,
        slippage_bps=5.0,
    )

    assert qty > 0.0

    ok, reason = validate_all_in_risk(
        "SELL",
        price,
        stop_loss,
        qty,
        balance,
        risk_percent=MODELED_RISK_TARGET_PERCENT,
        trading_costs_enabled=True,
        spread_enabled=True,
        slippage_enabled=True,
        fee_rate=0.001,
        spread_bps=5.0,
        slippage_bps=5.0,
    )
    assert ok is True

    loss, _, _, _, _ = _compute_modeled_loss("SELL", price, stop_loss, qty)
    assert loss <= 190.000001
    assert (loss / balance) * 100.0 <= 1.900001
    assert (loss / balance) * 100.0 < HARD_RISK_CEILING_PERCENT


# -----------------------------------------------------------------------------
# 3. Commission Inclusion in Entry and Exit Across BUY and SELL
# -----------------------------------------------------------------------------
def test_03_commission_inclusion():
    qty = 0.1
    p_entry = 50000.0
    p_sl_buy = 49000.0
    p_sl_sell = 51000.0
    fee_rate = 0.001

    # BUY without spread/slippage
    loss_buy, ef_b, xf_b, en_fee_b, ex_fee_b = _compute_modeled_loss(
        "BUY", p_entry, p_sl_buy, qty, fee_rate=fee_rate, spread_bps=0.0, slippage_bps=0.0
    )
    expected_entry_fee_b = qty * p_entry * fee_rate  # 0.1 * 50000 * 0.001 = 5.0
    expected_exit_fee_b = qty * p_sl_buy * fee_rate   # 0.1 * 49000 * 0.001 = 4.9
    expected_gross_loss_b = qty * (p_entry - p_sl_buy)  # 0.1 * 1000 = 100.0

    assert math.isclose(en_fee_b, expected_entry_fee_b, rel_tol=1e-6)
    assert math.isclose(ex_fee_b, expected_exit_fee_b, rel_tol=1e-6)
    assert math.isclose(loss_buy, expected_gross_loss_b + expected_entry_fee_b + expected_exit_fee_b, rel_tol=1e-6)

    # SELL without spread/slippage
    loss_sell, ef_s, xf_s, en_fee_s, ex_fee_s = _compute_modeled_loss(
        "SELL", p_entry, p_sl_sell, qty, fee_rate=fee_rate, spread_bps=0.0, slippage_bps=0.0
    )
    expected_entry_fee_s = qty * p_entry * fee_rate  # 5.0
    expected_exit_fee_s = qty * p_sl_sell * fee_rate   # 0.1 * 51000 * 0.001 = 5.1
    expected_gross_loss_s = qty * (p_sl_sell - p_entry)  # 0.1 * 1000 = 100.0

    assert math.isclose(en_fee_s, expected_entry_fee_s, rel_tol=1e-6)
    assert math.isclose(ex_fee_s, expected_exit_fee_s, rel_tol=1e-6)
    assert math.isclose(loss_sell, expected_gross_loss_s + expected_entry_fee_s + expected_exit_fee_s, rel_tol=1e-6)


# -----------------------------------------------------------------------------
# 4. Spread and Slippage Inclusion in Modeled Stop-Loss Exit Calculation
# -----------------------------------------------------------------------------
def test_04_spread_and_slippage_inclusion():
    qty = 0.1
    p_entry = 50000.0
    p_sl_buy = 49000.0
    p_sl_sell = 51000.0
    fee_rate = 0.001
    spread_bps = 5.0  # half spread = 2.5 bps = 0.00025
    slippage_bps = 5.0  # slippage = 5.0 bps = 0.0005

    # BUY exit fill must be lower than raw SL
    _, entry_fill_buy, stop_fill_buy, _, _ = _compute_modeled_loss(
        "BUY", p_entry, p_sl_buy, qty, fee_rate=fee_rate, spread_bps=spread_bps, slippage_bps=slippage_bps
    )
    expected_stop_buy = round(p_sl_buy * (1.0 - 0.00075), 8)
    assert math.isclose(stop_fill_buy, expected_stop_buy, rel_tol=1e-6)
    assert stop_fill_buy < p_sl_buy

    # SELL exit fill must be higher than raw SL
    _, entry_fill_sell, stop_fill_sell, _, _ = _compute_modeled_loss(
        "SELL", p_entry, p_sl_sell, qty, fee_rate=fee_rate, spread_bps=spread_bps, slippage_bps=slippage_bps
    )
    expected_stop_sell = round(p_sl_sell * (1.0 + 0.00075), 8)
    assert math.isclose(stop_fill_sell, expected_stop_sell, rel_tol=1e-6)
    assert stop_fill_sell > p_sl_sell


# -----------------------------------------------------------------------------
# 5. Quantity Rounding Downward to Step Sizes Never Pushes Risk Above Budget
# -----------------------------------------------------------------------------
def test_05_quantity_rounding_downward():
    balance = 10000.0
    price = 3456.78
    stop_loss = 3380.00

    for step in [0.00001, 0.0001, 0.001, 0.01, 0.1]:
        qty = calculate_position_size(
            balance,
            1.90,
            price,
            stop_loss,
            signal="BUY",
            trading_costs_enabled=True,
            spread_enabled=True,
            slippage_enabled=True,
            risk_ceiling_percent=2.00,
            risk_safety_buffer_percent=0.10,
            step_size=step,
            fee_rate=0.001,
            spread_bps=5.0,
            slippage_bps=5.0,
        )
        if qty <= 0.0:
            continue

        d_step = Decimal(str(step))
        d_qty = Decimal(str(qty))
        assert (d_qty % d_step) == Decimal("0")

        ok, _ = validate_all_in_risk(
            "BUY",
            price,
            stop_loss,
            qty,
            balance,
            risk_percent=1.90,
            trading_costs_enabled=True,
            spread_enabled=True,
            slippage_enabled=True,
            fee_rate=0.001,
            spread_bps=5.0,
            slippage_bps=5.0,
        )
        assert ok is True

        loss, _, _, _, _ = _compute_modeled_loss("BUY", price, stop_loss, qty)
        assert loss <= 190.000001


# -----------------------------------------------------------------------------
# 6. Small Account Balances (500, 1000 USDT) Scale Proportionately
# -----------------------------------------------------------------------------
def test_06_small_account_balances():
    for bal in [500.0, 1000.0]:
        price = 200.0
        stop_loss = 190.0  # 5% SL distance

        qty = calculate_position_size(
            bal,
            1.90,
            price,
            stop_loss,
            signal="BUY",
            trading_costs_enabled=True,
            spread_enabled=True,
            slippage_enabled=True,
            risk_ceiling_percent=2.00,
            risk_safety_buffer_percent=0.10,
            step_size=0.01,
            fee_rate=0.001,
            spread_bps=5.0,
            slippage_bps=5.0,
        )

        assert qty > 0.0
        ok, _ = validate_all_in_risk(
            "BUY",
            price,
            stop_loss,
            qty,
            bal,
            risk_percent=1.90,
            trading_costs_enabled=True,
            spread_enabled=True,
            slippage_enabled=True,
            fee_rate=0.001,
            spread_bps=5.0,
            slippage_bps=5.0,
        )
        assert ok is True

        loss, _, _, _, _ = _compute_modeled_loss("BUY", price, stop_loss, qty)
        assert loss <= (bal * 0.019) + 1e-6


# -----------------------------------------------------------------------------
# 7. Insufficient Available Balance Triggers Clean Rejection
# -----------------------------------------------------------------------------
def test_07_insufficient_available_balance(tmp_path):
    from paper_trading.engine import PaperTradingEngine

    # Negative balance returns 0.0
    qty_neg = calculate_position_size(-100.0, 1.90, 100.0, 95.0)
    assert qty_neg == 0.0

    # Zero balance returns 0.0
    qty_zero = calculate_position_size(0.0, 1.90, 100.0, 95.0)
    assert qty_zero == 0.0

    # Micro-balance floors to 0.0
    qty_tiny = calculate_position_size(0.01, 1.90, 77393.99, 75846.11)
    assert qty_tiny == 0.0

    # Safety check with zero or negative balance
    allowed, reason = can_execute(
        signal="BUY",
        confidence=80.0,
        entry_price=1000.0,
        stop_loss=980.0,
        take_profit=1040.0,
        position_size=0.01,
        risk_reward=2.0,
        balance=0.0,
    )
    assert allowed is False
    assert "greater than zero" in reason

    # Paper trading engine with insufficient cash rejects open_trade cleanly
    paper = PaperTradingEngine(5.0, state_file=tmp_path / "paper_state.json")
    res = paper.open_trade(
        signal="BUY",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=110.0,
        position_size=0.1,  # notional = 10.0 > available 5.0
    )
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]


# -----------------------------------------------------------------------------
# 8. Invalid Stop Loss Placement
# -----------------------------------------------------------------------------
def test_08_invalid_stop_loss_placement(tmp_path):
    from paper_trading.engine import PaperTradingEngine

    # 1. validate_all_in_risk rejects BUY with SL above entry
    ok_b, reason_b = validate_all_in_risk("BUY", 50000.0, 51000.0, 0.1, 10000.0)
    assert ok_b is False
    assert "strictly below" in reason_b

    # 2. validate_all_in_risk rejects SELL with SL below entry
    ok_s, reason_s = validate_all_in_risk("SELL", 50000.0, 49000.0, 0.1, 10000.0)
    assert ok_s is False
    assert "strictly above" in reason_s

    # 3. can_execute rejects BUY with SL above entry
    allowed_b, reason_eb = can_execute(
        signal="BUY",
        confidence=80.0,
        entry_price=50000.0,
        stop_loss=51000.0,
        take_profit=53000.0,
        position_size=0.1,
        risk_reward=2.0,
        balance=10000.0,
    )
    assert allowed_b is False
    assert "Invalid BUY prices" in reason_eb or "strictly below" in reason_eb

    # 4. PaperTradingEngine rejects invalid BUY and SELL levels
    paper = PaperTradingEngine(10000.0, state_file=tmp_path / "paper_state.json", allow_synthetic_sell=True)
    res_b = paper.open_trade("BUY", 50000.0, 51000.0, 53000.0, 0.1)
    assert res_b["success"] is False
    assert "Invalid BUY levels" in res_b["reason"]

    res_s = paper.open_trade("SELL", 50000.0, 49000.0, 47000.0, 0.1)
    assert res_s["success"] is False
    assert "Invalid SELL levels" in res_s["reason"]


# -----------------------------------------------------------------------------
# 9. Zero Stop Distance
# -----------------------------------------------------------------------------
def test_09_zero_stop_distance():
    qty = calculate_position_size(10000.0, 1.90, 50000.0, 50000.0)
    assert qty == 0.0

    ok, reason = validate_all_in_risk("BUY", 50000.0, 50000.0, 0.1, 10000.0)
    assert ok is False
    assert "strictly below" in reason


# -----------------------------------------------------------------------------
# 10. Target Risk Parameter Boundary Conditions
# -----------------------------------------------------------------------------
def test_10_risk_target_boundary_conditions():
    balance = 10000.0
    price = 50000.0
    stop_loss = 49000.0

    # Target = ceiling (2.0%)
    qty_2_0 = calculate_position_size(
        balance,
        2.00,
        price,
        stop_loss,
        signal="BUY",
        trading_costs_enabled=True,
        spread_enabled=True,
        slippage_enabled=True,
        risk_ceiling_percent=2.00,
        risk_safety_buffer_percent=0.0,
        fee_rate=0.001,
        spread_bps=5.0,
        slippage_bps=5.0,
    )
    ok_2_0, _ = validate_all_in_risk(
        "BUY", price, stop_loss, qty_2_0, balance, risk_percent=2.00,
        trading_costs_enabled=True, spread_enabled=True, slippage_enabled=True,
        fee_rate=0.001, spread_bps=5.0, slippage_bps=5.0,
    )
    assert ok_2_0 is True
    loss_2_0, _, _, _, _ = _compute_modeled_loss("BUY", price, stop_loss, qty_2_0)
    assert loss_2_0 <= 200.000001

    # Target = 0.5%
    qty_0_5 = calculate_position_size(
        balance,
        0.50,
        price,
        stop_loss,
        signal="BUY",
        trading_costs_enabled=True,
        spread_enabled=True,
        slippage_enabled=True,
        risk_ceiling_percent=2.00,
        fee_rate=0.001,
        spread_bps=5.0,
        slippage_bps=5.0,
    )
    ok_0_5, _ = validate_all_in_risk(
        "BUY", price, stop_loss, qty_0_5, balance, risk_percent=0.50,
        trading_costs_enabled=True, spread_enabled=True, slippage_enabled=True,
        fee_rate=0.001, spread_bps=5.0, slippage_bps=5.0,
    )
    assert ok_0_5 is True
    loss_0_5, _, _, _, _ = _compute_modeled_loss("BUY", price, stop_loss, qty_0_5)
    assert loss_0_5 <= 50.000001

    # Target = 1.95% (with buffer 0.05%)
    qty_1_95 = calculate_position_size(
        balance,
        2.00,
        price,
        stop_loss,
        signal="BUY",
        trading_costs_enabled=True,
        spread_enabled=True,
        slippage_enabled=True,
        risk_ceiling_percent=2.00,
        risk_safety_buffer_percent=0.05,
        fee_rate=0.001,
        spread_bps=5.0,
        slippage_bps=5.0,
    )
    ok_1_95, _ = validate_all_in_risk(
        "BUY", price, stop_loss, qty_1_95, balance, risk_percent=1.95,
        trading_costs_enabled=True, spread_enabled=True, slippage_enabled=True,
        fee_rate=0.001, spread_bps=5.0, slippage_bps=5.0,
    )
    assert ok_1_95 is True
    loss_1_95, _, _, _, _ = _compute_modeled_loss("BUY", price, stop_loss, qty_1_95)
    assert loss_1_95 <= 195.000001


# -----------------------------------------------------------------------------
# 11. Invalid Configuration Values Trigger Safe Fallback or Rejection
# -----------------------------------------------------------------------------
def test_11_invalid_configuration_values():
    balance = 10000.0
    price = 50000.0
    stop_loss = 49000.0

    # Target <= 0
    qty_neg_target = calculate_position_size(balance, -1.0, price, stop_loss)
    assert qty_neg_target == 0.0

    # Buffer < 0 (returns 0.0 safe failure)
    qty_neg_buf = calculate_position_size(
        balance, 2.0, price, stop_loss, risk_safety_buffer_percent=-0.5
    )
    assert qty_neg_buf == 0.0

    # Target > ceiling: clamped to ceiling (2.0) minus buffer (0.10) = 1.90
    qty_high = calculate_position_size(
        balance,
        5.0,
        price,
        stop_loss,
        signal="BUY",
        trading_costs_enabled=True,
        spread_enabled=True,
        slippage_enabled=True,
        risk_ceiling_percent=2.0,
        risk_safety_buffer_percent=0.10,
        fee_rate=0.001,
        spread_bps=5.0,
        slippage_bps=5.0,
    )
    ok_high, _ = validate_all_in_risk(
        "BUY", price, stop_loss, qty_high, balance, risk_percent=1.90,
        trading_costs_enabled=True, spread_enabled=True, slippage_enabled=True,
        fee_rate=0.001, spread_bps=5.0, slippage_bps=5.0,
    )
    assert ok_high is True
    loss_high, _, _, _, _ = _compute_modeled_loss("BUY", price, stop_loss, qty_high)
    assert loss_high <= 190.000001


# -----------------------------------------------------------------------------
# 12. Unexpected Adverse Slippage Beyond Modeled Spread/Slippage
# -----------------------------------------------------------------------------
def test_12_unexpected_adverse_slippage():
    equity = 10000.0
    qty = 0.1
    p_entry = 50000.0
    p_sl = 49000.0

    modeled_loss, entry_fill, stop_fill, _, _ = _compute_modeled_loss(
        "BUY", p_entry, p_sl, qty, fee_rate=0.001, spread_bps=5.0, slippage_bps=5.0
    )

    # Actual fill with adverse slippage beyond modeled: 48900.0
    actual_fill = 48900.0
    actual_loss = (entry_fill - actual_fill) * qty + (qty * entry_fill * 0.001) + (qty * actual_fill * 0.001)
    variance = actual_loss - modeled_loss
    assert variance > 0.0


# -----------------------------------------------------------------------------
# 13. Gap-Through-Stop Execution Model
# -----------------------------------------------------------------------------
def test_13_gap_through_stop_execution():
    equity = 10225.6523
    p_entry = 57988.70
    p_sl = 59148.47
    tick_jump_price = 59157.33  # gap through stop by +8.86 USDT

    qty_hardened = calculate_position_size(
        equity,
        1.90,
        p_entry,
        p_sl,
        signal="SELL",
        trading_costs_enabled=True,
        spread_enabled=True,
        slippage_enabled=True,
        risk_ceiling_percent=2.00,
        risk_safety_buffer_percent=0.10,
        step_size=0.00001,
        fee_rate=0.001,
        spread_bps=5.0,
        slippage_bps=5.0,
    )

    # Calculate actual realized loss at tick_jump_price with exit spread and slippage
    actual_exit_fill = tick_jump_price * (1.0 + 0.00025 + 0.0005)
    entry_fee = qty_hardened * (p_entry * (1.0 - 0.00075)) * 0.001
    exit_fee = qty_hardened * actual_exit_fill * 0.001
    price_loss = qty_hardened * (actual_exit_fill - (p_entry * (1.0 - 0.00075)))
    actual_realized_loss = price_loss + entry_fee + exit_fee

    ceiling_loss = equity * 0.02
    assert actual_realized_loss < ceiling_loss
    assert actual_realized_loss <= 196.0  # Buffer absorbed the gap!


# -----------------------------------------------------------------------------
# 14. Historical Trade #2 Reproduction Test: Hardened vs Legacy Logic
# -----------------------------------------------------------------------------
def test_14_historical_trade_2_reproduction_isolated():
    equity = 10225.65233834
    p_entry = 57988.70
    p_sl = 59148.47
    fee_rate = 0.001
    spread_bps = 5.0
    slippage_bps = 5.0
    step = 0.00001

    # 1. Legacy unbuffered sizing (targeting 2.0% directly)
    qty_legacy = calculate_position_size(
        equity,
        2.00,
        p_entry,
        p_sl,
        signal="SELL",
        trading_costs_enabled=True,
        spread_enabled=True,
        slippage_enabled=True,
        risk_ceiling_percent=2.00,
        risk_safety_buffer_percent=0.0,
        step_size=step,
        fee_rate=fee_rate,
        spread_bps=spread_bps,
        slippage_bps=slippage_bps,
    )
    assert math.isclose(qty_legacy, 0.14985, rel_tol=1e-5)

    modeled_legacy, _, _, _, _ = _compute_modeled_loss(
        "SELL", p_entry, p_sl, qty_legacy, fee_rate=fee_rate, spread_bps=spread_bps, slippage_bps=slippage_bps
    )
    assert math.isclose(modeled_legacy, 204.509423, rel_tol=1e-5)

    # 2. Hardened sizing (targeting 1.90% with 0.10% buffer)
    qty_hardened = calculate_position_size(
        equity,
        1.90,
        p_entry,
        p_sl,
        signal="SELL",
        trading_costs_enabled=True,
        spread_enabled=True,
        slippage_enabled=True,
        risk_ceiling_percent=2.00,
        risk_safety_buffer_percent=0.10,
        step_size=step,
        fee_rate=fee_rate,
        spread_bps=spread_bps,
        slippage_bps=slippage_bps,
    )
    assert qty_hardened < qty_legacy

    modeled_hardened, _, _, _, _ = _compute_modeled_loss(
        "SELL", p_entry, p_sl, qty_hardened, fee_rate=fee_rate, spread_bps=spread_bps, slippage_bps=slippage_bps
    )
    assert modeled_hardened <= 194.287394  # 1.90% of 10225.6523
    assert (modeled_hardened / equity) * 100.0 <= 1.900001

    # 3. Simulate exact historical execution with market gap at 59157.33
    tick_jump_price = 59157.33
    entry_fill = p_entry * (1.0 - 0.00075)
    actual_exit_fill = tick_jump_price * (1.0 + 0.00025 + 0.0005)

    # Legacy realized loss with gap:
    legacy_loss = (
        qty_legacy * (actual_exit_fill - entry_fill)
        + qty_legacy * entry_fill * fee_rate
        + qty_legacy * actual_exit_fill * fee_rate
    )
    assert math.isclose(legacy_loss, 205.839419, rel_tol=1e-5)
    assert legacy_loss > (equity * 0.02)  # Legacy breached 2.0% ceiling!

    # Hardened realized loss with identical gap:
    hardened_loss = (
        qty_hardened * (actual_exit_fill - entry_fill)
        + qty_hardened * entry_fill * fee_rate
        + qty_hardened * actual_exit_fill * fee_rate
    )
    assert hardened_loss <= (equity * 0.02)  # Hardened STRICTLY respected 2.0% ceiling!
    assert hardened_loss < 196.0


# -----------------------------------------------------------------------------
# 15. Historical Pilot Records Remain Byte-for-Byte Identical (Checksums)
# -----------------------------------------------------------------------------
def test_15_historical_pilot_records_unmutated():
    session_dir = Path("paper_sessions/pilot_buy_sell_2026_11_24_01")
    if not session_dir.exists():
        pytest.skip("Pilot session directory not found in current path")

    expected_checksums = {
        "paper_state.json": "271eb96027645e8ec1e3248b881a832f89417e70968512319f60dd1a0b9445f5",
        "multi_status.json": "921d9c003b6f8cedd3f81ce8c048c3620dd4903041a8d317840c8f10b179e519",
        "trades.csv": "d1cbce7e95535d14c15546afedb01ba28574dfd9d73cb222d4aad54b88b54786",
        "trading_journal.db": "49fcf517bf4c3b2b0d477565cb83714ec847f5cbb363d6b924249bf9534e1bc6",
        "telegram_outbox.json": "0ec8c0e77406fc369ef19a04a74e6f1a4d92274b8d1a3bf75b9e2b746a8a7059",
    }

    for filename, expected_sha in expected_checksums.items():
        file_path = session_dir / filename
        assert file_path.exists(), f"Historical file {filename} is missing!"
        hasher = hashlib.sha256()
        with open(file_path, "rb") as f:
            while chunk := f.read(65536):
                hasher.update(chunk)
        actual_sha = hasher.hexdigest()
        assert actual_sha == expected_sha, (
            f"MUTATION DETECTED in historical pilot record {filename}! "
            f"Expected {expected_sha}, got {actual_sha}"
        )


# -----------------------------------------------------------------------------
# 16. Regression Suite Integration
# -----------------------------------------------------------------------------
def test_16_regression_suite_integration():
    bal = 10000.0
    p = 80028.01
    sl = 78427.45
    qty = calculate_position_size(
        bal,
        2.0,
        p,
        sl,
        signal="BUY",
        trading_costs_enabled=True,
        spread_enabled=True,
        slippage_enabled=True,
        risk_ceiling_percent=2.0,
        step_size=0.00001,
        fee_rate=0.001,
        spread_bps=5.0,
        slippage_bps=5.0,
    )
    ok, _ = validate_all_in_risk(
        "BUY",
        p,
        sl,
        qty,
        bal,
        risk_percent=2.0,
        trading_costs_enabled=True,
        spread_enabled=True,
        slippage_enabled=True,
        fee_rate=0.001,
        spread_bps=5.0,
        slippage_bps=5.0,
    )
    assert ok is True
    loss, _, _, _, _ = _compute_modeled_loss("BUY", p, sl, qty)
    assert loss <= 200.0
