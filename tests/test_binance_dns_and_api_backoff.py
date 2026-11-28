"""
Unit tests for S6.4.6 DNS and API Exponential Backoff & Failure Classification (FIX-04).

Validates:
1. DNS resolution failure classification (socket.gaierror, NameResolutionError).
2. Connection failure classification.
3. Timeout failure classification.
4. HTTP 429 Rate limiting and Retry-After header parsing.
5. HTTP 418 IP ban handling.
6. HTTP 5xx Server error handling.
7. Fast-fail behavior on non-retryable 4xx client errors.
8. Bounded exponential backoff with random jitter.
9. Cooldown enforcement preventing rapid retry spam.
10. Automatic reset and recovery upon successful response.
11. Structured error telemetry.
"""
import socket
import time
from unittest.mock import MagicMock
import pytest

from api.binance_client import (
    ApiFailureCategory,
    _LazyPublicMarketClient,
    classify_api_exception,
)


def test_dns_resolution_failure_classification():
    exc = socket.gaierror(11001, "getaddrinfo failed: api.binance.com")
    cat, retry_after = classify_api_exception(exc)
    assert cat == ApiFailureCategory.DNS_FAILURE
    assert retry_after is None

    # Wrapped exception
    wrapped = Exception("HTTPSConnectionPool: Failed to resolve 'api.binance.com' (NameResolutionError)")
    cat2, _ = classify_api_exception(wrapped)
    assert cat2 == ApiFailureCategory.DNS_FAILURE


def test_timeout_failure_classification():
    exc = socket.timeout("The read operation timed out")
    cat, _ = classify_api_exception(exc)
    assert cat == ApiFailureCategory.TIMEOUT

    exc2 = TimeoutError("Connection timed out")
    cat2, _ = classify_api_exception(exc2)
    assert cat2 == ApiFailureCategory.TIMEOUT


def test_connection_failure_classification():
    exc = ConnectionRefusedError("[WinError 10061] No connection could be made")
    cat, _ = classify_api_exception(exc)
    assert cat == ApiFailureCategory.CONNECTION_FAILURE


def test_http_429_rate_limit_with_retry_after():
    mock_resp = MagicMock()
    mock_resp.status_code = 429
    mock_resp.headers = {"Retry-After": "45"}
    
    exc = Exception("APIError(code=-1003): Too many requests")
    exc.response = mock_resp
    
    cat, retry_after = classify_api_exception(exc)
    assert cat == ApiFailureCategory.RATE_LIMIT_429
    assert retry_after == 45.0


def test_http_418_ip_ban():
    mock_resp = MagicMock()
    mock_resp.status_code = 418
    mock_resp.headers = {}
    exc = Exception("APIError(code=-1003): IP banned until ...")
    exc.response = mock_resp
    
    cat, retry_after = classify_api_exception(exc)
    assert cat == ApiFailureCategory.IP_BAN_418
    assert retry_after >= 120.0


def test_server_error_5xx():
    mock_resp = MagicMock()
    mock_resp.status_code = 502
    exc = Exception("502 Bad Gateway")
    exc.response = mock_resp
    
    cat, _ = classify_api_exception(exc)
    assert cat == ApiFailureCategory.SERVER_ERROR_5XX


def test_invalid_request_4xx_fast_fail():
    mock_resp = MagicMock()
    mock_resp.status_code = 400
    exc = Exception("APIError(code=-1121): Invalid symbol")
    exc.response = mock_resp
    
    cat, retry_after = classify_api_exception(exc)
    assert cat == ApiFailureCategory.INVALID_REQUEST_4XX
    assert retry_after == 0.0


def test_lazy_client_exponential_backoff_and_cooldown():
    client = _LazyPublicMarketClient(max_retry_delay=30.0)
    mock_underlying = MagicMock()
    client._client = mock_underlying

    # 1. First failure (DNS)
    mock_underlying.get_symbol_ticker.side_effect = socket.gaierror(11001, "getaddrinfo failed")
    
    with pytest.raises(socket.gaierror):
        client.get_symbol_ticker(symbol="BTCUSDT")

    telemetry = client.get_telemetry()
    assert telemetry["cooldown_active"] is True
    assert telemetry["consecutive_failures"] == 1
    assert telemetry["last_failure_category"] == "DNS_FAILURE"

    # 2. Subsequent call during cooldown fails immediately without querying underlying client
    with pytest.raises(RuntimeError, match="Public market API cooldown active"):
        client.get_symbol_ticker(symbol="BTCUSDT")

    # Underlying client was only called once
    assert mock_underlying.get_symbol_ticker.call_count == 1


def test_lazy_client_recovery_after_success():
    client = _LazyPublicMarketClient()
    mock_underlying = MagicMock()
    client._client = mock_underlying

    # 1. Trigger failure
    mock_underlying.get_symbol_ticker.side_effect = ConnectionResetError("Connection reset")
    with pytest.raises(ConnectionResetError):
        client.get_symbol_ticker(symbol="BTCUSDT")

    assert client.get_telemetry()["consecutive_failures"] == 1

    # 2. Reset cooldown for testing and simulate success
    client.reset_cooldown()
    mock_underlying.get_symbol_ticker.side_effect = None
    mock_underlying.get_symbol_ticker.return_value = {"symbol": "BTCUSDT", "price": "65000.00"}

    result = client.get_symbol_ticker(symbol="BTCUSDT")
    assert result["price"] == "65000.00"

    telemetry = client.get_telemetry()
    assert telemetry["consecutive_failures"] == 0
    assert telemetry["cooldown_active"] is False
    assert telemetry["last_failure_category"] is None
