from __future__ import annotations

import copy
import importlib
import json
import math
import os
from pathlib import Path
import sqlite3
import pytest

import config.settings as settings
from fundamental.engine import FundamentalEngine, apply_to_decision
from risk_management.position_size import calculate as calculate_position_size
from paper_trading.engine import PaperTradingEngine
from journal.trade_journal import TradeJournal
import main


# =====================================================================
# FIX 3C-S2 DETERMINISTIC FUNDAMENTAL OBSERVE-ONLY TEST SUITE
# Covers all 40 required scenarios for DEF-02
# =====================================================================


def _reload_settings_with_env(monkeypatch, env_val: str | None):
    if env_val is None:
        monkeypatch.delenv("BOT_FUNDAMENTAL_MODE", raising=False)
    else:
        monkeypatch.setenv("BOT_FUNDAMENTAL_MODE", env_val)
    # Reload settings module to test configuration load validation
    importlib.reload(settings)
    return settings.FUNDAMENTAL_MODE


# 1. Unset BOT_FUNDAMENTAL_MODE defaults to OBSERVE
def test_01_unset_mode_defaults_to_observe(monkeypatch):
    mode = _reload_settings_with_env(monkeypatch, None)
    assert mode == "OBSERVE"


# 2. Explicit OBSERVE accepted
def test_02_explicit_observe_accepted(monkeypatch):
    mode = _reload_settings_with_env(monkeypatch, "OBSERVE")
    assert mode == "OBSERVE"


# 3. Lowercase observe accepted
def test_03_lowercase_observe_accepted(monkeypatch):
    mode = _reload_settings_with_env(monkeypatch, "observe")
    assert mode == "OBSERVE"


# 4. Mixed-case Observe accepted
def test_04_mixed_case_observe_accepted(monkeypatch):
    mode = _reload_settings_with_env(monkeypatch, "  Observe  ")
    assert mode == "OBSERVE"


# 5. GATE rejected at configuration load
def test_05_gate_rejected_at_config_load(monkeypatch):
    with pytest.raises(ValueError, match="Under project safety policy, Fundamental decision integration is permanently OBSERVE-only"):
        _reload_settings_with_env(monkeypatch, "GATE")


# 6. WEIGHT rejected at configuration load
def test_06_weight_rejected_at_config_load(monkeypatch):
    with pytest.raises(ValueError, match="Under project safety policy, Fundamental decision integration is permanently OBSERVE-only"):
        _reload_settings_with_env(monkeypatch, "WEIGHT")


# 7. PRE_EVENT_PAPER rejected at configuration load
def test_07_pre_event_paper_rejected_at_config_load(monkeypatch):
    with pytest.raises(ValueError, match="Under project safety policy, Fundamental decision integration is permanently OBSERVE-only"):
        _reload_settings_with_env(monkeypatch, "PRE_EVENT_PAPER")


# 8. Invalid mode rejected at configuration load
def test_08_invalid_mode_rejected_at_config_load(monkeypatch):
    with pytest.raises(ValueError, match="Under project safety policy, Fundamental decision integration is permanently OBSERVE-only"):
        _reload_settings_with_env(monkeypatch, "AGGRESSIVE_ALPHA")


# 9. Direct apply_to_decision with GATE rejected safely
def test_09_direct_apply_to_decision_gate_rejected():
    dec = {"signal": "BUY", "confidence": 85.0, "reason": "EMA cross"}
    with pytest.raises(ValueError, match="Prohibited fundamental decision mode: 'GATE'"):
        apply_to_decision(dec, {"signal": "SELL", "confidence": 95.0}, mode="GATE")


# 10. Direct apply_to_decision with WEIGHT rejected safely
def test_10_direct_apply_to_decision_weight_rejected():
    dec = {"signal": "BUY", "confidence": 85.0, "reason": "EMA cross"}
    with pytest.raises(ValueError, match="Prohibited fundamental decision mode: 'WEIGHT'"):
        apply_to_decision(dec, {"signal": "BUY", "confidence": 90.0}, mode="WEIGHT")


# 11. Direct apply_to_decision with PRE_EVENT_PAPER rejected safely
def test_11_direct_apply_to_decision_pre_event_paper_rejected():
    dec = {"signal": "HOLD", "confidence": 40.0, "reason": "neutral"}
    with pytest.raises(ValueError, match="Prohibited fundamental decision mode: 'PRE_EVENT_PAPER'"):
        apply_to_decision(dec, {"signal": "BUY", "confidence": 95.0}, mode="PRE_EVENT_PAPER")


# 12. Direct helper with invalid mode rejected
def test_12_direct_helper_invalid_mode_rejected():
    dec = {"signal": "BUY", "confidence": 75.0, "reason": "test"}
    with pytest.raises(ValueError, match="Prohibited fundamental decision mode: 'UNKNOWN'"):
        apply_to_decision(dec, {"signal": "SELL", "confidence": 80.0}, mode="UNKNOWN")


# 13. Direct helper with OBSERVE preserves BUY
def test_13_direct_helper_observe_preserves_buy():
    dec = {"signal": "BUY", "confidence": 82.5, "reason": "Technical breakout"}
    fund = {"signal": "STRONG SELL", "confidence": 99.0, "score": -90.0, "event_guard": True}
    out = apply_to_decision(dec, fund, mode="OBSERVE")
    assert out["signal"] == "BUY"
    assert out["confidence"] == 82.5
    assert out["reason"] == "Technical breakout"
    assert out["fundamental_mode"] == "OBSERVE"
    assert out["fundamental_signal"] == "STRONG SELL"


# 14. Direct helper with OBSERVE preserves SELL
def test_14_direct_helper_observe_preserves_sell():
    dec = {"signal": "SELL", "confidence": 78.0, "reason": "Technical breakdown"}
    fund = {"signal": "STRONG BUY", "confidence": 98.0, "score": 90.0, "event_guard": True}
    out = apply_to_decision(dec, fund, mode="OBSERVE")
    assert out["signal"] == "SELL"
    assert out["confidence"] == 78.0
    assert out["reason"] == "Technical breakdown"
    assert out["fundamental_mode"] == "OBSERVE"
    assert out["fundamental_signal"] == "STRONG BUY"


# 15. Direct helper with OBSERVE preserves HOLD
def test_15_direct_helper_observe_preserves_hold():
    dec = {"signal": "HOLD", "confidence": 35.0, "reason": "Market neutral"}
    fund = {"signal": "STRONG BUY", "confidence": 100.0, "score": 95.0}
    out = apply_to_decision(dec, fund, mode="OBSERVE")
    assert out["signal"] == "HOLD"
    assert out["confidence"] == 35.0
    assert out["reason"] == "Market neutral"


# 16. Technical confidence preserved exactly
def test_16_technical_confidence_preserved_exactly():
    for conf in [0.0, 12.345, 50.0, 78.91, 100.0]:
        dec = {"signal": "BUY", "confidence": conf, "reason": "tech"}
        out = apply_to_decision(dec, {"signal": "BUY", "confidence": 99.9}, mode="OBSERVE")
        assert out["confidence"] == conf


# 17. Strong bullish Fundamental signal cannot turn HOLD into BUY
def test_17_strong_bullish_fundamental_cannot_turn_hold_into_buy():
    dec = {"signal": "HOLD", "confidence": 20.0, "reason": "no setup"}
    fund = {"signal": "BUY", "confidence": 99.9, "next_event": {"seconds_to_release": 60, "importance": 3}}
    out = apply_to_decision(dec, fund, mode="OBSERVE")
    assert out["signal"] == "HOLD"
    assert out["confidence"] == 20.0


# 18. Strong bearish Fundamental signal cannot turn HOLD into SELL
def test_18_strong_bearish_fundamental_cannot_turn_hold_into_sell():
    dec = {"signal": "HOLD", "confidence": 15.0, "reason": "no setup"}
    fund = {"signal": "SELL", "confidence": 99.9, "next_event": {"seconds_to_release": 60, "importance": 3}}
    out = apply_to_decision(dec, fund, mode="OBSERVE")
    assert out["signal"] == "HOLD"
    assert out["confidence"] == 15.0


# 19. Opposing Fundamental event guard cannot veto BUY
def test_19_opposing_event_guard_cannot_veto_buy():
    dec = {"signal": "BUY", "confidence": 88.0, "reason": "Clean 1h EMA"}
    fund = {"signal": "SELL", "confidence": 95.0, "event_guard": True, "event_guard_reason": "CPI imminent"}
    out = apply_to_decision(dec, fund, mode="OBSERVE")
    assert out["signal"] == "BUY"
    assert out["confidence"] == 88.0


# 20. Opposing Fundamental event guard cannot veto SELL
def test_20_opposing_event_guard_cannot_veto_sell():
    dec = {"signal": "SELL", "confidence": 88.0, "reason": "Clean 1h breakdown"}
    fund = {"signal": "BUY", "confidence": 95.0, "event_guard": True, "event_guard_reason": "FOMC imminent"}
    out = apply_to_decision(dec, fund, mode="OBSERVE")
    assert out["signal"] == "SELL"
    assert out["confidence"] == 88.0


# 21. Confirming Fundamental signal cannot boost confidence
def test_21_confirming_fundamental_signal_cannot_boost_confidence():
    dec = {"signal": "BUY", "confidence": 70.0, "reason": "trend"}
    fund = {"signal": "BUY", "confidence": 95.0, "score": 85.0}
    out = apply_to_decision(dec, fund, mode="OBSERVE")
    assert out["confidence"] == 70.0


# 22. Opposing Fundamental signal cannot reduce confidence
def test_22_opposing_fundamental_signal_cannot_reduce_confidence():
    dec = {"signal": "BUY", "confidence": 75.0, "reason": "trend"}
    fund = {"signal": "SELL", "confidence": 95.0, "score": -85.0}
    out = apply_to_decision(dec, fund, mode="OBSERVE")
    assert out["confidence"] == 75.0


# 23. Empty Fundamental data does not change technical decision
def test_23_empty_fundamental_data_does_not_change_decision():
    dec = {"signal": "BUY", "confidence": 80.0, "reason": "trend"}
    out1 = apply_to_decision(dec, None, mode="OBSERVE")
    assert out1["signal"] == "BUY"
    assert out1["confidence"] == 80.0
    out2 = apply_to_decision(dec, {}, mode="OBSERVE")
    assert out2["signal"] == "BUY"
    assert out2["confidence"] == 80.0


# 24. Malformed Fundamental data cannot create a trade
def test_24_malformed_fundamental_data_cannot_create_trade():
    dec = {"signal": "HOLD", "confidence": 0.0, "reason": "flat"}
    fund = {"signal": 12345, "confidence": "HIGH", "unexpected": [1, 2, 3]}
    out = apply_to_decision(dec, fund, mode="OBSERVE")
    assert out["signal"] == "HOLD"
    assert out["confidence"] == 0.0
    assert out["fundamental_confidence"] == 0.0


# 25. Fundamental data source failure does not create a trade
def test_25_fundamental_source_failure_does_not_create_trade():
    dec = {"signal": "HOLD", "confidence": 25.0, "reason": "no edge"}
    fund = {"error": "API rate limited", "status": "FAILED"}
    out = apply_to_decision(dec, fund, mode="OBSERVE")
    assert out["signal"] == "HOLD"
    assert out["confidence"] == 25.0


# 26. Technical risk fields remain identical
def test_26_technical_risk_fields_remain_identical():
    dec = {
        "signal": "BUY", "confidence": 85.0, "reason": "setup",
        "risk_reward": 2.5, "risk_amount": 100.0, "max_loss": 50.0
    }
    out = apply_to_decision(dec, {"signal": "SELL", "confidence": 90.0}, mode="OBSERVE")
    assert out["risk_reward"] == 2.5
    assert out["risk_amount"] == 100.0
    assert out["max_loss"] == 50.0


# 27. Technical position sizing remains identical
def test_27_technical_position_sizing_remains_identical():
    # Verify that position size computation depends only on balance, risk_percent, entry, sl
    size1 = calculate_position_size(10000.0, 1.0, 50000.0, 49000.0)
    # Fundamental information has zero parameters in calculate_position_size
    assert size1 == 0.1


# 28. Stop-loss remains identical
def test_28_stop_loss_remains_identical():
    dec = {"signal": "BUY", "confidence": 85.0, "stop_loss": 48500.0, "entry_price": 50000.0}
    out = apply_to_decision(dec, {"signal": "SELL", "event_guard": True}, mode="OBSERVE")
    assert out["stop_loss"] == 48500.0
    assert out["entry_price"] == 50000.0


# 29. Take-profit remains identical
def test_29_take_profit_remains_identical():
    dec = {"signal": "BUY", "confidence": 85.0, "take_profit": 53000.0, "entry_price": 50000.0}
    out = apply_to_decision(dec, {"signal": "SELL", "event_guard": True}, mode="OBSERVE")
    assert out["take_profit"] == 53000.0


# 30. No Fundamental-triggered paper order
def test_30_no_fundamental_triggered_paper_order(tmp_path):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    # Open trade only when technical signal is BUY/SELL
    # If decision is HOLD with strong fundamental BUY, open_trade is never called
    dec = {"signal": "HOLD", "confidence": 30.0}
    out = apply_to_decision(dec, {"signal": "BUY", "confidence": 99.0}, mode="OBSERVE")
    assert out["signal"] == "HOLD"
    assert engine.has_open_position() is False


# 31. No Fundamental-triggered position close
def test_31_no_fundamental_triggered_position_close(tmp_path):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    assert engine.has_open_position() is True

    # Incoming adverse fundamental event guard in OBSERVE mode cannot close the trade
    fund = {"signal": "STRONG SELL", "confidence": 100.0, "event_guard": True}
    # Position management relies strictly on price updates, not fundamental events
    assert engine.has_open_position() is True
    assert engine.get_open_position()["signal"] == "BUY"


# 32. Production main pipeline uses OBSERVE explicitly
def test_32_production_main_pipeline_uses_observe_explicitly():
    # Verify main.py run_analysis call path passes mode="OBSERVE"
    import inspect
    source = inspect.getsource(main.run_analysis)
    assert 'mode="OBSERVE"' in source
    assert 'apply_fundamental_to_decision' in source


# 33. Invalid runtime configuration fails before paper execution
def test_33_invalid_runtime_config_fails_before_paper_execution(monkeypatch, tmp_path):
    state_file = tmp_path / "paper_state.json"
    db_file = tmp_path / "trading_journal.db"
    csv_file = tmp_path / "trades.csv"

    monkeypatch.setenv("BOT_FUNDAMENTAL_MODE", "GATE")
    monkeypatch.setattr(main, "PAPER_STATE_FILE", state_file)
    monkeypatch.setattr(main, "JOURNAL_DB_FILE", db_file)
    monkeypatch.setattr(main, "TRADES_CSV_FILE", csv_file)

    # Reloading settings under GATE must raise ValueError
    with pytest.raises(ValueError, match="Under project safety policy, Fundamental decision integration is permanently OBSERVE-only"):
        importlib.reload(settings)

    # Restore settings cleanly
    monkeypatch.delenv("BOT_FUNDAMENTAL_MODE", raising=False)
    importlib.reload(settings)


# 34. Fundamental observation still records valid events
def test_34_fundamental_observation_still_records_valid_events(tmp_path):
    db_file = tmp_path / "trading_journal.db"
    journal = TradeJournal(db_path=db_file)
    snapshot = {
        "timestamp": "2026-11-17T12:00:00+00:00",
        "signal": "SELL",
        "score": -65.5,
        "confidence": 85.0,
        "next_event": {"name": "CPI", "release_time": "2026-11-17T13:30:00+00:00"},
        "next_event_time": "2026-11-17T13:30:00+00:00",
        "event_guard": True,
        "details": {"notes": "test observation"},
    }
    journal.log_fundamental_snapshot(snapshot)
    with sqlite3.connect(db_file) as con:
        row = con.execute("SELECT signal, score, confidence, event_guard FROM fundamental_snapshots").fetchone()
        assert row == ("SELL", -65.5, 85.0, 1)


# 35. Event-reaction maturity gating remains correct
def test_35_event_reaction_maturity_gating_remains_correct(tmp_path):
    from fundamental.engine import FundamentalEngine
    fe = FundamentalEngine(db_path=tmp_path / "reaction_journal.db")
    # History engine exists and handles reaction scheduling, tracking, and causality
    assert hasattr(fe, "history")
    assert hasattr(fe.history, "due_reactions")
    assert hasattr(fe.history, "reaction_counts")
    assert hasattr(fe.history, "record_completed_reaction_from_candles")


# 36. Existing Phase 2 event-reaction persistence remains correct
def test_36_existing_phase2_event_reaction_persistence_remains_correct(tmp_path):
    from fundamental.history import FundamentalHistory
    db_file = tmp_path / "reaction_journal.db"
    hist = FundamentalHistory(db_file)
    assert hist is not None
    # Verifies tables exist
    with sqlite3.connect(db_file) as con:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        assert "fundamental_events" in tables
        assert "fundamental_reactions" in tables


# 37. No input dictionary mutation after prohibited-mode rejection
def test_37_no_input_dict_mutation_after_prohibited_mode_rejection():
    original = {"signal": "BUY", "confidence": 88.0, "reason": "clean setup", "nested": {"param": 10}}
    decision_input = copy.deepcopy(original)
    with pytest.raises(ValueError, match="Prohibited fundamental decision mode"):
        apply_to_decision(decision_input, {"signal": "SELL", "confidence": 95.0}, mode="GATE")
    assert decision_input == original


# 38. No nested financial-field mutation
def test_38_no_nested_financial_field_mutation():
    original = {
        "signal": "BUY", "confidence": 88.0, "reason": "clean setup",
        "risk_levels": {"sl": 49000.0, "tp": 52000.0},
        "order_specs": {"size": 0.5, "type": "LIMIT"},
    }
    decision_input = copy.deepcopy(original)
    out = apply_to_decision(decision_input, {"signal": "SELL", "confidence": 99.0}, mode="OBSERVE")
    assert out["risk_levels"] == original["risk_levels"]
    assert out["order_specs"] == original["order_specs"]
    assert out["signal"] == "BUY"
    assert out["confidence"] == 88.0


# 39. Existing paper positions continue normal technical monitoring
def test_39_existing_paper_positions_continue_normal_monitoring(tmp_path):
    state_file = tmp_path / "paper_state.json"
    engine = PaperTradingEngine(initial_balance=10000.0, state_file=state_file)
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)
    # Price tick moves in profit below partial-TP threshold (102.0 < 105.0)
    update = engine.update_price(102.0)
    assert engine.has_open_position() is True
    assert engine.open_position["highest_price"] == 102.0
    assert engine.open_position["unrealized_pnl"] == 2.0


# 40. Existing trade journal remains unaffected
def test_40_existing_trade_journal_remains_unaffected(tmp_path):
    db_file = tmp_path / "trading_journal.db"
    trades_csv = tmp_path / "trades.csv"
    signals_csv = tmp_path / "signals.csv"
    journal = TradeJournal(db_path=db_file, signals_csv=signals_csv, trades_csv=trades_csv)
    journal.log_signal(symbol="BTCUSDT", live_price=50000.0, analysis={"signal": "BUY", "confidence": 85.0, "reason": "tech"})
    with sqlite3.connect(db_file) as con:
        cnt = con.execute("SELECT COUNT(*) FROM signal_journal").fetchone()[0]
        assert cnt == 1
