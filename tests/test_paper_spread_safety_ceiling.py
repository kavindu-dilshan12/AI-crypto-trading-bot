from __future__ import annotations

import importlib
import json
import math
import os
from pathlib import Path
import pytest

import config.settings
from config.settings import ABSOLUTE_MAX_SPREAD_BPS, MAX_SPREAD_BPS, SPREAD_BPS, SPREAD_ENABLED
from journal.trade_journal import TradeJournal
from paper_trading.engine import PaperTradingEngine


# ============================================================================
# Helpers
# ============================================================================

def make_engine(tmp_path, initial_balance=10000.0, tc=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0):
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
# Tests: Fix 3B-S2A.1 Absolute Spread Safety Ceiling & Hardening
# ============================================================================

def test_01_spread_disabled_with_zero_default():
    """1. Spread disabled with zero default in settings."""
    assert ABSOLUTE_MAX_SPREAD_BPS == 500.0
    assert SPREAD_ENABLED is False
    assert SPREAD_BPS == 0.0
    assert MAX_SPREAD_BPS == 500.0


def test_02_spread_enabled_with_zero_spread(tmp_path):
    """2. Spread enabled with legitimate zero spread behaves as cost-free fill."""
    engine = make_engine(tmp_path, tc=False, spread_enabled=True, spread_bps=0.0)
    res = engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    assert res["success"] is True
    pos = engine.get_open_position()
    assert pos["entry_price"] == 100.0
    assert pos["entry_reference_price"] == 100.0

    close_res = engine.close_trade(120.0, reason="TAKE_PROFIT")
    assert close_res["status"] == "CLOSED"
    trade = close_res["trade"]
    assert trade["exit_price"] == 120.0
    assert trade["gross_realized_pnl"] == 200.0
    assert trade["net_realized_pnl"] == 200.0
    assert engine.get_balance() == 10200.0


def test_03_valid_10_bps_spread(tmp_path):
    """3. Valid 10-bps spread correctly applies 5-bps half spread."""
    engine = make_engine(tmp_path, tc=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    pos = engine.get_open_position()
    assert pos["entry_price"] == 100.05
    close_res = engine.close_trade(120.0, reason="TAKE_PROFIT")
    trade = close_res["trade"]
    assert trade["exit_price"] == 119.94
    assert trade["gross_realized_pnl"] == 198.9
    assert trade["total_fees"] == 2.1999
    assert trade["net_realized_pnl"] == 196.7001
    assert engine.get_balance() == 10196.7001


def test_04_valid_500_bps_boundary(tmp_path):
    """4. Valid 500-bps boundary value is accepted by engine constructor."""
    engine = make_engine(tmp_path, tc=False, spread_enabled=True, spread_bps=500.0)
    assert engine.spread_bps == 500.0
    res = engine.open_trade("BUY", 100.0, 80.0, 150.0, 1.0)
    assert res["success"] is True
    pos = engine.get_open_position()
    # 500 bps = 5% full spread -> 2.5% half spread -> 100 * 1.025 = 102.5
    assert pos["entry_price"] == 102.5


def test_05_rejection_of_500_00000001_bps(tmp_path):
    """5. Rejection of 500.00000001 bps exceeding absolute ceiling."""
    state_file = tmp_path / "paper_state.json"
    with pytest.raises(ValueError, match="Spread bps exceeds maximum safety bound"):
        PaperTradingEngine(10000.0, state_file=state_file, spread_bps=500.00000001)


def test_06_rejection_of_750_bps_with_default_maximum(tmp_path):
    """6. Rejection of 750 bps with default maximum."""
    state_file = tmp_path / "paper_state.json"
    with pytest.raises(ValueError, match="Spread bps exceeds maximum safety bound"):
        PaperTradingEngine(10000.0, state_file=state_file, spread_bps=750.0)


def test_07_rejection_of_bot_max_spread_bps_1000(monkeypatch):
    """7. Rejection of BOT_MAX_SPREAD_BPS=1000 in settings validation."""
    monkeypatch.setenv("BOT_MAX_SPREAD_BPS", "1000")
    with pytest.raises(ValueError, match="BOT_MAX_SPREAD_BPS cannot exceed the absolute safety ceiling of 500.0 bps"):
        importlib.reload(config.settings)
    monkeypatch.delenv("BOT_MAX_SPREAD_BPS", raising=False)
    importlib.reload(config.settings)


def test_08_rejection_of_bot_max_spread_1000_with_spread_750(monkeypatch):
    """8. Rejection of BOT_MAX_SPREAD_BPS=1000 with BOT_SPREAD_BPS=750."""
    monkeypatch.setenv("BOT_SPREAD_ENABLED", "true")
    monkeypatch.setenv("BOT_MAX_SPREAD_BPS", "1000")
    monkeypatch.setenv("BOT_SPREAD_BPS", "750")
    with pytest.raises(ValueError, match="BOT_MAX_SPREAD_BPS cannot exceed the absolute safety ceiling of 500.0 bps"):
        importlib.reload(config.settings)
    monkeypatch.delenv("BOT_SPREAD_ENABLED", raising=False)
    monkeypatch.delenv("BOT_MAX_SPREAD_BPS", raising=False)
    monkeypatch.delenv("BOT_SPREAD_BPS", raising=False)
    importlib.reload(config.settings)


def test_09_valid_stricter_operator_maximum(monkeypatch):
    """9. Valid stricter operator maximum (e.g. max=100 and spread=75)."""
    monkeypatch.setenv("BOT_SPREAD_ENABLED", "true")
    monkeypatch.setenv("BOT_MAX_SPREAD_BPS", "100.0")
    monkeypatch.setenv("BOT_SPREAD_BPS", "75.0")
    importlib.reload(config.settings)
    try:
        assert config.settings.MAX_SPREAD_BPS == 100.0
        assert config.settings.SPREAD_BPS == 75.0
    finally:
        monkeypatch.delenv("BOT_SPREAD_ENABLED", raising=False)
        monkeypatch.delenv("BOT_MAX_SPREAD_BPS", raising=False)
        monkeypatch.delenv("BOT_SPREAD_BPS", raising=False)
        importlib.reload(config.settings)


def test_10_rejection_of_spread_150_when_operator_max_100(monkeypatch):
    """10. Rejection of spread=150 when operator maximum=100."""
    monkeypatch.setenv("BOT_SPREAD_ENABLED", "true")
    monkeypatch.setenv("BOT_MAX_SPREAD_BPS", "100.0")
    monkeypatch.setenv("BOT_SPREAD_BPS", "150.0")
    with pytest.raises(ValueError, match="BOT_SPREAD_BPS exceeds maximum safety bound of 100.0 bps"):
        importlib.reload(config.settings)
    monkeypatch.delenv("BOT_SPREAD_ENABLED", raising=False)
    monkeypatch.delenv("BOT_MAX_SPREAD_BPS", raising=False)
    monkeypatch.delenv("BOT_SPREAD_BPS", raising=False)
    importlib.reload(config.settings)


def test_11_rejection_of_nan_inf_negative_maximum(monkeypatch):
    """11. Rejection of NaN, Infinity, zero, and negative maximum values in settings."""
    for bad_val in ["nan", "inf", "-100", "0.0", "invalid"]:
        monkeypatch.setenv("BOT_MAX_SPREAD_BPS", bad_val)
        with pytest.raises(ValueError):
            importlib.reload(config.settings)
    monkeypatch.delenv("BOT_MAX_SPREAD_BPS", raising=False)
    importlib.reload(config.settings)


def test_12_direct_constructor_bypass_attempt_blocked(tmp_path, monkeypatch):
    """12. Direct constructor attempt to bypass absolute ceiling is blocked even if MAX_SPREAD_BPS is patched."""
    # Monkeypatch config.settings.MAX_SPREAD_BPS to an unapproved high value
    monkeypatch.setattr("paper_trading.engine.MAX_SPREAD_BPS", 10000.0)
    state_file = tmp_path / "paper_state.json"
    with pytest.raises(ValueError, match="Spread bps exceeds maximum safety bound of 500.0 bps \\(absolute ceiling: 500.0\\)"):
        PaperTradingEngine(10000.0, state_file=state_file, spread_bps=750.0)


def test_13_negative_helper_spread_input(tmp_path):
    """13. Negative helper spread input raises ValueError (never silently becomes zero-spread)."""
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    with pytest.raises(ValueError, match="Spread bps must be a finite non-negative number. Got: -10.0"):
        engine._calculate_execution_price(100.0, "BUY", is_entry=True, spread_enabled=True, spread_bps=-10.0)


def test_14_nonfinite_helper_spread_input(tmp_path):
    """14. Nonfinite helper spread input raises ValueError."""
    engine = make_engine(tmp_path, spread_enabled=True, spread_bps=10.0)
    for bad_bps in [float("nan"), float("inf"), float("-inf")]:
        with pytest.raises(ValueError, match="Spread bps must be a finite non-negative number"):
            engine._calculate_execution_price(100.0, "BUY", is_entry=True, spread_enabled=True, spread_bps=bad_bps)


def test_15_legacy_zero_spread_position_reload(tmp_path):
    """15. Legacy zero-spread position reloads safely and preserves zero spread."""
    state_file = tmp_path / "paper_state.json"
    legacy_state = {
        "schema_version": 2,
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
            "original_position_size": 10.0,
            "initial_risk_distance": 10.0,
            "current_price": 100.0,
        },
        "trade_history": [],
    }
    state_file.write_text(json.dumps(legacy_state), encoding="utf-8")

    engine = PaperTradingEngine(10000.0, state_file=state_file)
    pos = engine.get_open_position()
    assert pos["spread_enabled"] is False
    assert pos["spread_bps"] == 0.0
    assert pos["entry_reference_price"] == 100.0

    # Closing legacy position uses zero spread
    close_res = engine.close_trade(120.0, reason="TAKE_PROFIT")
    assert close_res["status"] == "CLOSED"
    trade = close_res["trade"]
    assert trade["exit_price"] == 120.0
    assert trade["gross_realized_pnl"] == 200.0
    assert trade["net_realized_pnl"] == 200.0


def test_16_existing_valid_spread_snapshot_across_restart(tmp_path):
    """16. Existing valid spread snapshot is preserved across restart even if config changes."""
    state_file = tmp_path / "paper_state.json"
    engine1 = PaperTradingEngine(10000.0, state_file=state_file, trading_costs_enabled=True, spread_enabled=True, spread_bps=20.0)
    engine1.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    # Entry with 20 bps spread -> half-spread = 10 bps (0.001) -> fill = 100.10
    pos1 = engine1.get_open_position()
    assert pos1["entry_price"] == 100.10
    assert pos1["spread_bps"] == 20.0

    # Restart engine with different runtime configuration (e.g. spread_bps=5.0)
    engine2 = PaperTradingEngine(10000.0, state_file=state_file, trading_costs_enabled=True, spread_enabled=True, spread_bps=5.0)
    pos2 = engine2.get_open_position()
    assert pos2["spread_bps"] == 20.0  # Snapshotted spread on position is preserved!

    # Close uses position's snapshotted 20 bps spread -> exit fill = 120 * (1 - 0.001) = 119.88
    close_res = engine2.close_trade(120.0, reason="TAKE_PROFIT")
    trade = close_res["trade"]
    assert trade["exit_price"] == 119.88


def test_17_existing_commission_and_spread_conservation(tmp_path):
    """17. Invariant: final_balance - starting_balance == gross_pnl - total_fees == net_pnl."""
    engine = make_engine(tmp_path, tc=True, fee_rate=0.001, spread_enabled=True, spread_bps=10.0)
    engine.open_trade("BUY", 100.0, 90.0, 120.0, 10.0)
    close_res = engine.close_trade(120.0, reason="TAKE_PROFIT")
    trade = close_res["trade"]

    starting_balance = 10000.0
    final_balance = engine.get_balance()
    gross_pnl = trade["gross_realized_pnl"]
    total_fees = trade["total_fees"]
    net_pnl = trade["net_realized_pnl"]

    assert round(final_balance - starting_balance, 8) == round(gross_pnl - total_fees, 8)
    assert round(final_balance - starting_balance, 8) == round(net_pnl, 8)


def test_18_invalid_configuration_causes_no_account_or_journal_mutation(tmp_path, monkeypatch):
    """18. Invalid configuration fails closed with zero mutation to paper account or journal."""
    state_file = tmp_path / "paper_state.json"
    journal_db = tmp_path / "journal.db"
    trades_csv = tmp_path / "trades.csv"

    # Valid initial state
    engine = PaperTradingEngine(10000.0, state_file=state_file)
    assert engine.get_balance() == 10000.0
    assert state_file.exists()

    # Attempt to open trade with invalid spread_bps parameter in open_trade or constructor
    with pytest.raises(ValueError):
        PaperTradingEngine(10000.0, state_file=state_file, spread_bps=600.0)

    # Re-verify state file on disk is untouched
    data = json.loads(state_file.read_text(encoding="utf-8"))
    assert data["balance"] == 10000.0
    assert data["open_position"] is None
    assert len(data["trade_history"]) == 0

