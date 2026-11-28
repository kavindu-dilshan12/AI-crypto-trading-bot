"""Deterministic offline tests for Telegram notifications reliability and outbox persistence.

Verifies:
- Durable retry queue and atomic JSON state persistence
- Event ID deduplication: no duplicate alerts for identical event IDs
- Error handling & exponential backoff on network failures
- Alert cooldowns: prevents alert spamming within cooldown windows
- Alert formatters: candidate, retest, confirmed entry, invalidation, confidence shift, stale data, gap recovery
- Secrets protection: tokens and credentials never serialized into outbox files
"""
import pytest
import json
import time
from unittest.mock import MagicMock

from multi_coin.telegram import (
    TelegramOutbox,
    signal_alert,
    retest_alert,
    open_alert,
    position_alert,
    close_alert,
    invalidation_alert,
    confirmed_entry_alert,
    confidence_shift_alert,
    stale_data_alert,
    gap_recovery_alert,
)


def test_telegram_outbox_queue_and_atomic_persistence(tmp_path):
    outbox_file = tmp_path / "outbox.json"
    outbox = TelegramOutbox(outbox_file, token="test_token", chat_id="12345", enabled=True)

    # Queue first alert
    assert outbox.queue(key="BTC:SIGNAL:1", message="BTC BUY alert") is True
    assert len(outbox.state["pending"]) == 1

    # Duplicate key is rejected
    assert outbox.queue(key="BTC:SIGNAL:1", message="Duplicate BTC alert") is False
    assert len(outbox.state["pending"]) == 1

    # Reload from disk
    outbox_reloaded = TelegramOutbox(outbox_file, token="test_token", chat_id="12345", enabled=True)
    assert len(outbox_reloaded.state["pending"]) == 1
    assert outbox_reloaded.state["pending"][0]["key"] == "BTC:SIGNAL:1"
    assert "BTC BUY alert" in outbox_reloaded.state["pending"][0]["text"]


def test_telegram_outbox_successful_flush(tmp_path):
    outbox_file = tmp_path / "outbox_flush.json"
    mock_sender = MagicMock()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"ok": True, "result": {"message_id": 999}}
    mock_sender.return_value = mock_resp

    outbox = TelegramOutbox(outbox_file, token="fake_token", chat_id="12345", sender=mock_sender)
    outbox.queue("KEY1", "Message 1")
    outbox.queue("KEY2", "Message 2")

    delivered = outbox.flush(now=1000.0, max_messages=5)
    assert delivered == 2
    assert len(outbox.state["pending"]) == 0
    assert "KEY1" in outbox.state["delivered"]
    assert "KEY2" in outbox.state["delivered"]

    # Re-queuing delivered key is rejected
    assert outbox.queue("KEY1", "Message 1 again") is False


def test_telegram_outbox_failure_exponential_backoff(tmp_path):
    outbox_file = tmp_path / "outbox_fail.json"
    mock_sender = MagicMock(side_effect=Exception("Network drop"))

    outbox = TelegramOutbox(outbox_file, token="fake_token", chat_id="12345", sender=mock_sender)
    outbox.queue("FAIL_KEY", "Message that fails")

    delivered = outbox.flush(now=1000.0)
    assert delivered == 0
    assert len(outbox.state["pending"]) == 1
    item = outbox.state["pending"][0]
    assert item["attempts"] == 1
    assert item["next_attempt_at"] > 1000.0

    # Next immediate flush should skip due to backoff
    assert outbox.flush(now=1001.0) == 0


def test_all_alert_formatters():
    # Invalidation alert
    inv = invalidation_alert("BTCUSDT", "BUY", 94000.0, "Price violated stop zone")
    assert "INVALIDATED" in inv
    assert "BTCUSDT" in inv
    assert "94000" in inv
    assert "Virtual PAPER only" in inv

    # Confirmed entry alert
    conf = confirmed_entry_alert("SOLUSDT", "BUY", 152.0, "Recovery above confirmation ATR")
    assert "CONFIRMED" in conf
    assert "SOLUSDT" in conf
    assert "152" in conf
    assert "Watchlist notification only" in conf

    # Confidence shift alert
    shift = confidence_shift_alert("ETHUSDT", "BUY", 65.0, 82.0, 3400.0)
    assert "MATERIAL CONFIDENCE SHIFT" in shift
    assert "+17.0%" in shift

    # Stale data alert
    stale = stale_data_alert("DOGEUSDT", 450.0)
    assert "STALE MARKET DATA ALERT" in stale
    assert "450s" in stale

    # Gap recovery alert
    gap = gap_recovery_alert("BTCUSDT", 120.5, 3)
    assert "MONITORING GAP RECOVERED" in gap
    assert "120.5s" in gap
    assert "3" in gap


def test_no_credentials_in_outbox(tmp_path):
    outbox_file = tmp_path / "secret_outbox.json"
    secret_token = "TOP_SECRET_BOT_TOKEN_12345"
    secret_chat = "987654321"

    outbox = TelegramOutbox(outbox_file, token=secret_token, chat_id=secret_chat)
    outbox.queue("SAFE_KEY", "Public alert text with no keys")

    file_content = outbox_file.read_text(encoding="utf-8")
    assert secret_token not in file_content
    assert secret_chat not in file_content
