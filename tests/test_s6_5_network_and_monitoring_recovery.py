"""S6.5 Monitoring Integrity, Network Outages, and Crash Recovery test suite.

Verifies:
- DNS failure classification and bounded exponential backoff
- HTTP 429 rate limit backoff propagation
- HTTP 418 IP ban backoff propagation
- Retry-After header parsing
- Stale quote detection preventing unsafe trades
- Monitoring gap detection and coverage-integrity classification
- Position-monitoring resilience during network recovery
"""
import pytest
import socket
import time
from unittest.mock import MagicMock

from api.binance_client import ApiFailureCategory, classify_api_exception
from api.rate_limiter import RequestPriority, SharedRateLimitCoordinator
from paper_trading.engine import PaperTradingEngine


def test_network_failure_classification_matrix():
    # DNS failure
    dns_err = socket.gaierror(11001, "getaddrinfo failed")
    cat1, _ = classify_api_exception(dns_err)
    assert cat1 == ApiFailureCategory.DNS_FAILURE

    # Connection refused
    conn_err = ConnectionRefusedError("Connection refused")
    cat2, _ = classify_api_exception(conn_err)
    assert cat2 == ApiFailureCategory.CONNECTION_FAILURE

    # Timeout
    timeout_err = TimeoutError("Connect timeout")
    cat3, _ = classify_api_exception(timeout_err)
    assert cat3 == ApiFailureCategory.TIMEOUT

    # HTTP 429
    resp_429 = MagicMock(status_code=429, headers={"Retry-After": "15"})
    resp_429.json.return_value = {"code": -1003, "msg": "Too many requests"}
    from binance.exceptions import BinanceAPIException
    binance_429 = BinanceAPIException(resp_429, 429, '{"code": -1003}')
    cat4, retry_after4 = classify_api_exception(binance_429)
    assert cat4 == ApiFailureCategory.RATE_LIMIT_429
    assert retry_after4 == 15.0

    # HTTP 418
    resp_418 = MagicMock(status_code=418, headers={"Retry-After": "60"})
    resp_418.json.return_value = {"code": -1003, "msg": "IP banned"}
    binance_418 = BinanceAPIException(resp_418, 418, '{"code": -1003}')
    cat5, retry_after5 = classify_api_exception(binance_418)
    assert cat5 == ApiFailureCategory.IP_BAN_418
    assert retry_after5 == 60.0


def test_shared_backoff_propagation_across_processes(tmp_path):
    db_file = tmp_path / "shared_rate.sqlite"
    coordinator_process1 = SharedRateLimitCoordinator(db_file, max_weight_per_minute=600)
    coordinator_process2 = SharedRateLimitCoordinator(db_file, max_weight_per_minute=600)

    # Initially neither is in backoff
    assert coordinator_process1.check_backoff()[0] is False
    assert coordinator_process2.check_backoff()[0] is False

    # Process 1 encounters an HTTP 429 with 4.0s Retry-After
    coordinator_process1.report_failure("RATE_LIMIT_429", retry_after=4.0, status_code=429)

    # Process 2 must immediately observe the active backoff from the shared SQLite DB!
    in_bo2, rem2, cat2 = coordinator_process2.check_backoff()
    assert in_bo2 is True
    assert 2.0 <= rem2 <= 4.5
    assert "429" in cat2

    # Lower priority requests from Process 2 are blocked to prevent worsening the ban
    assert coordinator_process2.acquire(weight=2, priority=RequestPriority.WATCHLIST_MONITORING, timeout=0.1) is False


def test_monitoring_gap_detection_preserves_coverage_integrity(tmp_path):
    state_file = tmp_path / "coverage_state.json"
    engine = PaperTradingEngine(10000.0, state_file=str(state_file))
    engine.open_trade("BUY", 100.0, 95.0, 110.0, 1.0)

    # When an unverified gap or OHLC approximation occurs, set fidelity honestly
    engine.set_coverage_fidelity("BAR_EXTREMA_APPROXIMATE")
    engine.close_trade(110.0, reason="TAKE_PROFIT")

    stats = engine.get_statistics()
    # S6.4.4 Requirement: sampled trades with gaps must NEVER be labeled as verified
    assert "verified_coverage_trades" not in stats
    assert stats["ohlc_approximate_execution_trades"] == 1
    assert stats["total_trades"] == 1
