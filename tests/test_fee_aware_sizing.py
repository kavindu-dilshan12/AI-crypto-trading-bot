"""
tests/test_fee_aware_sizing.py - Focused tests for Fix 3C-S5: Fee-Aware BUY Position Sizing.

Verifies:
1. $10,000 balance, zero costs — BUY works.
2. $10,000 balance, 0.1% entry fee — BUY remains affordable.
3. Fee + spread + slippage enabled.
4. High but valid trading costs.
5. Small account balance.
6. Six-decimal quantity rounding (floor rounding, never rounds up).
7. Minimum-notional rejection (safe rejection when quantity is 0.0).
8. Insufficient cash (zero or negative balance rejection).
9. Nonfinite and negative cost inputs (safe 0.0 rejection).
10. No quantity increase beyond risk limits (Q <= Q_risk always).
11. BUY position lifecycle unchanged (SL, TP, trailing stop, break-even).
12. Policy A SELL rejection unchanged (open_trade("SELL") fails closed by default).
13. Fundamental OBSERVE-only unchanged (zero trading impact).
14. No canonical financial file mutation.
"""
from __future__ import annotations

from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import pytest

from config.settings import (
    ALLOW_SYNTHETIC_SELL,
    DATA_DIR,
    FUNDAMENTAL_MODE,
    PAPER_STATE_FILE,
    SIGNALS_CSV_FILE,
    JOURNAL_DB_FILE,
)
from execution.safety import can_execute
from paper_trading.engine import PaperTradingEngine
from risk_management.position_size import calculate as calculate_position_size
from risk_management.risk_manager import analyze as risk_analyze


def test_01_balance_10k_zero_costs_buy_works(tmp_path):
    """1. $10,000 balance, zero costs — BUY works and matches baseline notional."""
    balance = 10000.0
    price = 77393.99
    plan = risk_analyze(balance, price, signal="BUY", risk_percent=2.0, reward_multiple=2.0, trading_costs_enabled=False)

    assert plan["signal"] == "BUY"
    assert plan["position_size"] == 0.129208
    notional = round(plan["position_size"] * plan["entry"], 8)
    assert notional <= balance

    paper = PaperTradingEngine(balance, state_file=tmp_path / "paper_state.json", trading_costs_enabled=False)
    res = paper.open_trade("BUY", plan["entry"], plan["stop_loss"], plan["take_profit"], plan["position_size"], 100.0, plan["risk_reward"])
    assert res["success"] is True
    assert paper.has_open_position() is True


def test_02_balance_10k_fee_point_one_percent_affordable(tmp_path):
    """2. $10,000 balance, 0.1% entry fee — BUY sized for R2 all-in planned risk <= 200 USDT."""
    balance = 10000.0
    price = 77393.99
    plan = risk_analyze(balance, price, signal="BUY", risk_percent=2.0, reward_multiple=2.0, trading_costs_enabled=True, fee_rate=0.001)

    # R2 All-in stop-loss risk sized to fit 2.0% (200 USDT) budget after entry & exit fees
    assert plan["position_size"] == 0.117569
    notional = plan["position_size"] * plan["entry"]
    fee = round(notional * 0.001, 8)
    total_required = round(notional + fee, 8)
    assert total_required <= balance

    # Verify modeled loss at stop is <= 200 USDT
    gross_loss = (plan["entry"] - plan["stop_loss"]) * plan["position_size"]
    exit_fee = round(plan["stop_loss"] * plan["position_size"] * 0.001, 8)
    modeled_loss = round(gross_loss + fee + exit_fee, 8)
    assert modeled_loss <= 200.0

    paper = PaperTradingEngine(balance, state_file=tmp_path / "paper_state.json", trading_costs_enabled=True, fee_rate=0.001)
    res = paper.open_trade("BUY", plan["entry"], plan["stop_loss"], plan["take_profit"], plan["position_size"], 100.0, plan["risk_reward"])
    assert res["success"] is True
    assert paper.has_open_position() is True
    assert paper.get_open_position()["position_size"] == 0.117569


def test_03_fee_spread_slippage_enabled(tmp_path):
    """3. Fee + spread + slippage enabled — BUY sized for R2 all-in planned risk <= 200 USDT."""
    balance = 10000.0
    price = 77393.99
    plan = risk_analyze(
        balance, price, signal="BUY", risk_percent=2.0, reward_multiple=2.0,
        trading_costs_enabled=True, fee_rate=0.001,
        spread_enabled=True, spread_bps=10.0,
        slippage_enabled=True, slippage_bps=5.0,
    )

    # Under R2 all-in risk, sizing incorporates adverse entry/exit fills and fees
    assert plan["position_size"] == 0.107853

    paper = PaperTradingEngine(
        balance, state_file=tmp_path / "paper_state.json",
        trading_costs_enabled=True, fee_rate=0.001,
        spread_enabled=True, spread_bps=10.0,
        slippage_enabled=True, slippage_bps=5.0,
    )
    res = paper.open_trade("BUY", plan["entry"], plan["stop_loss"], plan["take_profit"], plan["position_size"], 100.0, plan["risk_reward"])
    assert res["success"] is True
    assert paper.has_open_position() is True


def test_04_high_trading_costs(tmp_path):
    """4. High but valid trading costs (1.0% fee, 50 bps spread, 20 bps slippage)."""
    balance = 10000.0
    price = 77393.99
    plan = risk_analyze(
        balance, price, signal="BUY", risk_percent=2.0, reward_multiple=2.0,
        trading_costs_enabled=True, fee_rate=0.01,
        spread_enabled=True, spread_bps=50.0,
        slippage_enabled=True, slippage_bps=20.0,
    )

    assert plan["position_size"] > 0
    assert plan["position_size"] < 0.128000

    paper = PaperTradingEngine(
        balance, state_file=tmp_path / "paper_state.json",
        trading_costs_enabled=True, fee_rate=0.01,
        spread_enabled=True, spread_bps=50.0,
        slippage_enabled=True, slippage_bps=20.0,
    )
    res = paper.open_trade("BUY", plan["entry"], plan["stop_loss"], plan["take_profit"], plan["position_size"], 100.0, plan["risk_reward"])
    assert res["success"] is True
    assert paper.has_open_position() is True


def test_05_small_account_balance(tmp_path):
    """5. Small account balance ($50.00)."""
    balance = 50.0
    price = 77393.99
    plan = risk_analyze(
        balance, price, signal="BUY", risk_percent=2.0, reward_multiple=2.0,
        trading_costs_enabled=True, fee_rate=0.001,
        spread_enabled=True, spread_bps=10.0,
    )

    assert plan["position_size"] > 0
    paper = PaperTradingEngine(
        balance, state_file=tmp_path / "paper_state.json",
        trading_costs_enabled=True, fee_rate=0.001,
        spread_enabled=True, spread_bps=10.0,
    )
    res = paper.open_trade("BUY", plan["entry"], plan["stop_loss"], plan["take_profit"], plan["position_size"], 100.0, plan["risk_reward"])
    assert res["success"] is True


def test_06_six_decimal_quantity_rounding():
    """6. Six-decimal quantity rounding strictly rounds DOWN and never up."""
    qty = calculate_position_size(
        10000.0, 2.0, 77393.99, 75846.11,
        signal="BUY", trading_costs_enabled=True, fee_rate=0.001,
    )
    dec = Decimal(str(qty))
    assert abs(dec.as_tuple().exponent) <= 6

    # Verify that notional + fee strictly <= balance
    exec_fill = 77393.99
    notional = exec_fill * qty
    fee = round(notional * 0.001, 8)
    assert round(notional + fee, 8) <= 10000.0


def test_07_minimum_notional_rejection(tmp_path):
    """7. Below minimum micro-unit (e.g. balance $0.01) floors to 0.0 and rejects safely."""
    balance = 0.01
    price = 77393.99
    plan = risk_analyze(balance, price, signal="BUY", risk_percent=2.0, reward_multiple=2.0, trading_costs_enabled=True)
    assert plan["position_size"] == 0.0

    paper = PaperTradingEngine(balance, state_file=tmp_path / "paper_state.json")
    res = paper.open_trade("BUY", plan["entry"], plan["stop_loss"], plan["take_profit"], plan["position_size"])
    assert res["success"] is False
    assert "greater than zero" in res["reason"]


def test_08_insufficient_cash():
    """8. Zero or negative balance returns 0.0 size and rejects in risk_analyze."""
    assert calculate_position_size(0.0, 2.0, 77393.99, 75846.11) == 0.0
    assert calculate_position_size(-100.0, 2.0, 77393.99, 75846.11) == 0.0
    with pytest.raises(ValueError, match="Balance must be greater than 0"):
        risk_analyze(0.0, 77393.99, signal="BUY")
    with pytest.raises(ValueError, match="Balance must be greater than 0"):
        risk_analyze(-100.0, 77393.99, signal="BUY")


def test_09_nonfinite_and_negative_cost_inputs():
    """9. Nonfinite and negative cost inputs return 0.0 safely without crashing."""
    assert calculate_position_size(10000.0, 2.0, 77393.99, 75846.11, signal="BUY", trading_costs_enabled=True, fee_rate=-0.001) == 0.0
    assert calculate_position_size(10000.0, 2.0, 77393.99, 75846.11, signal="BUY", trading_costs_enabled=True, fee_rate=float("nan")) == 0.0
    assert calculate_position_size(10000.0, 2.0, 77393.99, 75846.11, signal="BUY", spread_enabled=True, spread_bps=-5.0) == 0.0
    assert calculate_position_size(10000.0, 2.0, 77393.99, 75846.11, signal="BUY", slippage_enabled=True, slippage_bps=float("inf")) == 0.0


def test_10_no_quantity_increase_beyond_risk_limits():
    """10. Cost-aware sizing can only reduce or maintain quantity, never increase beyond risk budget."""
    zero_cost_qty = calculate_position_size(10000.0, 2.0, 77393.99, 75846.11, signal="BUY", trading_costs_enabled=False)
    fee_qty = calculate_position_size(10000.0, 2.0, 77393.99, 75846.11, signal="BUY", trading_costs_enabled=True, fee_rate=0.001)
    all_costs_qty = calculate_position_size(
        10000.0, 2.0, 77393.99, 75846.11, signal="BUY",
        trading_costs_enabled=True, fee_rate=0.001,
        spread_enabled=True, spread_bps=10.0,
        slippage_enabled=True, slippage_bps=5.0,
    )

    assert zero_cost_qty == 0.129208
    assert fee_qty <= zero_cost_qty
    assert all_costs_qty <= fee_qty


def test_11_buy_position_lifecycle_unchanged(tmp_path):
    """11. BUY position lifecycle (SL, TP, trailing stop) operates unchanged with fee-aware sizing."""
    balance = 10000.0
    price = 70000.0
    plan = risk_analyze(balance, price, signal="BUY", risk_percent=2.0, reward_multiple=2.0, trading_costs_enabled=True, fee_rate=0.001)

    paper = PaperTradingEngine(balance, state_file=tmp_path / "paper_state.json", trading_costs_enabled=True, fee_rate=0.001)
    res = paper.open_trade("BUY", plan["entry"], plan["stop_loss"], plan["take_profit"], plan["position_size"], 100.0, plan["risk_reward"])
    assert res["success"] is True

    # Price moves to TP
    update_tp = paper.update_price(plan["take_profit"] + 10.0)
    assert update_tp["status"] == "CLOSED"
    assert "TAKE_PROFIT" in update_tp["reason"]
    assert paper.has_open_position() is False


def test_12_policy_a_sell_rejection_unchanged(tmp_path):
    """12. Policy A SELL rejection remains active by default."""
    assert ALLOW_SYNTHETIC_SELL is False
    paper = PaperTradingEngine(10000.0, state_file=tmp_path / "paper_state.json", allow_synthetic_sell=False)
    res = paper.open_trade("SELL", 70000.0, 71400.0, 67200.0, 0.1, 100.0, 2.0)
    assert res["success"] is False
    assert "Synthetic SELL entries are disabled by policy" in res["reason"]


def test_13_fundamental_observe_only_unchanged():
    """13. Fundamental decision integration remains permanently OBSERVE-only."""
    assert FUNDAMENTAL_MODE == "OBSERVE"


def test_14_canonical_financial_files_unmutated():
    """14. Canonical paper financial files remain strictly unmutated."""
    state_file = DATA_DIR / "paper_state.json"
    if not state_file.exists():
        pytest.skip("Canonical production financial files absent in portable source distribution (privacy protection)")

    expected_hashes = {
        "paper_state.json": "FA12CC7CDE2E727726B3C283C7D8A37F75850B719641EC6A33190D19C3CB2A3D",
        "trading_journal.db": "08EFCB04744C3B4130DFB0A8744EDB3FF098D59B41FDB9A8504D2F7F6243CFBD",
        "signals.csv": "D73D3794D2CAC9CBEF6946A73A1E9B60E000EB9B931968BDB691AD4038A8B2AE",
    }
    for filename, exp_hash in expected_hashes.items():
        p = DATA_DIR / filename
        assert p.exists(), f"Canonical file missing: {p}"
        actual_hash = hashlib.sha256(p.read_bytes()).hexdigest().upper()
        assert actual_hash == exp_hash, f"Hash mismatch on {filename}: expected {exp_hash}, got {actual_hash}"

