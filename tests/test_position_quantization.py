from __future__ import annotations

import math
from decimal import Decimal
import pytest

from paper_trading.engine import PaperTradingEngine
from risk_management.position_size import calculate as calculate_position_size
from risk_management.risk_manager import analyze as risk_analyze


# ============================================================================
# Dedicated Deterministic Tests for Safe 6-Decimal Position Quantization
# ============================================================================

def test_original_sell_regression_passes(tmp_path):
    # Mandatory Reproduction Scenario:
    # Balance: 10000.00, Entry: 77393.99, Risk: 2%, Signal: SELL
    plan = risk_analyze(10000.0, 77393.99, signal="SELL")
    assert plan["signal"] == "SELL"
    assert plan["entry"] == 77393.99
    assert plan["stop_loss"] == 78941.87
    assert plan["take_profit"] == 74298.23
    assert plan["risk_reward"] == 2.0

    # Raw quantity is 200.0 / 1547.88 = 0.12920898260847094
    # Safe floor quantity MUST be 0.129208 (NOT rounded UP to 0.129209)
    assert plan["position_size"] == 0.129208

    safe_notional = round(plan["entry"] * plan["position_size"], 8)
    assert safe_notional == 9999.92265992
    assert safe_notional <= 10000.0
    headroom = round(10000.0 - safe_notional, 8)
    assert headroom == 0.07734008

    # Must open successfully in PaperTradingEngine
    paper = PaperTradingEngine(10000.0, state_file=tmp_path / "paper_state.json")
    result = paper.open_trade(
        "SELL",
        plan["entry"],
        plan["stop_loss"],
        plan["take_profit"],
        plan["position_size"],
        100,
        plan["risk_reward"],
    )
    assert result["success"] is True
    assert paper.get_open_position() is not None
    assert paper.get_open_position()["position_size"] == 0.129208


def test_equivalent_buy_regression_passes(tmp_path):
    # Symmetrical BUY scenario
    plan = risk_analyze(10000.0, 77393.99, signal="BUY")
    assert plan["signal"] == "BUY"
    assert plan["entry"] == 77393.99
    assert plan["stop_loss"] == 75846.11
    assert plan["take_profit"] == 80489.75
    assert plan["risk_reward"] == 2.0

    assert plan["position_size"] == 0.129208
    safe_notional = round(plan["entry"] * plan["position_size"], 8)
    assert safe_notional == 9999.92265992
    assert safe_notional <= 10000.0

    paper = PaperTradingEngine(10000.0, state_file=tmp_path / "paper_state.json")
    result = paper.open_trade(
        "BUY",
        plan["entry"],
        plan["stop_loss"],
        plan["take_profit"],
        plan["position_size"],
        100,
        plan["risk_reward"],
    )
    assert result["success"] is True
    assert paper.get_open_position() is not None
    assert paper.get_open_position()["position_size"] == 0.129208


def test_quantity_requiring_rounding_up_under_old_method():
    # Raw quantity 0.1292089826... has a 9 in the 7th decimal place
    # Old round(..., 6) rounded UP to 0.129209
    # New floor quantization MUST return 0.129208
    qty = calculate_position_size(10000.0, 2.0, 77393.99, 78941.87)
    assert qty == 0.129208
    assert qty <= (200.0 / 1547.88)


def test_quantity_requiring_rounding_down_under_old_method():
    # Raw quantity: risk_amount = 100, risk_per_coin = 810.0 -> 100 / 810 = 0.1234567901...
    # floor to 6 decimal places = 0.123456
    qty = calculate_position_size(5000.0, 2.0, 1000.0, 1810.0)
    assert qty == 0.123456
    assert qty <= (100.0 / 810.0)


def test_quantity_already_exactly_six_decimal_places():
    # Construct exact 6-decimal raw quantity: 0.123456
    # 123.456 / 1000.0 = 0.123456
    qty = calculate_position_size(6172.8, 2.0, 1000.0, 2000.0)
    assert qty == 0.123456


def test_very_small_quantity_below_minimum_unit(tmp_path):
    # Raw quantity below 0.000001 (e.g., 0.0000009)
    # Must floor to 0.0, NOT round UP to 0.000001
    qty = calculate_position_size(10.0, 0.01, 100000.0, 200000.0)
    assert qty == 0.0

    # Verify PaperTradingEngine safely rejects 0.0 quantity without opening a trade
    paper = PaperTradingEngine(10000.0, state_file=tmp_path / "paper_state.json")
    res = paper.open_trade("BUY", 100.0, 90.0, 120.0, qty)
    assert res["success"] is False
    assert "greater than zero" in res["reason"]
    assert paper.get_open_position() is None


def test_quantity_exactly_one_micro_unit():
    # Exactly 0.000001 BTC
    # balance = 100.0, risk_percent = 0.001 -> risk_amount = 0.001. risk_per_coin = 1000.0 -> 0.001 / 1000.0 = 0.000001
    qty = calculate_position_size(100.0, 0.001, 1000.0, 2000.0)
    assert qty == 0.000001


def test_large_finite_quantity():
    # Large account balance: $10,000,000.0, risk 2% = $200,000. risk_per_coin = 10.0 -> 20,000.0 coins
    qty = calculate_position_size(10000000.0, 2.0, 100.0, 90.0)
    assert qty == 20000.0


def test_high_entry_price_near_full_balance_notional():
    # High entry price $95,000, near 100% balance allocation
    # 2% risk, 2% risk distance
    balance = 10000.0
    entry = 95000.0
    sl = round(entry * 1.02, 2)
    qty = calculate_position_size(balance, 2.0, entry, sl)
    notional = round(qty * entry, 8)
    assert notional <= balance


def test_low_entry_price():
    # Low entry coin: entry = $0.50, sl = $0.25 (risk distance $0.25)
    # risk amount = 200 -> qty = 800.0
    qty = calculate_position_size(10000.0, 2.0, 0.50, 0.25)
    assert qty == 800.0

    # Low entry coin with binary float representation (0.50 - 0.48 = 0.020000000000000018):
    # Floor safely guarantees qty <= raw_size, yielding 9999.999999 rather than rounding up
    qty_float = calculate_position_size(10000.0, 2.0, 0.50, 0.48)
    assert qty_float == 9999.999999
    assert qty_float * 0.50 <= 10000.0


def test_risk_budget_conservation():
    # Invariant: actual risk = position_size * risk_per_coin <= target risk_amount
    balance = 10000.0
    risk_percent = 2.0
    entry = 77393.99
    sl = 78941.87
    risk_per_coin = abs(entry - sl)
    target_risk = balance * (risk_percent / 100.0)

    qty = calculate_position_size(balance, risk_percent, entry, sl)
    actual_risk = qty * risk_per_coin
    assert actual_risk <= target_risk


def test_no_unintended_quantity_increase_invariant():
    # Invariant: 0 <= quantized_quantity <= raw_quantity
    test_cases = [
        (10000.0, 2.0, 77393.99, 78941.87),
        (5000.0, 1.5, 65432.10, 64000.0),
        (1000.0, 3.0, 123.456, 110.0),
        (25000.0, 0.5, 3000.0, 2950.0),
        (500.0, 1.0, 0.05, 0.04),
    ]
    for b, rp, ep, sl in test_cases:
        raw_size = (b * (rp / 100.0)) / abs(ep - sl)
        quantized = calculate_position_size(b, rp, ep, sl)
        assert 0.0 <= quantized <= raw_size
        # Verify 6-decimal precision
        dec = Decimal(str(quantized))
        assert abs(dec.as_tuple().exponent) <= 6


def test_invalid_inputs_validation():
    # Invalid or non-positive inputs must return 0.0 safely
    assert calculate_position_size(0, 2.0, 100.0, 90.0) == 0.0
    assert calculate_position_size(-1000, 2.0, 100.0, 90.0) == 0.0
    assert calculate_position_size(1000, 0, 100.0, 90.0) == 0.0
    assert calculate_position_size(1000, -2.0, 100.0, 90.0) == 0.0
    assert calculate_position_size(1000, 2.0, 0, 90.0) == 0.0
    assert calculate_position_size(1000, 2.0, -100.0, 90.0) == 0.0
    assert calculate_position_size(1000, 2.0, 100.0, 100.0) == 0.0  # sl == entry
    assert calculate_position_size(float("nan"), 2.0, 100.0, 90.0) == 0.0
    assert calculate_position_size(1000, float("inf"), 100.0, 90.0) == 0.0
    assert calculate_position_size("invalid", 2.0, 100.0, 90.0) == 0.0
    assert calculate_position_size(None, 2.0, 100.0, 90.0) == 0.0


def test_risk_analyze_output_structure_unchanged():
    plan = risk_analyze(10000.0, 65000.0, signal="BUY")
    expected_keys = {"signal", "entry", "stop_loss", "take_profit", "position_size", "risk_reward", "risk_percent"}
    assert set(plan.keys()) == expected_keys
    assert isinstance(plan["position_size"], float)
    assert plan["position_size"] > 0


def test_idempotent_stability_across_repeated_calls():
    # Repeated calls must return exact same float
    res1 = calculate_position_size(10000.0, 2.0, 77393.99, 78941.87)
    res2 = calculate_position_size(10000.0, 2.0, 77393.99, 78941.87)
    res3 = calculate_position_size(10000.0, 2.0, 77393.99, 78941.87)
    assert res1 == res2 == res3 == 0.129208


def test_engine_integration_with_costs(tmp_path):
    # Verify that with costs enabled, an entry requiring more than balance is still rejected
    plan = risk_analyze(10000.0, 77393.99, signal="SELL")
    qty = plan["position_size"]  # 0.129208

    # With spread 10 bps and slippage 5 bps enabled, fill price becomes adverse
    # SELL fill = 77393.99 * (1 - 0.0010) = 77316.59601
    # notional = 77316.59601 * 0.129208 = 9989.92773726
    # fee = 9989.92773726 * 0.001 = 9.98992774
    # total = 9999.91766500 <= 10000.00 -> Accepted!
    paper = PaperTradingEngine(
        10000.0,
        state_file=tmp_path / "paper_state.json",
        trading_costs_enabled=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    res = paper.open_trade(
        "SELL",
        plan["entry"],
        plan["stop_loss"],
        plan["take_profit"],
        qty,
        100,
        plan["risk_reward"],
    )
    assert res["success"] is True

    # Now verify that an unaffordable entry is strictly rejected
    res_unaffordable = paper.open_trade(
        "SELL",
        plan["entry"],
        plan["stop_loss"],
        plan["take_profit"],
        qty * 1.5,
        100,
        plan["risk_reward"],
    )
    assert res_unaffordable["success"] is False
    assert "already open" in res_unaffordable["reason"]
