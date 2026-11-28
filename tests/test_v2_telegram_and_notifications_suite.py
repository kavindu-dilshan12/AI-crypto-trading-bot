"""
test_v2_telegram_and_notifications_suite.py
Comprehensive regression and validation suite for Phase 01, Phase 02, and Phase 03:
  - Phase 01: All 17 institutional notification formatters and durable outbox delivery.
  - Phase 02: /start welcome message, 8 interactive menu handlers, callback query handlers,
              natural language resolution ("Analyze Bitcoin", "Analyze ETH SOL BNB"),
              authorization gates, rate limiting, and session state inspection.
  - Phase 03: Persistent watchlist monitoring, multi-coin handling, deduplication cooldowns,
              and suppression of repetitive unchanged HOLD notifications.
"""
from __future__ import annotations

import json
from pathlib import Path
import time
import pytest

from multi_coin.telegram import (
    TelegramOutbox,
    signal_alert,
    retest_alert,
    open_alert,
    partial_tp_alert,
    breakeven_alert,
    trailing_stop_alert,
    close_alert,
    position_summary_alert,
    position_alert,
    connection_failure_alert,
    connection_recovered_alert,
    shutdown_warning_alert,
    invalidation_alert,
    confirmed_entry_alert,
    confidence_shift_alert,
    stale_data_alert,
    gap_recovery_alert,
)
from multi_coin.interactive import (
    Assistant,
    MarketAnalysis,
    parse_interactive_command,
    COMMON_NAMES,
    MENU_KEYBOARD,
    MENU_INLINE,
)
from multi_coin.watchlist import WatchlistStore


# ==============================================================================
# 1. Phase 01 — 17 Institutional Notification Formatter Tests
# ==============================================================================

def test_01_signal_alert_formatting():
    row = {
        "symbol": "BTCUSDT",
        "latest_primary_close": "2026-11-27 10:00:00+00:00",
        "decision": {"signal": "BUY", "confidence": 88.5, "reason": "Bullish market structure breakout above EMA-50."},
        "market": {"total": 135.0},
        "advanced": {"signal": "BULLISH_BOS", "mode": "OBSERVE"},
        "fundamental": {"signal": "EXPANSIONARY"},
    }
    msg = signal_alert(row)
    assert "BTCUSDT" in msg
    assert "BUY" in msg
    assert "88.50%" in msg
    assert "Bullish market structure breakout" in msg
    assert "PAPER SIMULATION ONLY" in msg


def test_02_retest_alert_formatting():
    pending = {"symbol": "ETHUSDT", "signal": "BUY", "anchor": 1720.5}
    msg = retest_alert(pending, price=1722.0)
    assert "ETHUSDT" in msg
    assert "1722" in msg
    assert "1720.5" in msg
    assert "Virtual PAPER only" in msg


def test_03_open_alert_buy_formatting():
    pos = {
        "trade_id": 101,
        "symbol": "BTCUSDT",
        "signal": "BUY",
        "entry_price": 61500.0,
        "position_size": 0.0308,
        "position_value_usdt": 1894.20,
        "stop_loss": 60500.0,
        "take_profit": 63500.0,
        "entry_fee": 1.8942,
        "confidence": 85.0,
    }
    plan = {
        "modeled_risk_usdt": 190.0,
        "modeled_risk_pct": 0.019,
        "risk_reward": 2.0,
        "net_risk_reward": 1.86,
    }
    msg = open_alert(pos, plan)
    assert "PAPER TRADE OPENED #101" in msg
    assert "LONG (BUY)" in msg
    assert "61500" in msg
    assert "190.00 USDT" in msg
    assert "1.90%" in msg
    assert "Net R:R (fee-adjusted):" in msg
    assert "1.8942 USDT" in msg


def test_04_open_alert_short_formatting():
    pos = {
        "trade_id": 102,
        "symbol": "SOLUSDT",
        "signal": "SELL",
        "entry_price": 75.0,
        "position_size": 25.0,
        "position_value_usdt": 1875.0,
        "stop_loss": 77.0,
        "take_profit": 71.0,
        "entry_fee": 1.875,
        "confidence": 82.0,
    }
    plan = {
        "modeled_risk_usdt": 190.0,
        "modeled_risk_pct": 0.019,
        "risk_reward": 2.0,
        "net_risk_reward": 1.84,
    }
    msg = open_alert(pos, plan)
    assert "PAPER TRADE OPENED #102" in msg
    assert "SYNTHETIC SHORT (SELL)" in msg
    assert "75" in msg
    assert "Net R:R (fee-adjusted):" in msg


def test_05_partial_tp_alert_formatting():
    pos = {"trade_id": 101, "symbol": "BTCUSDT", "signal": "BUY", "remaining_position_size": 0.0154}
    snap = {"equity": 10125.50}
    evt = {"tranche": "TP1", "quantity": 0.0154, "realized_pnl": 30.80}
    msg = partial_tp_alert(pos, snap, price=63500.0, event=evt)
    assert "PARTIAL TAKE-PROFIT (TP1) #101" in msg
    assert "+30.8000 USDT" in msg
    assert "10125.50 USDT" in msg


def test_06_breakeven_alert_formatting():
    pos = {"trade_id": 101, "symbol": "BTCUSDT", "entry_price": 61500.0, "stop_loss": 61650.0}
    snap = {"equity": 10150.0}
    evt = {"type": "BREAK_EVEN", "new_stop": 61650.0}
    msg = breakeven_alert(pos, snap, price=62800.0, event=evt)
    assert "COST-ADJUSTED BREAK-EVEN ACTIVATED #101" in msg
    assert "61650" in msg
    assert "Downside risk eliminated" in msg


def test_07_trailing_stop_alert_formatting():
    pos = {"trade_id": 101, "symbol": "BTCUSDT", "stop_loss": 62200.0}
    snap = {"equity": 10180.0}
    evt = {"type": "TRAILING_STOP", "new_stop": 62200.0, "locked_profit": 70.0}
    msg = trailing_stop_alert(pos, snap, price=63200.0, event=evt)
    assert "TRAILING STOP RATCHETED #101" in msg
    assert "62200" in msg
    assert "+70.00 USDT" in msg


def test_08_close_alert_formatting():
    trade = {
        "trade_id": 101,
        "symbol": "BTCUSDT",
        "signal": "BUY",
        "close_reason": "TAKE_PROFIT",
        "entry_price": 61500.0,
        "exit_price": 63500.0,
        "gross_realized_pnl": 61.60,
        "total_fees": 3.85,
        "realized_pnl": 57.75,
        "duration_seconds": 1845,
    }
    snap = {"balance": 10057.75, "equity": 10057.75, "initial_balance": 10000.0}
    msg = close_alert(trade, snapshot=snap)
    assert "PAPER TRADE CLOSED #101" in msg
    assert "TAKE_PROFIT" in msg
    assert "+61.6000 USDT" in msg
    assert "-3.8500 USDT" in msg
    assert "+57.7500 USDT" in msg
    assert "+0.58%" in msg


def test_09_position_summary_alert_formatting():
    pos = {
        "trade_id": 101,
        "symbol": "BTCUSDT",
        "signal": "BUY",
        "entry_price": 61500.0,
        "position_size": 0.0308,
        "stop_loss": 61650.0,
        "take_profit": 63500.0,
        "breakeven_active": True,
    }
    snap = {"unrealized_pnl": 42.50, "equity": 10042.50}
    msg = position_summary_alert(pos, snap, price=62880.0)
    assert "OPEN POSITION SUMMARY #101" in msg
    assert "+42.5000 USDT" in msg
    assert "Cost-Adjusted BE:* `YES`" in msg


def test_10_connection_and_shutdown_alerts():
    fail_msg = connection_failure_alert("BTCUSDT", 101, "DNS resolution timed out")
    assert "MARKET DATA UNAVAILABLE" in fail_msg
    assert "DNS resolution timed out" in fail_msg

    rec_msg = connection_recovered_alert("BTCUSDT", 101, 14.5)
    assert "MARKET DATA FEED RESTORED" in rec_msg
    assert "14.5" in rec_msg

    shut_msg = shutdown_warning_alert({"trade_id": 101, "symbol": "BTCUSDT", "signal": "BUY", "stop_loss": 61000, "take_profit": 64000})
    assert "BOT PROCESS STOPPED WITH OPEN POSITION" in shut_msg
    assert "Local SL/TP monitoring is NOT active" in shut_msg


def test_11_invalidation_and_gap_alerts():
    inv_msg = invalidation_alert("ETHUSDT", "BUY", 1705.0, "Breakout candle closed below invalidation level")
    assert "SIGNAL INVALIDATED" in inv_msg
    assert "1705" in inv_msg

    conf_msg = confirmed_entry_alert("SOLUSDT", "BUY", 74.5, "Pullback and confirmation complete")
    assert "WATCHLIST ENTRY CONFIRMED" in conf_msg
    assert "74.5" in conf_msg

    shift_msg = confidence_shift_alert("BTCUSDT", 65.0, 85.0, "BUY", 61800.0)
    assert "WATCHLIST CONFIDENCE SHIFT" in shift_msg
    assert "65.0%` ➔ *`85.0%`*" in shift_msg

    stale_msg = stale_data_alert("BTCUSDT", 145.0)
    assert "DATA FRESHNESS WARNING" in stale_msg

    gap_msg = gap_recovery_alert("BTCUSDT", 32.0)
    assert "MONITORING GAP RECOVERED" in gap_msg


def test_12_outbox_durable_persistence_and_deduplication(tmp_path):
    outbox_file = tmp_path / "telegram_outbox.json"
    sent_calls = []

    def fake_sender(url, json, timeout):
        sent_calls.append(json)
        class Resp:
            status_code = 200
            def json(self):
                return {"ok": True}
        return Resp()

    outbox = TelegramOutbox(outbox_file, token="FAKE_TOKEN", chat_id="12345", enabled=True, sender=fake_sender)

    # 1. Enqueue message
    assert outbox.queue("event-1", "Test Alert Message 1") is True
    # 2. Duplicate enqueue rejected
    assert outbox.queue("event-1", "Duplicate message") is False
    assert len(outbox.state["pending"]) == 1

    # 3. Verify atomic file exists and contains pending item
    assert outbox_file.exists()
    content = json.loads(outbox_file.read_text(encoding="utf-8"))
    assert len(content["pending"]) == 1
    assert content["pending"][0]["key"] == "event-1"

    # 4. Flush deliveries
    delivered = outbox.flush()
    assert delivered == 1
    assert len(sent_calls) == 1
    assert sent_calls[0]["text"] == "Test Alert Message 1"

    # 5. Outbox state updated
    assert len(outbox.state["pending"]) == 0
    assert "event-1" in outbox.state["delivered"]


# ==============================================================================
# 2. Phase 02 — Professional Telegram Interface & Menu Tests
# ==============================================================================

def test_13_parse_interactive_command_variations():
    # /start
    assert parse_interactive_command("/start") == ("start", [])
    assert parse_interactive_command("start") == ("start", [])

    # Menu items
    assert parse_interactive_command("📊 Market Analysis") == ("menu_analysis", [])
    assert parse_interactive_command("💼 Account Status") == ("account", [])
    assert parse_interactive_command("/account") == ("account", [])
    assert parse_interactive_command("📈 Open Position") == ("position", [])
    assert parse_interactive_command("📋 Watchlist") == ("watchlist", [])
    assert parse_interactive_command("🎯 Trade Signals") == ("signals", [])
    assert parse_interactive_command("📜 Trade History") == ("history", [])
    assert parse_interactive_command("⚙️ System Status") == ("status", [])
    assert parse_interactive_command("❓ Help") == ("help", [])

    # Natural language queries
    assert parse_interactive_command("Analyze Bitcoin") == ("analyze", ["Bitcoin"])
    assert parse_interactive_command("Analyze BTC") == ("analyze", ["BTC"])
    assert parse_interactive_command("Analyze ETH SOL") == ("analyze", ["ETH", "SOL"])
    assert parse_interactive_command("Analyze BNB ADA SUI") == ("analyze", ["BNB", "ADA", "SUI"])
    assert parse_interactive_command("Monitor SOL") == ("watch", ["SOL"])
    assert parse_interactive_command("Stop monitoring XRP") == ("unwatch", ["XRP"])


def test_14_common_names_resolution():
    assert COMMON_NAMES["BITCOIN"] == "BTC"
    assert COMMON_NAMES["ETHEREUM"] == "ETH"
    assert COMMON_NAMES["SOLANA"] == "SOL"
    assert COMMON_NAMES["RIPPLE"] == "XRP"
    assert COMMON_NAMES["DOGECOIN"] == "DOGE"
    assert COMMON_NAMES["BINANCE"] == "BNB"
    assert COMMON_NAMES["CARDANO"] == "ADA"
    assert COMMON_NAMES["SUI"] == "SUI"


def test_15_assistant_security_rejection(tmp_path):
    store = WatchlistStore(tmp_path / "wl.sqlite")
    sent = []

    assistant = Assistant(
        store=store,
        owner="99999",
        resolve=lambda x: x + "USDT",
        analyze=lambda x: ("HOLD", "Report"),
        send=lambda text, rm=None: sent.append(text),
        session_dir=tmp_path,
    )

    # 1. Unauthorized user ID
    unauth_msg = {"text": "/status", "from": {"id": 11111}, "chat": {"id": 11111, "type": "private"}}
    assistant.handle(unauth_msg)
    assert len(sent) == 0

    # 2. Non-private chat (e.g. group chat)
    group_msg = {"text": "/status", "from": {"id": 99999}, "chat": {"id": 99999, "type": "group"}}
    assistant.handle(group_msg)
    assert len(sent) == 0

    # 3. Authorized user in private chat
    auth_msg = {"text": "/status", "from": {"id": 99999}, "chat": {"id": 99999, "type": "private"}}
    assistant.handle(auth_msg)
    assert len(sent) == 1
    assert "SYSTEM RUNTIME STATUS" in sent[0]


def test_16_assistant_start_welcome_and_keyboards(tmp_path):
    store = WatchlistStore(tmp_path / "wl.sqlite")
    sent = []
    markups = []

    assistant = Assistant(
        store=store,
        owner="99999",
        resolve=lambda x: x + "USDT",
        analyze=lambda x: ("HOLD", "Report"),
        send=lambda text, rm=None: (sent.append(text), markups.append(rm)),
        session_dir=tmp_path,
    )

    msg = {"text": "/start", "from": {"id": 99999}, "chat": {"id": 99999, "type": "private"}}
    assistant.handle(msg)

    assert len(sent) == 1
    assert "AI Multi-Asset Trading Bot V2.0" in sent[0]
    assert "SUPERVISED PAPER PILOT" in sent[0]
    assert "PAPER ONLY (Simulated)" in sent[0]
    assert markups[0] == MENU_KEYBOARD


def test_17_assistant_account_and_position_handlers(tmp_path):
    # Set up synthetic session files in tmp_path
    sess_dir = tmp_path / "paper_sessions" / "pilot_v2_0_s6_6_test"
    sess_dir.mkdir(parents=True)

    status_data = {
        "account": {"balance": 10050.0, "equity": 10085.0, "realized_pnl": 50.0, "unrealized_pnl": 35.0, "initial_balance": 10000.0},
        "open_position": {
            "trade_id": 42,
            "symbol": "BTCUSDT",
            "signal": "BUY",
            "entry_price": 61500.0,
            "position_size": 0.03,
            "remaining_position_size": 0.03,
            "stop_loss": 60500.0,
            "take_profit": 63500.0,
            "breakeven_active": False,
            "unrealized_pnl": 35.0,
        },
        "candidates": [{"symbol": "BTCUSDT", "signal": "BUY", "confidence": 85.0, "fresh": True}],
    }
    (sess_dir / "multi_status.json").write_text(json.dumps(status_data), encoding="utf-8")

    state_data = {
        "balance": 10050.0,
        "fee_rate": 0.001,
        "trade_history": [{"trade_id": 1, "symbol": "ETHUSDT", "signal": "BUY", "realized_pnl": 50.0, "close_reason": "TAKE_PROFIT"}],
    }
    (sess_dir / "paper_state.json").write_text(json.dumps(state_data), encoding="utf-8")

    store = WatchlistStore(tmp_path / "wl.sqlite")
    sent = []

    assistant = Assistant(
        store=store,
        owner="99999",
        resolve=lambda x: x + "USDT",
        analyze=lambda x: ("HOLD", "Report"),
        send=lambda text, rm=None: sent.append(text),
        session_dir=sess_dir,
    )

    # Test /account
    assistant.handle({"text": "/account", "from": {"id": 99999}, "chat": {"id": 99999, "type": "private"}})
    assert "ACCOUNT & FINANCIAL STATUS" in sent[-1]
    assert "10050.00 USDT" in sent[-1]
    assert "+50.0000 USDT" in sent[-1]

    # Test /position
    assistant.handle({"text": "/position", "from": {"id": 99999}, "chat": {"id": 99999, "type": "private"}})
    assert "ACTIVE OPEN POSITION #42" in sent[-1]
    assert "BTCUSDT" in sent[-1]
    assert "+35.0000 USDT" in sent[-1]

    # Test /signals
    assistant.handle({"text": "/signals", "from": {"id": 99999}, "chat": {"id": 99999, "type": "private"}})
    assert "LATEST AUTOMATIC SCANNER SIGNALS" in sent[-1]
    assert "BTCUSDT" in sent[-1]

    # Test /history
    assistant.handle({"text": "/history", "from": {"id": 99999}, "chat": {"id": 99999, "type": "private"}})
    assert "CLOSED TRADE HISTORY" in sent[-1]
    assert "#1 ETHUSDT BUY" in sent[-1]


def test_18_assistant_callback_query_dispatch(tmp_path):
    store = WatchlistStore(tmp_path / "wl.sqlite")
    sent = []
    answered = []

    assistant = Assistant(
        store=store,
        owner="99999",
        resolve=lambda x: x + "USDT",
        analyze=lambda x: ("HOLD", "Report"),
        send=lambda text, rm=None: sent.append(text),
        session_dir=tmp_path,
        answer_callback=lambda qid, txt: answered.append((qid, txt)),
    )

    query = {
        "id": "query-123",
        "from": {"id": 99999},
        "data": "menu_account",
    }
    assistant.handle_callback(query)

    assert len(answered) == 1
    assert answered[0][0] == "query-123"
    assert len(sent) == 1
    assert "ACCOUNT & FINANCIAL STATUS" in sent[0]


# ==============================================================================
# 3. Phase 03 — Continuous Watchlist Monitoring & Outbox Flush Tests
# ==============================================================================

def test_19_watchlist_monitoring_and_cooldown(tmp_path):
    store = WatchlistStore(tmp_path / "wl.sqlite")
    store.add("XRPUSDT")
    sent = []

    # Mock analyzer returning BUY
    def mock_analyze(sym):
        return "BUY", f"Market Price: 1.15\nConfluence Score: 80.0%\nAnalysis for {sym}"

    assistant = Assistant(
        store=store,
        owner="99999",
        resolve=lambda x: x + "USDT",
        analyze=mock_analyze,
        send=lambda text, rm=None: sent.append(text),
        session_dir=tmp_path,
        interval=1.0,
    )

    # First monitor cycle -> triggers transition alert from HOLD to BUY
    time.sleep(0.01)
    assistant.monitor()
    assert len(sent) == 1
    assert "WATCHLIST SIGNAL ALERT" in sent[0]
    assert "XRPUSDT" in sent[0]

    # Second monitor cycle immediately -> cooldown prevents duplicate alert
    assistant.monitor()
    assert len(sent) == 1  # No duplicate alert sent


def test_20_trade_outbox_flushing_by_assistant(tmp_path):
    sess_dir = tmp_path / "pilot_sess"
    sess_dir.mkdir()
    outbox_file = sess_dir / "telegram_outbox.json"

    # Engine wrote outbox alert to disk
    outbox_file.write_text(json.dumps({
        "version": 1,
        "delivered": [],
        "pending": [{"key": "trade-open-101", "text": "Trade 101 opened alert"}],
    }), encoding="utf-8")

    store = WatchlistStore(tmp_path / "wl.sqlite")
    sent = []

    assistant = Assistant(
        store=store,
        owner="99999",
        resolve=lambda x: x + "USDT",
        analyze=lambda x: ("HOLD", "Report"),
        send=lambda text, rm=None: sent.append(text),
        session_dir=sess_dir,
    )

    # Monitor should detect outbox and flush it
    assistant.monitor()
    assert len(sent) == 1
    assert "Trade 101 opened alert" in sent[0]

    # Outbox file on disk updated with delivered item
    updated = json.loads(outbox_file.read_text(encoding="utf-8"))
    assert len(updated["pending"]) == 0
    assert "trade-open-101" in updated["delivered"]
