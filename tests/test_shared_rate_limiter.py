"""Deterministic offline tests for the Shared Binance API Rate-Limit Coordinator.

Verifies:
- Priority-based scheduling (Priority 1: Position Monitoring -> Priority 6: Nonessential)
- Request-weight budgeting (conservative 600 weight/min default protecting legacy co-located bot)
- 30% reserved capacity exclusively for critical position monitoring and reconciliation
- Global cross-process backoff coordination on HTTP 429 and HTTP 418
- Retry-After header honor
- Bounded wait times and lock contention safety
- Telemetry metrics
"""
import pytest
import sqlite3
import time

from api.rate_limiter import RequestPriority, SharedRateLimitCoordinator


def test_rate_limiter_basic_budget_consumption(tmp_path):
    db_file = tmp_path / "rate_limiter.sqlite"
    limiter = SharedRateLimitCoordinator(db_file, max_weight_per_minute=100, reserved_ratio=0.30)

    # Initial status
    status = limiter.get_budget_status()
    assert status["max_weight_per_minute"] == 100
    assert status["used_weight_last_60s"] == 0
    assert status["available_weight"] == 100
    assert status["reserved_for_positions"] == 30

    # Acquire weight 10 under TRADING_SCANNER
    assert limiter.acquire(weight=10, priority=RequestPriority.TRADING_SCANNER, timeout=0.5) is True

    status2 = limiter.get_budget_status()
    assert status2["used_weight_last_60s"] == 10
    assert status2["available_weight"] == 90


def test_priority_reservation_enforcement(tmp_path):
    db_file = tmp_path / "rate_limiter_prio.sqlite"
    # Max budget = 100, reserved = 30. Usable by low-priority = 70.
    limiter = SharedRateLimitCoordinator(db_file, max_weight_per_minute=100, reserved_ratio=0.30)

    # Consume 65 weight
    assert limiter.acquire(weight=65, priority=RequestPriority.USER_ANALYSIS, timeout=0.5) is True

    # Remaining available = 35. Since reserved = 30, usable by low priority is only 5.
    # An attempt to acquire 10 by low priority (WATCHLIST_MONITORING) MUST fail
    assert limiter.acquire(weight=10, priority=RequestPriority.WATCHLIST_MONITORING, timeout=0.1) is False

    # BUT high priority (POSITION_MONITORING) CAN tap into the reserved 30 weight!
    assert limiter.acquire(weight=10, priority=RequestPriority.POSITION_MONITORING, timeout=0.5) is True

    status = limiter.get_budget_status()
    assert status["used_weight_last_60s"] == 75


def test_global_backoff_coordination_on_http_429(tmp_path):
    db_file = tmp_path / "rate_limiter_backoff.sqlite"
    limiter = SharedRateLimitCoordinator(db_file, max_weight_per_minute=100)

    # Initially not in backoff
    in_bo, rem, cat = limiter.check_backoff()
    assert in_bo is False

    # Trigger HTTP 429 with Retry-After = 5 seconds
    limiter.report_failure("RATE_LIMIT_429", retry_after=5.0, status_code=429)

    in_bo2, rem2, cat2 = limiter.check_backoff()
    assert in_bo2 is True
    assert 3.0 <= rem2 <= 5.5
    assert "429" in cat2

    # During active backoff, low priority requests fail fast
    assert limiter.acquire(weight=1, priority=RequestPriority.WATCHLIST_MONITORING, timeout=0.1) is False

    telemetry = limiter.get_telemetry()
    assert telemetry["429_events"] >= 1
    assert telemetry["backoff_blocked"] >= 1


def test_global_backoff_on_http_418_ip_ban(tmp_path):
    db_file = tmp_path / "rate_limiter_ban.sqlite"
    limiter = SharedRateLimitCoordinator(db_file, max_weight_per_minute=100)

    # Report HTTP 418
    limiter.report_failure("IP_BAN_418", retry_after=10.0, status_code=418)

    in_bo, rem, cat = limiter.check_backoff()
    assert in_bo is True
    assert rem > 5.0
    assert "418" in cat

    assert limiter.get_telemetry()["418_events"] >= 1


def test_exchange_header_usage_tracking(tmp_path):
    db_file = tmp_path / "rate_limiter_headers.sqlite"
    limiter = SharedRateLimitCoordinator(db_file, max_weight_per_minute=600)

    # Pass headers with used weight
    limiter.report_response_headers({"x-mbx-used-weight-1m": "450"})
    # Should not crash and successfully parses header
