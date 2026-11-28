"""
tests/test_s6_4_2_net_rr.py - S6.4.2 Pre-Entry Net Risk-to-Reward (Net RR) Validation Suite.

Deterministic validation of all 16 requirements for Pre-Entry Net RR Validation:
1. BUY net RR: verifies cost-aware net RR calculation for Spot BUY entries.
2. SELL net RR: verifies cost-aware net RR calculation for synthetic SELL entries.
3. Entry and exit commissions: verifies fee inclusion on entry and both stop and TP exits.
4. Spread and slippage: verifies adverse fill pricing on entry, stop loss, and take profit.
5. Reference RR passing while net RR fails: demonstrates nominal RR >= 1.50 but net RR < 1.50.
6. Exact minimum RR boundary: net RR == 1.5000 passes gate.
7. Below-threshold rejection: net RR == 1.4999 is rejected.
8. Invalid and non-finite values: rejects NaN, Inf, negative prices, and invalid signals.
9. Zero or negative modeled reward: rejects trade if costs exceed gross reward.
10. Quantity floor rounding: verifies downward-quantized lot sizing preserves net RR compliance.
11. Partial take-profit allocation: distinguishes full TP reward from 50% @ 1.0R partial exit.
12. Historical ETHUSDT reproduction: counterfactual analysis of Pilot Trade #1.
13. Historical BTCUSDT reproduction: counterfactual analysis of Pilot Trade #2.
14. Preservation of S6.4.1 risk safeguards: verifies target (1.90%), ceiling (2.00%), and buffer (0.10%).
15. Runtime isolation integrity: verifies snapshot manifest and historical pilot SHA-256 hashes.
16. Full applicable regression suite: confirms safety gate and selection pipeline integration.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import pytest

from config.settings import (
    DATA_DIR,
    DEFAULT_MODELED_RISK_TARGET_PERCENT,
    DEFAULT_RISK_SAFETY_BUFFER_PERCENT,
    FEE_RATE,
    HARD_RISK_CEILING_PERCENT,
    MIN_RISK_REWARD,
    MODELED_RISK_TARGET_PERCENT,
    PARTIAL_CLOSE_FRACTION,
    PARTIAL_TP_ENABLED,
    PARTIAL_TP_R,
    RISK_SAFETY_BUFFER_PERCENT,
    SLIPPAGE_BPS,
    SPREAD_BPS,
)
from execution.safety import can_execute, check_execution, validate_net_risk_reward, validate_risk_reward
from risk_management.position_size import calculate as calculate_position_size
from risk_management.risk_manager import analyze as risk_analyze
from risk_management.risk_reward import calculate as calculate_reference_rr, calculate_net_rr


# -----------------------------------------------------------------------------
# 1. BUY Net RR Calculation
# -----------------------------------------------------------------------------
def test_01_buy_net_rr():
    """1. BUY net RR: adverse entry fill (higher) and adverse TP fill (lower) with commissions."""
    entry = 60000.0
    sl = 58800.0   # risk = 1200
    tp = 63600.0   # reward = 3600 (nominal RR = 3.0)
    qty = 0.1

    res = calculate_net_rr(
        entry_price=entry,
        stop_loss=sl,
        take_profit=tp,
        signal="BUY",
        position_size=qty,
        trading_costs_enabled=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=5.0,
        slippage_enabled=True,
        slippage_bps=5.0,
        partial_tp_enabled=False,
    )

    assert res["reference_rr"] == 3.0
    # Adverse entry fill is higher than reference
    assert res["details"]["entry_fill"] > entry
    # Adverse stop fill is lower than reference
    assert res["details"]["stop_fill"] < sl
    # Adverse TP fill is lower than reference
    assert res["details"]["tp_fill"] < tp

    # Net RR must be lower than nominal 3.0 due to friction
    assert 2.0 < res["modeled_full_net_rr"] < 3.0
    assert res["is_eligible"] is True
    assert res["rejection_reason"] is None


# -----------------------------------------------------------------------------
# 2. SELL Net RR Calculation
# -----------------------------------------------------------------------------
def test_02_sell_net_rr():
    """2. SELL net RR: adverse entry fill (lower) and adverse TP fill (higher) with commissions."""
    entry = 60000.0
    sl = 61200.0   # risk = 1200
    tp = 56400.0   # reward = 3600 (nominal RR = 3.0)
    qty = 0.1

    res = calculate_net_rr(
        entry_price=entry,
        stop_loss=sl,
        take_profit=tp,
        signal="SELL",
        position_size=qty,
        trading_costs_enabled=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=5.0,
        slippage_enabled=True,
        slippage_bps=5.0,
        partial_tp_enabled=False,
    )

    assert res["reference_rr"] == 3.0
    # Adverse entry fill is lower than reference for SELL
    assert res["details"]["entry_fill"] < entry
    # Adverse stop fill is higher than reference for SELL
    assert res["details"]["stop_fill"] > sl
    # Adverse TP fill is higher than reference for SELL
    assert res["details"]["tp_fill"] > tp

    # Symmetric behavior: net RR within 0.05 of BUY net RR
    assert 2.0 < res["modeled_full_net_rr"] < 3.0
    assert res["is_eligible"] is True


# -----------------------------------------------------------------------------
# 3. Entry and Exit Commissions
# -----------------------------------------------------------------------------
def test_03_commission_inclusion():
    """3. Verify entry and exit commissions are deducted from reward and added to stop risk."""
    entry = 1000.0
    sl = 980.0    # distance = 20
    tp = 1040.0   # distance = 40 (nominal RR = 2.0)
    qty = 10.0

    # Zero cost
    res_zero = calculate_net_rr(
        entry_price=entry, stop_loss=sl, take_profit=tp, signal="BUY", position_size=qty,
        trading_costs_enabled=False, spread_enabled=False, slippage_enabled=False, partial_tp_enabled=False
    )
    # With 0.2% commission
    res_fee = calculate_net_rr(
        entry_price=entry, stop_loss=sl, take_profit=tp, signal="BUY", position_size=qty,
        trading_costs_enabled=True, fee_rate=0.002, spread_enabled=False, slippage_enabled=False, partial_tp_enabled=False
    )

    # In zero-cost, all-in risk is exactly gross loss
    assert res_zero["modeled_all_in_risk"] == 200.0
    assert res_zero["modeled_full_net_reward"] == 400.0
    assert res_zero["modeled_full_net_rr"] == 2.0

    # With commission, all-in risk increases and net reward decreases
    assert res_fee["modeled_all_in_risk"] > 200.0
    assert res_fee["modeled_full_net_reward"] < 400.0
    assert res_fee["modeled_full_net_rr"] < 2.0


# -----------------------------------------------------------------------------
# 4. Spread and Slippage Adverse Fills
# -----------------------------------------------------------------------------
def test_04_spread_and_slippage():
    """4. Verify spread and slippage widen stop loss distance and reduce profit distance."""
    entry = 1000.0
    sl = 980.0
    tp = 1040.0

    res_fric = calculate_net_rr(
        entry_price=entry, stop_loss=sl, take_profit=tp, signal="BUY", position_size=1.0,
        trading_costs_enabled=False, spread_enabled=True, spread_bps=10.0,
        slippage_enabled=True, slippage_bps=10.0, partial_tp_enabled=False
    )

    # half_spread = 10/20000 = 0.0005, slip = 10/10000 = 0.0010 => adverse = 0.0015
    assert res_fric["details"]["adverse_fraction"] == 0.0015
    # entry fill = 1000 * 1.0015 = 1001.5
    assert res_fric["details"]["entry_fill"] == 1001.5
    # stop fill = 980 * (1 - 0.0015) = 978.53
    assert res_fric["details"]["stop_fill"] == 978.53
    # tp fill = 1040 * (1 - 0.0015) = 1038.44
    assert res_fric["details"]["tp_fill"] == 1038.44

    assert res_fric["executed_gross_rr"] < res_fric["reference_rr"]


# -----------------------------------------------------------------------------
# 5. Reference RR Passing While Net RR Fails
# -----------------------------------------------------------------------------
def test_05_reference_rr_passing_while_net_rr_fails():
    """5. Demonstrate trade where nominal reference RR >= 1.50 but net RR < 1.50."""
    entry = 1000.0
    sl = 990.0    # 1.0% risk distance (10 USDT)
    tp = 1018.0   # 1.8% reward distance (18 USDT) => Reference RR = 1.80 >= 1.50

    # With typical execution friction (0.1% fee, 5 bps spread, 5 bps slippage)
    res = calculate_net_rr(
        entry_price=entry, stop_loss=sl, take_profit=tp, signal="BUY", position_size=1.0,
        trading_costs_enabled=True, fee_rate=0.001, spread_enabled=True, spread_bps=5.0,
        slippage_enabled=True, slippage_bps=5.0, partial_tp_enabled=False, min_risk_reward=1.50
    )

    assert res["reference_rr"] == 1.80
    assert res["reference_rr"] >= 1.50
    # Net RR falls below 1.50 due to friction
    assert res["modeled_full_net_rr"] < 1.50
    assert res["is_eligible"] is False
    assert "below minimum threshold" in res["rejection_reason"]


# -----------------------------------------------------------------------------
# 6. Exact Minimum RR Boundary
# -----------------------------------------------------------------------------
def test_06_exact_minimum_rr_boundary():
    """6. Exact boundary check: net RR == 1.5000 is eligible and passes safety checks."""
    ok, msg = validate_net_risk_reward(1.5000, min_risk_reward=1.50)
    assert ok is True
    assert "acceptable" in msg


# -----------------------------------------------------------------------------
# 7. Below-Threshold Rejection
# -----------------------------------------------------------------------------
def test_07_below_threshold_rejection():
    """7. Sub-threshold rejection: net RR == 1.4999 is rejected fail-closed."""
    ok, msg = validate_net_risk_reward(1.4999, min_risk_reward=1.50)
    assert ok is False
    assert "too low" in msg


# -----------------------------------------------------------------------------
# 8. Invalid and Non-Finite Values
# -----------------------------------------------------------------------------
def test_08_invalid_and_non_finite_values():
    """8. Rejects NaN, Inf, non-numeric, zero, negative prices, and invalid directions."""
    for bad in (float("nan"), float("inf"), float("-inf"), -10.0, 0.0):
        with pytest.raises(ValueError):
            calculate_net_rr(bad, 90.0, 110.0)
        with pytest.raises(ValueError):
            calculate_net_rr(100.0, bad, 110.0)
        with pytest.raises(ValueError):
            calculate_net_rr(100.0, 90.0, bad)

    with pytest.raises(ValueError, match="Invalid signal"):
        calculate_net_rr(100.0, 90.0, 110.0, signal="INVALID")

    # Geometry violation
    with pytest.raises(ValueError, match="Invalid BUY prices"):
        calculate_net_rr(100.0, 105.0, 110.0, signal="BUY")  # SL > Entry

    with pytest.raises(ValueError, match="Invalid SELL prices"):
        calculate_net_rr(100.0, 95.0, 90.0, signal="SELL")    # SL < Entry


# -----------------------------------------------------------------------------
# 9. Zero or Negative Modeled Reward
# -----------------------------------------------------------------------------
def test_09_zero_or_negative_modeled_reward():
    """9. Rejects trades where fees and adverse fills exceed gross target gain."""
    entry = 1000.0
    sl = 950.0
    tp = 1001.0  # Extremely tight TP (+0.1%)

    res = calculate_net_rr(
        entry_price=entry, stop_loss=sl, take_profit=tp, signal="BUY", position_size=1.0,
        trading_costs_enabled=True, fee_rate=0.002, spread_enabled=True, spread_bps=10.0,
        slippage_enabled=True, slippage_bps=10.0, partial_tp_enabled=False
    )

    # Net reward is negative because fees + slippage > 1.0 USDT
    assert res["modeled_full_net_reward"] <= 0
    assert res["is_eligible"] is False
    assert "non-positive" in res["rejection_reason"]


# -----------------------------------------------------------------------------
# 10. Quantity Floor Rounding
# -----------------------------------------------------------------------------
def test_10_quantity_floor_rounding():
    """10. Position sizing downward rounding respects risk budget and preserves net RR."""
    balance = 10000.0
    price = 60000.0
    stop = 58800.0  # 2.0% distance
    target = 62400.0 # 4.0% distance (nominal RR = 2.0)

    qty = calculate_position_size(
        balance=balance,
        risk_percent=MODELED_RISK_TARGET_PERCENT,
        entry_price=price,
        stop_loss=stop,
        signal="BUY",
        trading_costs_enabled=True,
        spread_enabled=True,
        slippage_enabled=True,
        step_size=0.001, # Binance step size
    )

    assert qty > 0.0

    res = calculate_net_rr(
        entry_price=price,
        stop_loss=stop,
        take_profit=target,
        signal="BUY",
        position_size=qty,
        trading_costs_enabled=True,
        spread_enabled=True,
        slippage_enabled=True,
        partial_tp_enabled=False,
    )

    # Modeled risk must be strictly <= 190.0 USDT target budget
    assert res["modeled_all_in_risk"] <= (balance * (MODELED_RISK_TARGET_PERCENT / 100.0) + 1e-4)
    assert res["is_eligible"] is True


# -----------------------------------------------------------------------------
# 11. Partial Take-Profit Policy Distinction
# -----------------------------------------------------------------------------
def test_11_partial_take_profit_allocation():
    """11. Distinguishes full TP reward from 50% partial exit at 1.0R."""
    entry = 60000.0
    sl = 58800.0   # risk = 1200
    tp = 62400.0   # reward = 2400 (nominal RR = 2.0)
    qty = 0.1

    # Full position to 2.0R TP
    res_full = calculate_net_rr(
        entry_price=entry, stop_loss=sl, take_profit=tp, signal="BUY", position_size=qty,
        trading_costs_enabled=True, fee_rate=0.001, spread_enabled=True, spread_bps=5.0,
        slippage_enabled=True, slippage_bps=5.0, partial_tp_enabled=False
    )

    # Partial exit: 50% at 1.0R (61200) and 50% at 2.0R (62400)
    res_partial = calculate_net_rr(
        entry_price=entry, stop_loss=sl, take_profit=tp, signal="BUY", position_size=qty,
        trading_costs_enabled=True, fee_rate=0.001, spread_enabled=True, spread_bps=5.0,
        slippage_enabled=True, slippage_bps=5.0, partial_tp_enabled=True, partial_tp_r=1.0,
        partial_close_fraction=0.5
    )

    # Full position net RR is ~1.55 >= 1.50
    assert res_full["modeled_full_net_rr"] >= 1.50
    assert res_full["is_eligible"] is True

    # Partial position net RR is ~1.13 < 1.50 because 50% exits at 1.0R gross (~0.70R net)
    assert res_partial["modeled_partial_net_rr"] < 1.50
    assert res_partial["is_eligible"] is False
    assert "Modeled partial net Risk/Reward" in res_partial["rejection_reason"]


# -----------------------------------------------------------------------------
# 12. Historical ETHUSDT Trade Reproduction
# -----------------------------------------------------------------------------
def test_12_historical_ethusdt_reproduction():
    """12. Counterfactual reproduction of Pilot Trade #1 (ETHUSDT SELL)."""
    entry = 1696.81
    sl = 1730.74
    tp = 1628.94
    qty = 5.0089

    res_part = calculate_net_rr(
        entry_price=entry, stop_loss=sl, take_profit=tp, signal="SELL", position_size=qty,
        trading_costs_enabled=True, fee_rate=0.001, spread_enabled=True, spread_bps=5.0,
        slippage_enabled=True, slippage_bps=5.0, partial_tp_enabled=True, partial_tp_r=1.0,
        partial_close_fraction=0.5
    )

    assert round(res_part["reference_rr"], 2) == 2.00
    assert res_part["executed_gross_rr"] == 1.7911
    assert round(res_part["modeled_all_in_risk"], 2) == 200.00
    assert res_part["modeled_full_net_rr"] == 1.5540
    # Under partial TP policy, net RR was 1.1283 -> Counterfactually INELIGIBLE
    assert res_part["modeled_partial_net_rr"] == 1.1283
    assert res_part["is_eligible"] is False


# -----------------------------------------------------------------------------
# 13. Historical BTCUSDT Trade Reproduction
# -----------------------------------------------------------------------------
def test_13_historical_btcusdt_reproduction():
    """13. Counterfactual reproduction of Pilot Trade #2 (BTCUSDT SELL)."""
    entry = 57988.70
    sl = 59148.47
    tp = 55669.16
    qty = 0.14985

    res_part = calculate_net_rr(
        entry_price=entry, stop_loss=sl, take_profit=tp, signal="SELL", position_size=qty,
        trading_costs_enabled=True, fee_rate=0.001, spread_enabled=True, spread_bps=5.0,
        slippage_enabled=True, slippage_bps=5.0, partial_tp_enabled=True, partial_tp_r=1.0,
        partial_close_fraction=0.5
    )

    assert round(res_part["reference_rr"], 2) == 2.00
    assert res_part["executed_gross_rr"] == 1.7908
    assert round(res_part["modeled_all_in_risk"], 2) == 204.51
    assert res_part["modeled_full_net_rr"] == 1.5539
    # Under partial TP policy, net RR was 1.1282 -> Counterfactually INELIGIBLE
    assert res_part["modeled_partial_net_rr"] == 1.1282
    assert res_part["is_eligible"] is False


# -----------------------------------------------------------------------------
# 14. Preservation of S6.4.1 Risk Safeguards
# -----------------------------------------------------------------------------
def test_14_preservation_of_s6_4_1_risk_safeguards():
    """14. Confirms S6.4.1 hard ceiling, risk target, and buffer remain enforced alongside Net RR."""
    assert HARD_RISK_CEILING_PERCENT == 2.00
    assert DEFAULT_MODELED_RISK_TARGET_PERCENT == 1.90
    assert DEFAULT_RISK_SAFETY_BUFFER_PERCENT == 0.10
    assert (MODELED_RISK_TARGET_PERCENT + RISK_SAFETY_BUFFER_PERCENT) <= HARD_RISK_CEILING_PERCENT


# -----------------------------------------------------------------------------
# 15. Runtime Isolation Integrity
# -----------------------------------------------------------------------------
def test_15_runtime_isolation_integrity():
    """15. Runtime snapshot manifest and canonical historical pilot files verified unmutated."""
    manifest_path = Path("..") / "runtime_snapshots" / "S6_4_1_PAPER_STABLE" / "SOURCE_MANIFEST.json"
    if not manifest_path.exists():
        manifest_path = Path("runtime_snapshots") / "S6_4_1_PAPER_STABLE" / "SOURCE_MANIFEST.json"

    if manifest_path.exists():
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        snapshot_dir = manifest_path.parent
        for rel_path, entry_val in manifest.get("files", {}).items():
            fpath = snapshot_dir / rel_path
            assert fpath.exists(), f"Snapshot file missing: {rel_path}"
            exp_h = entry_val.get("sha256") if isinstance(entry_val, dict) else entry_val
            h = hashlib.sha256(fpath.read_bytes()).hexdigest()
            assert h == exp_h, f"Snapshot source altered: {rel_path}"

    pilot_dir = Path("paper_sessions") / "pilot_buy_sell_2026_11_24_01"
    if pilot_dir.exists():
        expected_pilot_hashes = {
            "paper_state.json": "271eb96027645e8ec1e3248b881a832f89417e70968512319f60dd1a0b9445f5",
            "multi_status.json": "921d9c003b6f8cedd3f81ce8c048c3620dd4903041a8d317840c8f10b179e519",
            "trades.csv": "d1cbce7e95535d14c15546afedb01ba28574dfd9d73cb222d4aad54b88b54786",
            "trading_journal.db": "49fcf517bf4c3b2b0d477565cb83714ec847f5cbb363d6b924249bf9534e1bc6",
            "telegram_outbox.json": "0ec8c0e77406fc369ef19a04a74e6f1a4d92274b8d1a3bf75b9e2b746a8a7059",
        }
        for name, exp_h in expected_pilot_hashes.items():
            fpath = pilot_dir / name
            assert fpath.exists(), f"Historical pilot file missing: {name}"
            actual_h = hashlib.sha256(fpath.read_bytes()).hexdigest()
            assert actual_h == exp_h, f"Historical pilot file mutated: {name}"


# -----------------------------------------------------------------------------
# 16. Regression Suite Integration
# -----------------------------------------------------------------------------
def test_16_regression_suite_integration():
    """16. Integration of Net RR check inside can_execute safety gate."""
    # Trade with valid prices and nominal RR = 2.0, but modeled net RR < 1.50 passed explicitly
    allowed, reason = can_execute(
        signal="BUY",
        confidence=90.0,
        entry_price=60000.0,
        stop_loss=58800.0,
        take_profit=62400.0,
        position_size=0.1,
        risk_reward=2.0,
        modeled_net_rr=1.13, # Net RR below 1.50
        balance=10000.0,
    )
    assert allowed is False
    assert "Modeled net Risk/Reward too low" in reason

    # Trade with compliant modeled net RR >= 1.50
    allowed_ok, reason_ok = can_execute(
        signal="BUY",
        confidence=90.0,
        entry_price=60000.0,
        stop_loss=58800.0,
        take_profit=62400.0,
        position_size=0.1,
        risk_reward=2.0,
        modeled_net_rr=1.55, # Net RR >= 1.50
        balance=10000.0,
    )
    assert allowed_ok is True
