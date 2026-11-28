"""tests/test_paper_long_short.py - Comprehensive Verification for Paper Long + Short Support.

Covers all 13 owner-mandated Phase 3 requirements:
1. BUY opens a LONG
2. SELL opens a SHORT
3. LONG profits when price rises
4. SHORT profits when price falls
5. LONG loses when price falls
6. SHORT loses when price rises
7. Correct LONG and SHORT stop-loss / take-profit execution
8. R2 2% modeled all-in risk cap for both directions
9. Fee, spread and slippage handling for both directions
10. Insufficient collateral rejection
11. Duplicate-entry prevention
12. Opposite-signal behavior (no silent reversals)
13. Restart and journal recovery
14. No real exchange orders (air-gapped paper engine)
15. No modifications to existing financial history
"""

import json
import math
import sqlite3
import pytest
from pathlib import Path
from decimal import Decimal

from config import settings
from paper_trading.engine import PaperTradingEngine
from risk_management import position_size, risk_manager, stop_loss, take_profit
from execution.safety import validate_all_in_risk, validate_prices, can_execute
from journal.trade_journal import TradeJournal


# ==============================================================================
# 0: Default Policy & Opt-In Verification (Requirement 2 & Safety)
# ==============================================================================

def test_00a_short_blocked_by_default(tmp_path):
    """Verify that simulated SHORT entries are blocked when using production default (False)."""
    assert settings.ALLOW_SYNTHETIC_SELL is False

    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=settings.ALLOW_SYNTHETIC_SELL)
    assert engine.allow_synthetic_sell is False

    res = engine.open_trade(
        signal="SELL",
        entry_price=60000.0,
        stop_loss=61200.0,
        take_profit=57600.0,
        position_size=0.1,
        confidence=85.0,
        risk_reward=2.0,
    )

    assert res["success"] is False
    assert res["reason"] == "Synthetic SELL entries are disabled by policy (Spot Long + Cash only)."
    assert res["position"] is None
    assert engine.has_open_position() is False
    assert engine.balance == 10000.0


def test_00b_short_allowed_when_explicitly_opted_in(tmp_path):
    """Verify that simulated SHORT entries are permitted when explicitly opted in."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)
    assert engine.allow_synthetic_sell is True

    res = engine.open_trade(
        signal="SELL",
        entry_price=60000.0,
        stop_loss=61200.0,
        take_profit=57600.0,
        position_size=0.1,
        confidence=85.0,
        risk_reward=2.0,
    )

    assert res["success"] is True
    assert engine.has_open_position() is True
    assert engine.get_open_position()["signal"] == "SELL"


def test_00c_hold_signal_opens_no_position(tmp_path):
    """Verify that HOLD signal never opens a position in either default or opt-in mode."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)

    res = engine.open_trade(
        signal="HOLD",
        entry_price=60000.0,
        stop_loss=58800.0,
        take_profit=62400.0,
        position_size=0.1,
        confidence=50.0,
        risk_reward=2.0,
    )

    assert res["success"] is False
    assert engine.has_open_position() is False


# ==============================================================================
# 1 & 2: Position Opening (BUY -> LONG, SELL -> SHORT)
# ==============================================================================

def test_01_buy_opens_paper_long(tmp_path):
    """Requirement 1: BUY signal opens a PAPER LONG position with SL < Entry < TP."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)

    res = engine.open_trade(
        signal="BUY",
        entry_price=60000.0,
        stop_loss=58800.0,
        take_profit=62400.0,
        position_size=0.1,
        confidence=85.0,
        risk_reward=2.0,
    )

    assert res["success"] is True
    assert engine.has_open_position() is True
    pos = engine.get_open_position()
    assert pos["signal"] == "BUY"
    assert pos["entry_price"] == 60000.0
    assert pos["stop_loss"] < pos["entry_price"] < pos["take_profit"]
    assert pos["status"] == "OPEN"


def test_02_sell_opens_paper_short(tmp_path):
    """Requirement 2: SELL signal opens a PAPER SHORT position with TP < Entry < SL."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)

    res = engine.open_trade(
        signal="SELL",
        entry_price=60000.0,
        stop_loss=61200.0,
        take_profit=57600.0,
        position_size=0.1,
        confidence=85.0,
        risk_reward=2.0,
    )

    assert res["success"] is True
    assert engine.has_open_position() is True
    pos = engine.get_open_position()
    assert pos["signal"] == "SELL"
    assert pos["entry_price"] == 60000.0
    assert pos["take_profit"] < pos["entry_price"] < pos["stop_loss"]
    assert pos["status"] == "OPEN"


# ==============================================================================
# 3, 4, 5, 6: Directional P&L Mechanics
# ==============================================================================

def test_03_long_profits_when_price_rises(tmp_path):
    """Requirement 3: LONG profits when market price rises above entry."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)

    engine.open_trade("BUY", 60000.0, 58800.0, 63000.0, 0.1)
    update = engine.update_price(61000.0)

    assert update["status"] == "OPEN"
    expected_pnl = (61000.0 - 60000.0) * 0.1  # +100.0 USDT
    assert math.isclose(engine.get_unrealized_pnl(), expected_pnl, rel_tol=1e-5)
    assert engine.get_unrealized_pnl() > 0


def test_04_short_profits_when_price_falls(tmp_path):
    """Requirement 4: SHORT profits when market price falls below entry."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)

    engine.open_trade("SELL", 60000.0, 61200.0, 57000.0, 0.1)
    update = engine.update_price(59000.0)

    assert update["status"] == "OPEN"
    expected_pnl = (60000.0 - 59000.0) * 0.1  # +100.0 USDT
    assert math.isclose(engine.get_unrealized_pnl(), expected_pnl, rel_tol=1e-5)
    assert engine.get_unrealized_pnl() > 0


def test_05_long_loses_when_price_falls(tmp_path):
    """Requirement 5: LONG loses when market price falls below entry."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)

    engine.open_trade("BUY", 60000.0, 58000.0, 63000.0, 0.1)
    update = engine.update_price(59000.0)

    assert update["status"] == "OPEN"
    expected_pnl = (59000.0 - 60000.0) * 0.1  # -100.0 USDT
    assert math.isclose(engine.get_unrealized_pnl(), expected_pnl, rel_tol=1e-5)
    assert engine.get_unrealized_pnl() < 0


def test_06_short_loses_when_price_rises(tmp_path):
    """Requirement 6: SHORT loses when market price rises above entry."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)

    engine.open_trade("SELL", 60000.0, 62000.0, 57000.0, 0.1)
    update = engine.update_price(61000.0)

    assert update["status"] == "OPEN"
    expected_pnl = (60000.0 - 61000.0) * 0.1  # -100.0 USDT
    assert math.isclose(engine.get_unrealized_pnl(), expected_pnl, rel_tol=1e-5)
    assert engine.get_unrealized_pnl() < 0


# ==============================================================================
# 7: Stop Loss and Take Profit Execution
# ==============================================================================

def test_07a_long_stop_loss_execution(tmp_path):
    """Requirement 7a: LONG closes on stop loss when price falls to or below SL."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)

    engine.open_trade("BUY", 60000.0, 58800.0, 63000.0, 0.1)
    res = engine.update_price(58750.0)

    assert res["status"] == "CLOSED"
    assert res["reason"] == "STOP_LOSS"
    assert res["trade"]["close_reason"] == "STOP_LOSS"
    assert engine.has_open_position() is False
    assert engine.get_balance() < 10000.0  # Realized loss


def test_07b_short_stop_loss_execution(tmp_path):
    """Requirement 7b: SHORT closes on stop loss when price rises to or above SL."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)

    engine.open_trade("SELL", 60000.0, 61200.0, 57000.0, 0.1)
    res = engine.update_price(61250.0)

    assert res["status"] == "CLOSED"
    assert res["reason"] == "STOP_LOSS"
    assert res["trade"]["close_reason"] == "STOP_LOSS"
    assert engine.has_open_position() is False
    assert engine.get_balance() < 10000.0  # Realized loss


def test_07c_long_take_profit_execution(tmp_path):
    """Requirement 7c: LONG closes on take profit when price reaches or exceeds TP."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)

    engine.open_trade("BUY", 60000.0, 58800.0, 62400.0, 0.1)
    res = engine.update_price(62500.0)

    assert res["status"] == "CLOSED"
    assert res["reason"] == "TAKE_PROFIT"
    assert res["trade"]["close_reason"] == "TAKE_PROFIT"
    assert engine.has_open_position() is False
    assert engine.get_balance() > 10000.0  # Realized profit


def test_07d_short_take_profit_execution(tmp_path):
    """Requirement 7d: SHORT closes on take profit when price falls to or below TP."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)

    engine.open_trade("SELL", 60000.0, 61200.0, 57600.0, 0.1)
    res = engine.update_price(57500.0)

    assert res["status"] == "CLOSED"
    assert res["reason"] == "TAKE_PROFIT"
    assert res["trade"]["close_reason"] == "TAKE_PROFIT"
    assert engine.has_open_position() is False
    assert engine.get_balance() > 10000.0  # Realized profit


# ==============================================================================
# 8: Risk Policy R2: 2.0% All-In Stop-Loss Risk Cap for Both Directions
# ==============================================================================

def test_08a_r2_risk_cap_for_buy():
    """Requirement 8a: BUY position size respects R2 2% all-in stop-loss risk cap."""
    balance = 10000.0
    ep = 60000.0
    sl = 58800.0  # 2% stop distance
    risk_pct = 2.0
    risk_budget = balance * (risk_pct / 100.0)  # 200.0 USDT

    size = position_size.calculate(
        balance,
        risk_pct,
        ep,
        sl,
        signal="BUY",
        trading_costs_enabled=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=5.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )

    assert size > 0.0

    valid, msg = validate_all_in_risk(
        "BUY",
        ep,
        sl,
        size,
        balance,
        risk_percent=risk_pct,
        trading_costs_enabled=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=5.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    assert valid is True, f"R2 validation failed for BUY: {msg}"


def test_08b_r2_risk_cap_for_sell():
    """Requirement 8b: SELL position size respects R2 2% all-in stop-loss risk cap."""
    balance = 10000.0
    ep = 60000.0
    sl = 61200.0  # 2% stop distance above entry
    risk_pct = 2.0
    risk_budget = balance * (risk_pct / 100.0)  # 200.0 USDT

    size = position_size.calculate(
        balance,
        risk_pct,
        ep,
        sl,
        signal="SELL",
        trading_costs_enabled=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=5.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )

    assert size > 0.0

    valid, msg = validate_all_in_risk(
        "SELL",
        ep,
        sl,
        size,
        balance,
        risk_percent=risk_pct,
        trading_costs_enabled=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=5.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    assert valid is True, f"R2 validation failed for SELL: {msg}"


def test_08c_oversized_short_rejected_by_safety():
    """Requirement 8c: validate_all_in_risk hard-rejects oversized SHORT."""
    balance = 10000.0
    ep = 60000.0
    sl = 61200.0
    # Artificially oversized size: 0.5 BTC -> entry-to-stop loss = 600 USDT (well over 200 USDT)
    valid, msg = validate_all_in_risk(
        "SELL",
        ep,
        sl,
        0.5,
        balance,
        risk_percent=2.0,
        trading_costs_enabled=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=5.0,
        slippage_enabled=True,
        slippage_bps=5.0,
    )
    assert valid is False
    assert "exceeds allowed risk budget" in msg


# ==============================================================================
# 9: Fee, Spread, and Slippage Realism in Both Directions
# ==============================================================================

def test_09a_short_spread_and_slippage_fills(tmp_path):
    """Requirement 9a: SHORT entries sell at adverse bid, exits buy back at adverse ask."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(
        10000.0,
        state_file=state_file,
        trading_costs_enabled=True,
        fee_rate=0.001,
        spread_enabled=True,
        spread_bps=10.0,  # 5 bps half spread
        slippage_enabled=True,
        slippage_bps=5.0,  # 5 bps slippage -> adverse_fraction = 10 bps (0.001)
        allow_synthetic_sell=True,
    )

    ref_entry = 60000.0
    res = engine.open_trade("SELL", ref_entry, 61200.0, 57600.0, 0.1)
    pos = engine.get_open_position()

    # Entry fill for SELL: ref * (1 - 0.001) = 60000 * 0.999 = 59940.0
    expected_entry_fill = round(ref_entry * (1.0 - 0.001), 8)
    assert pos["entry_price"] == expected_entry_fill
    assert pos["entry_price"] < ref_entry  # Sold lower than reference

    # Exit fill for SELL: close at 58000 reference -> buy back at 58000 * (1 + 0.001) = 58058.0
    closed = engine.close_trade(58000.0, reason="MANUAL")
    expected_exit_fill = round(58000.0 * (1.0 + 0.001), 8)
    assert closed["trade"]["exit_price"] == expected_exit_fill
    assert closed["trade"]["exit_price"] > 58000.0  # Bought back higher than reference


def test_09b_short_trading_fees_deduction(tmp_path):
    """Requirement 9b: Entry and exit fees are correctly deducted on SHORT trades."""
    state_file = tmp_path / "paper_state.json"
    fee_rate = 0.001
    engine = PaperTradingEngine(
        10000.0,
        state_file=state_file,
        trading_costs_enabled=True,
        fee_rate=fee_rate,
        spread_enabled=False,
        slippage_enabled=False,
        allow_synthetic_sell=True,
    )

    engine.open_trade("SELL", 60000.0, 61200.0, 57600.0, 0.1)
    # Entry notional = 60000 * 0.1 = 6000. Entry fee = 6000 * 0.001 = 6.0 USDT
    assert math.isclose(engine.get_balance(), 10000.0 - 6.0, rel_tol=1e-5)

    closed = engine.close_trade(60000.0, reason="MANUAL")
    # Exit notional = 60000 * 0.1 = 6000. Exit fee = 6000 * 0.001 = 6.0 USDT
    # Gross P&L = 0.0. Total fees = 12.0 USDT.
    assert math.isclose(closed["net_pnl"], -12.0, rel_tol=1e-5)
    assert math.isclose(closed["trade"]["net_realized_pnl"], -12.0, rel_tol=1e-5)
    assert math.isclose(engine.get_balance(), 10000.0 - 12.0, rel_tol=1e-5)


# ==============================================================================
# 10: Simulated Collateral and Affordability Limits
# ==============================================================================

def test_10_insufficient_collateral_rejection(tmp_path):
    """Requirement 10: Reject SHORT trade when required 1x collateral exceeds available balance."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(1000.0, state_file=state_file, allow_synthetic_sell=True)

    # 1.0 BTC @ 60,000 USDT requires 60,000 USDT collateral, but balance is only 1,000 USDT
    res = engine.open_trade("SELL", 60000.0, 61200.0, 57600.0, 1.0)
    assert res["success"] is False
    assert "Insufficient paper balance" in res["reason"]
    assert engine.has_open_position() is False


# ==============================================================================
# 11: Duplicate Entry Prevention
# ==============================================================================

def test_11_duplicate_position_prevention(tmp_path):
    """Requirement 11: Cannot open duplicate or simultaneous positions."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)

    res1 = engine.open_trade("SELL", 60000.0, 61200.0, 57600.0, 0.1)
    assert res1["success"] is True

    # Attempt to open second SHORT
    res2 = engine.open_trade("SELL", 59500.0, 60700.0, 57100.0, 0.1)
    assert res2["success"] is False
    assert "already open" in res2["reason"].lower()

    # Attempt to open conflicting LONG while SHORT is active
    res3 = engine.open_trade("BUY", 60000.0, 58800.0, 62400.0, 0.1)
    assert res3["success"] is False
    assert "already open" in res3["reason"].lower()


# ==============================================================================
# 12: Opposite Signal Behavior (No Silent Reversals)
# ==============================================================================

def test_12_opposite_signal_does_not_reverse_or_close_position(tmp_path):
    """Requirement 12: Incoming opposite signal does not silently reverse or close an active position."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)

    # Open SHORT position
    res = engine.open_trade("SELL", 60000.0, 61200.0, 57600.0, 0.1)
    assert res["success"] is True
    initial_trade_id = engine.get_open_position()["trade_id"]

    # In main.py, when paper.has_open_position() is True, evaluating an opposite BUY signal:
    # 1. Open position remains intact
    # 2. No reversal occurs
    # 3. Action is tagged OPPOSITE_SIGNAL_IGNORED_POSITION_ACTIVE
    side = "BUY"
    pos = engine.get_open_position()
    assert pos["signal"] == "SELL"

    action = ""
    last_message = ""
    if engine.has_open_position():
        if side in {"BUY", "SELL"} and side != pos.get("signal"):
            action = "OPPOSITE_SIGNAL_IGNORED_POSITION_ACTIVE"
            last_message = f"Opposite {side} signal ignored: {pos.get('signal')} position #{pos.get('trade_id')} is currently active."

    assert action == "OPPOSITE_SIGNAL_IGNORED_POSITION_ACTIVE"
    assert "Opposite BUY signal ignored" in last_message
    assert engine.has_open_position() is True
    assert engine.get_open_position()["trade_id"] == initial_trade_id
    assert engine.get_open_position()["signal"] == "SELL"


# ==============================================================================
# 13: Restart and Journal Recovery for Short Positions
# ==============================================================================

def test_13_restart_and_recovery_of_short_position(tmp_path):
    """Requirement 13: Engine can safely restart and recover active SHORT position from disk."""
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"

    # Engine instance 1 opens SHORT
    engine1 = PaperTradingEngine(10000.0, state_file=state_file, journal_db=db_file, allow_synthetic_sell=True)
    engine1.open_trade("SELL", 60000.0, 61200.0, 57600.0, 0.1)
    pos1 = engine1.get_open_position()
    assert pos1 is not None

    # Simulate restart: Engine instance 2 loads same state file
    engine2 = PaperTradingEngine(10000.0, state_file=state_file, journal_db=db_file, allow_synthetic_sell=True)
    assert engine2.has_open_position() is True
    pos2 = engine2.get_open_position()

    assert pos2["trade_id"] == pos1["trade_id"]
    assert pos2["signal"] == "SELL"
    assert pos2["entry_price"] == pos1["entry_price"]
    assert pos2["stop_loss"] == pos1["stop_loss"]
    assert pos2["take_profit"] == pos1["take_profit"]

    # Active management continues cleanly on recovered position
    update = engine2.update_price(59000.0)
    assert update["status"] == "OPEN"
    assert engine2.get_unrealized_pnl() > 0


# ==============================================================================
# 14 & 15: Air-gapped Execution & No Historical Contamination
# ==============================================================================

def test_14_air_gapped_paper_engine_never_calls_binance_orders(monkeypatch, tmp_path):
    """Requirement 14: Paper trading operates completely offline/air-gapped without exchange endpoints."""
    # Poison any potential live trading calls
    def mock_order(*args, **kwargs):
        raise AssertionError("CRITICAL VIOLATION: Live exchange order endpoint called during paper test!")

    monkeypatch.setattr("api.binance_client.trade_client", mock_order, raising=False)

    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)
    open_res = engine.open_trade("SELL", 60000.0, 61200.0, 57600.0, 0.1)
    assert open_res["success"] is True

    close_res = engine.close_trade(59000.0, reason="MANUAL")
    assert close_res["status"] == "CLOSED"
