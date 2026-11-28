from __future__ import annotations

from pathlib import Path

import pandas as pd

from fundamental.engine import apply_to_decision
from fundamental.scoring import event_score
from lifecycle.signal_store import SignalLifecycleStore
from paper_trading.engine import PaperTradingEngine


def _sell(paper: PaperTradingEngine):
    opened = paper.open_trade(
        signal="SELL", entry_price=100.0, stop_loss=102.0, take_profit=96.0,
        position_size=10.0, confidence=90.0, risk_reward=2.0,
        signal_id="SIG-TEST", signal_generated_at="2026-01-01T00:00:00+00:00",
        signal_fingerprint="abc",
    )
    assert opened["success"]


def test_reconciliation_closes_trade_when_final_tp_was_touched_offline():
    paper = PaperTradingEngine(10000)
    _sell(paper)
    candles = pd.DataFrame([
        {"Open Time": pd.Timestamp("2026-01-01 00:01", tz="UTC"), "Close Time": pd.Timestamp("2026-01-01 00:02", tz="UTC"),
         "Open": 98.0, "High": 98.2, "Low": 95.9, "Close": 96.2}
    ])
    result = paper.reconcile_candles(candles)
    assert result["status"] == "CLOSED"
    assert not paper.has_open_position()
    assert len(paper.get_trade_history()) == 1
    assert paper.get_trade_history()[0]["close_reason"].startswith("RECONCILED_")


def test_reconciliation_same_candle_stop_and_target_is_conservative():
    paper = PaperTradingEngine(10000)
    _sell(paper)
    result = paper.process_candle({
        "Open Time": pd.Timestamp("2026-01-01 00:01", tz="UTC"),
        "Close Time": pd.Timestamp("2026-01-01 00:02", tz="UTC"),
        "Open": 100.0, "High": 103.0, "Low": 95.0, "Close": 99.0,
    })
    assert result["status"] == "CLOSED"
    assert result["reason"] == "RECONCILED_STOP_AMBIGUOUS"
    assert paper.get_trade_history()[0]["exit_price"] == 102.0


def test_signal_generated_time_survives_restart(tmp_path: Path):
    path = tmp_path / "signals.json"
    store = SignalLifecycleStore(path)
    sig = store.ensure_detected(
        symbol="BTCUSDT", side="SELL", primary_candle_time="2026-01-01T01:00:00+00:00",
        confidence=88.0, reason="test", strategy_version="v1",
    )
    generated = sig["generated_at"]
    restarted = SignalLifecycleStore(path)
    restored = restarted.active()
    assert restored["signal_id"] == sig["signal_id"]
    assert restored["generated_at"] == generated


def test_consumed_signal_fingerprint_is_blocked(tmp_path: Path):
    store = SignalLifecycleStore(tmp_path / "signals.json")
    sig = store.ensure_detected(symbol="BTCUSDT", side="SELL", primary_candle_time="2026-01-01T01:00:00Z", confidence=90, reason="x", strategy_version="v1")
    store.link_trade(1)
    store.close_active("TAKE_PROFIT", trade_id=1)
    again = store.ensure_detected(symbol="BTCUSDT", side="SELL", primary_candle_time="2026-01-01T01:00:00Z", confidence=90, reason="x", strategy_version="v1")
    assert again["blocked"] is True
    assert again["reason"] == "SIGNAL_ALREADY_TRADED"


def test_hot_core_cpi_pre_release_maps_to_btc_sell_context():
    event = {"Event": "Core CPI MoM", "Forecast": "0.2%", "TEForecast": "0.4%", "Importance": 3}
    scored = event_score(event, pre_release=True)
    assert scored["score"] < 0
    assert scored["category"] == "INFLATION"


def test_fundamental_observe_does_not_change_direction():
    decision = {"signal": "BUY", "confidence": 80.0, "reason": "technical"}
    fundamental = {"signal": "SELL", "confidence": 95.0, "event_guard": False}
    out = apply_to_decision(decision, fundamental, mode="OBSERVE")
    assert out["signal"] == "BUY"
    assert out["confidence"] == 80.0


def test_fundamental_gate_blocks_strong_opposite_signal():
    decision = {"signal": "BUY", "confidence": 84.0, "reason": "technical"}
    fundamental = {"signal": "SELL", "confidence": 90.0, "event_guard": False}
    import pytest
    with pytest.raises(ValueError, match="Prohibited fundamental decision mode"):
        apply_to_decision(decision, fundamental, mode="GATE")
    assert decision["signal"] == "BUY"
    assert decision["confidence"] == 84.0


def test_fundamental_event_guard_blocks_new_direction_in_gate_mode():
    decision = {"signal": "SELL", "confidence": 88.0, "reason": "technical"}
    fundamental = {"signal": "SELL", "confidence": 80.0, "event_guard": True}
    # In OBSERVE mode, event_guard cannot change SELL to HOLD
    out = apply_to_decision(decision, fundamental, mode="OBSERVE")
    assert out["signal"] == "SELL"
    assert out["confidence"] == 88.0
    import pytest
    with pytest.raises(ValueError, match="Prohibited fundamental decision mode"):
        apply_to_decision(decision, fundamental, mode="GATE")
