
from __future__ import annotations

from datetime import datetime, timezone

import requests

from fundamental.providers import CFTCProvider, GDELTProvider, _get_json


def test_cftc_normalize_managed_money_net_and_percentile():
    provider = CFTCProvider()
    row = {
        "market_and_exchange_names": "GOLD - COMMODITY EXCHANGE INC.",
        "contract_market_name": "GOLD",
        "cftc_contract_market_code": "088691",
        "report_date_as_yyyy_mm_dd": "2026-09-29T00:00:00.000",
        "m_money_positions_long_all": "150000",
        "m_money_positions_short_all": "50000",
        "open_interest_all": "400000",
    }
    history = [
        {**row, "report_date_as_yyyy_mm_dd": "2026-09-29", "m_money_positions_long_all": "150000", "m_money_positions_short_all": "50000"},
        {**row, "report_date_as_yyyy_mm_dd": "2026-09-22", "m_money_positions_long_all": "145000", "m_money_positions_short_all": "55000"},
        {**row, "report_date_as_yyyy_mm_dd": "2026-09-15", "m_money_positions_long_all": "120000", "m_money_positions_short_all": "60000"},
    ]
    out = provider._normalize(row, history, category="managed_money")
    assert out["net"] == 100000
    assert out["weekly_change_net"] == 10000
    assert out["percentile_156w"] == 100.0
    assert out["contract_code"] == "088691"


def test_gdelt_snapshot_deduplicates_urls(monkeypatch):
    provider = GDELTProvider()
    rows = [
        {"title": "Bitcoin headline", "url": "https://example.com/a", "seendate": "20261008T080000Z"},
        {"title": "Bitcoin headline duplicate", "url": "https://example.com/a", "seendate": "20261008T080100Z"},
        {"title": "Fed headline", "url": "https://example.com/b", "seendate": "20261008T080200Z"},
    ]

    def fake_fetch(url, query, label, context=False):
        return [provider._normalize_article(x, source="GDELT DOC 2.0", query_label=label) for x in rows]

    monkeypatch.setattr(provider, "_fetch", fake_fetch)
    provider.queries = [("BTC", "bitcoin"), ("MACRO", "FOMC")]
    out = provider.snapshot()
    assert out["article_count"] == 2
    assert len(out["items"]) == 2


def test_http_error_is_sanitized(monkeypatch):
    class FakeResponse:
        status_code = 402
        reason = "Payment Required"

    def fake_get(*args, **kwargs):
        raise requests.HTTPError(
            "https://financialmodelingprep.com/stable/news/crypto-latest?apikey=SUPER_SECRET",
            response=FakeResponse(),
        )

    monkeypatch.setattr(requests, "get", fake_get)
    try:
        _get_json("https://financialmodelingprep.com/stable/news/crypto-latest", params={"apikey": "SUPER_SECRET"})
    except RuntimeError as exc:
        text = str(exc)
        assert "SUPER_SECRET" not in text
        assert "402" in text
    else:
        raise AssertionError("expected ProviderError/RuntimeError")


def test_unified_calendar_date_only_does_not_create_exact_timestamp_guard():
    from fundamental.providers import UnifiedEconomicCalendarProvider

    dt = datetime(2026, 10, 28, 12, tzinfo=timezone.utc)
    event = UnifiedEconomicCalendarProvider._event(
        name="ECB Governing Council monetary policy meeting",
        dt=dt,
        country="Euro Area",
        source="ECB",
        url="https://www.ecb.europa.eu/",
        importance=3,
        time_precision="date",
    )
    assert event["time_precision"] == "date"
    assert event["Importance"] == 3


def test_crypto_fear_greed_provider_parses_and_bounds_values(monkeypatch):
    from fundamental.providers import CryptoFearGreedProvider

    monkeypatch.setattr(
        "fundamental.providers._get_json",
        lambda *args, **kwargs: {
            "data": [
                {"value": "72", "value_classification": "Greed", "timestamp": "1791504000"},
                {"value": "64", "value_classification": "Greed", "timestamp": "1791417600"},
            ]
        },
    )
    snapshot = CryptoFearGreedProvider(enabled=True).snapshot()
    assert snapshot["current"]["value"] == 72
    assert snapshot["current"]["classification"] == "Greed"
    assert snapshot["previous"]["value"] == 64
    assert snapshot["change"] == 8
    assert snapshot["interpretation"].endswith("not a trade signal")


def test_crypto_fear_greed_provider_rejects_invalid_payload(monkeypatch):
    from fundamental.providers import CryptoFearGreedProvider, ProviderError

    monkeypatch.setattr("fundamental.providers._get_json", lambda *args, **kwargs: {"data": [{"value": "150", "timestamp": "0"}]})
    try:
        CryptoFearGreedProvider(enabled=True).snapshot()
    except ProviderError as exc:
        assert "no valid index values" in str(exc)
    else:
        raise AssertionError("expected ProviderError for invalid Fear & Greed data")
