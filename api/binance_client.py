"""Lazy Binance public-market client for the paper-only bot with S6.4.6 DNS/API resiliency.

Importing the bot must never connect to Binance or initialize an authenticated
client. Public market calls are made only when the monitor explicitly requests
market data. The production environment must install python-binance.
"""
from __future__ import annotations

from enum import Enum
import logging
import os
import random
import socket
import time
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)


class ApiFailureCategory(str, Enum):
    DNS_FAILURE = "DNS_FAILURE"
    CONNECTION_FAILURE = "CONNECTION_FAILURE"
    TIMEOUT = "TIMEOUT"
    RATE_LIMIT_429 = "RATE_LIMIT_429"
    IP_BAN_418 = "IP_BAN_418"
    SERVER_ERROR_5XX = "SERVER_ERROR_5XX"
    INVALID_REQUEST_4XX = "INVALID_REQUEST_4XX"
    UNEXPECTED_ERROR = "UNEXPECTED_ERROR"


def classify_api_exception(exc: Exception) -> tuple[ApiFailureCategory, float | None]:
    """Classify network and exchange exceptions into structured categories with optional Retry-After."""
    msg = str(exc).lower()

    # 1. DNS Resolution Failures
    if isinstance(exc, socket.gaierror) or "getaddrinfo failed" in msg or "nameresolutionerror" in msg or "failed to resolve" in msg:
        return ApiFailureCategory.DNS_FAILURE, None

    # Check inner exception contexts for DNS
    cur = exc
    while cur is not None:
        if isinstance(cur, socket.gaierror):
            return ApiFailureCategory.DNS_FAILURE, None
        cur = getattr(cur, "__cause__", None) or getattr(cur, "__context__", None)

    # 2. HTTP Status checks if response object is present
    response = getattr(exc, "response", None)
    status_code = getattr(response, "status_code", None)
    retry_after = None
    if response is not None and hasattr(response, "headers"):
        raw_ra = response.headers.get("Retry-After")
        if raw_ra:
            try:
                retry_after = float(raw_ra)
            except (ValueError, TypeError):
                retry_after = None

    if status_code == 418 or "ip banned" in msg or ("banned" in msg and "-1003" in msg):
        return ApiFailureCategory.IP_BAN_418, retry_after or 120.0

    if status_code == 429 or "-1003" in msg or "too many requests" in msg:
        return ApiFailureCategory.RATE_LIMIT_429, retry_after or 15.0

    if status_code and 500 <= status_code < 600 or "502 bad gateway" in msg or "503 service unavailable" in msg:
        return ApiFailureCategory.SERVER_ERROR_5XX, None

    # 3. Timeouts
    if isinstance(exc, (TimeoutError, socket.timeout)) or "timed out" in msg or "connecttimeout" in msg or "readtimeout" in msg:
        return ApiFailureCategory.TIMEOUT, None

    # 4. Connection Failures
    if isinstance(exc, (ConnectionRefusedError, ConnectionResetError, BrokenPipeError)) or "connection refused" in msg or "connection reset" in msg or "failed to establish a new connection" in msg:
        return ApiFailureCategory.CONNECTION_FAILURE, None

    # 5. Non-retryable 4xx Client Errors (e.g. invalid ticker symbol)
    if status_code and 400 <= status_code < 500 or "invalid symbol" in msg or "-1121" in msg or "-1013" in msg:
        return ApiFailureCategory.INVALID_REQUEST_4XX, 0.0

    return ApiFailureCategory.UNEXPECTED_ERROR, None


class _LazyPublicMarketClient:
    def __init__(self, max_retry_delay: float = 60.0):
        self._client = None
        self._next = 0.0
        self._failures = 0
        self.max_retry_delay = float(max_retry_delay)
        self.last_failure_category: ApiFailureCategory | None = None
        self.last_failure_message: str | None = None
        self.total_failures: int = 0
        self._last_logged_category: ApiFailureCategory | None = None

    def get_telemetry(self) -> dict:
        """Structured error and backoff telemetry for health monitoring."""
        return {
            "cooldown_active": time.monotonic() < self._next,
            "cooldown_remaining_seconds": max(0.0, round(self._next - time.monotonic(), 2)),
            "consecutive_failures": self._failures,
            "total_failures": self.total_failures,
            "last_failure_category": self.last_failure_category.value if self.last_failure_category else None,
            "last_failure_message": self.last_failure_message,
        }

    def reset_cooldown(self) -> None:
        """Explicit recovery / reset for testing."""
        self._next = 0.0
        self._failures = 0

    def __getattr__(self, method):
        if method not in {"get_exchange_info", "get_symbol_info", "get_symbol_ticker", "get_klines", "get_historical_klines"}:
            raise AttributeError(method)
        def call(*args, **kwargs):
            if time.monotonic() < self._next:
                raise RuntimeError(
                    f"Public market API cooldown active ({self.last_failure_category or 'BACKOFF'}, "
                    f"{max(0.0, self._next - time.monotonic()):.1f}s remaining)"
                )
            try:
                if self._client is None:
                    from binance.client import Client
                    self._client = Client(ping=False, requests_params={"timeout": 5})
                result = getattr(self._client, method)(*args, **kwargs)
                if self._failures > 0:
                    logger.info("Public market API recovered after %d consecutive failures", self._failures)
                self._failures = 0
                self._next = 0.0
                self.last_failure_category = None
                self._last_logged_category = None
                return result
            except Exception as exc:
                self._failures += 1
                self.total_failures += 1
                category, retry_after = classify_api_exception(exc)
                self.last_failure_category = category
                self.last_failure_message = str(exc)[:300]

                # Report to global shared rate limiter for cross-process backoff
                try:
                    from api.rate_limiter import shared_rate_limiter
                    status_code = getattr(exc, "status_code", None)
                    shared_rate_limiter.report_failure(category.value, retry_after=retry_after, status_code=status_code)
                except Exception:
                    pass

                # Log failure with duplicate category suppression
                if category != self._last_logged_category or self._failures % 10 == 1:
                    logger.warning("Binance API failure [%s]: %s (failures: %d)", category.value, exc, self._failures)
                    self._last_logged_category = category

                # Calculate bounded exponential backoff with +/- 15% jitter
                if category == ApiFailureCategory.INVALID_REQUEST_4XX:
                    # Do not lock down entire market client for invalid symbol/params
                    self._next = 0.0
                elif retry_after is not None:
                    self._next = time.monotonic() + retry_after
                else:
                    exp_delay = min(self.max_retry_delay, 2.0 ** min(6, self._failures))
                    jitter = random.uniform(0.85, 1.15)
                    self._next = time.monotonic() + (exp_delay * jitter)
                raise
        return call


market_client = _LazyPublicMarketClient()

# Testnet client is NEVER constructed at import time.
trade_client = None


def get_trade_client():
    """Explicit TESTNET-only client; never used by main.py paper mode."""
    global trade_client
    key = os.getenv("BINANCE_API_KEY")
    secret = os.getenv("BINANCE_SECRET_KEY")
    if not key or not secret:
        raise RuntimeError("Binance TESTNET credentials not configured; paper mode needs none.")
    if trade_client is None:
        from binance.client import Client
        trade_client = Client(api_key=key, api_secret=secret, testnet=True)
    return trade_client
