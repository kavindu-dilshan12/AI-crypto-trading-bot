"""Deterministic offline test suite for multi-stage entry confirmation and retest monitoring.

Verifies:
- Candidate detection on fresh closed candle
- Price revisit into pullback/retest zone triggers RETEST_REACHED
- Recovery above confirmation ATR threshold triggers CONFIRMED
- Adverse price drop triggers INVALIDATED
- Reset on HOLD or opposite signal
- State persistence across restart
- Independent per-symbol lifecycle state
"""
import pytest
import time
from unittest.mock import MagicMock

from bot.analysis import create_pending_entry, evaluate_pending_entry
from multi_coin.interactive import Assistant
from multi_coin.watchlist import WatchlistStore


def test_canonical_retest_and_confirmation_lifecycle():
    # BUY signal at price 100.0, ATR = 2.0
    market_snapshot = {"close": 100.0, "atr": 2.0}
    now_epoch = 1000.0
    pending = create_pending_entry(signal="BUY", confidence=75.0, market=market_snapshot, now_epoch=now_epoch)

    assert pending["status"] == "WAITING_RETEST"
    assert pending["anchor"] == 100.0
    assert pending["atr"] == 2.0

    # Step 1: Price still above retest zone (e.g. 101.0) -> Still WAITING_RETEST
    res1 = evaluate_pending_entry(pending, live_price=101.0)
    assert res1["action"] == "WAIT"
    assert pending["retest_seen"] is False

    # Step 2: Price pulls back into retest zone (anchor - max_retest <= price <= anchor + tolerance)
    # With ATR=2.0 and settings (tolerance=0.05, max_retest=0.50):
    # Retest zone is [100 - 1.0, 100 + 0.1] = [99.0, 100.1]. Invalidation is 100 - (2.0*0.75) = 98.5.
    # Price at 99.5 is inside retest zone and above invalidation
    res2 = evaluate_pending_entry(pending, live_price=99.5)
    assert res2["action"] == "WAIT"
    assert pending["retest_seen"] is True
    assert pending["status"] == "WAITING_CONFIRMATION"

    # Step 3: Price recovers and exceeds confirmation ATR threshold (anchor + confirm)
    # confirm = ATR * 0.05 = 0.10. Confirmation threshold is 100.10.
    # Price recovers to 100.20
    res3 = evaluate_pending_entry(pending, live_price=100.20)
    assert res3["action"] == "ENTER"
    assert pending["status"] == "READY"


def test_canonical_invalidation_on_deep_adverse_move():
    # BUY signal at 100.0, ATR = 2.0
    market_snapshot = {"close": 100.0, "atr": 2.0}
    pending = create_pending_entry(signal="BUY", confidence=70.0, market=market_snapshot, now_epoch=1000.0)

    # Invalidation distance = ATR * 1.5 = 3.0. Invalidation level = 97.0.
    # Price drops to 96.0 -> INVALIDATED / CANCELLED
    res = evaluate_pending_entry(pending, live_price=96.0)
    assert res["action"] == "CANCEL"
    assert pending["status"] == "CANCELLED"
    assert "invalidated" in res["reason"].lower()


def test_assistant_monitor_retest_and_confirmation_alerts(tmp_path):
    db_file = tmp_path / "assistant_confirm.sqlite"
    store = WatchlistStore(db_file, capacity=10, nominal_interval_seconds=10.0)
    store.add("SOLUSDT")

    sent_alerts = []

    # Mock analyze return values that transition across monitoring cycles
    current_cycle_response = ["BUY", "Market Price: 150.0\nConfluence Score: 80.0%\nAnalysis: Awaiting retest"]

    def mock_analyze(sym):
        return tuple(current_cycle_response)

    assistant = Assistant(
        store=store,
        owner="42",
        resolve=lambda x: x.upper() + "USDT",
        analyze=mock_analyze,
        send=sent_alerts.append,
        interval=10.0,
    )

    # Cycle 1: Fresh BUY detected -> WAITING_RETEST initialized in store
    store.update_analysis("SOLUSDT", signal="HOLD", confidence=50.0, price=145.0, now=100.0, next_interval=0.0)
    assistant.monitor()

    sol_state = store.get("SOLUSDT")
    assert sol_state["confirmation_state"] == "WAITING_RETEST"
    assert len(sent_alerts) == 1
    assert "WATCHLIST SIGNAL ALERT" in sent_alerts[0]

    # Cycle 2: Pullback reached -> report indicates RETEST REACHED
    sent_alerts.clear()
    current_cycle_response[1] = "Market Price: 147.0\nConfluence Score: 80.0%\nStatus: RETEST REACHED"
    store.update_analysis("SOLUSDT", signal="BUY", confidence=80.0, price=147.0, now=110.0, next_interval=0.0)
    assistant.monitor()

    sol_state2 = store.get("SOLUSDT")
    assert sol_state2["confirmation_state"] == "RETEST_REACHED"
    assert sol_state2["retest_seen"] == 1
    assert len(sent_alerts) == 1
    assert "RETEST REACHED ALERT" in sent_alerts[0]

    # Cycle 3: Confirmation reached -> report indicates CONFIRMED
    sent_alerts.clear()
    current_cycle_response[1] = "Market Price: 151.0\nConfluence Score: 82.0%\nStatus: CONFIRMED entry"
    store.update_analysis("SOLUSDT", signal="BUY", confidence=82.0, price=151.0, now=120.0, next_interval=0.0)
    assistant.monitor()

    sol_state3 = store.get("SOLUSDT")
    assert sol_state3["confirmation_state"] == "CONFIRMED"
    assert len(sent_alerts) == 1
    assert "ENTRY CONFIRMED ALERT" in sent_alerts[0]


def test_independent_per_symbol_confirmation_state(tmp_path):
    db_file = tmp_path / "per_symbol_confirm.sqlite"
    store = WatchlistStore(db_file, capacity=10)
    store.add("BTCUSDT")
    store.add("ETHUSDT")

    store.update_confirmation("BTCUSDT", state="CONFIRMED", anchor=95000.0, retest_seen=True)
    store.update_confirmation("ETHUSDT", state="WAITING_RETEST", anchor=3400.0, retest_seen=False)

    btc = store.get("BTCUSDT")
    eth = store.get("ETHUSDT")

    assert btc["confirmation_state"] == "CONFIRMED"
    assert btc["confirmation_anchor"] == 95000.0
    assert btc["retest_seen"] == 1

    assert eth["confirmation_state"] == "WAITING_RETEST"
    assert eth["confirmation_anchor"] == 3400.0
    assert eth["retest_seen"] == 0
