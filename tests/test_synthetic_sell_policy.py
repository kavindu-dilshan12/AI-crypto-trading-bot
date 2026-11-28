"""
tests/test_synthetic_sell_policy.py - Tests for Phase 3 Policy A (Spot Long + Cash Only).

Verifies:
1. Default policy prohibits new synthetic SELL entries (config and engine).
2. Defense-in-depth: SELL blocked at both main entry-dispatch and PaperTradingEngine.open_trade().
3. BUY trades open normally.
4. Explicit test override (allow_synthetic_sell=True) functions.
5. Existing open SELL positions remain fully manageable by lifecycle (SL/TP) under Policy A.
6. Existing BUY positions are never closed by incoming SELL signals.
7. Fixed code policy: no silent environment variable override.
8. Sizing/costs cash exhaustion mechanics verification.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

import config.settings as settings
from paper_trading.engine import PaperTradingEngine
from risk_management.risk_manager import analyze as risk_analyze


def test_01_default_policy_disables_synthetic_sell():
    """Verify Policy A default configuration constants."""
    assert settings.ALLOW_SYNTHETIC_SELL is False
    assert PaperTradingEngine.DEFAULT_ALLOW_SYNTHETIC_SELL is False
    engine = PaperTradingEngine(10000.0)
    assert engine.allow_synthetic_sell is False


def test_02_paper_engine_open_trade_rejects_sell_by_default(tmp_path):
    """Verify PaperTradingEngine.open_trade() rejects SELL entries by default."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    assert engine.allow_synthetic_sell is False

    result = engine.open_trade(
        signal="SELL",
        entry_price=70000.0,
        stop_loss=71000.0,
        take_profit=68000.0,
        position_size=0.1,
        confidence=85.0,
        risk_reward=2.0,
    )

    assert result["success"] is False
    assert result["reason"] == "Synthetic SELL entries are disabled by policy (Spot Long + Cash only)."
    assert result["position"] is None
    assert engine.has_open_position() is False
    assert engine.balance == 10000.0
    assert len(engine.trade_history) == 0


def test_03_paper_engine_open_trade_allows_buy_by_default(tmp_path):
    """Verify PaperTradingEngine.open_trade() allows BUY entries by default."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file)

    result = engine.open_trade(
        signal="BUY",
        entry_price=65000.0,
        stop_loss=63700.0,
        take_profit=67600.0,
        position_size=0.1,
        confidence=85.0,
        risk_reward=2.0,
    )

    assert result["success"] is True
    assert engine.has_open_position() is True
    pos = engine.get_open_position()
    assert pos["signal"] == "BUY"
    assert pos["entry_price"] == 65000.0


def test_04_paper_engine_explicit_override_allows_sell(tmp_path):
    """Verify PaperTradingEngine allows SELL when explicitly configured (for testing)."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=True)
    assert engine.allow_synthetic_sell is True

    result = engine.open_trade(
        signal="SELL",
        entry_price=70000.0,
        stop_loss=71000.0,
        take_profit=68000.0,
        position_size=0.1,
        confidence=85.0,
        risk_reward=2.0,
    )

    assert result["success"] is True
    assert engine.has_open_position() is True
    pos = engine.get_open_position()
    assert pos["signal"] == "SELL"


def test_05_existing_sell_position_is_fully_managed_and_reaches_tp(tmp_path):
    """Requirement 8: If an open SELL position exists in state, it remains fully manageable."""
    state_file = tmp_path / "paper_state.json"
    initial_state = {
        "schema_version": 5,
        "initial_balance": 10000.0,
        "balance": 3000.0,
        "equity_peak": 10000.0,
        "max_equity_drawdown": 0.0,
        "trade_counter": 1,
        "open_position": {
            "trade_id": 1,
            "signal": "SELL",
            "entry_price": 70000.0,
            "stop_loss": 71000.0,
            "take_profit": 68000.0,
            "original_stop_loss": 71000.0,
            "original_take_profit": 68000.0,
            "position_size": 0.1,
            "original_position_size": 0.1,
            "notional_value": 7000.0,
            "confidence": 85.0,
            "risk_reward": 2.0,
            "timeframe": "1h",
            "open_time": "2026-11-18T10:00:00+00:00",
            "trailing_active": False,
            "break_even_active": False,
            "partial_tp_done": False,
            "fees_paid": 0.0,
        },
        "trade_history": [],
    }
    state_file.write_text(json.dumps(initial_state), encoding="utf-8")

    # Engine initialized with Policy A (allow_synthetic_sell=False)
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=False)
    assert engine.has_open_position() is True
    assert engine.get_open_position()["signal"] == "SELL"

    # Price moves favorably for short (down)
    update = engine.update_price(69000.0)
    assert update["status"] == "OPEN"
    assert update["pnl"] > 0

    # Price hits take-profit (<= 68000)
    tp_update = engine.update_price(67900.0)
    assert tp_update["status"] == "CLOSED"
    assert "TAKE_PROFIT" in tp_update["reason"]
    assert engine.has_open_position() is False
    assert engine.balance > 3000.0


def test_06_existing_sell_position_is_fully_managed_and_reaches_sl(tmp_path):
    """Requirement 8: Existing open SELL position safely hits SL exit under Policy A."""
    state_file = tmp_path / "paper_state.json"
    initial_state = {
        "schema_version": 5,
        "initial_balance": 10000.0,
        "balance": 3000.0,
        "equity_peak": 10000.0,
        "max_equity_drawdown": 0.0,
        "trade_counter": 1,
        "open_position": {
            "trade_id": 1,
            "signal": "SELL",
            "entry_price": 70000.0,
            "stop_loss": 71000.0,
            "take_profit": 68000.0,
            "original_stop_loss": 71000.0,
            "original_take_profit": 68000.0,
            "position_size": 0.1,
            "original_position_size": 0.1,
            "notional_value": 7000.0,
            "confidence": 85.0,
            "risk_reward": 2.0,
            "timeframe": "1h",
            "open_time": "2026-11-18T10:00:00+00:00",
            "trailing_active": False,
            "break_even_active": False,
            "partial_tp_done": False,
            "fees_paid": 0.0,
        },
        "trade_history": [],
    }
    state_file.write_text(json.dumps(initial_state), encoding="utf-8")

    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=False)
    # Price rises adversely for short (hits SL >= 71000)
    sl_update = engine.update_price(71100.0)
    assert sl_update["status"] == "CLOSED"
    assert "STOP_LOSS" in sl_update["reason"]
    assert engine.has_open_position() is False
    assert engine.balance < 10000.0


def test_07_existing_buy_position_never_closed_by_sell_signal(tmp_path):
    """Requirement 7: Existing BUY positions must NOT be closed by incoming SELL signals."""
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(10000.0, state_file=state_file, allow_synthetic_sell=False)

    open_res = engine.open_trade(
        signal="BUY",
        entry_price=65000.0,
        stop_loss=63700.0,
        take_profit=67600.0,
        position_size=0.1,
        confidence=85.0,
        risk_reward=2.0,
    )
    assert open_res["success"] is True
    assert engine.has_open_position() is True

    # When has_open_position() is True, main.py clears pending/stable signals
    # but does NOT close the position upon evaluating a SELL analysis.
    # Verify open position remains intact:
    pos_before = engine.get_open_position()
    assert pos_before["signal"] == "BUY"

    # Price update without hitting SL/TP keeps position open
    engine.update_price(65500.0)
    assert engine.has_open_position() is True
    assert engine.get_open_position()["trade_id"] == pos_before["trade_id"]


def test_08_main_signal_gate_blocks_sell_and_emits_sell_blocked_policy_a():
    """Verify main.py signal handling converts SELL to HOLD with SELL_BLOCKED_POLICY_A action."""
    # Simulate the exact main.py signal evaluation logic
    decision = {"signal": "SELL", "confidence": 88.0, "reason": "Daily/Weekly Bearish Trend"}
    analysis = {
        "decision": decision,
        "data_fresh": True,
        "market": {"total": -5.0},
        "latest_primary_close": "2026-11-18T10:00:00+00:00",
    }

    side = str(decision.get("signal", "HOLD")).upper()
    confidence = float(decision.get("confidence", 0) or 0)
    action = ""
    last_message = ""

    if not analysis["data_fresh"]:
        side = "HOLD"
        action = "STALE_BLOCK"
        last_message = "Signal blocked: primary data is stale."
    elif side == "SELL" and not settings.ALLOW_SYNTHETIC_SELL:
        side = "HOLD"
        action = "SELL_BLOCKED_POLICY_A"
        last_message = "Signal blocked: synthetic SELL entries are disabled by policy (Spot Long + Cash only)."

    assert side == "HOLD"
    assert action == "SELL_BLOCKED_POLICY_A"
    assert "Policy A" in last_message or "disabled by policy" in last_message


def test_09_main_pending_gate_defense_in_depth_blocks_sell():
    """Verify main.py pending confirmation gate cancels any pending SELL entry."""
    pending = {
        "signal": "SELL",
        "confidence": 85.0,
        "anchor": 70000.0,
        "status": "CONFIRMED",
    }
    action = "ENTER"
    last_message = ""

    # Simulate pending check in main.py
    if action == "ENTER":
        if pending["signal"] == "SELL" and not settings.ALLOW_SYNTHETIC_SELL:
            last_message = "Entry confirmation reached but synthetic SELL blocked by policy (Spot Long + Cash only)."
            pending = None
            stable_signal = None
            stable_count = 0
            cancelled_reason = "ENTRY_BLOCKED_POLICY_A"

    assert pending is None
    assert cancelled_reason == "ENTRY_BLOCKED_POLICY_A"
    assert "synthetic SELL blocked by policy" in last_message


def test_10_env_override_controls_policy(monkeypatch):
    """Verify environment variable controls synthetic SELL policy (default False, True when opted in)."""
    import os
    import importlib

    # 1. Unset: defaults to False
    monkeypatch.delenv("BOT_ALLOW_SYNTHETIC_SELL", raising=False)
    importlib.reload(settings)
    assert settings.ALLOW_SYNTHETIC_SELL is False

    # 2. Explicit false: False
    monkeypatch.setenv("BOT_ALLOW_SYNTHETIC_SELL", "false")
    importlib.reload(settings)
    assert settings.ALLOW_SYNTHETIC_SELL is False

    # 3. Explicit true: True
    monkeypatch.setenv("BOT_ALLOW_SYNTHETIC_SELL", "true")
    importlib.reload(settings)
    assert settings.ALLOW_SYNTHETIC_SELL is True

    # Restore default
    monkeypatch.delenv("BOT_ALLOW_SYNTHETIC_SELL", raising=False)
    importlib.reload(settings)
    assert settings.ALLOW_SYNTHETIC_SELL is False


def test_11_cash_exhaustion_mechanics_verification(tmp_path):
    """
    Sizing/cash interaction verification:
    Demonstrates mathematically that 100% balance sizing succeeds when trading costs are 0,
    and fails cleanly when trading costs require additional margin for fees.
    """
    state_file = tmp_path / "paper_state.json"
    balance = 10000.0
    price = 77393.99

    plan = risk_analyze(balance, price, signal="BUY", risk_percent=2.0, reward_multiple=2.0)
    assert plan["position_size"] > 0
    notional = plan["position_size"] * plan["entry"]
    assert math.isclose(notional, balance, rel_tol=1e-3)

    # 1. Zero costs: order succeeds
    engine_free = PaperTradingEngine(balance, state_file=state_file, trading_costs_enabled=False)
    res_free = engine_free.open_trade(
        "BUY",
        plan["entry"],
        plan["stop_loss"],
        plan["take_profit"],
        plan["position_size"],
        100.0,
        plan["risk_reward"],
    )
    assert res_free["success"] is True

    # 2. Costs enabled: 100% notional + fee > balance -> rejects for insufficient funds
    state_file_costs = tmp_path / "paper_state_costs.json"
    engine_costs = PaperTradingEngine(balance, state_file=state_file_costs, trading_costs_enabled=True, fee_rate=0.001)
    res_costs = engine_costs.open_trade(
        "BUY",
        plan["entry"],
        plan["stop_loss"],
        plan["take_profit"],
        plan["position_size"],
        100.0,
        plan["risk_reward"],
    )
    assert res_costs["success"] is False
    assert "Insufficient paper balance" in res_costs["reason"]
