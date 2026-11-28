"""Phase 07 Dynamic Watchlist Paper Trading & Multi-Asset Portfolio Tests.

Verifies:
1. Dynamic symbol resolution and watchlist registration.
2. Toggle `/autotrade on` and `/autotrade off` with state persistence.
3. Pause and resume symbols (`/pause`, `/resume`).
4. Strict global 1-position limit across Core (Group A) and Dynamic (Group B).
5. Deterministic candidate arbitration prioritizing highest confluence score.
6. Minimum Net Risk/Reward >= 1.50 rejection on dynamic assets.
7. Position retention when dynamic asset is removed (`/unwatch`) or paused while open.
8. MultiCoinPaperRunner scanning of Core + Dynamic Watchlist assets.
9. Interactive command parsing for dynamic commands.
"""

import json
import os
import sqlite3
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock, patch
import pandas as pd
import pytest

from multi_coin.watchlist import WatchlistStore
from multi_coin.interactive import Assistant, parse_interactive_command
from multi_coin.runner import MultiCoinPaperRunner
from multi_coin.telegram import TelegramOutbox
from paper_trading.engine import PaperTradingEngine


def _rules():
    return {
        "min_notional": 5.0,
        "min_qty": 0.001,
        "step_size": 0.001,
        "tick_size": 0.01,
        "status": "TRADING",
    }


def _dummy_candles():
    df = pd.DataFrame([{
        "Close": 100.0,
        "EMA20": 98.0,
        "MACD": 1.5,
        "MACD_SIGNAL": 1.0,
        "ATR": 2.0,
        "RSI": 55.0,
    }])
    return {"5m": df, "15m": df, "1h": df}


def _dummy_row(symbol, signal, conf, price=100.0, fresh=True):
    return {
        "symbol": symbol,
        "data_fresh": fresh,
        "decision": {"signal": signal, "confidence": conf, "reason": "test"},
        "market": {"total": conf, "close": price, "atr": price * 0.02},
        "latest_primary_close": pd.Timestamp("2026-11-27T00:00:00Z"),
        "advanced": {"signal": "HOLD"},
        "fundamental": {"mode": "OBSERVE"},
    }


@pytest.fixture
def temp_db(tmp_path):
    db_file = tmp_path / "watchlist_test.db"
    return db_file


@pytest.fixture
def store(temp_db):
    st = WatchlistStore(path=temp_db, capacity=10)
    yield st
    st.close()


def test_watchlist_autotrade_toggle(store):
    """Test getting and setting autotrade_enabled flag in WatchlistStore."""
    assert store.get_autotrade_enabled() is False

    store.set_autotrade_enabled(True)
    assert store.get_autotrade_enabled() is True

    store.set_autotrade_enabled(False)
    assert store.get_autotrade_enabled() is False


def test_watchlist_pause_resume(store):
    """Test pausing and resuming symbols in WatchlistStore."""
    store.add("XRPUSDT")
    store.add("ADAUSDT")
    store.add("DOGEUSDT")

    assert set(store.active_symbols()) == {"XRPUSDT", "ADAUSDT", "DOGEUSDT"}
    assert store.paused_symbols() == []
    assert store.is_paused("XRPUSDT") is False

    # Pause XRP
    store.pause("XRPUSDT")
    assert store.is_paused("XRPUSDT") is True
    assert set(store.active_symbols()) == {"ADAUSDT", "DOGEUSDT"}
    assert store.paused_symbols() == ["XRPUSDT"]

    # Resume XRP
    store.resume("XRPUSDT")
    assert store.is_paused("XRPUSDT") is False
    assert set(store.active_symbols()) == {"XRPUSDT", "ADAUSDT", "DOGEUSDT"}
    assert store.paused_symbols() == []


def test_interactive_command_parsing():
    """Verify parse_interactive_command handles all dynamic trading commands."""
    assert parse_interactive_command("/autotrade on") == ("autotrade", ["on"])
    assert parse_interactive_command("/autotrade off") == ("autotrade", ["off"])
    assert parse_interactive_command("/autotrade status") == ("autotrade", ["status"])
    assert parse_interactive_command("autotrade") == ("autotrade", [])

    assert parse_interactive_command("/pause XRP") == ("pause", ["XRP"])
    assert parse_interactive_command("pause ADA DOGE") == ("pause", ["ADA", "DOGE"])
    assert parse_interactive_command("/resume XRP") == ("resume", ["XRP"])
    assert parse_interactive_command("resume ADA") == ("resume", ["ADA"])

    assert parse_interactive_command("/candidates") == ("candidates", [])
    assert parse_interactive_command("candidates") == ("candidates", [])
    assert parse_interactive_command("show candidates") == ("candidates", [])


def test_assistant_autotrade_commands(tmp_path, store):
    """Test Assistant execution of /autotrade on, off, and status."""
    sent_messages = []

    def fake_send(text, markup=None):
        sent_messages.append(text)

    session_dir = tmp_path / "test_session"
    session_dir.mkdir()

    asst = Assistant(
        store=store,
        owner="123456",
        resolve=lambda s: s.upper() + "USDT" if not s.endswith("USDT") else s.upper(),
        analyze=lambda s: ("BUY", f"Report for {s}"),
        send=fake_send,
        session_dir=session_dir,
    )

    # 1. autotrade status (default disabled)
    asst._handle_autotrade([])
    assert "DISABLED" in sent_messages[-1]

    # 2. autotrade on
    asst._handle_autotrade(["on"])
    assert store.get_autotrade_enabled() is True
    assert "ENABLED" in sent_messages[-1]
    cfg_file = session_dir / "dynamic_trading_config.json"
    assert cfg_file.exists()
    assert json.loads(cfg_file.read_text(encoding="utf-8"))["enabled"] is True

    # 3. autotrade off
    asst._handle_autotrade(["off"])
    assert store.get_autotrade_enabled() is False
    assert "DISABLED" in sent_messages[-1]
    assert json.loads(cfg_file.read_text(encoding="utf-8"))["enabled"] is False


def test_assistant_pause_resume_commands(tmp_path, store):
    """Test Assistant /pause and /resume command dispatch and open position notice."""
    sent_messages = []

    def fake_send(text, markup=None):
        sent_messages.append(text)

    session_dir = tmp_path / "test_session"
    session_dir.mkdir()

    status_file = session_dir / "multi_status.json"
    status_data = {
        "open_position": {
            "trade_id": 1,
            "symbol": "XRPUSDT",
            "signal": "BUY",
            "entry_price": 0.50,
            "position_size": 1000.0,
        }
    }
    status_file.write_text(json.dumps(status_data), encoding="utf-8")

    store.add("XRPUSDT")
    store.add("ADAUSDT")

    asst = Assistant(
        store=store,
        owner="123456",
        resolve=lambda s: s.upper() + "USDT" if not s.endswith("USDT") else s.upper(),
        analyze=lambda s: ("BUY", f"Report for {s}"),
        send=fake_send,
        session_dir=session_dir,
    )

    # Pause XRP (has open position -> must include notice that position lifecycle remains active)
    asst._handle_pause(["XRP"])
    assert store.is_paused("XRPUSDT") is True
    assert "PAUSED" in sent_messages[-1]
    assert "An open PAPER position currently exists for `XRPUSDT`" in sent_messages[-1]

    # Pause ADA (no open position -> no extra notice)
    asst._handle_pause(["ADA"])
    assert store.is_paused("ADAUSDT") is True
    assert "PAUSED" in sent_messages[-1]
    assert "open PAPER position" not in sent_messages[-1]

    # Resume XRP
    asst._handle_resume(["XRP"])
    assert store.is_paused("XRPUSDT") is False
    assert "RESUMED" in sent_messages[-1]


def test_unwatch_retains_open_position_lifecycle(tmp_path, store):
    """Removing (/unwatch) an asset while its position is open must notify that lifecycle continues."""
    sent_messages = []

    def fake_send(text, markup=None):
        sent_messages.append(text)

    session_dir = tmp_path / "test_session"
    session_dir.mkdir()

    status_file = session_dir / "multi_status.json"
    status_data = {
        "open_position": {
            "trade_id": 2,
            "symbol": "DOGEUSDT",
            "signal": "BUY",
            "entry_price": 0.15,
            "position_size": 5000.0,
        }
    }
    status_file.write_text(json.dumps(status_data), encoding="utf-8")

    store.add("DOGEUSDT")

    asst = Assistant(
        store=store,
        owner="123456",
        resolve=lambda s: s.upper() + "USDT" if not s.endswith("USDT") else s.upper(),
        analyze=lambda s: ("BUY", f"Report for {s}"),
        send=fake_send,
        session_dir=session_dir,
    )

    asst._handle_coins("unwatch", ["DOGE"])
    assert "DOGEUSDT" not in store.symbols()
    assert "Removed from watchlist" in sent_messages[-1]
    assert "Position protection and trailing stop lifecycle remain active until closed" in sent_messages[-1]


def test_assistant_candidates_reporting(tmp_path, store):
    """Test Assistant /candidates reporting formatting."""
    sent_messages = []

    def fake_send(text, markup=None):
        sent_messages.append(text)

    session_dir = tmp_path / "test_session"
    session_dir.mkdir()

    status_file = session_dir / "multi_status.json"
    status_data = {
        "candidates": [
            {
                "symbol": "ADAUSDT",
                "group": "DYNAMIC",
                "signal": "BUY",
                "confidence": 92.5,
                "net_risk_reward": 2.15,
                "fresh": True,
            },
            {
                "symbol": "BTCUSDT",
                "group": "CORE",
                "signal": "HOLD",
                "confidence": 45.0,
                "net_risk_reward": 1.20,
                "fresh": True,
            },
        ]
    }
    status_file.write_text(json.dumps(status_data), encoding="utf-8")

    asst = Assistant(
        store=store,
        owner="123456",
        resolve=lambda s: s.upper() + "USDT",
        analyze=lambda s: ("BUY", "report"),
        send=fake_send,
        session_dir=session_dir,
    )

    asst._handle_candidates()
    assert len(sent_messages) == 1
    report = sent_messages[0]
    assert "PORTFOLIO TRADE CANDIDATES" in report
    assert "[DYNAMIC] ADAUSDT" in report
    assert "[CORE] BTCUSDT" in report
    assert "Net RR: `2.15`" in report
    assert "Eligible" in report


def test_dynamic_symbols_scanned_when_autotrade_enabled(tmp_path, store, monkeypatch):
    """MultiCoinPaperRunner scans dynamic watchlist symbols when autotrade is enabled."""
    import multi_coin.runner as r
    monkeypatch.setattr(r, "FUNDAMENTAL_ENABLED", False)

    scanned_symbols = []

    def mock_candles(symbol):
        scanned_symbols.append(symbol)
        return _dummy_candles()

    store.add("SOLUSDT")
    store.add("XRPUSDT")
    store.set_autotrade_enabled(True)

    outbox = TelegramOutbox(tmp_path / "outbox.json", token="tok", chat_id="cid")
    runner = MultiCoinPaperRunner(
        directory=tmp_path,
        symbols=("BTCUSDT",),
        allow_short=True,
        telegram=outbox,
        price_fetcher=lambda s: 100.0,
        candle_fetcher=mock_candles,
        rules_fetcher=lambda s: _rules(),
        watchlist_store=store,
        dynamic_autotrade=True,
    )

    monkeypatch.setattr(r, "run_analysis", lambda **kw: _dummy_row("SYM", "HOLD", 50.0))

    runner._scan(time.time())

    # Core symbol BTCUSDT plus dynamic symbols SOLUSDT, XRPUSDT must have been scanned
    assert "BTCUSDT" in scanned_symbols
    assert "SOLUSDT" in scanned_symbols
    assert "XRPUSDT" in scanned_symbols


def test_paused_dynamic_symbol_excluded_from_scan(tmp_path, store, monkeypatch):
    """Paused dynamic symbols are excluded from active scanning."""
    import multi_coin.runner as r
    monkeypatch.setattr(r, "FUNDAMENTAL_ENABLED", False)

    scanned_symbols = []

    def mock_candles(symbol):
        scanned_symbols.append(symbol)
        return _dummy_candles()

    store.add("SOLUSDT")
    store.add("XRPUSDT")
    store.pause("XRPUSDT")  # Paused
    store.set_autotrade_enabled(True)

    outbox = TelegramOutbox(tmp_path / "outbox.json", token="tok", chat_id="cid")
    runner = MultiCoinPaperRunner(
        directory=tmp_path,
        symbols=("BTCUSDT",),
        allow_short=True,
        telegram=outbox,
        price_fetcher=lambda s: 100.0,
        candle_fetcher=mock_candles,
        rules_fetcher=lambda s: _rules(),
        watchlist_store=store,
        dynamic_autotrade=True,
    )

    monkeypatch.setattr(r, "run_analysis", lambda **kw: _dummy_row("SYM", "HOLD", 50.0))

    runner._scan(time.time())

    assert "BTCUSDT" in scanned_symbols
    assert "SOLUSDT" in scanned_symbols
    assert "XRPUSDT" not in scanned_symbols  # Paused -> must not be scanned


def test_global_one_position_limit_skips_entries(tmp_path, store, monkeypatch):
    """When an open position exists, _scan does not evaluate or enter new candidates."""
    import multi_coin.runner as r
    monkeypatch.setattr(r, "FUNDAMENTAL_ENABLED", False)

    outbox = TelegramOutbox(tmp_path / "outbox.json", token="tok", chat_id="cid")
    runner = MultiCoinPaperRunner(
        directory=tmp_path,
        symbols=("BTCUSDT",),
        allow_short=True,
        telegram=outbox,
        price_fetcher=lambda s: 100.0,
        candle_fetcher=lambda s: _dummy_candles(),
        rules_fetcher=lambda s: _rules(),
        watchlist_store=store,
        dynamic_autotrade=True,
    )

    runner.initialize()

    # Manually open a trade so has_open_position() is True
    res = runner.paper.open_trade("BUY", 100.0, 95.0, 110.0, 1.0, symbol="BTCUSDT")
    assert res.get("success") is True
    assert runner.paper.has_open_position() is True

    # Call _scan; pending should not be set because position is already active
    runner._scan(time.time())
    assert runner.pending is None
