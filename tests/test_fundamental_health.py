"""Unit tests for Phase 1 — Fundamental Provider Health & Freshness Monitoring.

Covers:
- Successful responses with latency and schema validation
- Failed responses and error isolation
- Stale data detection against category SLAs
- Missing credentials handling (NOT_CONFIGURED)
- Disabled provider handling (DISABLED)
- Invalid responses / schema validation warnings (DEGRADED)
- Timeout handling
- Secret/credential redaction in error messages
- Bounded retries with exponential backoff
- Readable health table formatting
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from fundamental.health import (
    DEFAULT_FRESHNESS_THRESHOLDS,
    FundamentalHealthMonitor,
    HealthStatus,
    ProviderCategory,
    execute_with_retry,
    parse_utc_timestamp,
    sanitize_error,
    validate_fear_greed_payload,
    validate_gdelt_payload,
    validate_cftc_payload,
)


def test_sanitize_error_redacts_credentials_and_explicit_secrets():
    secrets = ["SUPER_SECRET_FRED_KEY_12345", "MY_TOKEN_999"]
    raw_error = (
        "HTTP 401 Unauthorized for URL: "
        "https://api.stlouisfed.org/fred/series/observations?api_key=SUPER_SECRET_FRED_KEY_12345&file_type=json "
        "with Bearer MY_TOKEN_999"
    )
    sanitized = sanitize_error(raw_error, secrets=secrets)
    assert "SUPER_SECRET_FRED_KEY_12345" not in sanitized
    assert "MY_TOKEN_999" not in sanitized
    assert "[REDACTED]" in sanitized
    assert "api_key=[REDACTED]" in sanitized


def test_record_successful_response():
    monitor = FundamentalHealthMonitor()
    payload = {
        "current": {"value": 75, "timestamp": datetime.now(timezone.utc).isoformat()},
        "previous": {"value": 70, "timestamp": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()},
    }
    rec = monitor.record_success(
        "Crypto Fear & Greed",
        ProviderCategory.SENTIMENT,
        payload=payload,
        latency_ms=145.2,
        item_count=1,
    )
    assert rec.status == HealthStatus.HEALTHY
    assert rec.success is True
    assert rec.configured is True
    assert rec.enabled is True
    assert rec.request_duration_ms == 145.2
    assert rec.item_count == 1
    assert rec.error_details == ""
    assert rec.last_success_at is not None
    assert rec.data_age_seconds is not None
    assert rec.data_age_seconds < 60.0


def test_record_failed_response_isolates_error():
    monitor = FundamentalHealthMonitor(secrets_to_redact=["SECRET_BEA_123"])
    exc = RuntimeError("BEA API call failed: token=SECRET_BEA_123 timed out")
    rec = monitor.record_failure(
        "BEA",
        ProviderCategory.MACRO_GROWTH,
        error=exc,
        latency_ms=502.0,
    )
    assert rec.status == HealthStatus.FAILED
    assert rec.success is False
    assert rec.configured is True
    assert rec.request_duration_ms == 502.0
    assert "SECRET_BEA_123" not in rec.error_details
    assert "[REDACTED]" in rec.error_details


def test_stale_data_detection_against_category_sla():
    monitor = FundamentalHealthMonitor()
    # GDELT News SLA is 2 hours (7200 seconds)
    stale_timestamp = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    payload = {
        "items": [
            {"title": "Old News", "url": "https://example.com/old", "seendate": "20260101T000000Z"}
        ]
    }
    rec = monitor.record_success(
        "GDELT News",
        ProviderCategory.NEWS,
        payload=payload,
        latency_ms=80.0,
        latest_data_timestamp=stale_timestamp,
    )
    assert rec.is_stale is True
    assert rec.status == HealthStatus.STALE
    assert "exceeds category SLA" in rec.error_details


def test_missing_credentials_marked_not_configured():
    monitor = FundamentalHealthMonitor()
    rec = monitor.record_not_configured(
        "FRED",
        ProviderCategory.MACRO_RATES,
        reason="FRED_API_KEY not configured",
    )
    assert rec.status == HealthStatus.NOT_CONFIGURED
    assert rec.configured is False
    assert rec.enabled is True
    assert rec.success is False
    assert "FRED_API_KEY not configured" in rec.error_details


def test_disabled_provider_marked_disabled():
    monitor = FundamentalHealthMonitor()
    rec = monitor.record_disabled(
        "CFTC COT",
        ProviderCategory.POSITIONING,
        reason="CFTC_COT_ENABLED is false",
    )
    assert rec.status == HealthStatus.DISABLED
    assert rec.enabled is False
    assert rec.configured is False
    assert rec.success is False


def test_invalid_schema_flags_degraded():
    monitor = FundamentalHealthMonitor()
    # Invalid Fear & Greed payload: value out of bounds (150)
    invalid_payload = {
        "current": {"value": 150, "timestamp": datetime.now(timezone.utc).isoformat()}
    }
    rec = monitor.record_success(
        "Crypto Fear & Greed",
        ProviderCategory.SENTIMENT,
        payload=invalid_payload,
        latency_ms=110.0,
        validate_schema=True,
    )
    assert rec.status == HealthStatus.DEGRADED
    assert rec.success is False
    assert "Schema validation warning" in rec.error_details


def test_timeout_exception_handling():
    monitor = FundamentalHealthMonitor()
    timeout_exc = TimeoutError("Connection to publicreporting.cftc.gov timed out after 10.0s")
    rec = monitor.record_failure(
        "CFTC COT",
        ProviderCategory.POSITIONING,
        error=timeout_exc,
        latency_ms=10005.0,
    )
    assert rec.status == HealthStatus.FAILED
    assert "timed out" in rec.error_details
    assert rec.request_duration_ms == 10005.0


def test_cached_fallback_on_failure_marks_degraded():
    monitor = FundamentalHealthMonitor()
    # First success
    monitor.record_success(
        "Crypto Fear & Greed",
        ProviderCategory.SENTIMENT,
        payload={"current": {"value": 60, "timestamp": datetime.now(timezone.utc).isoformat()}},
        latency_ms=95.0,
    )
    # Subsequent transient failure with cached fallback available
    rec = monitor.record_failure(
        "Crypto Fear & Greed",
        ProviderCategory.SENTIMENT,
        error="Temporary 503 Service Unavailable",
        cached_fallback_available=True,
    )
    assert rec.status == HealthStatus.DEGRADED
    assert rec.details.get("fallback") == "serving cached data after error"


def test_bounded_retry_helper_success_on_retry():
    calls = 0

    def flaky_func():
        nonlocal calls
        calls += 1
        if calls < 2:
            raise ConnectionResetError("Connection reset by peer")
        return {"data": "ok"}

    result, retries = execute_with_retry(
        flaky_func,
        max_retries=2,
        base_delay_seconds=0.01,
        max_delay_seconds=0.05,
    )
    assert result == {"data": "ok"}
    assert retries == 1
    assert calls == 2


def test_bounded_retry_helper_raises_when_retries_exhausted():
    calls = 0

    def always_fails():
        nonlocal calls
        calls += 1
        raise ConnectionRefusedError("Server down")

    with pytest.raises(ConnectionRefusedError):
        execute_with_retry(
            always_fails,
            max_retries=2,
            base_delay_seconds=0.01,
            max_delay_seconds=0.05,
        )
    assert calls == 3  # initial attempt + 2 retries


def test_format_report_produces_readable_table():
    monitor = FundamentalHealthMonitor()
    monitor.record_success(
        "Crypto Fear & Greed",
        ProviderCategory.SENTIMENT,
        payload={"current": {"value": 65, "timestamp": datetime.now(timezone.utc).isoformat()}},
        latency_ms=120.0,
        item_count=1,
    )
    monitor.record_not_configured(
        "FRED",
        ProviderCategory.MACRO_RATES,
        reason="FRED_API_KEY not configured",
    )
    report = monitor.format_report()
    assert "FUNDAMENTAL PROVIDER HEALTH & FRESHNESS REPORT" in report
    assert "Crypto Fear & Greed" in report
    assert "HEALTHY" in report
    assert "FRED" in report
    assert "NOT_CONFIGURED" in report
    assert "SUMMARY:" in report

