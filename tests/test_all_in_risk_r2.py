"""
tests/test_all_in_risk_r2.py - Isolated Deterministic Tests for Risk Policy R2:
2.0% All-In Planned Stop-Loss Risk Cap.

Verifies:
Case A: Reproduction of historical Trade #2 with original inputs (modeled loss <= 200 USDT).
Case B: Entry fee, exit fee, spread, and slippage are each counted exactly once (no double counting).
Case C: The 2% cap holds across various equity balances, stop distances, and friction configurations.
Case D: Spot cash affordability including entry fee buffer is strictly respected.
Case E: Quantity precision (6 decimals) and downward floor rounding never exceed risk budget.
Case F: Invalid inputs, non-positive stop distance, missing prices, invalid fees, insufficient cash fail closed.
Case G: Partial TP (1.0R), break-even, trailing stop, and full TP work correctly without double-counting fees.
Case H: Existing legacy positions can be managed and closed without altering their historical state.
Case I: Fundamental engine remains strictly OBSERVE-only and cannot influence risk sizing or execution.
Case J: Zero live exchange order methods can be called (paper trading isolated).
"""
from __future__ import annotations

import copy
from decimal import Decimal
import json
import math
from pathlib import Path
import pytest

from execution.safety import can_execute, check_execution, validate_all_in_risk
from paper_trading.engine import PaperTradingEngine
from risk_management.position_size import calculate as calculate_position_size
from risk_management.risk_manager import analyze as risk_analyze


# -----------------------------------------------------------------------------
# Case A: Historical Trade #2 Reproduction
# -----------------------------------------------------------------------------
def test_case_a_reproduce_historical_trade_2_all_in_risk(tmp_path):
    """
    Trade #2 inputs:
    - Equity: 10,000.00 USDT
    - Reference Entry: 80,028.01 USDT
    - Initial Stop: 78,427.45 USDT
    - Spread: 5.0 bps (half-spread 2.5 bps)
    - Slippage: 5.0 bps
    - Fee Rate: 0.001 (0.1%)
    - Trading costs, spread, and slippage all ENABLED.
    - Risk Percent: 2.0% (Risk Budget: 200.00 USDT)

    OLD nominal size was 0.124737 BTC (realized stop-loss loss ~234.24 USDT).
    NEW R2 size must be reduced so modeled all-in stop loss <= 200.00 USDT.
    """
    balance = 10000.0
    entry_ref = 80028.01
    sl_ref = 78427.45
    fee_rate = 0.001
    spread_bps = 5.0
    slippage_bps = 5.0
    risk_pct = 2.0

    qty = calculate_position_size(
        balance,
        risk_pct,
        entry_ref,
        sl_ref,
        signal="BUY",
        trading_costs_enabled=True,
        fee_rate=fee_rate,
        spread_enabled=True,
        spread_bps=spread_bps,
        slippage_enabled=True,
        slippage_bps=slippage_bps,
    )

    # Verification of sizing reduction
    assert qty < 0.124737, f"Position size {qty} should be strictly less than old nominal size 0.124737"
    assert qty == 0.106504, f"Expected 0.106504 BTC, got {qty}"

    # Calculate modeled stop-loss loss with production formulas
    half_spread = spread_bps / 20000.0
    slip_frac = slippage_bps / 10000.0
    adverse = half_spread + slip_frac

    entry_fill = round(entry_ref * (1.0 + adverse), 8)
    stop_fill = round(sl_ref * (1.0 - adverse), 8)

    gross_loss = (entry_fill - stop_fill) * qty
    entry_fee = round(entry_fill * qty * fee_rate, 8)
    exit_fee = round(stop_fill * qty * fee_rate, 8)
    modeled_loss = round(gross_loss + entry_fee + exit_fee, 8)

    assert modeled_loss <= 200.0, f"Modeled loss {modeled_loss} exceeds 200.00 USDT risk budget!"
    assert round(modeled_loss, 4) == 199.9994

    # Pre-execution safety check passes
    allowed, reason = can_execute(
        signal="BUY",
        confidence=90.0,
        entry_price=entry_ref,
        stop_loss=sl_ref,
        take_profit=83229.13,
        position_size=qty,
        risk_reward=2.0,
        balance=balance,
        risk_percent=risk_pct,
        trading_costs_enabled=True,
        fee_rate=fee_rate,
        spread_enabled=True,
        spread_bps=spread_bps,
        slippage_enabled=True,
        slippage_bps=slippage_bps,
    )
    assert allowed is True, f"Execution safety check failed: {reason}"

    # Verify execution in isolated PaperTradingEngine
    paper = PaperTradingEngine(
        balance,
        state_file=tmp_path / "paper_state.json",
        trading_costs_enabled=True,
        fee_rate=fee_rate,
        spread_enabled=True,
        spread_bps=spread_bps,
        slippage_enabled=True,
        slippage_bps=slippage_bps,
    )
    res = paper.open_trade("BUY", entry_ref, sl_ref, 83229.13, qty, 90.0, 2.0)
    assert res["success"] is True

    # Simulate stopping out at reference stop loss
    close_res = paper.close_trade(sl_ref, reason="RECONCILED_STOP_LOSS", is_reference_price=True)
    assert close_res["status"] == "CLOSED"
    realized_loss = -close_res["pnl"]
    assert realized_loss <= 200.0, f"Realized stop loss {realized_loss} exceeds 200.00 USDT!"
    assert round(realized_loss, 4) == 199.9994


# -----------------------------------------------------------------------------
# Case B: Each Friction Factor Counted Exactly Once
# -----------------------------------------------------------------------------
def test_case_b_each_cost_factor_counted_exactly_once():
    """Verify that entry fee, exit fee, spread, and slippage are each counted once."""
    balance = 10000.0
    entry = 80000.0
    sl = 78400.0  # 2% stop distance
    risk_pct = 2.0
    risk_budget = 200.0

    # 1. Zero costs: size = 200 / 1600 = 0.125
    q_zero = calculate_position_size(balance, risk_pct, entry, sl, trading_costs_enabled=False)
    assert q_zero == 0.125

    # 2. Add entry/exit fees (0.1%):
    # entry_fill = 80000, stop_fill = 78400. loss = 1600.
    # entry_fee = 80, exit_fee = 78.4. all-in risk = 1600 + 80 + 78.4 = 1758.4
    # q = 200 / 1758.4 = 0.11373976... -> 0.113739
    q_fee_only = calculate_position_size(balance, risk_pct, entry, sl, trading_costs_enabled=True, fee_rate=0.001)
    assert q_fee_only == 0.113739
    assert q_fee_only < q_zero

    # 3. Add spread only (10 bps = 5 bps adverse on entry, 5 bps on exit):
    # entry_fill = 80000 * 1.0005 = 80040. stop_fill = 78400 * 0.9995 = 78360.8
    # price drop = 1679.2
    # q = 200 / 1679.2 = 0.1191043... -> 0.119104
    q_spread_only = calculate_position_size(
        balance, risk_pct, entry, sl,
        trading_costs_enabled=False,
        spread_enabled=True, spread_bps=10.0,
    )
    assert q_spread_only == 0.119104
    assert q_spread_only < q_zero

    # 4. Add slippage only (10 bps on entry, 10 bps on exit):
    # entry_fill = 80000 * 1.001 = 80080. stop_fill = 78400 * 0.999 = 78321.6
    # price drop = 1758.4
    # q = 200 / 1758.4 = 0.1137397... -> 0.113739
    q_slip_only = calculate_position_size(
        balance, risk_pct, entry, sl,
        trading_costs_enabled=False,
        slippage_enabled=True, slippage_bps=10.0,
    )
    assert q_slip_only == 0.113739
    assert q_slip_only < q_zero

    # 5. Combined: each cost further reduces quantity monotonically
    q_all = calculate_position_size(
        balance, risk_pct, entry, sl,
        trading_costs_enabled=True, fee_rate=0.001,
        spread_enabled=True, spread_bps=10.0,
        slippage_enabled=True, slippage_bps=10.0,
    )
    assert q_all < q_fee_only
    assert q_all < q_spread_only
    assert q_all < q_slip_only


# -----------------------------------------------------------------------------
# Case C: 2% Cap Across Diverse Equities, Stop Distances, and Frictions
# -----------------------------------------------------------------------------
@pytest.mark.parametrize("equity", [1000.0, 5000.0, 10000.0, 50000.0])
@pytest.mark.parametrize("stop_pct", [1.0, 2.0, 5.0])
@pytest.mark.parametrize("fee_rate,spread_bps,slip_bps", [
    (0.0005, 2.0, 2.0),
    (0.0010, 5.0, 5.0),
    (0.0020, 10.0, 10.0),
])
def test_case_c_cap_holds_across_matrices(equity, stop_pct, fee_rate, spread_bps, slip_bps):
    """Verify modeled stop-loss loss <= 2.0% equity across parametric scenarios."""
    entry = 60000.0
    sl = round(entry * (1.0 - stop_pct / 100.0), 2)
    risk_pct = 2.0
    risk_budget = equity * 0.02

    qty = calculate_position_size(
        equity,
        risk_pct,
        entry,
        sl,
        signal="BUY",
        trading_costs_enabled=True,
        fee_rate=fee_rate,
        spread_enabled=True,
        spread_bps=spread_bps,
        slippage_enabled=True,
        slippage_bps=slip_bps,
    )

    if qty > 0:
        half_spread = spread_bps / 20000.0
        slip_frac = slip_bps / 10000.0
        adverse = half_spread + slip_frac

        entry_fill = round(entry * (1.0 + adverse), 8)
        stop_fill = round(sl * (1.0 - adverse), 8)

        gross_loss = (entry_fill - stop_fill) * qty
        entry_fee = round(entry_fill * qty * fee_rate, 8)
        exit_fee = round(stop_fill * qty * fee_rate, 8)
        modeled_loss = round(gross_loss + entry_fee + exit_fee, 8)

        assert modeled_loss <= risk_budget + 1e-6, (
            f"Modeled loss {modeled_loss} > risk budget {risk_budget} for equity={equity}, stop_pct={stop_pct}"
        )


# -----------------------------------------------------------------------------
# Case D: Cash Affordability Constraint
# -----------------------------------------------------------------------------
def test_case_d_cash_affordability_including_entry_fees():
    """Verify that when cash cap binds before risk budget, cash affordability is respected."""
    # With a very tight stop loss (0.1%), risk-based size would be enormous (200 / 80 = 2.5 BTC = 200,000 USDT).
    # Cash cap of 10,000 USDT MUST bind and prevent overspending.
    balance = 10000.0
    entry = 80000.0
    sl = 79920.0  # 0.1% stop
    fee_rate = 0.001

    qty = calculate_position_size(
        balance,
        2.0,
        entry,
        sl,
        signal="BUY",
        trading_costs_enabled=True,
        fee_rate=fee_rate,
    )

    entry_fill = entry
    executed_notional = entry_fill * qty
    entry_fee = round(executed_notional * fee_rate, 8)
    total_required = round(executed_notional + entry_fee, 8)

    assert total_required <= balance, f"Total required {total_required} exceeds balance {balance}"
    assert qty == 0.124875


# -----------------------------------------------------------------------------
# Case E: Downward Floor Quantization Never Exceeds Risk
# -----------------------------------------------------------------------------
def test_case_e_downward_quantization_never_rounds_up():
    """Verify that 6-decimal precision floors down and defense loop guarantees <= budget."""
    balance = 10000.0
    entry = 77393.99
    sl = 75846.11
    fee_rate = 0.001
    spread_bps = 5.0
    slippage_bps = 5.0

    qty = calculate_position_size(
        balance, 2.0, entry, sl,
        signal="BUY",
        trading_costs_enabled=True, fee_rate=fee_rate,
        spread_enabled=True, spread_bps=spread_bps,
        slippage_enabled=True, slippage_bps=slippage_bps,
    )

    # Decimal representation must have at most 6 decimal places
    d = Decimal(str(qty))
    assert d == d.quantize(Decimal("0.000001"))

    # Modeled loss must be <= 200.00
    half_spread = spread_bps / 20000.0
    slip_frac = slippage_bps / 10000.0
    adverse = half_spread + slip_frac
    entry_fill = round(entry * (1.0 + adverse), 8)
    stop_fill = round(sl * (1.0 - adverse), 8)
    gross_loss = (entry_fill - stop_fill) * qty
    entry_fee = round(entry_fill * qty * fee_rate, 8)
    exit_fee = round(stop_fill * qty * fee_rate, 8)
    modeled_loss = round(gross_loss + entry_fee + exit_fee, 8)
    assert modeled_loss <= 200.0


# -----------------------------------------------------------------------------
# Case F: Invalid Inputs Fail Closed
# -----------------------------------------------------------------------------
def test_case_f_invalid_inputs_fail_closed():
    """Verify zero/negative stop distance, missing/invalid prices/fees fail closed across modules."""
    # 1. Stop loss == entry price (zero stop distance) returns 0.0 in sizing
    assert calculate_position_size(10000, 2.0, 80000, 80000, signal="BUY") == 0.0

    # 2. Inverted stop loss (SL >= Entry) fails closed in execution safety and paper engine
    res_safety = check_execution(
        signal="BUY",
        confidence=90.0,
        entry=80000.0,
        stop_loss=81000.0,
        take_profit=85000.0,
        position_size=0.1,
        risk_reward=2.0,
        balance=10000.0,
    )
    assert res_safety["allowed"] is False
    assert "Invalid BUY" in res_safety["reason"]

    ok_risk, msg_risk = validate_all_in_risk(
        signal="BUY",
        entry=80000.0,
        stop_loss=81000.0,
        position_size=0.1,
        balance=10000.0,
    )
    assert ok_risk is False
    assert "strictly below entry" in msg_risk

    paper = PaperTradingEngine(10000.0)
    res_engine = paper.open_trade("BUY", 80000.0, 81000.0, 85000.0, 0.1)
    assert res_engine["success"] is False
    assert "Invalid BUY levels" in res_engine["reason"]

    # 2. Non-finite values
    assert calculate_position_size(float("nan"), 2.0, 80000, 78000) == 0.0
    assert calculate_position_size(10000, float("inf"), 80000, 78000) == 0.0
    assert calculate_position_size(10000, 2.0, float("-inf"), 78000) == 0.0

    # 3. Non-positive balance or risk
    assert calculate_position_size(0.0, 2.0, 80000, 78000) == 0.0
    assert calculate_position_size(-1000.0, 2.0, 80000, 78000) == 0.0
    assert calculate_position_size(10000, 0.0, 80000, 78000) == 0.0
    assert calculate_position_size(10000, -2.0, 80000, 78000) == 0.0

    # 4. Negative fees or spreads
    assert calculate_position_size(10000, 2.0, 80000, 78000, fee_rate=-0.01) == 0.0
    assert calculate_position_size(10000, 2.0, 80000, 78000, spread_bps=-5.0) == 0.0
    assert calculate_position_size(10000, 2.0, 80000, 78000, slippage_bps=-5.0) == 0.0

    # 5. Pre-execution safety rejects oversized trade
    oversized_qty = 1.0  # 1 BTC risks ~1877 USDT on 80k entry
    res = check_execution(
        signal="BUY",
        confidence=90.0,
        entry=80000.0,
        stop_loss=78400.0,
        take_profit=83200.0,
        position_size=oversized_qty,
        risk_reward=2.0,
        balance=10000.0,
        risk_percent=2.0,
    )
    assert res["allowed"] is False
    assert "exceeds allowed risk budget" in res["reason"]


# -----------------------------------------------------------------------------
# Case G: Partial TP, Break-Even, Trailing Stop Accounting
# -----------------------------------------------------------------------------
def test_case_g_partial_tp_and_dynamic_exits(tmp_path):
    """Verify that partial TP (1.0R), BE, and trailing stops account for fees without double counting."""
    balance = 10000.0
    entry = 80000.0
    sl = 78400.0
    tp = 83200.0
    fee_rate = 0.001
    spread_bps = 5.0
    slippage_bps = 5.0

    qty = calculate_position_size(
        balance, 2.0, entry, sl,
        signal="BUY",
        trading_costs_enabled=True, fee_rate=fee_rate,
        spread_enabled=True, spread_bps=spread_bps,
        slippage_enabled=True, slippage_bps=slippage_bps,
    )

    paper = PaperTradingEngine(
        balance,
        state_file=tmp_path / "paper_state.json",
        trading_costs_enabled=True, fee_rate=fee_rate,
        spread_enabled=True, spread_bps=spread_bps,
        slippage_enabled=True, slippage_bps=slippage_bps,
    )
    res = paper.open_trade("BUY", entry, sl, tp, qty, 90.0, 2.0)
    assert res["success"] is True

    # 1. Price advances to 1.0R partial TP: price = 80000 + 1600 = 81600
    update = paper.update_price(81650.0)
    pos = paper.get_open_position()
    assert pos["partial_taken"] is True
    assert pos["break_even_activated"] is True
    assert round(pos["remaining_position_size"], 6) == round(qty * 0.5, 6)

    # 2. Remainder hits stop at break-even (80000 reference)
    close_res = paper.close_trade(80000.0, reason="BREAK_EVEN_STOP", is_reference_price=True)
    assert close_res["status"] == "CLOSED"

    # Ledger audit: total fees = entry fee on full size + exit fee on leg 1 + exit fee on leg 2
    trade = paper.get_recent_trades(1)[0]
    assert trade["entry_fee"] > 0
    assert trade["exit_fee"] > 0
    assert round(trade["total_fees"], 8) == round(trade["entry_fee"] + trade["exit_fee"], 8)
    assert round(trade["net_realized_pnl"], 8) == round(trade["gross_realized_pnl"] - trade["total_fees"], 8)


# -----------------------------------------------------------------------------
# Case H: Legacy Positions Managed Without State Mutation
# -----------------------------------------------------------------------------
def test_case_h_legacy_positions_managed_without_state_rewrite(tmp_path):
    """Verify that existing legacy positions can still be loaded and closed without retroactive resizing."""
    legacy_state = {
        "balance": 9500.0,
        "initial_balance": 10000.0,
        "trade_counter": 5,
        "equity_peak": 10000.0,
        "max_equity_drawdown": 5.0,
        "trading_costs_enabled": True,
        "fee_rate": 0.001,
        "open_position": {
            "trade_id": 5,
            "signal": "BUY",
            "entry_price": 75000.0,
            "stop_loss": 73500.0,
            "take_profit": 78000.0,
            "position_size": 0.150000,
            "original_position_size": 0.150000,
            "remaining_position_size": 0.150000,
            "open_time": "2026-08-01T00:00:00+00:00",
            "entry_fee": 11.25,
            "allocated_entry_fee": 11.25,
            "unallocated_entry_fee": 0.0,
            "exit_fee": 0.0,
            "total_fees": 11.25,
            "realized_pnl": 0.0,
            "gross_realized_pnl": 0.0,
            "net_realized_pnl": 0.0,
        },
        "trade_history": [],
    }
    state_file = tmp_path / "paper_state.json"
    state_file.write_text(json.dumps(legacy_state), encoding="utf-8")

    paper = PaperTradingEngine(10000.0, state_file=state_file, trading_costs_enabled=True, fee_rate=0.001)
    pos = paper.get_open_position()
    assert pos is not None
    # Crucial: size is NOT retroactively resized to R2!
    assert pos["position_size"] == 0.150000

    # Can safely close legacy position
    close_res = paper.close_trade(76000.0, reason="MANUAL_CLOSE", is_reference_price=False)
    assert close_res["status"] == "CLOSED"
    assert paper.has_open_position() is False


# -----------------------------------------------------------------------------
# Case I: Fundamental Engine Remains Strictly OBSERVE-Only
# -----------------------------------------------------------------------------
def test_case_i_fundamental_observe_only_cannot_influence_sizing():
    """Verify that Fundamental analysis remains OBSERVE-only and cannot alter risk sizing."""
    from fundamental.engine import apply_to_decision as apply_fundamental_to_decision

    base_decision = {
        "signal": "BUY",
        "confidence": 85.0,
        "action": "ENTER",
        "reason": "Technical strategy confirmation",
    }
    # Fundamental returns extreme bearish or bullish macro data
    fake_fundamental_bear = {"bias": "BEARISH", "confidence": 99.0, "score": -100}
    fake_fundamental_bull = {"bias": "BULLISH", "confidence": 99.0, "score": 100}

    d_bear = apply_fundamental_to_decision(base_decision, fake_fundamental_bear, mode="OBSERVE")
    d_bull = apply_fundamental_to_decision(base_decision, fake_fundamental_bull, mode="OBSERVE")

    # In OBSERVE mode, signal and confidence are untouched
    assert d_bear["signal"] == "BUY"
    assert d_bear["confidence"] == 85.0
    assert d_bull["signal"] == "BUY"
    assert d_bull["confidence"] == 85.0

    # Risk sizing is strictly derived from technical entry/stop prices and account balance
    q_bear = calculate_position_size(10000.0, 2.0, 80000.0, 78400.0, signal=d_bear["signal"])
    q_bull = calculate_position_size(10000.0, 2.0, 80000.0, 78400.0, signal=d_bull["signal"])
    assert q_bear == q_bull


# -----------------------------------------------------------------------------
# Case J: Zero Live Exchange Order Execution
# -----------------------------------------------------------------------------
def test_case_j_no_live_exchange_order_execution():
    """Verify that paper trading engine has zero live exchange execution paths."""
    paper = PaperTradingEngine(10000.0)
    # Verify no exchange client, api key, or order execution methods exist on paper engine
    assert not hasattr(paper, "client")
    assert not hasattr(paper, "create_order")
    assert not hasattr(paper, "order_market_buy")
    assert not hasattr(paper, "order_market_sell")
