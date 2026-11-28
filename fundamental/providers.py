from __future__ import annotations

from datetime import datetime, timedelta, timezone
import calendar as _calendar
import re
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import xml.etree.ElementTree as ET

import requests

from config.settings import (
    BLS_API_KEY, COINMARKETCAL_API_KEY, FMP_API_KEY, FRED_API_KEY,
    FUNDAMENTAL_HTTP_TIMEOUT_SECONDS, TRADING_ECONOMICS_API_KEY,
    CFTC_COT_ENABLED, CFTC_COT_API_BASE, CFTC_COT_APP_TOKEN,
    CFTC_COT_TFF_FUTURES_ONLY_DATASET, CFTC_COT_DISAGG_FUTURES_ONLY_DATASET,
    CFTC_COT_LOOKBACK_WEEKS, CFTC_COT_MARKETS,
    ECONOMIC_CALENDAR_DAYS_AHEAD, ECONOMIC_CALENDAR_BLS,
    ECONOMIC_CALENDAR_BEA, ECONOMIC_CALENDAR_FED, ECONOMIC_CALENDAR_ECB,
    ECONOMIC_CALENDAR_BOE, ECONOMIC_CALENDAR_BOJ, ECONOMIC_CALENDAR_BOC,
    ECONOMIC_CALENDAR_FRED,
    GDELT_NEWS_ENABLED, GDELT_DOC_API_BASE, GDELT_CONTEXT_API_BASE,
    GDELT_TIMESPAN, GDELT_MAX_RECORDS, GDELT_QUERIES, GDELT_REFRESH_MINUTES,
    CRYPTO_FEAR_GREED_ENABLED,
)


class ProviderError(RuntimeError):
    pass


def _safe_headers(headers=None) -> dict:
    out = {"User-Agent": "AI-Crypto-Trading-Bot/phase1-fundamental"}
    if headers:
        out.update(headers)
    return out


def _get_json(url: str, *, params=None, headers=None, timeout=None):
    try:
        r = requests.get(
            url,
            params=params,
            headers=_safe_headers(headers),
            timeout=timeout or FUNDAMENTAL_HTTP_TIMEOUT_SECONDS,
        )
        r.raise_for_status()
    except requests.HTTPError as exc:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        reason = getattr(response, "reason", "") or ""
        suffix = f" {reason}".strip() if reason else ""
        raise ProviderError(f"HTTP {status or 'error'}{suffix}") from None
    except requests.RequestException as exc:
        raise ProviderError(f"Request failed: {type(exc).__name__}") from None
    try:
        return r.json()
    except ValueError:
        raise ProviderError("Response was not valid JSON.") from None


def _get_text(url: str, *, params=None, headers=None, timeout=None) -> str:
    try:
        r = requests.get(
            url,
            params=params,
            headers=_safe_headers(headers),
            timeout=timeout or FUNDAMENTAL_HTTP_TIMEOUT_SECONDS,
        )
        r.raise_for_status()
        return r.text
    except requests.HTTPError as exc:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        reason = getattr(response, "reason", "") or ""
        suffix = f" {reason}".strip() if reason else ""
        raise ProviderError(f"HTTP {status or 'error'}{suffix}") from None
    except requests.RequestException as exc:
        raise ProviderError(f"Request failed: {type(exc).__name__}") from None


class TradingEconomicsProvider:
    name = "Trading Economics"
    base = "https://api.tradingeconomics.com"

    def __init__(self, api_key: str | None = None):
        self.api_key = (api_key if api_key is not None else TRADING_ECONOMICS_API_KEY).strip()

    @property
    def configured(self):
        return bool(self.api_key)

    def calendar(self, start_date: str, end_date: str, country: str = "United States") -> list[dict]:
        if not self.configured:
            raise ProviderError("TRADING_ECONOMICS_API_KEY is not configured.")
        params = {"c": self.api_key, "d1": start_date, "d2": end_date, "f": "json"}
        # Country path keeps the response focused and reduces rate-limit cost.
        url = f"{self.base}/calendar/country/{country.replace(' ', '%20')}"
        data = _get_json(url, params=params)
        return data if isinstance(data, list) else []


class FREDProvider:
    name = "FRED"
    base = "https://api.stlouisfed.org/fred/series/observations"

    def __init__(self, api_key: str | None = None):
        self.api_key = (api_key if api_key is not None else FRED_API_KEY).strip()

    @property
    def configured(self):
        return bool(self.api_key)

    def observations(self, series_id: str, limit: int = 10) -> list[dict]:
        if not self.configured:
            raise ProviderError("FRED_API_KEY is not configured.")
        data = _get_json(self.base, params={
            "series_id": series_id, "api_key": self.api_key, "file_type": "json",
            "sort_order": "desc", "limit": int(limit),
        })
        out = []
        for row in data.get("observations", []):
            try:
                value = float(row.get("value"))
            except Exception:
                continue
            out.append({"date": row.get("date"), "value": value, "realtime_start": row.get("realtime_start"), "realtime_end": row.get("realtime_end")})
        return out


class BLSProvider:
    name = "BLS"
    url = "https://api.bls.gov/publicAPI/v2/timeseries/data/"

    def __init__(self, api_key: str | None = None):
        self.api_key = (api_key if api_key is not None else BLS_API_KEY).strip()

    @property
    def configured(self):
        # BLS supports limited public access without a key.
        return True

    def latest(self, series_ids: list[str]) -> dict[str, dict]:
        year = datetime.now(timezone.utc).year
        payload: dict[str, Any] = {"seriesid": series_ids, "startyear": str(year - 1), "endyear": str(year)}
        if self.api_key:
            payload["registrationkey"] = self.api_key
        r = requests.post(self.url, json=payload, timeout=FUNDAMENTAL_HTTP_TIMEOUT_SECONDS)
        r.raise_for_status()
        data = r.json()
        result = {}
        for series in data.get("Results", {}).get("series", []):
            rows = series.get("data") or []
            if rows:
                result[series.get("seriesID")] = rows[0]
        return result


class FederalReserveProvider:
    name = "Federal Reserve"
    monetary_rss = "https://www.federalreserve.gov/feeds/press_monetary.xml"

    @property
    def configured(self):
        return True

    def latest_monetary_releases(self, limit: int = 10) -> list[dict]:
        r = requests.get(self.monetary_rss, timeout=FUNDAMENTAL_HTTP_TIMEOUT_SECONDS)
        r.raise_for_status()
        root = ET.fromstring(r.content)
        items = []
        for item in root.findall(".//item")[:limit]:
            items.append({
                "title": (item.findtext("title") or "").strip(),
                "link": (item.findtext("link") or "").strip(),
                "published": (item.findtext("pubDate") or "").strip(),
                "description": (item.findtext("description") or "").strip(),
            })
        return items


class CoinMarketCalProvider:
    name = "CoinMarketCal"
    base = "https://api.coinmarketcal.com/v2/events"

    def __init__(self, api_key: str | None = None):
        self.api_key = (api_key if api_key is not None else COINMARKETCAL_API_KEY).strip()

    @property
    def configured(self):
        return bool(self.api_key)

    def events(self, max_results: int = 20) -> list[dict]:
        if not self.configured:
            raise ProviderError("COINMARKETCAL_API_KEY is not configured.")
        data = _get_json(self.base, headers={"x-api-key": self.api_key}, params={"coins": "bitcoin", "limit": int(max_results)})
        body = data.get("data") if isinstance(data, dict) else None
        return body if isinstance(body, list) else []


class FMPProvider:
    name = "Financial Modeling Prep"
    crypto_base = "https://financialmodelingprep.com/stable/news/crypto-latest"
    forex_base = "https://financialmodelingprep.com/stable/news/forex-latest"

    def __init__(self, api_key: str | None = None):
        self.api_key = (api_key if api_key is not None else FMP_API_KEY).strip()

    @property
    def configured(self):
        return bool(self.api_key)

    def crypto_news(self, limit: int = 20) -> list[dict]:
        if not self.configured:
            raise ProviderError("FMP_API_KEY is not configured.")
        data = _get_json(self.crypto_base, params={"apikey": self.api_key, "limit": int(limit)})
        return data if isinstance(data, list) else []

    def forex_news(self, limit: int = 20) -> list[dict]:
        if not self.configured:
            raise ProviderError("FMP_API_KEY is not configured.")
        data = _get_json(self.forex_base, params={"apikey": self.api_key, "limit": int(limit)})
        return data if isinstance(data, list) else []



class CFTCProvider:
    """Public CFTC Commitments of Traders adapter.

    Uses the official Socrata public-reporting API. No paid key is required;
    an optional Socrata app token can be supplied through CFTC_COT_APP_TOKEN
    if the user's network starts hitting shared-IP throttling.
    """

    name = "CFTC COT"

    def __init__(self):
        self.enabled = bool(CFTC_COT_ENABLED)
        self.base = CFTC_COT_API_BASE
        self.app_token = CFTC_COT_APP_TOKEN
        self.tff_dataset = CFTC_COT_TFF_FUTURES_ONLY_DATASET
        self.disagg_dataset = CFTC_COT_DISAGG_FUTURES_ONLY_DATASET
        self.lookback_weeks = max(26, int(CFTC_COT_LOOKBACK_WEEKS))
        self.market_specs = self._parse_market_specs(CFTC_COT_MARKETS)

    @property
    def configured(self):
        return self.enabled

    @staticmethod
    def _parse_market_specs(raw: str) -> list[tuple[str, str]]:
        out = []
        for item in str(raw or "").split(";"):
            if "=" not in item:
                continue
            alias, query = item.split("=", 1)
            alias, query = alias.strip().upper(), query.strip()
            if alias and query:
                out.append((alias, query))
        return out

    def _rows(self, dataset: str, *, where: str | None = None, limit: int = 100, order: str = "report_date_as_yyyy_mm_dd DESC"):
        if not self.enabled:
            raise ProviderError("CFTC_COT_ENABLED is false.")
        headers = {}
        if self.app_token:
            headers["X-App-Token"] = self.app_token
        params = {"$limit": int(limit), "$order": order}
        if where:
            params["$where"] = where
        return _get_json(
            f"{self.base}/{dataset}.json",
            params=params,
            headers=headers,
        )

    @staticmethod
    def _num(row: dict, *names) -> float | None:
        for name in names:
            try:
                value = row.get(name)
                if value is not None and str(value).strip() != "":
                    return float(value)
            except Exception:
                continue
        return None

    @staticmethod
    def _date(row: dict) -> str:
        raw = str(row.get("report_date_as_yyyy_mm_dd") or row.get("report_date") or "")
        return raw[:10]

    @staticmethod
    def _clean_market_name(row: dict) -> str:
        return str(row.get("market_and_exchange_names") or row.get("contract_market_name") or "").strip()

    @staticmethod
    def _is_full_contract(name: str) -> bool:
        upper = name.upper()
        return not any(token in upper for token in ("MICRO", "NANO", "DIVIDEND", "MINI DOW"))

    def _latest_contract(self, dataset: str, market_query: str) -> dict | None:
        safe = market_query.replace("'", "''").upper()
        where = f"market_and_exchange_names like '%{safe}%'"
        rows = self._rows(dataset, where=where, limit=250)
        if not rows:
            return None
        # CFTC names can match multiple contract variants. Prefer the deepest
        # open-interest full-size contract on the most recent report date.
        rows = [r for r in rows if self._clean_market_name(r) and self._is_full_contract(self._clean_market_name(r))]
        if not rows:
            return None
        latest_date = max(self._date(r) for r in rows)
        same = [r for r in rows if self._date(r) == latest_date]
        same.sort(key=lambda r: self._num(r, "open_interest_all") or 0.0, reverse=True)
        return same[0] if same else None

    def _history(self, dataset: str, code: str) -> list[dict]:
        safe = str(code).replace("'", "''")
        where = f"cftc_contract_market_code='{safe}'"
        return self._rows(
            dataset,
            where=where,
            limit=self.lookback_weeks,
            order="report_date_as_yyyy_mm_dd DESC",
        )

    @staticmethod
    def _percentile(values: list[float], current: float) -> float | None:
        vals = [float(v) for v in values if v is not None]
        if not vals:
            return None
        return round(100.0 * sum(v <= current for v in vals) / len(vals), 1)

    def _normalize(self, row: dict, history: list[dict], *, category: str) -> dict:
        if category == "leveraged_funds":
            long_name, short_name = "lev_money_positions_long", "lev_money_positions_short"
        else:
            long_name, short_name = "m_money_positions_long_all", "m_money_positions_short_all"
        current_long = self._num(row, long_name) or 0.0
        current_short = self._num(row, short_name) or 0.0
        current_net = current_long - current_short

        hist = []
        for item in history:
            long = self._num(item, long_name)
            short = self._num(item, short_name)
            if long is not None and short is not None:
                hist.append({
                    "date": self._date(item),
                    "net": long - short,
                    "long": long,
                    "short": short,
                    "open_interest": self._num(item, "open_interest_all"),
                })
        hist.sort(key=lambda x: x["date"], reverse=True)
        previous_net = hist[1]["net"] if len(hist) > 1 else None
        return {
            "market_name": self._clean_market_name(row),
            "contract_market_name": row.get("contract_market_name"),
            "contract_code": row.get("cftc_contract_market_code"),
            "report_date": self._date(row),
            "category": category,
            "long": current_long,
            "short": current_short,
            "net": round(current_net, 2),
            "weekly_change_net": round(current_net - previous_net, 2) if previous_net is not None else None,
            "open_interest": self._num(row, "open_interest_all"),
            "percentile_156w": self._percentile([x["net"] for x in hist], current_net),
            "history_count": len(hist),
        }

    def snapshot(self) -> dict:
        if not self.enabled:
            raise ProviderError("CFTC_COT_ENABLED is false.")
        markets = {}
        errors = []
        for alias, query in self.market_specs:
            try:
                if alias in {"GOLD", "XAU", "OIL", "WTI"}:
                    dataset, category = self.disagg_dataset, "managed_money"
                else:
                    dataset, category = self.tff_dataset, "leveraged_funds"
                latest = self._latest_contract(dataset, query)
                if not latest:
                    errors.append(f"{alias}: market not found")
                    continue
                code = latest.get("cftc_contract_market_code")
                if not code:
                    errors.append(f"{alias}: contract code missing")
                    continue
                history = self._history(dataset, code)
                markets[alias] = self._normalize(latest, history, category=category)
            except Exception as exc:
                errors.append(f"{alias}: {exc}")
        if not markets and errors:
            raise ProviderError("; ".join(errors[:4]))
        return {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "dataset": {
                "tff_futures_only": self.tff_dataset,
                "disaggregated_futures_only": self.disagg_dataset,
            },
            "markets": markets,
            "errors": errors[:10],
            "source": "CFTC Public Reporting Environment",
            "source_url": self.base,
        }


class GDELTProvider:
    """Free GDELT DOC 2.0 + Context 2.0 news adapter.

    GDELT requires no API key. The adapter deduplicates URLs across several
    market-specific queries and preserves the raw tone/metadata when present.
    """

    name = "GDELT News"

    def __init__(self):
        self.enabled = bool(GDELT_NEWS_ENABLED)
        self.doc_url = GDELT_DOC_API_BASE
        self.context_url = GDELT_CONTEXT_API_BASE
        self.timespan = GDELT_TIMESPAN
        self.max_records = max(10, min(200, int(GDELT_MAX_RECORDS)))
        self.refresh_seconds = max(60, int(GDELT_REFRESH_MINUTES) * 60)
        self.queries = self._parse_queries(GDELT_QUERIES)
        self._last_snapshot: dict | None = None
        self._last_refresh_at: datetime | None = None

    @property
    def configured(self):
        return self.enabled

    @staticmethod
    def _parse_queries(raw: str) -> list[tuple[str, str]]:
        out = []
        for item in str(raw or "").split(";"):
            if ":" not in item:
                continue
            label, query = item.split(":", 1)
            label, query = label.strip().upper(), query.strip()
            if label and query:
                out.append((label, query))
        return out

    @staticmethod
    def _normalize_article(row: dict, *, source: str, query_label: str) -> dict:
        return {
            "title": str(row.get("title") or row.get("name") or "").strip(),
            "url": str(row.get("url") or row.get("documentidentifier") or "").strip(),
            "domain": str(row.get("domain") or "").strip(),
            "seendate": row.get("seendate") or row.get("date") or row.get("published"),
            "language": row.get("language"),
            "sourcecountry": row.get("sourcecountry"),
            "tone": row.get("tone"),
            "text": str(row.get("snippet") or row.get("description") or row.get("text") or "").strip(),
            "source": source,
            "query": query_label,
        }

    def _fetch(self, url: str, query: str, label: str, *, context: bool = False) -> list[dict]:
        params = {
            "query": query,
            "mode": "artlist",
            "format": "json",
            "maxrecords": self.max_records,
            "timespan": self.timespan,
            "sort": "datedesc",
        }
        data = _get_json(url, params=params)
        rows = data.get("articles") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return []
        source = "GDELT Context 2.0" if context else "GDELT DOC 2.0"
        return [self._normalize_article(x, source=source, query_label=label) for x in rows]

    def snapshot(self) -> dict:
        if not self.enabled:
            raise ProviderError("GDELT_NEWS_ENABLED is false.")
        now = datetime.now(timezone.utc)
        if (
            self._last_snapshot is not None
            and self._last_refresh_at is not None
            and (now - self._last_refresh_at).total_seconds() < self.refresh_seconds
        ):
            cached = dict(self._last_snapshot)
            cached["cached"] = True
            cached["cache_age_seconds"] = round((now - self._last_refresh_at).total_seconds(), 1)
            return cached

        articles: list[dict] = []
        errors = []
        for label, query in self.queries:
            try:
                articles.extend(self._fetch(self.doc_url, query, label, context=False))
            except Exception as exc:
                errors.append(f"DOC {label}: {exc}")

        # Context search is especially useful for macro surprise/risk language.
        macro_query = next((q for label, q in self.queries if label == "MACRO"), None)
        if macro_query:
            try:
                articles.extend(self._fetch(self.context_url, macro_query, "MACRO_CONTEXT", context=True))
            except Exception as exc:
                errors.append(f"CONTEXT MACRO: {exc}")

        dedup = {}
        for item in articles:
            key = item.get("url") or f"{item.get('title')}|{item.get('seendate')}"
            if not key:
                continue
            if key not in dedup:
                dedup[key] = item
        items = list(dedup.values())
        items.sort(key=lambda x: str(x.get("seendate") or ""), reverse=True)
        if not items and errors:
            raise ProviderError("; ".join(errors[:4]))
        snapshot = {
            "updated_at": now.isoformat(),
            "items": items[: self.max_records * 2],
            "article_count": len(items),
            "errors": errors[:10],
            "queries": [label for label, _ in self.queries],
            "source": "GDELT DOC 2.0 / Context 2.0",
            "cached": False,
        }
        self._last_snapshot = snapshot
        self._last_refresh_at = now
        return snapshot


class CryptoFearGreedProvider:
    """Free Alternative.me Crypto Fear & Greed index adapter.

    This is a sentiment observation, not a standalone directional signal. The
    caller should keep it visible in OBSERVE mode until it is validated against
    a sufficiently large, out-of-sample BTC paper-trading sample.
    """

    name = "Crypto Fear & Greed"
    url = "https://api.alternative.me/fng/"

    def __init__(self, enabled: bool | None = None):
        self.enabled = CRYPTO_FEAR_GREED_ENABLED if enabled is None else bool(enabled)

    @property
    def configured(self) -> bool:
        return self.enabled

    def snapshot(self) -> dict:
        if not self.enabled:
            raise ProviderError("CRYPTO_FEAR_GREED_ENABLED is false.")
        payload = _get_json(self.url, params={"limit": 2, "format": "json"})
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list) or not rows:
            raise ProviderError("Fear & Greed response contained no data rows.")

        parsed = []
        for row in rows[:2]:
            if not isinstance(row, dict):
                continue
            try:
                value = int(row.get("value"))
                timestamp = int(row.get("timestamp"))
            except (TypeError, ValueError):
                continue
            if not 0 <= value <= 100 or timestamp <= 0:
                continue
            parsed.append({
                "value": value,
                "classification": str(row.get("value_classification") or "Unknown"),
                "timestamp": datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat(),
            })
        if not parsed:
            raise ProviderError("Fear & Greed response contained no valid index values.")
        current = parsed[0]
        previous = parsed[1] if len(parsed) > 1 else None
        return {
            "source": self.name,
            "source_url": self.url,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "current": current,
            "previous": previous,
            "change": (current["value"] - previous["value"]) if previous else None,
            "observation_age_seconds": max(0, int(datetime.now(timezone.utc).timestamp()) - int(datetime.fromisoformat(current["timestamp"]).timestamp())),
            "interpretation": "sentiment context only; not a trade signal",
        }


class UnifiedEconomicCalendarProvider:
    """Official-source economic calendar aggregation.

    The calendar intentionally separates exact-time releases from date-only
    meeting schedules. Date-only items are useful for planning but do not
    activate the bot's minute-level event guard.
    """

    name = "Unified Economic Calendar"

    def __init__(self):
        self.enabled = bool(
            ECONOMIC_CALENDAR_FRED or ECONOMIC_CALENDAR_BLS or ECONOMIC_CALENDAR_BEA
            or ECONOMIC_CALENDAR_FED or ECONOMIC_CALENDAR_ECB or ECONOMIC_CALENDAR_BOE
            or ECONOMIC_CALENDAR_BOJ or ECONOMIC_CALENDAR_BOC
        )

    @property
    def configured(self):
        return bool(self.enabled)

    @staticmethod
    def _importance(name: str, default: int = 2) -> int:
        n = (name or "").lower()
        high = (
            "consumer price", "cpi", "employment situation", "nonfarm", "payroll",
            "fomc", "interest rate", "monetary policy", "gdp", "personal income",
            "personal consumption", "pce", "policy rate", "rate announcement",
            "monetary policy report",
        )
        return 3 if any(x in n for x in high) else default

    @staticmethod
    def _event(
        *,
        name: str,
        dt: datetime,
        country: str,
        source: str,
        url: str,
        importance: int,
        time_precision: str = "exact",
    ) -> dict:
        return {
            "Event": name,
            "Date": dt.astimezone(timezone.utc).isoformat(),
            "Country": country,
            "Importance": importance,
            "Forecast": None,
            "TEForecast": None,
            "Actual": None,
            "Previous": None,
            "source": source,
            "source_url": url,
            "time_precision": time_precision,
        }

    @staticmethod
    def _et_datetime(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
        return datetime(year, month, day, hour, minute, tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)

    @staticmethod
    def _parse_month_day(text: str, year: int) -> tuple[int, int] | None:
        m = re.search(r"\b([A-Z][a-z]+)\s+(\d{1,2})\b", text)
        if not m:
            return None
        try:
            month = datetime.strptime(m.group(1), "%B").month
            return month, int(m.group(2))
        except ValueError:
            return None

    def _fred(self, now: datetime, end: datetime) -> list[dict]:
        if not ECONOMIC_CALENDAR_FRED or not FRED_API_KEY:
            return []
        data = _get_json(
            "https://api.stlouisfed.org/fred/releases/dates",
            params={
                "api_key": FRED_API_KEY,
                "file_type": "json",
                "realtime_start": now.date().isoformat(),
                "realtime_end": end.date().isoformat(),
                "include_release_dates_with_no_data": "true",
                "limit": 1000,
                "order_by": "release_date",
                "sort_order": "asc",
            },
        )
        out = []
        for row in data.get("release_dates", []):
            raw = str(row.get("date") or "")
            try:
                d = datetime.fromisoformat(raw).date()
            except Exception:
                continue
            if not (now.date() <= d <= end.date()):
                continue
            name = str(row.get("release_name") or "FRED release")
            # FRED's all-releases endpoint exposes dates, not release times.
            dt = datetime(d.year, d.month, d.day, 12, 0, tzinfo=timezone.utc)
            out.append(self._event(
                name=f"{name} (FRED release date)",
                dt=dt,
                country="United States",
                source="FRED",
                url="https://fred.stlouisfed.org/releases",
                importance=self._importance(name, 1),
                time_precision="date",
            ))
        return out

    def _bls(self, now: datetime, end: datetime) -> list[dict]:
        if not ECONOMIC_CALENDAR_BLS:
            return []
        from bs4 import BeautifulSoup
        out = []
        months = {(now.year, now.month)}
        cursor = datetime(now.year, now.month, 1, tzinfo=timezone.utc)
        for _ in range(3):
            if cursor <= end + timedelta(days=31):
                months.add((cursor.year, cursor.month))
            cursor = (cursor + timedelta(days=32)).replace(day=1)
        for year, month in sorted(months):
            url = f"https://www.bls.gov/schedule/{year}/{month:02d}_sched_list.htm"
            text = _get_text(url)
            soup = BeautifulSoup(text, "html.parser")
            page_text = soup.get_text(" ", strip=True)
            # The list-view table has rows like:
            # Thursday, October 1, 2026 10:00 AM <release name>.
            pattern = re.compile(
                r"(?P<weekday>Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),\s*"
                r"(?P<month>[A-Za-z]+)\s+(?P<day>\d{1,2}),\s*(?P<year>\d{4})\s+"
                r"(?P<time>\d{1,2}:\d{2}\s*[AP]M)\s+"
                r"(?P<name>.*?)(?=(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),\s*[A-Za-z]+\s+\d{1,2},\s+\d{4}\s+|\Z)",
                re.I,
            )
            for m in pattern.finditer(page_text):
                try:
                    d = datetime.strptime(
                        f"{m.group('month')} {m.group('day')} {m.group('year')} {m.group('time')}",
                        "%B %d %Y %I:%M %p",
                    )
                    dt = d.replace(tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc)
                except Exception:
                    continue
                if not (now <= dt <= end):
                    continue
                name = re.sub(r"\s+", " ", m.group("name")).strip(" .")
                if not name or "NOTE:" in name.upper():
                    continue
                out.append(self._event(
                    name=name,
                    dt=dt,
                    country="United States",
                    source="BLS",
                    url="https://www.bls.gov/schedule/",
                    importance=self._importance(name, 2),
                    time_precision="exact",
                ))
        return out

    def _bea(self, now: datetime, end: datetime) -> list[dict]:
        if not ECONOMIC_CALENDAR_BEA:
            return []
        from bs4 import BeautifulSoup
        url = "https://www.bea.gov/news/schedule/full"
        text = _get_text(url)
        soup = BeautifulSoup(text, "html.parser")
        page_text = soup.get_text(" ", strip=True)
        out = []
        # Current BEA schedule text is normalized to:
        # January 8 8:30 AM News <release>.
        pattern = re.compile(
            r"\b(?P<month>January|February|March|April|May|June|July|August|September|October|November|December)\s+"
            r"(?P<day>\d{1,2})\s+(?P<time>\d{1,2}:\d{2}\s*[AP]M)\s+"
            r"(?P<kind>News|Data|Article|Visual Data)\s+"
            r"(?P<name>.*?)(?=\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2}\s+\d{1,2}:\d{2}\s*[AP]M\s+|\bTo Be Announced\b|\Z)",
            re.I,
        )
        year = now.year
        for m in pattern.finditer(page_text):
            try:
                dt_local = datetime.strptime(
                    f"{m.group('month')} {m.group('day')} {year} {m.group('time')}",
                    "%B %d %Y %I:%M %p",
                ).replace(tzinfo=ZoneInfo("America/New_York"))
                dt = dt_local.astimezone(timezone.utc)
            except Exception:
                continue
            if not (now <= dt <= end):
                continue
            name = re.sub(r"\s+", " ", m.group("name")).strip(" .")
            if not name:
                continue
            out.append(self._event(
                name=name,
                dt=dt,
                country="United States",
                source="BEA",
                url=url,
                importance=self._importance(name, 2),
                time_precision="exact",
            ))
        return out

    def _fed(self, now: datetime, end: datetime) -> list[dict]:
        if not ECONOMIC_CALENDAR_FED:
            return []
        from bs4 import BeautifulSoup
        url = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
        text = _get_text(url)
        soup = BeautifulSoup(text, "html.parser")
        body = soup.get_text("\n", strip=True)
        out = []
        # Parse the explicit 2026/2027 calendar section.
        for year in range(now.year, end.year + 1):
            m_year = re.search(rf"{year}\s+FOMC Meetings(?P<body>.*?)(?=\n(?:{year+1}|{year-1})\s+FOMC Meetings|\Z)", body, re.S)
            if not m_year:
                continue
            section = m_year.group("body")
            month_names = list(_calendar.month_name)[1:]
            for month_name in month_names:
                mm = re.search(
                    rf"\b{month_name}\b\s*\n(?P<dates>\d{{1,2}}(?:-\d{{1,2}})?(?:\s*\*)?)",
                    section,
                    re.I,
                )
                if not mm:
                    continue
                dates = mm.group("dates").replace("*", "").strip()
                parts = dates.split("-")
                try:
                    start_day = int(parts[0])
                    end_day = int(parts[1]) if len(parts) > 1 else start_day
                    # Meeting decision is released on the second day at 14:00 ET.
                    dt = self._et_datetime(year, datetime.strptime(month_name, "%B").month, end_day, 14, 0)
                except Exception:
                    continue
                if now <= dt <= end:
                    out.append(self._event(
                        name="FOMC Meeting / Statement",
                        dt=dt,
                        country="United States",
                        source="Federal Reserve",
                        url=url,
                        importance=3,
                        time_precision="exact",
                    ))
        return out

    @staticmethod
    def _date_only(year: int, month: int, day: int, tz_name: str = "UTC") -> datetime:
        return datetime(year, month, day, 12, 0, tzinfo=ZoneInfo(tz_name)).astimezone(timezone.utc)

    def _ecb(self, now: datetime, end: datetime) -> list[dict]:
        if not ECONOMIC_CALENDAR_ECB:
            return []
        from bs4 import BeautifulSoup
        url = "https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.en.html"
        text = BeautifulSoup(_get_text(url), "html.parser").get_text(" ", strip=True)
        out=[]
        for m in re.finditer(r"\b(\d{2})/(\d{2})/(\d{4})\b", text):
            day, month, year = map(int, m.groups())
            start=m.end()
            snippet=text[start:start+180]
            if "monetary policy meeting" not in snippet.lower():
                continue
            dt=self._date_only(year, month, day, "Europe/Berlin")
            if now <= dt <= end:
                out.append(self._event(
                    name="ECB Governing Council monetary policy meeting",
                    dt=dt, country="Euro Area", source="ECB", url=url,
                    importance=3, time_precision="date",
                ))
        return out

    def _boe(self, now: datetime, end: datetime) -> list[dict]:
        if not ECONOMIC_CALENDAR_BOE:
            return []
        from bs4 import BeautifulSoup
        url = "https://www.bankofengland.co.uk/monetary-policy/upcoming-mpc-dates"
        text = BeautifulSoup(_get_text(url), "html.parser").get_text(" ", strip=True)
        out=[]
        for m in re.finditer(
            r"\b(?:Thursday|Wednesday|Tuesday|Monday|Friday)\s+(\d{1,2})\s+([A-Za-z]+)\b",
            text,
        ):
            day, month = int(m.group(1)), m.group(2)
            try:
                month_num=datetime.strptime(month, "%B").month
            except ValueError:
                continue
            year=now.year
            dt=self._date_only(year, month_num, day, "Europe/London")
            snippet=text[m.end():m.end()+100]
            if "MPC" not in text[max(0,m.start()-80):m.end()+100]:
                continue
            if now <= dt <= end:
                out.append(self._event(
                    name="Bank of England MPC decision",
                    dt=dt, country="United Kingdom", source="BoE", url=url,
                    importance=3, time_precision="date",
                ))
        return out

    def _boj(self, now: datetime, end: datetime) -> list[dict]:
        if not ECONOMIC_CALENDAR_BOJ:
            return []
        from bs4 import BeautifulSoup
        url = "https://www.boj.or.jp/en/mopo/mpmsche_minu/index.htm"
        text = BeautifulSoup(_get_text(url), "html.parser").get_text(" ", strip=True)
        out=[]
        year=now.year
        # e.g. "Oct. 29 (Thurs.), 30 (Fri.)"
        pattern=re.compile(r"\b([A-Z][a-z]{2})\.\s+(\d{1,2})\s+\([A-Za-z]+\),\s*(\d{1,2})\s+\([A-Za-z]+\)")
        for m in pattern.finditer(text):
            try:
                month_num=datetime.strptime(m.group(1), "%b").month
                day=int(m.group(2)); second=int(m.group(3))
            except ValueError:
                continue
            # Policy statement is released after the second day; use date-only.
            dt=self._date_only(year, month_num, second, "Asia/Tokyo")
            if now <= dt <= end:
                out.append(self._event(
                    name="Bank of Japan monetary policy meeting",
                    dt=dt, country="Japan", source="BoJ", url=url,
                    importance=3, time_precision="date",
                ))
        return out

    def _boc(self, now: datetime, end: datetime) -> list[dict]:
        if not ECONOMIC_CALENDAR_BOC:
            return []
        from bs4 import BeautifulSoup
        url = "https://www.bankofcanada.ca/press/upcoming-events/"
        text = BeautifulSoup(_get_text(url), "html.parser").get_text(" ", strip=True)
        out=[]
        pattern=re.compile(
            r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+"
            r"(\d{1,2}),\s*(\d{4})\s+(?:Interest Rate Announcement(?: and Monetary Policy Report)?)"
            r"(?:\s+(\d{1,2}:\d{2})\s*\(ET\))?",
            re.I,
        )
        for m in pattern.finditer(text):
            try:
                month_num=datetime.strptime(m.group(1), "%B").month
                day, year=int(m.group(2)), int(m.group(3))
                hh,mm=(9,45) if not m.group(4) else map(int,m.group(4).split(":"))
                dt=self._et_datetime(year, month_num, day, int(hh), int(mm))
            except Exception:
                continue
            if now <= dt <= end:
                out.append(self._event(
                    name="Bank of Canada interest rate announcement",
                    dt=dt, country="Canada", source="BoC", url=url,
                    importance=3, time_precision="exact",
                ))
        return out

    def calendar(self, now: datetime, days_ahead: int | None = None) -> list[dict]:
        if not self.enabled:
            return []
        days = max(1, int(days_ahead or ECONOMIC_CALENDAR_DAYS_AHEAD))
        end = now + timedelta(days=days)
        out=[]
        errors=[]
        funcs=[
            ("FRED", self._fred), ("BLS", self._bls), ("BEA", self._bea),
            ("Federal Reserve", self._fed), ("ECB", self._ecb), ("BoE", self._boe),
            ("BoJ", self._boj), ("BoC", self._boc),
        ]
        for name, fn in funcs:
            try:
                out.extend(fn(now, end))
            except Exception as exc:
                errors.append(f"{name}: {exc}")
        dedup={}
        for e in out:
            key=f"{e.get('Event')}|{e.get('Date')}|{e.get('Country')}"
            dedup[key]=e
        rows=list(dedup.values())
        rows.sort(key=lambda e: str(e.get("Date") or ""))
        return {"events": rows, "errors": errors[:10], "source": self.name}


class BEAProvider:
    name = "BEA"
    base = "https://apps.bea.gov/api/data"

    def __init__(self, api_key: str | None = None):
        from config.settings import BEA_API_KEY
        self.api_key = (api_key if api_key is not None else BEA_API_KEY).strip()

    @property
    def configured(self):
        return bool(self.api_key)

    def nipa_table(self, table_name: str, year: str = "X", frequency: str = "Q") -> list[dict]:
        if not self.configured:
            raise ProviderError("BEA_API_KEY is not configured.")
        data = _get_json(self.base, params={
            "UserID": self.api_key, "method": "GetData", "datasetname": "NIPA",
            "TableName": table_name, "Frequency": frequency, "Year": year, "ResultFormat": "JSON",
        })
        try:
            return data["BEAAPI"]["Results"]["Data"]
        except Exception:
            return []


class CMEFedWatchProvider:
    """Optional CME FedWatch REST adapter.

    CME's FedWatch API is a licensed product. The endpoint/authorization shape
    is supplied by the subscriber, so this adapter never scrapes the website.
    """
    name = "CME FedWatch"

    def __init__(self):
        from config.settings import CME_FEDWATCH_API_TOKEN, CME_FEDWATCH_API_URL
        self.url = CME_FEDWATCH_API_URL
        self.token = CME_FEDWATCH_API_TOKEN

    @property
    def configured(self):
        return bool(self.url and self.token)

    def snapshot(self) -> Any:
        if not self.configured:
            raise ProviderError("CME_FEDWATCH_API_URL/TOKEN are not configured.")
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        return _get_json(self.url, headers=headers)


class ClevelandFedNowcastProvider:
    name = "Cleveland Fed Inflation Nowcast"
    url = "https://www.clevelandfed.org/indicators-and-data/inflation-nowcasting"

    @property
    def configured(self):
        from config.settings import CLEVELAND_NOWCAST_ENABLED
        return bool(CLEVELAND_NOWCAST_ENABLED)

    def latest(self) -> dict:
        if not self.configured:
            raise ProviderError("Cleveland Fed nowcast provider disabled.")
        from bs4 import BeautifulSoup
        r = requests.get(self.url, timeout=FUNDAMENTAL_HTTP_TIMEOUT_SECONDS)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "html.parser")
        # Locate rows with four numeric inflation columns. The page is public
        # but not a formal API, so parsing failure is treated as source-down.
        tables = soup.find_all("table")
        candidates = []
        for table in tables:
            headers = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
            if not any("core cpi" in h for h in headers):
                continue
            for tr in table.find_all("tr"):
                cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
                if len(cells) < 5:
                    continue
                nums = []
                for cell in cells[1:5]:
                    try: nums.append(float(cell.replace("%", "").strip()))
                    except Exception: nums.append(None)
                if sum(x is not None for x in nums) >= 3:
                    candidates.append({"period": cells[0], "cpi": nums[0], "core_cpi": nums[1], "pce": nums[2], "core_pce": nums[3]})
        if not candidates:
            raise ProviderError("Unable to parse Cleveland Fed nowcast table.")
        return {"rows": candidates[:4], "source_url": self.url}


class AtlantaFedGDPNowProvider:
    """Public Atlanta Fed GDPNow page adapter.

    GDPNow is a public model nowcast, not an official Atlanta Fed forecast. A
    parser failure is treated as source-down and never blocks paper mode.
    """
    name = "Atlanta Fed GDPNow"
    url = "https://www.atlantafed.org/research-and-data/data/gdpnow/current-and-past-gdpnow-commentaries"

    @property
    def configured(self):
        from config.settings import ATLANTA_GDPNOW_ENABLED
        return bool(ATLANTA_GDPNOW_ENABLED)

    def latest(self) -> dict:
        if not self.configured:
            raise ProviderError("Atlanta Fed GDPNow provider disabled.")
        from bs4 import BeautifulSoup
        r = requests.get(self.url, timeout=FUNDAMENTAL_HTTP_TIMEOUT_SECONDS)
        r.raise_for_status()
        text = BeautifulSoup(r.text, "html.parser").get_text(" ", strip=True)
        patterns = [
            r"GDPNow model estimate for real GDP growth[^.]{0,220}?is\s+([-+]?\d+(?:\.\d+)?)\s+percent",
            r"([-+]?\d+(?:\.\d+)?)\s*%+\s+[^.]{0,100}?GDPNow Estimate",
        ]
        estimate = None
        for pattern in patterns:
            m = re.search(pattern, text, flags=re.IGNORECASE)
            if m:
                estimate = float(m.group(1)); break
        if estimate is None:
            raise ProviderError("Unable to parse Atlanta Fed GDPNow estimate.")
        m_date = re.search(r"Updated:\s*([A-Za-z]+\s+\d{1,2},\s+\d{4})", text, flags=re.IGNORECASE)
        return {"estimate": estimate, "updated": m_date.group(1) if m_date else None, "source_url": self.url}
