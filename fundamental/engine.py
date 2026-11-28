from __future__ import annotations

from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import math
from pathlib import Path
import time

import pandas as pd

from config.settings import (
    FUNDAMENTAL_BLOCK_OPPOSITE_CONFIDENCE,
    FUNDAMENTAL_CACHE_FILE,
    JOURNAL_DB_FILE,
    FUNDAMENTAL_CONFIRM_BONUS_MAX,
    FUNDAMENTAL_EVENT_COOLDOWN_MINUTES,
    FUNDAMENTAL_EVENT_GUARD_MINUTES,
    FUNDAMENTAL_EVENT_LOOKAHEAD_HOURS,
    FUNDAMENTAL_MODE,
    FUNDAMENTAL_PRE_EVENT_MIN_CONFIDENCE,
    FUNDAMENTAL_REFRESH_SECONDS,
    FUNDAMENTAL_SLOW_CONTEXT_SECONDS,
    SYMBOL,
    CFTC_COT_ENABLED, ECONOMIC_CALENDAR_DAYS_AHEAD, ECONOMIC_CALENDAR_ENABLED,
    GDELT_NEWS_ENABLED,
    TRADING_ECONOMICS_API_KEY, FRED_API_KEY, BLS_API_KEY,
    BEA_API_KEY, COINMARKETCAL_API_KEY, FMP_API_KEY,
    CFTC_COT_APP_TOKEN, CME_FEDWATCH_API_TOKEN,
)
from .health import (
    FundamentalHealthMonitor,
    HealthStatus,
    ProviderCategory,
    sanitize_error,
)
from .history import FundamentalHistory
from .providers import (
    AtlantaFedGDPNowProvider, BEAProvider, BLSProvider, CMEFedWatchProvider, ClevelandFedNowcastProvider,
    CoinMarketCalProvider, FMPProvider, FREDProvider, FederalReserveProvider,
    CFTCProvider, GDELTProvider, CryptoFearGreedProvider, UnifiedEconomicCalendarProvider,
    ProviderError, TradingEconomicsProvider,
)
from .scoring import classify_event, event_score, importance_value, news_risk_score, number


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(value) -> datetime | None:
    if not value:
        return None
    try:
        ts = pd.Timestamp(value)
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        else:
            ts = ts.tz_convert("UTC")
        return ts.to_pydatetime()
    except Exception:
        return None


def _event_name(e: dict) -> str:
    return str(e.get("Event") or e.get("event") or e.get("title") or "Unknown event")


def _event_time(e: dict) -> datetime | None:
    return _parse_time(e.get("Date") or e.get("date") or e.get("release_time"))


def _event_key(e: dict) -> str:
    raw = f"{_event_time(e)}|{_event_name(e)}|{e.get('Country') or e.get('country') or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


class FundamentalEngine:
    """Structured macro/fundamental intelligence for BTC paper trading.

    Sources fail independently. Missing API keys or a temporary source outage do
    not crash the bot; source health is surfaced and OBSERVE remains safe.
    """

    def __init__(self, cache_file: str | Path = FUNDAMENTAL_CACHE_FILE, db_path: str | Path = JOURNAL_DB_FILE, read_only: bool = False):
        self.cache_file = Path(cache_file)
        self.read_only = bool(read_only)
        if not self.read_only:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.te = TradingEconomicsProvider()
        self.calendar_provider = UnifiedEconomicCalendarProvider()
        self.cftc = CFTCProvider()
        self.gdelt = GDELTProvider()
        self.fear_greed = CryptoFearGreedProvider()
        self.fred = FREDProvider()
        self.bls = BLSProvider()
        self.bea = BEAProvider()
        self.fed = FederalReserveProvider()
        self.cme = CMEFedWatchProvider()
        self.cleveland = ClevelandFedNowcastProvider()
        self.atlanta = AtlantaFedGDPNowProvider()
        self.cmc = CoinMarketCalProvider()
        self.fmp = FMPProvider()
        self.history = FundamentalHistory(db_path=db_path, read_only=read_only)
        self.last_snapshot: dict | None = self._load_cache()

        # Centralized health monitor with credential redaction
        self.health_monitor = FundamentalHealthMonitor(
            secrets_to_redact=[
                k for k in [
                    TRADING_ECONOMICS_API_KEY, FRED_API_KEY, BLS_API_KEY,
                    BEA_API_KEY, COINMARKETCAL_API_KEY, FMP_API_KEY,
                    CFTC_COT_APP_TOKEN, CME_FEDWATCH_API_TOKEN,
                ] if k
            ]
        )

        # Provider cadence is split deliberately:
        # - Trading Economics calendar may be refreshed rapidly around releases.
        # - official macro/FRED context is much slower-moving and is cached.
        # - crypto/news context is refreshed on the normal cadence, not every
        #   fast event poll.  This avoids hammering upstream APIs near CPI/NFP.
        self._slow_context_at: datetime | None = None
        self._slow_official: dict = {}
        self._slow_fred_score: float = 0.0
        self._slow_fred_components: dict = {}
        self._slow_health: list[dict] = []
        self._crypto_context_at: datetime | None = None
        self._crypto_score: float = 0.0
        self._crypto_payload: dict = {}
        self._crypto_health: list[dict] = []

    @staticmethod
    def _default_snapshot() -> dict:
        return {
            "updated_at": None,
            "mode": FUNDAMENTAL_MODE,
            "signal": "HOLD",
            "score": 0.0,
            "confidence": 0.0,
            "data_quality": 0.0,
            "event_guard": False,
            "event_guard_reason": None,
            "next_event": None,
            "upcoming_events": [],
            "recent_events": [],
            "macro_components": {},
            "official_context": {},
            "crypto_context": {},
            "cot_context": {},
            "cot_score": 0.0,
            "source_health": [],
            "provider_health": {},
            "health_summary": {},
            "reasons": ["Fundamental cache uninitialized or missing; neutral HOLD observation"],
            "historical_similar_1h": [],
            "reaction_summary": {},
            "is_cached": False,
        }

    def _load_cache(self) -> dict:
        """Safely load persisted fundamental cache snapshot.

        Contract:
        - Missing file: returns safe default neutral snapshot.
        - Empty file: returns safe default neutral snapshot.
        - Corrupted/malformed JSON: returns safe default neutral snapshot.
        - Valid JSON non-dict: returns safe default neutral snapshot.
        - Valid JSON dict: returns parsed dict ensuring required neutral keys.
        """
        if not self.cache_file.exists():
            return self._default_snapshot()
        try:
            content = self.cache_file.read_text(encoding="utf-8").strip()
            if not content:
                return self._default_snapshot()
            data = json.loads(content)
            if not isinstance(data, dict):
                return self._default_snapshot()
            data.setdefault("signal", "HOLD")
            data.setdefault("score", 0.0)
            data.setdefault("confidence", 0.0)
            data.setdefault("mode", FUNDAMENTAL_MODE)
            data.setdefault("is_cached", True)
            return data
        except Exception:
            return self._default_snapshot()

    def _save_cache(self, snapshot: dict):
        temp = self.cache_file.with_suffix(self.cache_file.suffix + ".tmp")
        temp.write_text(json.dumps(snapshot, indent=2, default=str), encoding="utf-8")
        temp.replace(self.cache_file)
        self.last_snapshot = snapshot

    @staticmethod
    def _health(name: str, ok: bool, *, configured=True, error="", latency_ms=None, count=None) -> dict:
        return {"source": name, "ok": bool(ok), "configured": bool(configured), "error": str(error or ""),
                "latency_ms": latency_ms, "count": count, "checked_at": _now().isoformat()}

    def _fred_regime(self, health: list[dict]) -> tuple[float, dict]:
        if not self.fred.configured:
            health.append(self._health("FRED", False, configured=False, error="FRED_API_KEY not configured"))
            self.health_monitor.record_not_configured("FRED", ProviderCategory.MACRO_RATES, "FRED_API_KEY not configured")
            return 0.0, {}
        t0 = time.perf_counter()
        series = {
            "DGS2": ("2Y yield", -12.0), "DGS10": ("10Y yield", -6.0),
            "DFII10": ("10Y real yield", -12.0), "DTWEXBGS": ("Broad USD", -12.0),
            "WALCL": ("Fed assets", +10.0), "WTREGEN": ("TGA", -7.0),
            "RRPONTSYD": ("RRP", -5.0), "DCOILWTICO": ("WTI oil", -4.0),
        }
        score = 0.0; components = {}; errors=[]
        latest_date = None

        def fetch(item):
            sid, (label, weight) = item
            obs = self.fred.observations(sid, limit=6)
            if len(obs) < 2:
                return sid, None
            latest = float(obs[0]["value"]); older = float(obs[-1]["value"])
            obs_date = obs[0].get("date")
            change_pct = ((latest - older) / abs(older) * 100.0) if older else 0.0
            direction = 1 if change_pct > 0 else (-1 if change_pct < 0 else 0)
            contribution = direction * weight * min(1.0, abs(change_pct) / 2.0 + 0.25)
            return sid, {"label": label, "latest": latest, "older": older, "change_pct": change_pct, "contribution": contribution, "date": obs_date}

        with ThreadPoolExecutor(max_workers=min(8, len(series))) as pool:
            futures = {pool.submit(fetch, item): item[0] for item in series.items()}
            for future in as_completed(futures):
                sid = futures[future]
                try:
                    key, component = future.result()
                    if component:
                        components[key] = component
                        score += float(component["contribution"])
                        d = component.get("date")
                        if d and (latest_date is None or str(d) > str(latest_date)):
                            latest_date = d
                except Exception as exc:
                    errors.append(f"{sid}: {exc}")
        latency_ms = (time.perf_counter() - t0) * 1000.0
        health.append(self._health("FRED", bool(components), configured=True, error="; ".join(errors[:3]), count=len(components), latency_ms=round(latency_ms, 1)))
        if components:
            self.health_monitor.record_success(
                "FRED", ProviderCategory.MACRO_RATES,
                latency_ms=latency_ms, item_count=len(components),
                latest_data_timestamp=latest_date,
                details={"series_count": len(components), "errors": errors[:3]},
            )
        else:
            self.health_monitor.record_failure(
                "FRED", ProviderCategory.MACRO_RATES,
                error="; ".join(errors[:3]) or "No FRED series returned",
                latency_ms=latency_ms,
            )
        return max(-45.0, min(45.0, score)), components

    def _calendar(self, now: datetime, health: list[dict]) -> list[dict]:
        events: list[dict] = []
        if ECONOMIC_CALENDAR_ENABLED:
            t0 = time.perf_counter()
            try:
                payload = self.calendar_provider.calendar(now, ECONOMIC_CALENDAR_DAYS_AHEAD)
                events.extend(payload.get("events") or [])
                errors = payload.get("errors") or []
                latency_ms = (time.perf_counter() - t0) * 1000.0
                health.append(self._health(
                    "Unified Economic Calendar",
                    bool(events) or not errors,
                    configured=True,
                    error="; ".join(errors[:3]),
                    count=len(events),
                    latency_ms=round(latency_ms, 1),
                ))
                if events or not errors:
                    self.health_monitor.record_success(
                        "Unified Economic Calendar", ProviderCategory.CALENDAR,
                        payload=payload, latency_ms=latency_ms, item_count=len(events),
                        details={"errors": errors[:3]},
                    )
                else:
                    self.health_monitor.record_failure(
                        "Unified Economic Calendar", ProviderCategory.CALENDAR,
                        error="; ".join(errors[:3]), latency_ms=latency_ms,
                    )
            except Exception as exc:
                latency_ms = (time.perf_counter() - t0) * 1000.0
                health.append(self._health("Unified Economic Calendar", False, configured=True, error=str(exc), latency_ms=round(latency_ms, 1)))
                self.health_monitor.record_failure(
                    "Unified Economic Calendar", ProviderCategory.CALENDAR,
                    error=exc, latency_ms=latency_ms,
                )
        else:
            health.append(self._health("Unified Economic Calendar", False, configured=False, error="ECONOMIC_CALENDAR_ENABLED is false"))
            self.health_monitor.record_disabled("Unified Economic Calendar", ProviderCategory.CALENDAR, "ECONOMIC_CALENDAR_ENABLED is false")

        # Trading Economics remains an optional premium calendar. It is never
        # required for the free/public calendar layer.
        if self.te.configured:
            t0 = time.perf_counter()
            start = (now - timedelta(days=1)).date().isoformat()
            end = (now + timedelta(days=ECONOMIC_CALENDAR_DAYS_AHEAD)).date().isoformat()
            try:
                te_events = self.te.calendar(start, end)
                events.extend(te_events)
                latency_ms = (time.perf_counter() - t0) * 1000.0
                health.append(self._health("Trading Economics", True, configured=True, count=len(te_events), latency_ms=round(latency_ms, 1)))
                self.health_monitor.record_success(
                    "Trading Economics", ProviderCategory.CALENDAR,
                    payload=te_events, latency_ms=latency_ms, item_count=len(te_events),
                )
            except Exception as exc:
                latency_ms = (time.perf_counter() - t0) * 1000.0
                health.append(self._health("Trading Economics", False, configured=True, error=str(exc), latency_ms=round(latency_ms, 1)))
                self.health_monitor.record_failure(
                    "Trading Economics", ProviderCategory.CALENDAR,
                    error=exc, latency_ms=latency_ms,
                )
        else:
            health.append(self._health("Trading Economics", False, configured=False, error="TRADING_ECONOMICS_API_KEY not configured"))
            self.health_monitor.record_not_configured("Trading Economics", ProviderCategory.CALENDAR, "TRADING_ECONOMICS_API_KEY not configured")

        dedup = {}
        for event in events:
            key = _event_key(event)
            dedup[key] = event
        rows = list(dedup.values())
        rows.sort(key=lambda e: str(_event_time(e) or datetime.max.replace(tzinfo=timezone.utc)))
        return rows

    def _official_context(self, health: list[dict]) -> dict:
        context = {}
        tasks = []

        def add_task(pool, source, key, cat, configured, fn):
            if not configured:
                health.append(self._health(source, False, configured=False, error=f"{source} not configured"))
                self.health_monitor.record_not_configured(source, cat, f"{source} not configured")
                return
            tasks.append((source, key, cat, time.perf_counter(), pool.submit(fn)))

        with ThreadPoolExecutor(max_workers=6) as pool:
            add_task(pool, "BLS", "bls", ProviderCategory.MACRO_LABOR, True, lambda: self.bls.latest(["CUUR0000SA0", "LNS14000000"]))
            add_task(pool, "Federal Reserve", "fed_releases", ProviderCategory.MONETARY_POLICY, True, lambda: self.fed.latest_monetary_releases(5))
            add_task(pool, "BEA", "bea_gdp_table", ProviderCategory.MACRO_GROWTH, self.bea.configured, lambda: self.bea.nipa_table("T10101", year="X", frequency="Q")[:20])
            add_task(pool, "CME FedWatch", "cme_fedwatch", ProviderCategory.MONETARY_POLICY, self.cme.configured, self.cme.snapshot)
            add_task(pool, "Cleveland Fed Inflation Nowcast", "cleveland_nowcast", ProviderCategory.NOWCAST, self.cleveland.configured, self.cleveland.latest)
            add_task(pool, "Atlanta Fed GDPNow", "atlanta_gdpnow", ProviderCategory.NOWCAST, self.atlanta.configured, self.atlanta.latest)
            for source, key, cat, start_t, future in tasks:
                lat = (time.perf_counter() - start_t) * 1000.0
                try:
                    value = future.result()
                    context[key] = value
                    count = len(value.get("rows", [])) if isinstance(value, dict) and "rows" in value else (len(value) if hasattr(value, "__len__") and not isinstance(value, (str, bytes, dict)) else 1)
                    health.append(self._health(source, True, configured=True, count=count, latency_ms=round(lat, 1)))
                    self.health_monitor.record_success(source, cat, payload=value, latency_ms=lat, item_count=count)
                except Exception as exc:
                    health.append(self._health(source, False, configured=True, error=str(exc), latency_ms=round(lat, 1)))
                    self.health_monitor.record_failure(source, cat, error=exc, latency_ms=lat)
        return context

    def _crypto_context(self, health: list[dict]) -> tuple[float, dict]:
        items=[]; extra={}; tasks=[]
        with ThreadPoolExecutor(max_workers=4) as pool:
            if self.fmp.configured:
                tasks.append(("FMP Crypto News", "fmp_crypto", ProviderCategory.NEWS, time.perf_counter(), pool.submit(self.fmp.crypto_news, 20)))
                tasks.append(("FMP Forex News", "fmp_forex", ProviderCategory.NEWS, time.perf_counter(), pool.submit(self.fmp.forex_news, 20)))
            else:
                health.append(self._health("FMP", False, configured=False, error="FMP_API_KEY not configured"))
                self.health_monitor.record_not_configured("FMP", ProviderCategory.NEWS, "FMP_API_KEY not configured")
            if self.cmc.configured:
                tasks.append(("CoinMarketCal", "cmc", ProviderCategory.CRYPTO_EVENTS, time.perf_counter(), pool.submit(self.cmc.events, 20)))
            else:
                health.append(self._health("CoinMarketCal", False, configured=False, error="COINMARKETCAL_API_KEY not configured"))
                self.health_monitor.record_not_configured("CoinMarketCal", ProviderCategory.CRYPTO_EVENTS, "COINMARKETCAL_API_KEY not configured")
            if GDELT_NEWS_ENABLED:
                tasks.append(("GDELT News", "gdelt", ProviderCategory.NEWS, time.perf_counter(), pool.submit(self.gdelt.snapshot)))
            else:
                health.append(self._health("GDELT News", False, configured=False, error="GDELT_NEWS_ENABLED is false"))
                self.health_monitor.record_disabled("GDELT News", ProviderCategory.NEWS, "GDELT_NEWS_ENABLED is false")
            if self.fear_greed.configured:
                tasks.append(("Crypto Fear & Greed", "fear_greed", ProviderCategory.SENTIMENT, time.perf_counter(), pool.submit(self.fear_greed.snapshot)))
            else:
                health.append(self._health("Crypto Fear & Greed", False, configured=False, error="CRYPTO_FEAR_GREED_ENABLED is false"))
                self.health_monitor.record_disabled("Crypto Fear & Greed", ProviderCategory.SENTIMENT, "CRYPTO_FEAR_GREED_ENABLED is false")

            for source, kind, cat, start_t, future in tasks:
                lat = (time.perf_counter() - start_t) * 1000.0
                try:
                    rows=future.result()
                    if kind=="fmp_crypto":
                        items.extend(rows); extra["fmp_news"] = rows[:10]
                        self.health_monitor.record_success(source, cat, payload=rows, latency_ms=lat, item_count=len(rows))
                    elif kind=="fmp_forex":
                        items.extend(rows); extra["fmp_forex_news"] = rows[:10]
                        self.health_monitor.record_success(source, cat, payload=rows, latency_ms=lat, item_count=len(rows))
                    elif kind=="gdelt":
                        gdelt_items = list(rows.get("items") or [])
                        items.extend(gdelt_items)
                        extra["gdelt_news"] = gdelt_items[:25]
                        extra["gdelt_meta"] = {k: rows.get(k) for k in ("article_count","queries","errors","updated_at","source")}
                        for err in rows.get("errors") or []:
                            health.append(self._health("GDELT News detail", False, configured=True, error=str(err)))
                        self.health_monitor.record_success(source, cat, payload=rows, latency_ms=lat, item_count=len(gdelt_items), details={"errors": rows.get("errors") or []})
                    elif kind=="fear_greed":
                        extra["crypto_fear_greed"] = rows
                        self.health_monitor.record_success(
                            source, cat, payload=rows, latency_ms=lat,
                            latest_data_timestamp=rows.get("current", {}).get("timestamp"),
                            item_count=1,
                        )
                    else:
                        extra["coinmarketcal_events"] = rows[:10]
                        items.extend({"title": x.get("title") or x.get("name") or "", "description": str(x)} for x in rows)
                        self.health_monitor.record_success(source, cat, payload=rows, latency_ms=lat, item_count=len(rows))
                    if kind == "fear_greed":
                        row_count = 1 if rows.get("current") else 0
                    else:
                        row_count = len(rows.get("items", [])) if isinstance(rows, dict) else len(rows)
                    health.append(self._health(source, bool(row_count) or kind == "gdelt", configured=True, count=row_count, latency_ms=round(lat, 1)))
                except Exception as exc:
                    health.append(self._health(source, False, configured=True, error=str(exc), latency_ms=round(lat, 1)))
                    self.health_monitor.record_failure(source, cat, error=exc, latency_ms=lat)
        score,reasons=news_risk_score(items)
        extra["news_reasons"] = reasons
        return score,extra

    @staticmethod
    def _cached_health(rows: list[dict], *, cache_age_seconds: float) -> list[dict]:
        out = []
        for row in rows:
            item = dict(row)
            item["cached"] = True
            item["cache_age_seconds"] = round(max(0.0, float(cache_age_seconds)), 1)
            out.append(item)
        return out

    def _slow_context(self, now: datetime, health: list[dict]) -> tuple[dict, float, dict]:
        stale = (
            self._slow_context_at is None
            or (now - self._slow_context_at).total_seconds() >= max(60, FUNDAMENTAL_SLOW_CONTEXT_SECONDS)
        )
        if stale:
            slow_health: list[dict] = []
            official = self._official_context(slow_health)
            fred_score, fred_components = self._fred_regime(slow_health)
            self._slow_context_at = now
            self._slow_official = official
            self._slow_fred_score = fred_score
            self._slow_fred_components = fred_components
            self._slow_health = slow_health
            health.extend(slow_health)
        else:
            age = (now - self._slow_context_at).total_seconds()
            health.extend(self._cached_health(self._slow_health, cache_age_seconds=age))
            for row in self._slow_health:
                src = row.get("source")
                if src and row.get("ok"):
                    rec = self.health_monitor.get_record(src)
                    if rec:
                        rec.cached = True
                        rec.data_age_seconds = max(rec.data_age_seconds or 0.0, float(age))
        return self._slow_official, self._slow_fred_score, self._slow_fred_components

    def _cftc_context(self, health: list[dict]) -> dict:
        if not CFTC_COT_ENABLED:
            health.append(self._health("CFTC COT", False, configured=False, error="CFTC_COT_ENABLED is false"))
            self.health_monitor.record_disabled("CFTC COT", ProviderCategory.POSITIONING, "CFTC_COT_ENABLED is false")
            return {}
        t0 = time.perf_counter()
        try:
            payload = self.cftc.snapshot()
            lat = (time.perf_counter() - t0) * 1000.0
            markets = payload.get("markets") or {}
            health.append(self._health("CFTC COT", bool(markets), configured=True, count=len(markets), latency_ms=round(lat, 1)))
            self.health_monitor.record_success(
                "CFTC COT", ProviderCategory.POSITIONING,
                payload=payload, latency_ms=lat, item_count=len(markets),
            )
            return payload
        except Exception as exc:
            lat = (time.perf_counter() - t0) * 1000.0
            health.append(self._health("CFTC COT", False, configured=True, error=str(exc), latency_ms=round(lat, 1)))
            self.health_monitor.record_failure("CFTC COT", ProviderCategory.POSITIONING, error=exc, latency_ms=lat)
            return {}

    def _fresh_crypto_context(self, now: datetime, health: list[dict]) -> tuple[float, dict]:
        # Keep news/event-source polling bounded even when the economic calendar
        # enters the fast-release window.  Normal refresh defaults to 60 sec.
        min_age = max(30, int(FUNDAMENTAL_REFRESH_SECONDS))
        stale = (
            self._crypto_context_at is None
            or (now - self._crypto_context_at).total_seconds() >= min_age
        )
        if stale:
            crypto_health: list[dict] = []
            score, payload = self._crypto_context(crypto_health)
            self._crypto_context_at = now
            self._crypto_score = score
            self._crypto_payload = payload
            self._crypto_health = crypto_health
            health.extend(crypto_health)
        else:
            age = (now - self._crypto_context_at).total_seconds()
            health.extend(self._cached_health(self._crypto_health, cache_age_seconds=age))
            for row in self._crypto_health:
                src = row.get("source")
                if src and row.get("ok"):
                    rec = self.health_monitor.get_record(src)
                    if rec:
                        rec.cached = True
                        rec.data_age_seconds = max(rec.data_age_seconds or 0.0, float(age))
        return self._crypto_score, self._crypto_payload

    def _record_and_backfill_reactions(self, events: list[dict], live_price: float | None, now: datetime):
        for e in events:
            t = _event_time(e)
            if not t:
                continue
            pre = event_score(e, pre_release=True)
            rel = event_score(e, pre_release=False)
            category = pre["category"]
            time_precision_raw = str(e.get("time_precision") or "").strip().lower()
            if time_precision_raw in ("date", "day", "date_only"):
                timestamp_precision = "DATE_ONLY"
            elif time_precision_raw == "exact":
                timestamp_precision = "EXACT"
            elif t.hour == 0 and t.minute == 0 and t.second == 0 and not time_precision_raw:
                timestamp_precision = "DATE_ONLY"
            else:
                timestamp_precision = "MINUTE"

            actual_val = rel.get("actual")
            actual_release = e.get("actual_release_time")
            
            # Baseline is NEVER set from live_price. It is strictly extracted from
            # completed historical 1-minute candles prior to release.
            self.history.upsert_event({
                "event_key": _event_key(e),
                "release_time": t.isoformat(),
                "name": _event_name(e),
                "category": category,
                "importance": importance_value(e.get("Importance")),
                "consensus": pre.get("consensus"),
                "estimate": pre.get("estimate"),
                "actual": actual_val,
                "previous": rel.get("previous"),
                "pre_score": pre.get("score"),
                "release_score": rel.get("score"),
                "source": e.get("source") or "Unified Economic Calendar",
                "baseline_price": None,
                "country": e.get("Country"),
                "currency": e.get("Currency"),
                "scheduled_release_time": t.isoformat(),
                "actual_release_time": actual_release,
                "status": "RELEASED" if actual_val is not None else "SCHEDULED",
                "timestamp_precision": timestamp_precision,
                "timestamp_source": e.get("source") or "Unified Economic Calendar",
            })

        # Recover release-time BTC baselines after a restart/offline period.
        # This makes post-event learning resilient instead of depending on the
        # process being alive during the exact release minute.
        for missing in self.history.events_missing_baseline(limit=10)[:3]:
            try:
                prec = str(missing.get("timestamp_precision") or "").upper()
                if prec in ("DATE_ONLY", "UNKNOWN"):
                    continue
                rel_time_str = str(missing.get("release_time") or "")
                if not rel_time_str or (prec == "DATE_ONLY" and "00:00:00" in rel_time_str):
                    continue
                from api.market_data import get_candles_between
                rel_dt = _parse_time(rel_time_str)
                if not rel_dt:
                    continue
                candles = get_candles_between(
                    SYMBOL,
                    "1m",
                    rel_dt - timedelta(minutes=15),
                    rel_dt + timedelta(minutes=2),
                    request_pause_seconds=0,
                )
                if candles is not None and not candles.empty:
                    self.history.record_baseline_from_candles(missing["event_key"], candles)
            except Exception:
                continue

        # Fill overdue BTC reaction horizons from historical 1m candles.
        for due in self.history.due_reactions(now.isoformat(), limit=30)[:3]:
            try:
                from api.market_data import get_candles_between
                rel_dt = _parse_time(due.get("release_time"))
                target_dt = due.get("target_dt") or _parse_time(due.get("target_time"))
                if not rel_dt or not target_dt:
                    continue
                candles = get_candles_between(
                    SYMBOL,
                    "1m",
                    rel_dt - timedelta(minutes=1),
                    target_dt + timedelta(minutes=2),
                    request_pause_seconds=0,
                )
                if candles is not None and not candles.empty:
                    self.history.record_completed_reaction_from_candles(
                        due["event_key"],
                        due["horizon"],
                        candles,
                        data_provenance="HISTORICAL_BACKFILLED",
                        now_dt=now,
                    )
                else:
                    if (now - target_dt).total_seconds() > 3600:
                        self.history.save_reaction(
                            due["event_key"],
                            due["horizon"],
                            due["target_time"],
                            price=None,
                            baseline=float(due["baseline_price"]),
                            status="MISSING_DATA",
                            data_provenance="MISSING",
                        )
            except Exception:
                continue

    def refresh(self, *, live_price: float | None = None, now: datetime | None = None) -> dict:
        now = now or _now(); health=[]
        # Calendar stays on the caller-selected cadence because actual releases
        # can change within seconds. Slower macro and news providers are cached.
        # Independent source groups run concurrently so one slow public endpoint
        # does not serially delay every other provider.
        cal_health: list[dict] = []; slow_health: list[dict] = []; crypto_health: list[dict] = []; cftc_health: list[dict] = []
        with ThreadPoolExecutor(max_workers=4) as pool:
            f_calendar = pool.submit(self._calendar, now, cal_health)
            f_slow = pool.submit(self._slow_context, now, slow_health)
            f_crypto = pool.submit(self._fresh_crypto_context, now, crypto_health)
            f_cftc = pool.submit(self._cftc_context, cftc_health)
            events = f_calendar.result()
            official,fred_score,fred_components = f_slow.result()
            crypto_score,crypto = f_crypto.result()
            cftc = f_cftc.result()
        health.extend(cal_health); health.extend(slow_health); health.extend(crypto_health); health.extend(cftc_health)

        # Public Cleveland Fed daily nowcasts can improve CPI/Core CPI pre-release
        # estimates when Trading Economics supplies the event/consensus calendar.
        cleveland_rows = ((official.get("cleveland_nowcast") or {}).get("rows") or [])
        cleveland_latest = cleveland_rows[0] if cleveland_rows else {}
        atlanta_gdpnow = ((official.get("atlanta_gdpnow") or {}).get("estimate"))

        upcoming=[]; recent=[]
        for e in events:
            t=_event_time(e)
            if not t: continue
            delta=(t-now).total_seconds()
            imp=importance_value(e.get("Importance"))
            normalized={
                "event_key":_event_key(e),"name":_event_name(e),"release_time":t.isoformat(),"seconds_to_release":delta,
                "importance":imp,"country":e.get("Country"),"consensus":number(e.get("Forecast")),"estimate":number(e.get("TEForecast")),
                "actual":number(e.get("Actual")),"previous":number(e.get("Previous")),"raw":e,
            }
            if 0 <= delta <= FUNDAMENTAL_EVENT_LOOKAHEAD_HOURS*3600:
                # Override only the estimate input, never the consensus/actual.
                # The source is retained in the event details for auditability.
                e_for_pre = dict(e)
                lname = _event_name(e).lower()
                if cleveland_latest:
                    if "core cpi" in lname and cleveland_latest.get("core_cpi") is not None:
                        e_for_pre["TEForecast"] = cleveland_latest.get("core_cpi"); normalized["estimate_source"] = "Cleveland Fed nowcast"
                    elif ("cpi" in lname or "consumer price" in lname) and cleveland_latest.get("cpi") is not None:
                        e_for_pre["TEForecast"] = cleveland_latest.get("cpi"); normalized["estimate_source"] = "Cleveland Fed nowcast"
                    elif "core pce" in lname and cleveland_latest.get("core_pce") is not None:
                        e_for_pre["TEForecast"] = cleveland_latest.get("core_pce"); normalized["estimate_source"] = "Cleveland Fed nowcast"
                    elif "pce" in lname and cleveland_latest.get("pce") is not None:
                        e_for_pre["TEForecast"] = cleveland_latest.get("pce"); normalized["estimate_source"] = "Cleveland Fed nowcast"
                if "gdp" in lname and atlanta_gdpnow is not None:
                    e_for_pre["TEForecast"] = atlanta_gdpnow
                    normalized["estimate_source"] = "Atlanta Fed GDPNow"
                normalized["estimate"] = number(e_for_pre.get("TEForecast"))
                normalized["pre"] = event_score(e_for_pre,pre_release=True); upcoming.append(normalized)
            elif -6*3600 <= delta < 0:
                normalized["release"] = event_score(e,pre_release=False); recent.append(normalized)
        upcoming.sort(key=lambda x:x["release_time"]); recent.sort(key=lambda x:x["release_time"],reverse=True)

        score=fred_score+crypto_score; reasons=[]; weights=0.0
        # COT is weekly positioning context, not a short-term price predictor.
        # Keep its influence intentionally small and expose the raw snapshot for
        # audit/history instead of letting it dominate the technical decision.
        cot_score = 0.0
        for alias, row in (cftc.get("markets") or {}).items():
            pct = row.get("percentile_156w")
            if pct is None:
                continue
            if float(pct) >= 80.0:
                cot_score += 4.0
            elif float(pct) <= 20.0:
                cot_score -= 4.0
        cot_score = max(-12.0, min(12.0, cot_score))
        score += cot_score
        # The nearest high/medium impact pre-release signal gets meaningful but bounded influence.
        for ev in upcoming[:5]:
            pre=ev.get("pre") or {}; imp=ev["importance"]
            if imp < 2: continue
            w=1.0 if imp>=3 else 0.5
            score += float(pre.get("score",0.0))*0.35*w; weights += 35*w
            if abs(float(pre.get("score",0.0)))>=20: reasons.append(f"{ev['name']}: {pre.get('reason')}")
        # Fresh actual surprises carry more short-lived weight than pre-release estimates.
        for ev in recent[:5]:
            rel=ev.get("release") or {}; imp=ev["importance"]
            if imp < 2 or rel.get("actual") is None: continue
            age=abs(float(ev["seconds_to_release"])); decay=max(0.15,1.0-age/(6*3600))
            w=(1.0 if imp>=3 else 0.5)*decay
            score += float(rel.get("score",0.0))*0.55*w; weights += 55*w
            if abs(float(rel.get("score",0.0)))>=20: reasons.append(f"{ev['name']} release: {rel.get('reason')}")

        score=max(-100.0,min(100.0,score))
        self.health_monitor.evaluate_freshness()
        health_summary = self.health_monitor.summary()
        legacy_source_health = self.health_monitor.to_legacy_source_health()
        legacy_sources = {h["source"] for h in legacy_source_health}
        for h in health:
            if h.get("source") not in legacy_sources:
                legacy_source_health.append(h)
        provider_health = self.health_monitor.to_dict_list()
        data_quality = float(health_summary.get("data_quality_pct", 0.0))

        confidence=min(95.0,abs(score)*0.65+data_quality*0.25+(10.0 if upcoming or recent else 0.0))
        signal="BUY" if score>=25 else ("SELL" if score<=-25 else "HOLD")
        next_event=upcoming[0] if upcoming else None
        event_guard=False; event_guard_reason=""
        if (
            next_event
            and next_event["importance"]>=3
            and next_event.get("time_precision") == "exact"
            and 0 <= next_event["seconds_to_release"] <= FUNDAMENTAL_EVENT_GUARD_MINUTES*60
        ):
            event_guard=True; event_guard_reason=f"High-impact event within {FUNDAMENTAL_EVENT_GUARD_MINUTES} minutes."
        if not event_guard:
            for ev in recent:
                if int(ev.get("importance",0) or 0) >= 3 and ev.get("time_precision") == "exact" and abs(float(ev.get("seconds_to_release",0) or 0)) <= FUNDAMENTAL_EVENT_COOLDOWN_MINUTES*60:
                    event_guard=True; event_guard_reason=f"Post-release cooldown active for {ev.get('name','high-impact event')}."; break
        category=next_event.get("pre",{}).get("category") if next_event else None
        historical=self.history.similar_stats(category,"1h") if category else {"count":0,"mean_return_pct":0.0,"median_return_pct":0.0}

        if not self.read_only:
            try:
                self._record_and_backfill_reactions(events, live_price, now)
            except Exception:
                pass

        rx_counts = self.history.reaction_counts()
        completed_reactions = self.history.get_completed_reactions(limit=500)
        reaction_summary = {
            "counts": rx_counts,
            "pending_count": rx_counts.get("pending", 0),
            "ready_count": rx_counts.get("ready", 0),
            "completed_count": rx_counts.get("completed", 0),
            "missing_count": rx_counts.get("missing_data", 0),
            "data_quality_pct": rx_counts.get("data_quality_pct"),
            "recent_completed": completed_reactions[:5] if completed_reactions else [],
            "category_analytics_1h": {
                cat: self.history.category_analytics(cat, horizon="1h")
                for cat in ("CPI", "PPI", "NFP", "FOMC", "INTEREST_RATE", "GDP", "UNEMPLOYMENT")
            },
        }

        snapshot={
            "updated_at":now.isoformat(),"mode":FUNDAMENTAL_MODE,"signal":signal,"score":round(score,2),"confidence":round(confidence,2),
            "data_quality":round(data_quality,1),"event_guard":event_guard,"event_guard_reason":event_guard_reason,"next_event":next_event,"upcoming_events":upcoming[:8],
            "recent_events":recent[:8],"macro_components":fred_components,"official_context":official,"crypto_context":crypto,"cot_context":cftc,"cot_score":round(cot_score,2),
            "source_health":legacy_source_health,"provider_health":provider_health,"health_summary":health_summary,"reasons":reasons[:6] or (["macro/news inputs are mixed or insufficient"] if signal=="HOLD" else []),
            "historical_similar_1h":historical,
            "reaction_summary":reaction_summary,
        }
        if not self.read_only:
            self._save_cache(snapshot)
        return snapshot

    def get_cached(self) -> dict:
        """Public cache contract: returns a dictionary, never None."""
        if isinstance(self.last_snapshot, dict):
            return self.last_snapshot
        self.last_snapshot = self._load_cache()
        return self.last_snapshot


def apply_to_decision(decision: dict, fundamental: dict | None, *, mode: str | None = None,
                      block_opposite_confidence: float = FUNDAMENTAL_BLOCK_OPPOSITE_CONFIDENCE,
                      confirm_bonus_max: float = FUNDAMENTAL_CONFIRM_BONUS_MAX,
                      pre_event_min_confidence: float = FUNDAMENTAL_PRE_EVENT_MIN_CONFIDENCE,
                      advanced: dict | None = None, market: dict | None = None) -> dict:
    mode_raw = mode if mode is not None else FUNDAMENTAL_MODE
    mode_str = str(mode_raw or "OBSERVE").strip().upper()

    if mode_str != "OBSERVE":
        raise ValueError(
            f"Prohibited fundamental decision mode: '{mode_raw}'. "
            "Under project safety policy, Fundamental analytics is strictly OBSERVE-only. "
            "Modes GATE, WEIGHT, and PRE_EVENT_PAPER are prohibited from altering trading decisions."
        )

    out = dict(decision)
    fundamental_data = fundamental or {}
    fs = str(fundamental_data.get("signal", "HOLD")).upper()
    try:
        fc = float(fundamental_data.get("confidence", 0.0) or 0.0)
        if not math.isfinite(fc):
            fc = 0.0
    except (TypeError, ValueError, OverflowError):
        fc = 0.0

    # Attach purely informational observation metadata; technical decision is completely immutable
    out["fundamental_mode"] = "OBSERVE"
    out["fundamental_signal"] = fs
    out["fundamental_confidence"] = fc
    return out
