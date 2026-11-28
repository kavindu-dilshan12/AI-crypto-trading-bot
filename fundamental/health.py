"""Centralized provider health and data-freshness monitoring system.

Tracks provider state, execution latency, retry counts, payload schema
validation, and timestamp-based freshness against category-specific SLAs.
Ensures secret redaction and error isolation so no single provider failure
can crash the fundamental engine or leak credentials.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple, Union


class HealthStatus(str, Enum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    STALE = "STALE"
    FAILED = "FAILED"
    NOT_CONFIGURED = "NOT_CONFIGURED"
    DISABLED = "DISABLED"


class ProviderCategory(str, Enum):
    CALENDAR = "CALENDAR"
    POSITIONING = "POSITIONING"
    NEWS = "NEWS"
    SENTIMENT = "SENTIMENT"
    MACRO_RATES = "MACRO_RATES"
    MACRO_LABOR = "MACRO_LABOR"
    MACRO_GROWTH = "MACRO_GROWTH"
    MONETARY_POLICY = "MONETARY_POLICY"
    NOWCAST = "NOWCAST"
    CRYPTO_EVENTS = "CRYPTO_EVENTS"
    GENERAL = "GENERAL"


# Natural freshness SLAs by category (in seconds)
# News changes rapidly, COT is weekly, macro indicators are monthly/quarterly.
DEFAULT_FRESHNESS_THRESHOLDS: Dict[ProviderCategory, float] = {
    ProviderCategory.NEWS: 2.0 * 3600.0,              # 2 hours
    ProviderCategory.SENTIMENT: 36.0 * 3600.0,        # 36 hours (daily index)
    ProviderCategory.CALENDAR: 48.0 * 3600.0,         # 48 hours
    ProviderCategory.POSITIONING: 10.0 * 86400.0,     # 10 days (weekly COT)
    ProviderCategory.NOWCAST: 7.0 * 86400.0,          # 7 days
    ProviderCategory.MACRO_RATES: 7.0 * 86400.0,      # 7 days
    ProviderCategory.MACRO_LABOR: 45.0 * 86400.0,     # 45 days (monthly)
    ProviderCategory.MACRO_GROWTH: 90.0 * 86400.0,    # 90 days (quarterly)
    ProviderCategory.MONETARY_POLICY: 14.0 * 86400.0, # 14 days
    ProviderCategory.CRYPTO_EVENTS: 48.0 * 3600.0,    # 48 hours
    ProviderCategory.GENERAL: 24.0 * 3600.0,          # 24 hours
}


def utc_now() -> datetime:
    """Return current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def utc_iso(dt: Optional[datetime] = None) -> str:
    """Return ISO 8601 string in UTC with seconds precision."""
    d = dt or utc_now()
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    else:
        d = d.astimezone(timezone.utc)
    return d.isoformat(timespec="seconds")


def parse_utc_timestamp(value: Any) -> Optional[datetime]:
    """Parse various timestamp formats into a UTC datetime."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except Exception:
            return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    # Handle GDELT seendate format: YYYYMMDDTHHMMSSZ or YYYYMMDDHHMMSS
    gdelt_match = re.match(r"^(\d{4})(\d{2})(\d{2})T?(\d{2})(\d{2})(\d{2})Z?$", text)
    if gdelt_match:
        try:
            parts = [int(p) for p in gdelt_match.groups()]
            return datetime(parts[0], parts[1], parts[2], parts[3], parts[4], parts[5], tzinfo=timezone.utc)
        except Exception:
            pass
    # Standard ISO format or date
    try:
        import pandas as pd
        ts = pd.Timestamp(text)
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        else:
            ts = ts.tz_convert("UTC")
        return ts.to_pydatetime()
    except Exception:
        return None


def sanitize_error(message: str, secrets: Optional[List[str]] = None) -> str:
    """Redact API keys, tokens, and query credentials from error messages."""
    text = str(message or "")
    if secrets:
        for secret in secrets:
            s = str(secret or "").strip()
            if len(s) >= 4:
                text = text.replace(s, "[REDACTED]")

    # Redact common URL query param credentials: ?apikey=..., &token=..., etc.
    patterns = [
        (r"(?i)(api[_-]?key|token|secret|password|access[_-]?token|auth)=([^&\s'\"]+)", r"\1=[REDACTED]"),
        (r"(?i)bearer\s+([a-zA-Z0-9_\-\.]{8,})", r"Bearer [REDACTED]"),
        (r"(?i)user-agent:\s*([^\r\n]+)", r"User-Agent: [REDACTED]"),
    ]
    for pattern, replacement in patterns:
        text = re.sub(pattern, replacement, text)
    return text.strip()


@dataclass
class ProviderHealthRecord:
    """Detailed health record for an individual fundamental provider."""

    provider_name: str
    category: str
    enabled: bool = True
    configured: bool = True
    status: HealthStatus = HealthStatus.HEALTHY
    last_attempt_at: Optional[str] = None
    last_success_at: Optional[str] = None
    latest_data_timestamp: Optional[str] = None
    data_age_seconds: Optional[float] = None
    request_duration_ms: Optional[float] = None
    success: bool = True
    error_details: str = ""
    retry_count: int = 0
    is_stale: bool = False
    cached: bool = False
    item_count: int = 0
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value if isinstance(self.status, HealthStatus) else str(self.status)
        return d


class SchemaValidationError(ValueError):
    """Raised when a provider payload violates the expected schema."""
    pass


# ---------------------------------------------------------------------------
# Schema Validators
# ---------------------------------------------------------------------------

def validate_fear_greed_payload(payload: Any) -> Tuple[bool, Optional[str], Optional[datetime], int]:
    """Validate Alternative.me Fear & Greed payload.

    Returns (valid, error_reason, latest_timestamp, count).
    """
    if not isinstance(payload, dict):
        return False, "Payload must be a dictionary", None, 0
    current = payload.get("current")
    if not isinstance(current, dict):
        return False, "Payload missing 'current' record", None, 0
    val = current.get("value")
    if val is None or not (0 <= int(val) <= 100):
        return False, f"Invalid sentiment index value: {val}", None, 0
    ts = parse_utc_timestamp(current.get("timestamp"))
    if not ts:
        return False, "Missing or invalid timestamp in 'current' record", None, 0
    count = 1 + (1 if payload.get("previous") else 0)
    return True, None, ts, count


def validate_cftc_payload(payload: Any) -> Tuple[bool, Optional[str], Optional[datetime], int]:
    """Validate CFTC COT payload.

    Returns (valid, error_reason, latest_timestamp, count).
    """
    if not isinstance(payload, dict):
        return False, "Payload must be a dictionary", None, 0
    markets = payload.get("markets")
    if not isinstance(markets, dict):
        return False, "Payload missing 'markets' mapping", None, 0
    latest_ts = None
    for sym, row in markets.items():
        if isinstance(row, dict) and "report_date" in row:
            dt = parse_utc_timestamp(row["report_date"])
            if dt and (latest_ts is None or dt > latest_ts):
                latest_ts = dt
    return True, None, latest_ts, len(markets)


def validate_gdelt_payload(payload: Any) -> Tuple[bool, Optional[str], Optional[datetime], int]:
    """Validate GDELT News snapshot payload.

    Returns (valid, error_reason, latest_timestamp, count).
    """
    if not isinstance(payload, dict):
        return False, "Payload must be a dictionary", None, 0
    items = payload.get("items")
    if not isinstance(items, list):
        return False, "Payload missing 'items' list", None, 0
    latest_ts = None
    for article in items:
        if isinstance(article, dict):
            seendate = article.get("seendate") or article.get("date")
            dt = parse_utc_timestamp(seendate)
            if dt and (latest_ts is None or dt > latest_ts):
                latest_ts = dt
    return True, None, latest_ts, len(items)


def validate_calendar_payload(payload: Any) -> Tuple[bool, Optional[str], Optional[datetime], int]:
    """Validate Economic Calendar payload (Unified or Trading Economics).

    Returns (valid, error_reason, latest_timestamp, count).
    """
    if isinstance(payload, dict):
        events = payload.get("events")
        if not isinstance(events, list):
            return False, "Payload dictionary missing 'events' list", None, 0
    elif isinstance(payload, list):
        events = payload
    else:
        return False, "Calendar payload must be list or dict", None, 0

    latest_ts = None
    for ev in events:
        if isinstance(ev, dict):
            d = ev.get("Date") or ev.get("date") or ev.get("release_time")
            dt = parse_utc_timestamp(d)
            if dt and (latest_ts is None or dt > latest_ts):
                latest_ts = dt
    return True, None, latest_ts, len(events)


def validate_nowcast_payload(payload: Any) -> Tuple[bool, Optional[str], Optional[datetime], int]:
    """Validate Cleveland Fed Nowcast or Atlanta Fed GDPNow payload."""
    if not isinstance(payload, dict):
        return False, "Payload must be a dictionary", None, 0
    if "estimate" in payload:
        # Atlanta Fed GDPNow
        try:
            float(payload["estimate"])
        except (TypeError, ValueError):
            return False, "Atlanta Fed estimate must be numeric", None, 0
        ts = parse_utc_timestamp(payload.get("updated"))
        return True, None, ts, 1
    if "rows" in payload:
        # Cleveland Fed
        rows = payload.get("rows")
        if not isinstance(rows, list):
            return False, "Cleveland nowcast missing 'rows' list", None, 0
        return True, None, None, len(rows)
    return False, "Unrecognized nowcast payload format", None, 0


def validate_fred_payload(payload: Any) -> Tuple[bool, Optional[str], Optional[datetime], int]:
    """Validate FRED observations payload."""
    if isinstance(payload, list):
        # List of observations
        latest_ts = None
        for obs in payload:
            if isinstance(obs, dict) and "date" in obs:
                dt = parse_utc_timestamp(obs["date"])
                if dt and (latest_ts is None or dt > latest_ts):
                    latest_ts = dt
        return True, None, latest_ts, len(payload)
    if isinstance(payload, dict) and "observations" in payload:
        return validate_fred_payload(payload["observations"])
    return False, "FRED payload must be list or observations dict", None, 0


# Registry of known schema validators by provider name
VALIDATORS: Dict[str, Callable[[Any], Tuple[bool, Optional[str], Optional[datetime], int]]] = {
    "Crypto Fear & Greed": validate_fear_greed_payload,
    "CFTC COT": validate_cftc_payload,
    "GDELT News": validate_gdelt_payload,
    "Unified Economic Calendar": validate_calendar_payload,
    "Trading Economics": validate_calendar_payload,
    "Cleveland Fed Inflation Nowcast": validate_nowcast_payload,
    "Atlanta Fed GDPNow": validate_nowcast_payload,
    "FRED": validate_fred_payload,
}


# ---------------------------------------------------------------------------
# Bounded Retry Helper
# ---------------------------------------------------------------------------

def execute_with_retry(
    func: Callable[[], Any],
    *,
    max_retries: int = 2,
    base_delay_seconds: float = 0.5,
    max_delay_seconds: float = 2.0,
    retry_exceptions: Tuple[type, ...] = (Exception,),
    on_retry: Optional[Callable[[int, Exception, float], None]] = None,
) -> Tuple[Any, int]:
    """Execute a zero-argument callable with bounded exponential backoff retries.

    Returns (result, retry_count).
    """
    retries = 0
    delay = max(0.01, float(base_delay_seconds))
    while True:
        try:
            result = func()
            return result, retries
        except retry_exceptions as exc:
            if retries >= max_retries:
                raise
            retries += 1
            if on_retry:
                try:
                    on_retry(retries, exc, delay)
                except Exception:
                    pass
            time.sleep(delay)
            delay = min(delay * 2.0, max_delay_seconds)


# ---------------------------------------------------------------------------
# Central Health Monitor
# ---------------------------------------------------------------------------

class FundamentalHealthMonitor:
    """Centralized provider-health and data-freshness monitoring system.

    Maintains in-memory records of all fundamental data providers, updates
    freshness state based on observation timestamps and SLAs, isolates errors,
    and produces structured status dictionaries and human-readable reports.
    """

    def __init__(
        self,
        freshness_thresholds: Optional[Dict[ProviderCategory, float]] = None,
        secrets_to_redact: Optional[List[str]] = None,
    ):
        self.thresholds: Dict[ProviderCategory, float] = dict(DEFAULT_FRESHNESS_THRESHOLDS)
        if freshness_thresholds:
            self.thresholds.update(freshness_thresholds)
        self.secrets_to_redact: List[str] = list(secrets_to_redact or [])
        self._records: Dict[str, ProviderHealthRecord] = {}
        self._lock = threading.Lock()

    def add_secret(self, secret: str) -> None:
        """Register a sensitive token/key for error sanitization."""
        s = str(secret or "").strip()
        if len(s) >= 4 and s not in self.secrets_to_redact:
            self.secrets_to_redact.append(s)

    def _get_or_create(self, provider_name: str, category: Union[str, ProviderCategory]) -> ProviderHealthRecord:
        with self._lock:
            if provider_name not in self._records:
                cat_str = category.value if isinstance(category, ProviderCategory) else str(category)
                self._records[provider_name] = ProviderHealthRecord(
                    provider_name=provider_name,
                    category=cat_str,
                )
            return self._records[provider_name]

    def record_disabled(self, provider_name: str, category: Union[str, ProviderCategory], reason: str = "") -> ProviderHealthRecord:
        """Mark provider as disabled by configuration."""
        rec = self._get_or_create(provider_name, category)
        rec.enabled = False
        rec.configured = False
        rec.status = HealthStatus.DISABLED
        rec.success = False
        rec.error_details = reason or f"{provider_name} is disabled"
        rec.last_attempt_at = utc_iso()
        return rec

    def record_not_configured(self, provider_name: str, category: Union[str, ProviderCategory], reason: str = "") -> ProviderHealthRecord:
        """Mark provider as enabled but lacking required API credentials."""
        rec = self._get_or_create(provider_name, category)
        rec.enabled = True
        rec.configured = False
        rec.status = HealthStatus.NOT_CONFIGURED
        rec.success = False
        rec.error_details = reason or f"{provider_name} credentials not configured"
        rec.last_attempt_at = utc_iso()
        return rec

    def record_success(
        self,
        provider_name: str,
        category: Union[str, ProviderCategory],
        payload: Any = None,
        *,
        latency_ms: Optional[float] = None,
        retry_count: int = 0,
        latest_data_timestamp: Optional[Union[str, datetime]] = None,
        item_count: Optional[int] = None,
        cached: bool = False,
        cache_age_seconds: Optional[float] = None,
        details: Optional[Dict[str, Any]] = None,
        validate_schema: bool = True,
    ) -> ProviderHealthRecord:
        """Record a successful update from a provider."""
        rec = self._get_or_create(provider_name, category)
        now_dt = utc_now()
        now_str = utc_iso(now_dt)

        rec.enabled = True
        rec.configured = True
        rec.last_attempt_at = now_str
        rec.request_duration_ms = round(float(latency_ms), 1) if latency_ms is not None else None
        rec.retry_count = int(retry_count)
        rec.cached = bool(cached)
        rec.details = details or {}

        # Optional schema validation
        validated_ts: Optional[datetime] = None
        count_from_val = 0
        if validate_schema and payload is not None and provider_name in VALIDATORS:
            validator = VALIDATORS[provider_name]
            is_valid, val_err, val_ts, val_count = validator(payload)
            if not is_valid:
                rec.status = HealthStatus.DEGRADED
                rec.success = False
                rec.error_details = f"Schema validation warning: {val_err}"
                return rec
            validated_ts = val_ts
            count_from_val = val_count

        if not cached:
            rec.last_success_at = now_str

        # Resolve latest data timestamp
        resolved_ts: Optional[datetime] = None
        if latest_data_timestamp:
            resolved_ts = parse_utc_timestamp(latest_data_timestamp)
        elif validated_ts:
            resolved_ts = validated_ts

        if resolved_ts:
            rec.latest_data_timestamp = utc_iso(resolved_ts)
            rec.data_age_seconds = max(0.0, (now_dt - resolved_ts).total_seconds())
        elif cached and cache_age_seconds is not None:
            rec.data_age_seconds = max(0.0, float(cache_age_seconds))

        if item_count is not None:
            rec.item_count = int(item_count)
        elif count_from_val > 0:
            rec.item_count = count_from_val

        # Freshness evaluation
        rec.is_stale = self._is_data_stale(category, rec.data_age_seconds)
        if rec.is_stale:
            rec.status = HealthStatus.STALE
            rec.success = True
            rec.error_details = f"Data age ({self._format_duration(rec.data_age_seconds)}) exceeds category SLA"
        elif retry_count > 0:
            rec.status = HealthStatus.DEGRADED
            rec.success = True
            rec.error_details = f"Succeeded after {retry_count} retry"
        else:
            rec.status = HealthStatus.HEALTHY
            rec.success = True
            rec.error_details = ""

        return rec

    def record_failure(
        self,
        provider_name: str,
        category: Union[str, ProviderCategory],
        error: Union[str, Exception],
        *,
        latency_ms: Optional[float] = None,
        retry_count: int = 0,
        cached_fallback_available: bool = False,
        details: Optional[Dict[str, Any]] = None,
    ) -> ProviderHealthRecord:
        """Record an error/failure during a provider update."""
        rec = self._get_or_create(provider_name, category)
        now_dt = utc_now()
        rec.enabled = True
        rec.configured = True
        rec.last_attempt_at = utc_iso(now_dt)
        rec.request_duration_ms = round(float(latency_ms), 1) if latency_ms is not None else None
        rec.retry_count = int(retry_count)
        rec.details = details or {}

        # Sanitize error message to ensure no tokens/keys leak
        raw_msg = str(error)
        rec.error_details = sanitize_error(raw_msg, self.secrets_to_redact)

        # If a cached fallback exists, mark DEGRADED instead of total FAILED
        if cached_fallback_available and rec.last_success_at:
            rec.status = HealthStatus.DEGRADED
            rec.success = False
            rec.details["fallback"] = "serving cached data after error"
        else:
            rec.status = HealthStatus.FAILED
            rec.success = False

        return rec

    def _is_data_stale(self, category: Union[str, ProviderCategory], age_seconds: Optional[float]) -> bool:
        if age_seconds is None:
            return False
        cat_enum = category if isinstance(category, ProviderCategory) else ProviderCategory(category) if category in ProviderCategory.__members__ else ProviderCategory.GENERAL
        sla = self.thresholds.get(cat_enum, self.thresholds[ProviderCategory.GENERAL])
        return age_seconds > sla

    @staticmethod
    def _format_duration(seconds: Optional[float]) -> str:
        if seconds is None:
            return "N/A"
        secs = int(max(0.0, seconds))
        if secs < 60:
            return f"{secs}s"
        mins, s = divmod(secs, 60)
        if mins < 60:
            return f"{mins}m {s}s"
        hrs, m = divmod(mins, 60)
        if hrs < 24:
            return f"{hrs}h {m}m"
        days, h = divmod(hrs, 24)
        return f"{days}d {h}h"

    def evaluate_freshness(self) -> None:
        """Re-evaluate freshness for all records against current UTC time."""
        now_dt = utc_now()
        with self._lock:
            for rec in self._records.values():
                if rec.latest_data_timestamp:
                    ts = parse_utc_timestamp(rec.latest_data_timestamp)
                    if ts:
                        rec.data_age_seconds = max(0.0, (now_dt - ts).total_seconds())
                        rec.is_stale = self._is_data_stale(rec.category, rec.data_age_seconds)
                        if rec.status == HealthStatus.HEALTHY and rec.is_stale:
                            rec.status = HealthStatus.STALE
                            rec.error_details = f"Data age ({self._format_duration(rec.data_age_seconds)}) exceeds category SLA"

    def get_record(self, provider_name: str) -> Optional[ProviderHealthRecord]:
        with self._lock:
            return self._records.get(provider_name)

    def all_records(self) -> List[ProviderHealthRecord]:
        with self._lock:
            return sorted(list(self._records.values()), key=lambda r: (r.category, r.provider_name))

    def to_dict_list(self) -> List[Dict[str, Any]]:
        """Return list of dictionary representations compatible with serialization."""
        return [r.to_dict() for r in self.all_records()]

    def to_legacy_source_health(self) -> List[Dict[str, Any]]:
        """Return backward-compatible source_health format expected by older components."""
        out = []
        for r in self.all_records():
            out.append({
                "source": r.provider_name,
                "ok": r.status in (HealthStatus.HEALTHY, HealthStatus.DEGRADED),
                "configured": r.configured,
                "error": r.error_details,
                "latency_ms": r.request_duration_ms,
                "count": r.item_count,
                "cached": r.cached,
                "status": r.status.value,
                "checked_at": r.last_attempt_at or utc_iso(),
            })
        return out

    def summary(self) -> Dict[str, Any]:
        """Aggregate health metrics across all registered providers."""
        records = self.all_records()
        total = len(records)
        healthy = sum(1 for r in records if r.status == HealthStatus.HEALTHY)
        degraded = sum(1 for r in records if r.status == HealthStatus.DEGRADED)
        stale = sum(1 for r in records if r.status == HealthStatus.STALE)
        failed = sum(1 for r in records if r.status == HealthStatus.FAILED)
        not_configured = sum(1 for r in records if r.status == HealthStatus.NOT_CONFIGURED)
        disabled = sum(1 for r in records if r.status == HealthStatus.DISABLED)

        active_operational = healthy + degraded
        total_configured = healthy + degraded + stale + failed
        data_quality_pct = (active_operational / max(1, total_configured) * 100.0) if total_configured > 0 else 0.0

        return {
            "total_providers": total,
            "healthy": healthy,
            "degraded": degraded,
            "stale": stale,
            "failed": failed,
            "not_configured": not_configured,
            "disabled": disabled,
            "data_quality_pct": round(data_quality_pct, 1),
            "updated_at": utc_iso(),
        }

    def format_report(self, verbose: bool = False) -> str:
        """Produce a formatted, readable CLI status table."""
        records = self.all_records()
        summary = self.summary()

        lines = [
            "=" * 100,
            f"FUNDAMENTAL PROVIDER HEALTH & FRESHNESS REPORT (UTC: {utc_iso()})",
            "=" * 100,
            f"{'PROVIDER':<32} {'CATEGORY':<14} {'STATUS':<16} {'LATENCY':<10} {'DATA AGE':<12} {'DETAILS'}",
            "-" * 100,
        ]

        for r in records:
            status_text = r.status.value
            lat_text = f"{r.request_duration_ms:.0f}ms" if r.request_duration_ms is not None else "-"
            age_text = self._format_duration(r.data_age_seconds) if r.data_age_seconds is not None else "-"
            cached_flag = " [cached]" if r.cached else ""
            retries_flag = f" [retry:{r.retry_count}]" if r.retry_count > 0 else ""
            items_flag = f" [{r.item_count} items]" if r.item_count > 0 else ""
            err_flag = f" | {r.error_details}" if r.error_details else ""
            detail = f"{cached_flag}{retries_flag}{items_flag}{err_flag}".strip()

            lines.append(
                f"{r.provider_name:<32} {r.category:<14} {status_text:<16} {lat_text:<10} {age_text:<12} {detail}"
            )

        lines.extend([
            "-" * 100,
            f"SUMMARY: Total: {summary['total_providers']} | Healthy: {summary['healthy']} | Degraded: {summary['degraded']} | "
            f"Stale: {summary['stale']} | Failed: {summary['failed']} | Not Configured: {summary['not_configured']} | "
            f"Disabled: {summary['disabled']} | Data Quality: {summary['data_quality_pct']:.1f}%",
            "=" * 100,
        ])
        return "\n".join(lines)
