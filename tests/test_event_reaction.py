from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from fundamental.history import (
    FundamentalHistory,
    HORIZONS,
    RESEARCH_CATEGORIES,
    classify_research_category,
    compute_reaction_metrics,
    determine_direction,
    extract_pre_event_baseline,
    parse_utc_dt,
    utc_iso,
    utc_now,
    validate_horizon_candles,
)
from fundamental.engine import apply_to_decision


# =====================================================================
# FIXTURES
# =====================================================================

@pytest.fixture
def temp_history(tmp_path: Path) -> FundamentalHistory:
    db_file = tmp_path / "test_reactions.db"
    return FundamentalHistory(db_path=db_file)


def make_mock_candles(start_dt: datetime, n_minutes: int, base_price: float = 60000.0) -> pd.DataFrame:
    rows = []
    price = base_price
    for i in range(n_minutes):
        open_time = start_dt + timedelta(minutes=i)
        close_time = open_time + timedelta(minutes=1)
        # Synthetic upward drift + jitter
        price += (i % 3 - 1) * 10.0 + 5.0
        high = price + 15.0
        low = price - 15.0
        vol = 2.0 + (i % 5) * 0.5
        rows.append({
            "Open Time": open_time.isoformat(),
            "Close Time": close_time.isoformat(),
            "Open": price - 2.0,
            "High": high,
            "Low": low,
            "Close": price,
            "Volume": vol,
        })
    return pd.DataFrame(rows)


# =====================================================================
# UNIT TESTS
# =====================================================================

def test_timezone_conversion_and_iso():
    # Naive dt
    naive = datetime(2026, 10, 15, 12, 30, 0)
    parsed = parse_utc_dt(naive)
    assert parsed.tzinfo == timezone.utc
    assert parsed.hour == 12

    # String with offset (-04:00)
    offset_str = "2026-10-15T08:30:00-04:00"
    parsed_offset = parse_utc_dt(offset_str)
    assert parsed_offset.tzinfo == timezone.utc
    assert parsed_offset.hour == 12  # 08:30 -04:00 is 12:30 UTC

    # UTC string
    utc_str = "2026-10-15T12:30:00Z"
    parsed_utc = parse_utc_dt(utc_str)
    assert parsed_utc.tzinfo == timezone.utc
    assert parsed_utc.minute == 30

    # utc_iso formatting
    iso = utc_iso(parsed_utc)
    assert "2026-10-15T12:30:00" in iso

    # Invalid input
    assert parse_utc_dt(None) is None
    assert parse_utc_dt("") is None
    assert parse_utc_dt("not_a_date") is None


def test_research_category_classification():
    assert classify_research_category("US CPI MoM") == "CPI"
    assert classify_research_category("Core PCE Price Index") == "CPI"
    assert classify_research_category("PPI Final Demand MoM") == "PPI"
    assert classify_research_category("Nonfarm Payrolls") == "NFP"
    assert classify_research_category("ADP Employment Change") == "NFP"
    assert classify_research_category("FOMC Rate Decision") == "FOMC"
    assert classify_research_category("ECB Interest Rate Decision") == "INTEREST_RATE"
    assert classify_research_category("BoE Official Bank Rate") == "INTEREST_RATE"
    assert classify_research_category("Real GDP Annualized QoQ") == "GDP"
    assert classify_research_category("Initial Jobless Claims") == "UNEMPLOYMENT"
    assert classify_research_category("Unemployment Rate") == "UNEMPLOYMENT"
    assert classify_research_category("Retail Sales MoM") == "OTHER"
    assert classify_research_category("ISM Manufacturing PMI") == "OTHER"


def test_directional_classification():
    assert determine_direction(0.50, threshold_pct=0.10) == "BULLISH"
    assert determine_direction(-0.25, threshold_pct=0.10) == "BEARISH"
    assert determine_direction(0.08, threshold_pct=0.10) == "NEUTRAL"
    assert determine_direction(-0.09, threshold_pct=0.10) == "NEUTRAL"
    assert determine_direction(0.10, threshold_pct=0.10) == "BULLISH"
    assert determine_direction(-0.10, threshold_pct=0.10) == "BEARISH"


def test_baseline_selection_strictly_pre_event():
    release_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    # Candles starting at 12:15 up to 12:45 (30 candles)
    candles = make_mock_candles(start_dt=release_dt - timedelta(minutes=15), n_minutes=30, base_price=65000.0)

    baseline = extract_pre_event_baseline(release_dt, candles)
    assert baseline is not None
    assert baseline["baseline_price"] > 0
    assert baseline["baseline_volume"] > 0
    assert baseline["baseline_timeframe"] == "1m"

    # Pre-event bar must have Open Time strictly < 12:30:00 (i.e. 12:29:00 bar)
    baseline_dt = parse_utc_dt(baseline["baseline_timestamp"])
    assert baseline_dt < release_dt
    assert baseline_dt == release_dt - timedelta(minutes=1)

    # If only post-event candles exist, baseline must be None (no lookahead / future data)
    post_only_candles = make_mock_candles(start_dt=release_dt, n_minutes=15, base_price=65000.0)
    assert extract_pre_event_baseline(release_dt, post_only_candles) is None


def test_compute_reaction_metrics():
    baseline_price = 60000.0
    baseline_volume = 2.0  # 2.0 BTC / min
    release_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)

    # 5m window candles (5 bars)
    candles = pd.DataFrame([
        {"Open Time": (release_dt + timedelta(minutes=0)).isoformat(), "High": 60100.0, "Low": 59950.0, "Close": 60050.0, "Volume": 4.0},
        {"Open Time": (release_dt + timedelta(minutes=1)).isoformat(), "High": 60200.0, "Low": 60000.0, "Close": 60150.0, "Volume": 5.0},
        {"Open Time": (release_dt + timedelta(minutes=2)).isoformat(), "High": 60300.0, "Low": 60100.0, "Close": 60250.0, "Volume": 6.0},
        {"Open Time": (release_dt + timedelta(minutes=3)).isoformat(), "High": 60400.0, "Low": 60200.0, "Close": 60350.0, "Volume": 5.0},
        {"Open Time": (release_dt + timedelta(minutes=4)).isoformat(), "High": 60500.0, "Low": 60300.0, "Close": 60450.0, "Volume": 5.0},
    ])

    metrics = compute_reaction_metrics(baseline_price, baseline_volume, candles, horizon_seconds=300)

    # Final close is 60450.0 -> return = (60450 - 60000) / 60000 = +0.75%
    expected_ret = ((60450.0 - 60000.0) / 60000.0) * 100.0
    assert metrics["price"] == 60450.0
    assert abs(metrics["return_pct"] - expected_ret) < 1e-4
    assert metrics["directional_reaction"] == "BULLISH"

    # Window high = 60500.0, low = 59950.0
    assert metrics["window_high"] == 60500.0
    assert metrics["window_low"] == 59950.0
    expected_volatility = ((60500.0 - 59950.0) / 60000.0) * 100.0  # 550 / 60000 = ~0.9167%
    assert abs(metrics["realized_volatility"] - expected_volatility) < 1e-4

    # Total volume = 25.0, 5 min -> 5.0 BTC/min. Baseline = 2.0 -> ((5.0 - 2.0) / 2.0) * 100 = +150%
    assert metrics["volume"] == 25.0
    assert metrics["volume_change"] == 150.0
    assert metrics["candle_count"] == 5


def test_event_deduplication_and_upsert(temp_history: FundamentalHistory):
    event_data = {
        "event_key": "cpi_2026_10_15",
        "name": "US CPI MoM",
        "release_time": "2026-10-15T12:30:00+00:00",
        "category": "INFLATION",
        "importance": 3,
        "consensus": 0.2,
        "estimate": 0.3,
        "actual": None,
        "country": "United States",
        "currency": "USD",
        "source": "BLS",
    }

    # First insert
    key1 = temp_history.upsert_event(event_data)
    assert key1 == "cpi_2026_10_15"

    ev1 = temp_history.get_event(key1)
    assert ev1 is not None
    assert ev1["status"] == "SCHEDULED"
    assert ev1["actual"] is None

    # Update with actual release value
    event_update = {**event_data, "actual": 0.4, "status": "RELEASED"}
    key2 = temp_history.upsert_event(event_update)
    assert key2 == key1

    # Verify deduplication: exactly 1 event exists, updated in-place
    ev2 = temp_history.get_event(key1)
    assert ev2["actual"] == 0.4
    assert ev2["status"] == "RELEASED"

    # Stable SHA-256 hash when event_key is omitted
    key_hash = temp_history.upsert_event({
        "name": "FOMC Rate Decision",
        "release_time": "2026-11-05T18:00:00+00:00",
        "country": "United States",
    })
    assert len(key_hash) == 24


def test_pending_horizon_registration_and_scheduling(temp_history: FundamentalHistory):
    release_dt = datetime.now(timezone.utc) + timedelta(minutes=10)  # Future event
    event_key = temp_history.upsert_event({
        "event_key": "future_event_1",
        "name": "Initial Jobless Claims",
        "release_time": release_dt.isoformat(),
        "importance": 2,
    })

    pending = temp_history.get_pending_reactions()
    event_pending = [p for p in pending if p["event_key"] == event_key]
    # All 5 standard horizons should be registered as PENDING
    assert len(event_pending) == 5
    registered_horizons = {p["horizon"] for p in event_pending}
    assert registered_horizons == {"5m", "15m", "1h", "4h", "24h"}


def test_due_reactions_filter(temp_history: FundamentalHistory):
    now = datetime.now(timezone.utc)
    # Event released 20 minutes ago
    rel_dt = now - timedelta(minutes=20)
    key = temp_history.upsert_event({
        "event_key": "past_event_1",
        "name": "US Core CPI YoY",
        "release_time": rel_dt.isoformat(),
        "importance": 3,
        "baseline_price": 60000.0,
    })

    # Due reactions at `now`
    due = temp_history.due_reactions(now_iso=now.isoformat())
    event_due = [d for d in due if d["event_key"] == key]

    # At 20 minutes post-release:
    # 5m and 15m target times have passed -> DUE
    # 1h, 4h, 24h target times are in the future -> NOT DUE
    due_horizons = {d["horizon"] for d in event_due}
    assert "5m" in due_horizons
    assert "15m" in due_horizons
    assert "1h" not in due_horizons
    assert "4h" not in due_horizons
    assert "24h" not in due_horizons


def test_completed_reaction_from_candles(temp_history: FundamentalHistory):
    now = datetime.now(timezone.utc)
    rel_dt = now - timedelta(minutes=20)
    key = temp_history.upsert_event({
        "event_key": "past_event_2",
        "name": "US Producer Price Index",
        "release_time": rel_dt.isoformat(),
        "importance": 2,
        "baseline_price": 62000.0,
        "baseline_volume": 3.0,
    })

    # Generate candles for the 15m window
    candles = make_mock_candles(start_dt=rel_dt, n_minutes=16, base_price=62000.0)

    success = temp_history.record_completed_reaction_from_candles(
        event_key=key,
        horizon="15m",
        candles=candles,
        data_provenance="HISTORICAL_BACKFILLED",
    )
    assert success is True

    # Check stored record
    completed = temp_history.get_completed_reactions(horizon="15m")
    ev_completed = [c for c in completed if c["event_key"] == key]
    assert len(ev_completed) == 1
    rec = ev_completed[0]
    assert rec["status"] == "COMPLETED"
    assert rec["data_provenance"] == "HISTORICAL_BACKFILLED"
    assert rec["price"] > 0
    assert rec["return_pct"] is not None
    assert rec["window_high"] >= rec["price"]
    assert rec["window_low"] <= rec["price"]

    # Once completed, horizon must no longer be in due_reactions
    due = temp_history.due_reactions(now_iso=now.isoformat())
    due_for_key = [d for d in due if d["event_key"] == key and d["horizon"] == "15m"]
    assert len(due_for_key) == 0


def test_missing_historical_candles_handling(temp_history: FundamentalHistory):
    now = datetime.now(timezone.utc)
    rel_dt = now - timedelta(hours=3)
    key = temp_history.upsert_event({
        "event_key": "missing_candle_event",
        "name": "Foreign Central Bank Decision",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0,
    })

    # Empty DataFrame
    empty_df = pd.DataFrame()
    success = temp_history.record_completed_reaction_from_candles(key, "1h", empty_df)
    assert success is False

    # Should be saved as MISSING_DATA without crashing
    with temp_history._connect() as con:
        row = con.execute(
            "SELECT * FROM fundamental_reactions WHERE event_key=? AND horizon=?",
            (key, "1h"),
        ).fetchone()
        assert row is not None
        assert row["status"] == "MISSING_DATA"
        assert row["data_provenance"] == "MISSING"


def test_duplicate_observation_prevention(temp_history: FundamentalHistory):
    key = "dup_test_event"
    temp_history.upsert_event({
        "event_key": key,
        "name": "GDP Growth Rate",
        "release_time": "2026-10-15T12:30:00+00:00",
        "baseline_price": 60000.0,
    })

    # Save reaction once
    temp_history.save_reaction(
        event_key=key,
        horizon="1h",
        target_time="2026-10-15T13:30:00+00:00",
        price=60600.0,
        baseline=60000.0,
    )
    # Save reaction second time (e.g. restart or retry)
    temp_history.save_reaction(
        event_key=key,
        horizon="1h",
        target_time="2026-10-15T13:30:00+00:00",
        price=60650.0,
        baseline=60000.0,
    )

    with temp_history._connect() as con:
        rows = con.execute("SELECT * FROM fundamental_reactions WHERE event_key=? AND horizon='1h'", (key,)).fetchall()
        assert len(rows) == 1
        assert rows[0]["price"] == 60650.0


def test_restart_recovery_and_backfill(tmp_path: Path):
    db_file = tmp_path / "restart_test.db"
    h1 = FundamentalHistory(db_path=db_file)

    past_time = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = h1.upsert_event({
        "event_key": "restart_event_1",
        "name": "Nonfarm Payrolls",
        "release_time": past_time.isoformat(),
        "importance": 3,
        # baseline is None initially (bot was offline during release)
        "baseline_price": None,
    })

    # Restart bot: new instance pointing to same SQLite database
    h2 = FundamentalHistory(db_path=db_file)
    missing = h2.events_missing_baseline()
    assert any(m["event_key"] == key for m in missing)

    # Recover baseline from historical 1m candles
    candles = make_mock_candles(start_dt=past_time - timedelta(minutes=15), n_minutes=30, base_price=64000.0)
    baseline_recovered = h2.record_baseline_from_candles(key, candles)
    assert baseline_recovered is True

    # Baseline is now set
    ev_updated = h2.get_event(key)
    assert ev_updated["baseline_price"] is not None
    assert ev_updated["baseline_volume"] is not None
    assert ev_updated["baseline_volatility"] is not None

    # Check overdue horizons can now be processed
    now = past_time + timedelta(hours=2)
    due = h2.due_reactions(now_iso=now.isoformat())
    due_horizons = {d["horizon"] for d in due if d["event_key"] == key}
    assert {"5m", "15m", "1h"}.issubset(due_horizons)


def test_category_analytics_and_small_sample_flag(temp_history: FundamentalHistory):
    # Insert 2 CPI events (n < 5)
    for i, (ret, direction) in enumerate([(0.45, "BULLISH"), (-0.25, "BEARISH")]):
        k = f"cpi_event_{i}"
        temp_history.upsert_event({
            "event_key": k,
            "name": f"US CPI Release {i}",
            "release_time": f"2026-0{i+1}-15T12:30:00+00:00",
            "category": "INFLATION",
            "research_category": "CPI",
            "baseline_price": 60000.0,
        })
        temp_history.save_reaction(
            event_key=k,
            horizon="1h",
            target_time=f"2026-0{i+1}-15T13:30:00+00:00",
            price=60000.0 * (1 + ret / 100.0),
            baseline=60000.0,
            directional_reaction=direction,
            realized_volatility=0.8,
            volume_change=25.0,
            status="COMPLETED",
        )

    stats = temp_history.category_analytics("CPI", horizon="1h", min_sample_size=5)
    assert stats["sample_count"] == 2
    assert stats["is_small_sample"] is True
    assert "Small sample" in stats["interpretive_note"]
    assert stats["positive_frequency_pct"] == 50.0
    assert stats["negative_frequency_pct"] == 50.0
    assert stats["neutral_frequency_pct"] == 0.0

    # Insert 5 NFP events (n >= 5)
    for i in range(5):
        k = f"nfp_event_{i}"
        temp_history.upsert_event({
            "event_key": k,
            "name": f"Nonfarm Payrolls {i}",
            "release_time": f"2026-0{i+1}-05T12:30:00+00:00",
            "category": "EMPLOYMENT_HOT",
            "research_category": "NFP",
            "baseline_price": 60000.0,
        })
        temp_history.save_reaction(
            event_key=k,
            horizon="1h",
            target_time=f"2026-0{i+1}-05T13:30:00+00:00",
            price=60300.0,
            baseline=60000.0,
            directional_reaction="BULLISH",
            realized_volatility=1.0,
            volume_change=40.0,
            status="COMPLETED",
        )

    nfp_stats = temp_history.category_analytics("NFP", horizon="1h", min_sample_size=5)
    assert nfp_stats["sample_count"] == 5
    assert nfp_stats["is_small_sample"] is False
    assert nfp_stats["positive_frequency_pct"] == 100.0


def test_format_reaction_report_output(temp_history: FundamentalHistory):
    report = temp_history.format_reaction_report(horizon="1h")
    assert "ECONOMIC EVENT REACTION RESEARCH REPORT" in report
    assert "HORIZON: 1h" in report
    assert "OBSERVE MODE" in report
    assert "CPI" in report
    assert "NFP" in report
    assert "FOMC" in report
    assert "Past post-event price reaction is not a predictive guarantee" in report


def test_safety_observe_mode_no_trading_impact():
    # Verify that in OBSERVE mode, event reactions and fundamental scores NEVER alter signals
    base_decision = {
        "signal": "BUY",
        "confidence": 75.0,
        "reason": "Strong EMA crossover and order book delta.",
    }
    fundamental_snapshot = {
        "signal": "SELL",
        "score": -80.0,
        "confidence": 90.0,
        "event_guard": True,
        "event_guard_reason": "High-impact event within 15 minutes.",
        "reaction_summary": {
            "completed_count": 25,
            "category_analytics_1h": {
                "CPI": {"sample_count": 10, "mean_return_pct": -1.5, "negative_frequency_pct": 80.0},
            },
        },
    }

    # In OBSERVE mode:
    out = apply_to_decision(base_decision, fundamental_snapshot, mode="OBSERVE")
    assert out["signal"] == "BUY"
    assert out["confidence"] == 75.0
    assert out["fundamental_mode"] == "OBSERVE"
    assert out["fundamental_signal"] == "SELL"
    assert out["reason"] == "Strong EMA crossover and order book delta."


# =====================================================================
# PHASE 2 AUDIT FIX & DATA INTEGRITY REGRESSION TESTS
# =====================================================================

def test_horizon_candle_boundaries_strictly_excludes_future_candles(temp_history: FundamentalHistory):
    """Prove that candles opening at target or closing after target are strictly excluded."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "boundary_test_event"
    temp_history.upsert_event({
        "event_key": key,
        "name": "US CPI MoM",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0,
        "baseline_volume": 2.0,
        "timestamp_precision": "EXACT",
    })

    # 5m horizon target is 12:35:00 UTC
    # Construct 7 candles:
    # 0: 12:30 - 12:31 (price 60100)
    # 1: 12:31 - 12:32 (price 60200)
    # 2: 12:32 - 12:33 (price 60300)
    # 3: 12:33 - 12:34 (price 60400)
    # 4: 12:34 - 12:35 (price 60500)  <-- Should be the last candle in 5m window
    # 5: 12:35 - 12:36 (price 99999)  <-- Opens AT target, closes AFTER target: MUST BE EXCLUDED!
    # 6: 12:36 - 12:37 (price 88888)  <-- Closes AFTER target: MUST BE EXCLUDED!
    candles = pd.DataFrame([
        {"Open Time": (rel_dt + timedelta(minutes=0)).isoformat(), "Close Time": (rel_dt + timedelta(minutes=1)).isoformat(), "Open": 60000.0, "High": 60150.0, "Low": 59950.0, "Close": 60100.0, "Volume": 2.0},
        {"Open Time": (rel_dt + timedelta(minutes=1)).isoformat(), "Close Time": (rel_dt + timedelta(minutes=2)).isoformat(), "Open": 60100.0, "High": 60250.0, "Low": 60050.0, "Close": 60200.0, "Volume": 2.0},
        {"Open Time": (rel_dt + timedelta(minutes=2)).isoformat(), "Close Time": (rel_dt + timedelta(minutes=3)).isoformat(), "Open": 60200.0, "High": 60350.0, "Low": 60150.0, "Close": 60300.0, "Volume": 2.0},
        {"Open Time": (rel_dt + timedelta(minutes=3)).isoformat(), "Close Time": (rel_dt + timedelta(minutes=4)).isoformat(), "Open": 60300.0, "High": 60450.0, "Low": 60250.0, "Close": 60400.0, "Volume": 2.0},
        {"Open Time": (rel_dt + timedelta(minutes=4)).isoformat(), "Close Time": (rel_dt + timedelta(minutes=5)).isoformat(), "Open": 60400.0, "High": 60550.0, "Low": 60350.0, "Close": 60500.0, "Volume": 2.0},
        # Future candles containing extreme values
        {"Open Time": (rel_dt + timedelta(minutes=5)).isoformat(), "Close Time": (rel_dt + timedelta(minutes=6)).isoformat(), "Open": 60500.0, "High": 99999.0, "Low": 60500.0, "Close": 99999.0, "Volume": 100.0},
        {"Open Time": (rel_dt + timedelta(minutes=6)).isoformat(), "Close Time": (rel_dt + timedelta(minutes=7)).isoformat(), "Open": 99999.0, "High": 99999.0, "Low": 88888.0, "Close": 88888.0, "Volume": 100.0},
    ])

    success = temp_history.record_completed_reaction_from_candles(
        event_key=key,
        horizon="5m",
        candles=candles,
        now_dt=rel_dt + timedelta(minutes=10),
    )
    assert success is True

    reactions = temp_history.get_completed_reactions(horizon="5m")
    ev_rx = [r for r in reactions if r["event_key"] == key][0]

    # Must contain exactly 5 candles, not 6 or 7
    assert ev_rx["candle_count"] == 5
    assert ev_rx["expected_candle_count"] == 5
    assert ev_rx["coverage_ratio"] == 1.0

    # Final price must be 60500.0 from candle 4, NOT the future 99999.0 price
    assert ev_rx["price"] == 60500.0
    assert ev_rx["window_high"] == 60550.0  # NOT 99999.0!
    assert ev_rx["volume"] == 10.0          # 5 candles * 2.0, NOT including 100.0 from future bar!


def test_baseline_strictly_pre_event_zero_overlap():
    """Prove that baseline candle strictly closes before release and never overlaps."""
    # Release at 12:30:30 UTC (sub-minute release)
    rel_dt = datetime(2026, 10, 15, 12, 30, 30, tzinfo=timezone.utc)
    
    candles = pd.DataFrame([
        # Candle 1: 12:28:00 - 12:29:00 (Close 12:29:00 <= 12:30:30)
        {"Open Time": "2026-10-15T12:28:00Z", "Close Time": "2026-10-15T12:29:00Z", "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60000.0, "Volume": 1.0},
        # Candle 2: 12:29:00 - 12:30:00 (Close 12:30:00 <= 12:30:30)  <-- THIS MUST BE THE BASELINE
        {"Open Time": "2026-10-15T12:29:00Z", "Close Time": "2026-10-15T12:30:00Z", "Open": 60000.0, "High": 60100.0, "Low": 59980.0, "Close": 60050.0, "Volume": 3.0},
        # Candle 3: 12:30:00 - 12:31:00 (Closes AFTER 12:30:30, OVERLAPS EVENT!) <-- MUST BE REJECTED!
        {"Open Time": "2026-10-15T12:30:00Z", "Close Time": "2026-10-15T12:31:00Z", "Open": 60050.0, "High": 75000.0, "Low": 60050.0, "Close": 75000.0, "Volume": 50.0},
    ])

    baseline = extract_pre_event_baseline(rel_dt, candles)
    assert baseline is not None
    # Baseline must be Candle 2 (Close = 60050.0), NOT Candle 3 (75000.0)
    assert baseline["baseline_price"] == 60050.0
    assert baseline["baseline_volume"] == 3.0
    assert "12:29:00" in baseline["baseline_timestamp"]
    assert "12:30:00" in baseline["baseline_close_timestamp"]


def test_baseline_missing_prior_candle_and_out_of_order():
    """Test out-of-order candles, duplicates, and missing candle handling."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)

    # Shuffled, out-of-order candles with duplicate
    shuffled = pd.DataFrame([
        {"Open Time": "2026-10-15T12:27:00Z", "Close Time": "2026-10-15T12:28:00Z", "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60000.0, "Volume": 1.0},
        {"Open Time": "2026-10-15T12:29:00Z", "Close Time": "2026-10-15T12:30:00Z", "Open": 60100.0, "High": 60200.0, "Low": 60050.0, "Close": 60150.0, "Volume": 2.5},
        {"Open Time": "2026-10-15T12:28:00Z", "Close Time": "2026-10-15T12:29:00Z", "Open": 60050.0, "High": 60100.0, "Low": 60000.0, "Close": 60100.0, "Volume": 1.5},
        # Duplicate of 12:29
        {"Open Time": "2026-10-15T12:29:00Z", "Close Time": "2026-10-15T12:30:00Z", "Open": 60100.0, "High": 60200.0, "Low": 60050.0, "Close": 60150.0, "Volume": 2.5},
    ])

    base = extract_pre_event_baseline(rel_dt, shuffled)
    assert base is not None
    assert base["baseline_price"] == 60150.0
    assert "12:29:00" in base["baseline_timestamp"]

    # When all candles are in the future -> returns None (never fabricates baseline)
    future_candles = pd.DataFrame([
        {"Open Time": "2026-10-15T12:30:00Z", "Close Time": "2026-10-15T12:31:00Z", "Open": 60200.0, "High": 60300.0, "Low": 60150.0, "Close": 60250.0, "Volume": 2.0},
    ])
    assert extract_pre_event_baseline(rel_dt, future_candles) is None

    # Stale candles (> 15 minutes lookback) -> returns None
    stale_candles = pd.DataFrame([
        {"Open Time": "2026-10-15T12:00:00Z", "Close Time": "2026-10-15T12:01:00Z", "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60000.0, "Volume": 1.0},
    ])
    assert extract_pre_event_baseline(rel_dt, stale_candles, lookback_minutes=15) is None


def test_live_price_never_used_as_baseline(temp_history: FundamentalHistory):
    """Prove that live price cannot silently become an unverified pre-event baseline."""
    from fundamental.engine import FundamentalEngine
    engine = FundamentalEngine(db_path=temp_history.db_path)
    engine.history = temp_history

    rel_dt = datetime.now(timezone.utc) - timedelta(seconds=60)
    fake_event = {
        "Event": "FOMC Statement",
        "Date": rel_dt.isoformat(),
        "Importance": 3,
        "Country": "United States",
        "time_precision": "exact",
    }

    # Call _record_and_backfill_reactions with a live price of 75000.0
    # The event occurred 60s ago. Under old logic, live_price would become baseline_price!
    engine._record_and_backfill_reactions([fake_event], live_price=75000.0, now=datetime.now(timezone.utc))

    from fundamental.engine import _event_key
    ev_key = _event_key(fake_event)
    ev = temp_history.get_event(ev_key)
    assert ev is not None
    # Baseline price MUST be None, NOT the post-release live price of 75000.0!
    assert ev["baseline_price"] is None

    # Baseline is only set through completed historical 1m candles
    candles = make_mock_candles(start_dt=rel_dt - timedelta(minutes=15), n_minutes=30, base_price=64000.0)
    recovered = temp_history.record_baseline_from_candles(ev_key, candles)
    assert recovered is True

    ev_after = temp_history.get_event(ev_key)
    assert ev_after["baseline_price"] is not None
    assert ev_after["baseline_price"] != 75000.0  # Valid candle baseline, not unverified live price


def test_incomplete_candle_coverage_cannot_become_completed(temp_history: FundamentalHistory):
    """Prove that missing first, middle, or final candles prevents COMPLETED status."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "coverage_test_event"
    temp_history.upsert_event({
        "event_key": key,
        "name": "US GDP Advance",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0,
        "baseline_volume": 2.0,
        "timestamp_precision": "EXACT",
    })

    # Expected for 5m horizon: 5 contiguous 1m bars (12:30 to 12:35)
    full_5m = [
        {"Open Time": (rel_dt + timedelta(minutes=i)).isoformat(), "Close Time": (rel_dt + timedelta(minutes=i+1)).isoformat(), "Open": 60000.0, "High": 60100.0, "Low": 59900.0, "Close": 60050.0, "Volume": 2.0}
        for i in range(5)
    ]

    now_eval = rel_dt + timedelta(minutes=10)

    # Case A: Missing first candle (starts at 12:31 instead of 12:30)
    missing_first = pd.DataFrame(full_5m[1:])
    success_first = temp_history.record_completed_reaction_from_candles(key, "5m", missing_first, now_dt=now_eval)
    assert success_first is False
    rx_first = temp_history.get_completed_reactions(horizon="5m")
    assert len(rx_first) == 0  # NOT completed!

    # Case B: Missing middle candle (drop index 2: 12:32)
    missing_middle = pd.DataFrame([full_5m[0], full_5m[1], full_5m[3], full_5m[4]])
    success_middle = temp_history.record_completed_reaction_from_candles(key, "5m", missing_middle, now_dt=now_eval)
    assert success_middle is False

    # Case C: Missing final candle (only 4 bars: 12:30 to 12:34)
    missing_final = pd.DataFrame(full_5m[:4])
    success_final = temp_history.record_completed_reaction_from_candles(key, "5m", missing_final, now_dt=now_eval)
    assert success_final is False

    # Case D: Only 2 bars available for 1h horizon (requires 60 bars)
    success_sparse = temp_history.record_completed_reaction_from_candles(key, "1h", pd.DataFrame(full_5m[:2]), now_dt=now_eval)
    assert success_sparse is False

    # Case E: Complete 5 bars provided -> successfully completes!
    success_full = temp_history.record_completed_reaction_from_candles(key, "5m", pd.DataFrame(full_5m), now_dt=now_eval)
    assert success_full is True
    rx_full = temp_history.get_completed_reactions(horizon="5m")
    assert len(rx_full) == 1
    assert rx_full[0]["status"] == "COMPLETED"
    assert rx_full[0]["coverage_ratio"] == 1.0


def test_future_horizon_cannot_complete_before_target_time(temp_history: FundamentalHistory):
    """Prove that an observation cannot be marked complete before its time has elapsed."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "future_target_event"
    temp_history.upsert_event({
        "event_key": key,
        "name": "Initial Jobless Claims",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0,
        "timestamp_precision": "EXACT",
    })

    candles = make_mock_candles(start_dt=rel_dt, n_minutes=60, base_price=60000.0)
    # Evaluate at 12:32:00 (only 2 minutes after release, 15m and 1h horizons have NOT elapsed)
    success = temp_history.record_completed_reaction_from_candles(
        key, "15m", candles, now_dt=rel_dt + timedelta(minutes=2)
    )
    assert success is False
    # Horizon remains in non-completed status
    completed = temp_history.get_completed_reactions(horizon="15m")
    assert len(completed) == 0


def test_recovery_from_missing_data_to_completed(temp_history: FundamentalHistory):
    """Prove that incomplete data marked MISSING_DATA can be recovered when full candles arrive."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "recovery_test_event"
    temp_history.upsert_event({
        "event_key": key,
        "name": "PPI Final Demand",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0,
        "baseline_volume": 2.0,
        "timestamp_precision": "EXACT",
    })

    now_eval = rel_dt + timedelta(minutes=30)
    sparse_candles = make_mock_candles(start_dt=rel_dt, n_minutes=5, base_price=60000.0)

    # First attempt: only 5 candles available for 15m horizon -> marked MISSING_DATA
    temp_history.record_completed_reaction_from_candles(key, "15m", sparse_candles, now_dt=now_eval)
    
    with temp_history._connect() as con:
        r1 = con.execute("SELECT status, coverage_ratio FROM fundamental_reactions WHERE event_key=? AND horizon='15m'", (key,)).fetchone()
        assert r1["status"] == "MISSING_DATA"
        assert r1["coverage_ratio"] < 1.0

    # Historical backfill arrives later with all 15 candles
    full_candles = make_mock_candles(start_dt=rel_dt, n_minutes=15, base_price=60000.0)
    recovered = temp_history.record_completed_reaction_from_candles(key, "15m", full_candles, now_dt=now_eval)
    assert recovered is True

    # Status has recovered to COMPLETED
    with temp_history._connect() as con:
        r2 = con.execute("SELECT status, coverage_ratio FROM fundamental_reactions WHERE event_key=? AND horizon='15m'", (key,)).fetchone()
        assert r2["status"] == "COMPLETED"
        assert r2["coverage_ratio"] == 1.0


def test_volume_rate_change_formula_and_units():
    """Verify volume rate is compared with consistent units (BTC/second)."""
    baseline_price = 60000.0
    baseline_volume = 6.0  # 6.0 BTC in 1 minute -> 0.10 BTC/sec
    release_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)

    # 5m horizon: 5 candles of 12.0 BTC each -> Total 60.0 BTC in 300s -> 0.20 BTC/sec
    candles_5m = pd.DataFrame([
        {
            "Open Time": (release_dt + timedelta(minutes=i)).isoformat(),
            "Close Time": (release_dt + timedelta(minutes=i+1)).isoformat(),
            "High": 60100.0, "Low": 59900.0, "Close": 60050.0, "Volume": 12.0,
        }
        for i in range(5)
    ])

    metrics_5m = compute_reaction_metrics(
        baseline_price, baseline_volume, candles_5m, horizon_seconds=300, baseline_duration_seconds=60.0
    )
    assert metrics_5m["baseline_volume_rate"] == 0.10
    assert metrics_5m["window_volume_rate"] == 0.20
    # ((0.20 / 0.10) - 1.0) * 100.0 = +100.0%
    assert abs(metrics_5m["volume_change"] - 100.0) < 1e-4

    # 15m horizon with exact same volume rate (36.0 BTC per 3m -> 0.20 BTC/sec)
    candles_15m = pd.DataFrame([
        {
            "Open Time": (release_dt + timedelta(minutes=i)).isoformat(),
            "Close Time": (release_dt + timedelta(minutes=i+1)).isoformat(),
            "High": 60100.0, "Low": 59900.0, "Close": 60050.0, "Volume": 12.0,
        }
        for i in range(15)
    ])
    metrics_15m = compute_reaction_metrics(
        baseline_price, baseline_volume, candles_15m, horizon_seconds=900, baseline_duration_seconds=60.0
    )
    assert metrics_15m["window_volume_rate"] == 0.20
    # Duration difference between 5m and 15m does NOT distort rate comparison
    assert abs(metrics_15m["volume_change"] - 100.0) < 1e-4

    # Safe handling of zero baseline volume
    metrics_zero = compute_reaction_metrics(
        baseline_price, 0.0, candles_5m, horizon_seconds=300
    )
    assert metrics_zero["baseline_volume_rate"] == 0.0
    assert metrics_zero["volume_change"] == 0.0


def test_timestamp_precision_date_only_vs_exact(temp_history: FundamentalHistory):
    """Verify that DATE_ONLY events do not generate false intraday reactions."""
    # Date-only event (e.g. FRED release date or central bank meeting date)
    key_date = "date_only_event_1"
    temp_history.upsert_event({
        "event_key": key_date,
        "name": "ECB Governing Council Meeting",
        "release_time": "2026-10-15T00:00:00+00:00",
        "timestamp_precision": "DATE_ONLY",
        "time_precision": "date",
    })

    # Exact event scheduled in future
    future_dt = datetime.now(timezone.utc) + timedelta(hours=2)
    key_exact = "exact_event_1"
    temp_history.upsert_event({
        "event_key": key_exact,
        "name": "US Nonfarm Payrolls",
        "release_time": future_dt.isoformat(),
        "timestamp_precision": "EXACT",
    })

    # Only the EXACT event should have pending intraday reactions registered
    pending = temp_history.get_pending_reactions()
    pending_keys = {p["event_key"] for p in pending}
    assert key_exact in pending_keys
    assert key_date not in pending_keys

    # Direct database check: Date-only event has 0 registered horizons
    with temp_history._connect() as con:
        exact_rows = con.execute("SELECT * FROM fundamental_reactions WHERE event_key=?", (key_exact,)).fetchall()
        date_rows = con.execute("SELECT * FROM fundamental_reactions WHERE event_key=?", (key_date,)).fetchall()
        assert len(exact_rows) == 5
        assert len(date_rows) == 0

    # Date-only event must NOT appear in events_missing_baseline
    missing = temp_history.events_missing_baseline()
    missing_keys = {m["event_key"] for m in missing}
    assert key_date not in missing_keys


def test_reaction_counts_and_data_quality_metrics(temp_history: FundamentalHistory):
    """Verify separate reaction counts for total, completed, ready, pending, missing, and quality %."""
    rel_dt = datetime.now(timezone.utc) - timedelta(hours=2)
    key = "counts_test_event"
    temp_history.upsert_event({
        "event_key": key,
        "name": "US CPI YoY",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0,
        "baseline_volume": 2.0,
        "timestamp_precision": "EXACT",
    })

    # 5m completed
    candles_5m = make_mock_candles(start_dt=rel_dt, n_minutes=5, base_price=60000.0)
    temp_history.record_completed_reaction_from_candles(key, "5m", candles_5m)

    # 15m missing data (only 5 candles provided)
    temp_history.record_completed_reaction_from_candles(key, "15m", candles_5m)

    # Counts
    counts = temp_history.reaction_counts()
    assert counts["total"] == 5
    assert counts["completed"] == 1
    assert counts["missing_data"] == 1
    # 1 completed out of 2 evaluated -> 50.0%
    assert counts["data_quality_pct"] == 50.0


def test_schema_migration_backward_compatibility(tmp_path: Path):
    """Verify backward-compatible schema migration against existing SQLite tables."""
    import sqlite3
    db_file = tmp_path / "legacy.db"
    
    # Create older schema without Phase 2 audit columns
    con = sqlite3.connect(db_file)
    con.execute("""
        CREATE TABLE fundamental_events (
            event_key TEXT PRIMARY KEY,
            release_time TEXT,
            name TEXT,
            category TEXT,
            importance INTEGER,
            consensus REAL,
            estimate REAL,
            actual REAL,
            previous REAL,
            pre_score REAL,
            release_score REAL,
            source TEXT,
            baseline_price REAL,
            created_at TEXT,
            updated_at TEXT
        )
    """)
    con.execute("INSERT INTO fundamental_events(event_key, name) VALUES ('test_legacy', 'Legacy Event')")
    con.commit()
    con.close()

    # Instantiate FundamentalHistory -> should run migrations without error
    h = FundamentalHistory(db_path=db_file)
    ev = h.get_event("test_legacy")
    assert ev is not None
    assert ev["name"] == "Legacy Event"

    # Call _schema again to verify complete idempotence
    h._schema()


def test_data_quality_offline_scenarios(tmp_path: Path):
    """Test data quality metric under:
    1. Zero matured observations -> data_quality_pct is None (Quality: N/A)
    2. All completed -> 100.0%
    3. All missing -> 0.0%
    4. Mixed completed/missing -> accurate percentage (e.g. 75.0%)
    """
    db_file = tmp_path / "dq_test.db"
    h = FundamentalHistory(db_path=db_file)

    # Scenario 1: Only pending reactions (no matured observations)
    ev_key = "future_ev_1"
    future_dt = datetime.now(timezone.utc) + timedelta(hours=5)
    h.upsert_event({
        "event_key": ev_key,
        "name": "Future Event",
        "release_time": future_dt.isoformat(),
        "timestamp_precision": "EXACT",
    })
    c1 = h.reaction_counts()
    assert c1["completed"] == 0
    assert c1["missing_data"] == 0
    assert c1["matured"] == 0
    assert c1["pending"] == 5
    assert c1["data_quality_pct"] is None  # Quality: N/A

    # Scenario 2: All completed observations
    db_file2 = tmp_path / "dq_completed.db"
    h2 = FundamentalHistory(db_path=db_file2)
    ev_key2 = "comp_ev"
    h2.upsert_event({"event_key": ev_key2, "name": "Completed Event", "timestamp_precision": "EXACT"})
    for hor in ["5m", "15m", "1h", "4h", "24h"]:
        h2.save_reaction(ev_key2, hor, "2026-10-15T12:35:00Z", price=61000.0, baseline=60000.0, status="COMPLETED")
    c2 = h2.reaction_counts()
    assert c2["completed"] == 5
    assert c2["missing_data"] == 0
    assert c2["matured"] == 5
    assert c2["data_quality_pct"] == 100.0

    # Scenario 3: All missing observations
    db_file3 = tmp_path / "dq_missing.db"
    h3 = FundamentalHistory(db_path=db_file3)
    ev_key3 = "miss_ev"
    h3.upsert_event({"event_key": ev_key3, "name": "Missing Event", "timestamp_precision": "EXACT"})
    for hor in ["5m", "15m", "1h", "4h", "24h"]:
        h3.save_reaction(ev_key3, hor, "2026-10-15T12:35:00Z", price=None, baseline=60000.0, status="MISSING_DATA")
    c3 = h3.reaction_counts()
    assert c3["completed"] == 0
    assert c3["missing_data"] == 5
    assert c3["matured"] == 5
    assert c3["data_quality_pct"] == 0.0

    # Scenario 4: Mixed (3 completed, 1 missing, 1 pending)
    db_file4 = tmp_path / "dq_mixed.db"
    h4 = FundamentalHistory(db_path=db_file4)
    ev_key4 = "mixed_ev"
    h4.upsert_event({"event_key": ev_key4, "name": "Mixed Event", "timestamp_precision": "EXACT"})
    for hor in ["5m", "15m", "1h"]:
        h4.save_reaction(ev_key4, hor, "2026-10-15T12:35:00Z", price=61000.0, baseline=60000.0, status="COMPLETED")
    h4.save_reaction(ev_key4, "4h", "2026-10-15T16:30:00Z", price=None, baseline=60000.0, status="MISSING_DATA")
    # 24h left as PENDING (not matured)
    with h4._connect() as con:
        con.execute("INSERT INTO fundamental_reactions(event_key, horizon, target_time, status) VALUES (?,?,?,?)",
                    (ev_key4, "24h", "2099-01-01T00:00:00Z", "PENDING"))
    c4 = h4.reaction_counts()
    assert c4["completed"] == 3
    assert c4["missing_data"] == 1
    assert c4["pending"] == 1
    assert c4["matured"] == 4
    # 3 / 4 * 100 = 75.0%
    assert c4["data_quality_pct"] == 75.0


def test_non_minute_aligned_expected_candles_formula():
    """Verify calculate_expected_candles across :00, :15, :30, and :45 for all horizons."""
    from fundamental.history import calculate_expected_candles

    horizons = {
        "5m": 300,
        "15m": 900,
        "1h": 3600,
        "4h": 14400,
        "24h": 86400,
    }

    # For :00 seconds (minute-aligned):
    base_dt_00 = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    for h_name, secs in horizons.items():
        res = calculate_expected_candles(base_dt_00, secs)
        assert res["expected_candles"] == secs // 60
        assert res["coverage_ratio"] == 1.0
        assert res["lost_seconds"] == 0
        assert res["is_minute_aligned"] is True

    # For sub-minute releases (:15, :30, :45):
    for sec_val in (15, 30, 45):
        base_dt_sub = datetime(2026, 10, 15, 12, 30, sec_val, tzinfo=timezone.utc)
        for h_name, secs in horizons.items():
            res = calculate_expected_candles(base_dt_sub, secs)
            expected_n = (secs // 60) - 1
            assert res["expected_candles"] == expected_n
            assert res["lost_seconds"] == 60
            assert res["is_minute_aligned"] is False
            expected_cov = round((expected_n * 60.0) / float(secs), 4)
            assert res["coverage_ratio"] == expected_cov


def test_non_minute_aligned_binance_candles_execution(temp_history: FundamentalHistory):
    """Test 5m horizon execution with discrete Binance 1m candles for releases at :00, :15, :30, :45."""
    # Discrete 1-minute Binance candles running from 12:28:00 to 12:40:00 (every bar opens at :00)
    base_time = datetime(2026, 10, 15, 12, 28, 0, tzinfo=timezone.utc)
    all_binance_candles = pd.DataFrame([
        {
            "Open Time": (base_time + timedelta(minutes=i)).isoformat(),
            "Close Time": (base_time + timedelta(minutes=i, seconds=59, milliseconds=999)).isoformat(),
            "Open": 60000.0 + i * 10.0,
            "High": 60050.0 + i * 10.0,
            "Low": 59950.0 + i * 10.0,
            "Close": 60020.0 + i * 10.0,
            "Volume": 2.0,
        }
        for i in range(12)  # 12 bars: 12:28 to 12:39
    ])

    now_eval = datetime(2026, 10, 15, 13, 0, 0, tzinfo=timezone.utc)

    # 1. Release at :00 (12:30:00) -> 5m target 12:35:00
    # Valid bars: 12:30, 12:31, 12:32, 12:33, 12:34 (5 bars)
    key_00 = "event_sec_00"
    temp_history.upsert_event({
        "event_key": key_00, "name": "Event 00s",
        "release_time": "2026-10-15T12:30:00+00:00",
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })
    ok_00 = temp_history.record_completed_reaction_from_candles(key_00, "5m", all_binance_candles, now_dt=now_eval)
    assert ok_00 is True
    rx_00 = [r for r in temp_history.get_completed_reactions(horizon="5m") if r["event_key"] == key_00][0]
    assert rx_00["candle_count"] == 5
    assert rx_00["expected_candle_count"] == 5
    assert rx_00["coverage_ratio"] == 1.0

    # 2. Release at :15 (12:30:15) -> 5m target 12:35:15
    # 12:30:00 bar opens before 12:30:15 -> EXCLUDED (zero look-ahead, never overlaps release!)
    # 12:35:00 bar closes at 12:35:59.999 > 12:35:15 -> EXCLUDED (never closes after target!)
    # Valid bars: 12:31, 12:32, 12:33, 12:34 (4 bars)
    key_15 = "event_sec_15"
    temp_history.upsert_event({
        "event_key": key_15, "name": "Event 15s",
        "release_time": "2026-10-15T12:30:15+00:00",
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })
    ok_15 = temp_history.record_completed_reaction_from_candles(key_15, "5m", all_binance_candles, now_dt=now_eval)
    assert ok_15 is True
    rx_15 = [r for r in temp_history.get_completed_reactions(horizon="5m") if r["event_key"] == key_15][0]
    assert rx_15["candle_count"] == 4
    assert rx_15["expected_candle_count"] == 4  # Avoided incorrectly expecting 5!
    assert rx_15["coverage_ratio"] == 0.80      # 240s / 300s

    # 3. Release at :30 (12:30:30) -> 5m target 12:35:30
    key_30 = "event_sec_30"
    temp_history.upsert_event({
        "event_key": key_30, "name": "Event 30s",
        "release_time": "2026-10-15T12:30:30+00:00",
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })
    ok_30 = temp_history.record_completed_reaction_from_candles(key_30, "5m", all_binance_candles, now_dt=now_eval)
    assert ok_30 is True
    rx_30 = [r for r in temp_history.get_completed_reactions(horizon="5m") if r["event_key"] == key_30][0]
    assert rx_30["candle_count"] == 4
    assert rx_30["expected_candle_count"] == 4
    assert rx_30["coverage_ratio"] == 0.80

    # 4. Release at :45 (12:30:45) -> 5m target 12:35:45
    key_45 = "event_sec_45"
    temp_history.upsert_event({
        "event_key": key_45, "name": "Event 45s",
        "release_time": "2026-10-15T12:30:45+00:00",
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })
    ok_45 = temp_history.record_completed_reaction_from_candles(key_45, "5m", all_binance_candles, now_dt=now_eval)
    assert ok_45 is True
    rx_45 = [r for r in temp_history.get_completed_reactions(horizon="5m") if r["event_key"] == key_45][0]
    assert rx_45["candle_count"] == 4
    assert rx_45["expected_candle_count"] == 4
    assert rx_45["coverage_ratio"] == 0.80


def test_non_minute_aligned_incomplete_data_rejected(temp_history: FundamentalHistory):
    """Prove that insufficient historical data for sub-minute release is never marked COMPLETED."""
    base_time = datetime(2026, 10, 15, 12, 28, 0, tzinfo=timezone.utc)
    # Only 3 candles provided (12:31, 12:32, 12:33) when 4 are required for 12:30:30 release
    incomplete_candles = pd.DataFrame([
        {
            "Open Time": (base_time + timedelta(minutes=i)).isoformat(),
            "Close Time": (base_time + timedelta(minutes=i, seconds=59, milliseconds=999)).isoformat(),
            "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60010.0, "Volume": 2.0,
        }
        for i in [3, 4, 5]  # 12:31, 12:32, 12:33 (missing 12:34)
    ])

    key = "incomplete_subminute_event"
    temp_history.upsert_event({
        "event_key": key, "name": "Incomplete Event",
        "release_time": "2026-10-15T12:30:30+00:00",
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })

    success = temp_history.record_completed_reaction_from_candles(
        key, "5m", incomplete_candles, now_dt=datetime(2026, 10, 15, 13, 0, 0, tzinfo=timezone.utc)
    )
    # Must fail! Never mark incomplete observations COMPLETED!
    assert success is False

    with temp_history._connect() as con:
        rx = con.execute("SELECT * FROM fundamental_reactions WHERE event_key=? AND horizon='5m'", (key,)).fetchone()
        assert rx is not None
        assert rx["status"] == "MISSING_DATA"
        assert rx["candle_count"] == 3
        assert rx["expected_candle_count"] == 4
        assert rx["coverage_ratio"] == 0.60  # 180s / 300s


def test_non_minute_aligned_multi_horizon_coverage(temp_history: FundamentalHistory):
    """Verify coverage and boundary handling across 15m, 1h, 4h, and 24h for a :30 release."""
    # Test 15m (requires 14 bars for :30 release, 840s coverage)
    rel_dt = datetime(2026, 10, 15, 12, 30, 30, tzinfo=timezone.utc)
    key_15m = "multi_hz_15m"
    temp_history.upsert_event({
        "event_key": key_15m, "name": "15m Multi Horizon Event",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })

    # Discrete 1m bars from 12:30:00 to 12:47:00
    # 12:30:00 is excluded (overlaps release 12:30:30)
    # 12:45:00 is excluded (target is 12:45:30, closes at 12:45:59.999 > target!)
    # Bars 12:31:00 to 12:44:00 (14 bars) are valid
    bars_15m = pd.DataFrame([
        {
            "Open Time": (datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc) + timedelta(minutes=i)).isoformat(),
            "Close Time": (datetime(2026, 10, 15, 12, 30, 59, 999000, tzinfo=timezone.utc) + timedelta(minutes=i)).isoformat(),
            "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60010.0, "Volume": 2.0,
        }
        for i in range(17)  # 12:30 to 12:46
    ])

    ok = temp_history.record_completed_reaction_from_candles(
        key_15m, "15m", bars_15m, now_dt=rel_dt + timedelta(hours=1)
    )
    assert ok is True
    rx = [r for r in temp_history.get_completed_reactions(horizon="15m") if r["event_key"] == key_15m][0]
    assert rx["candle_count"] == 14
    assert rx["expected_candle_count"] == 14
    assert rx["coverage_ratio"] == round(840.0 / 900.0, 4)  # 0.9333


# =====================================================================
# CANDLE TIMEFRAME VALIDATION & DATA INTEGRITY TESTS
# =====================================================================

def test_candle_timeframe_validation_30s_candles_rejected(temp_history: FundamentalHistory):
    """Verify that candles with 30-second duration are strictly rejected and never marked COMPLETED."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "timeframe_30s_event"
    temp_history.upsert_event({
        "event_key": key, "name": "30s Kline Event",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })

    # Construct 10 30-second candles covering the 5-minute window
    candles_30s = pd.DataFrame([
        {
            "Open Time": (rel_dt + timedelta(seconds=i * 30)).isoformat(),
            "Close Time": (rel_dt + timedelta(seconds=(i + 1) * 30)).isoformat(),
            "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60010.0, "Volume": 1.0,
        }
        for i in range(10)
    ])

    success = temp_history.record_completed_reaction_from_candles(
        key, "5m", candles_30s, now_dt=rel_dt + timedelta(minutes=10)
    )
    assert success is False

    with temp_history._connect() as con:
        rx = con.execute("SELECT * FROM fundamental_reactions WHERE event_key=? AND horizon='5m'", (key,)).fetchone()
        assert rx is not None
        assert rx["status"] == "MISSING_DATA"
        assert rx["data_provenance"] == "MISSING"
        assert rx["price"] is None

    completed = temp_history.get_completed_reactions(horizon="5m")
    assert not any(c["event_key"] == key for c in completed)


def test_candle_timeframe_validation_2m_candles_rejected(temp_history: FundamentalHistory):
    """Verify that candles with 2-minute duration (120s) are strictly rejected."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "timeframe_2m_event"
    temp_history.upsert_event({
        "event_key": key, "name": "2m Kline Event",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })

    # Construct 3 2-minute candles
    candles_2m = pd.DataFrame([
        {
            "Open Time": (rel_dt + timedelta(minutes=i * 2)).isoformat(),
            "Close Time": (rel_dt + timedelta(minutes=(i + 1) * 2)).isoformat(),
            "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60010.0, "Volume": 4.0,
        }
        for i in range(3)
    ])

    success = temp_history.record_completed_reaction_from_candles(
        key, "5m", candles_2m, now_dt=rel_dt + timedelta(minutes=10)
    )
    assert success is False

    with temp_history._connect() as con:
        rx = con.execute("SELECT * FROM fundamental_reactions WHERE event_key=? AND horizon='5m'", (key,)).fetchone()
        assert rx is not None
        assert rx["status"] == "MISSING_DATA"
        assert rx["data_provenance"] == "MISSING"


def test_candle_timeframe_validation_irregular_duration_rejected(temp_history: FundamentalHistory):
    """Verify that irregular duration candles (e.g. 45s or 90s) are rejected."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "timeframe_irregular_event"
    temp_history.upsert_event({
        "event_key": key, "name": "Irregular Kline Event",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })

    # 5 candles where candle 2 has a 45-second duration
    candles = []
    t = rel_dt
    for i in range(5):
        dur = 45 if i == 2 else 60
        t_end = t + timedelta(seconds=dur)
        candles.append({
            "Open Time": t.isoformat(),
            "Close Time": t_end.isoformat(),
            "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60010.0, "Volume": 2.0,
        })
        t = t_end

    success = temp_history.record_completed_reaction_from_candles(
        key, "5m", pd.DataFrame(candles), now_dt=rel_dt + timedelta(minutes=10)
    )
    assert success is False

    with temp_history._connect() as con:
        rx = con.execute("SELECT * FROM fundamental_reactions WHERE event_key=? AND horizon='5m'", (key,)).fetchone()
        assert rx is not None
        assert rx["status"] == "MISSING_DATA"


def test_candle_timeframe_validation_excess_candles_rejected(temp_history: FundamentalHistory):
    """Verify that actual_candles > expected_candles is strictly rejected and never truncated."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)

    # 1. Direct validation helper test: expected=5, actual=6
    candles_6 = make_mock_candles(start_dt=rel_dt, n_minutes=6)
    val = validate_horizon_candles(
        candles=candles_6,
        release_dt=rel_dt,
        target_dt=datetime(2026, 10, 15, 12, 36, 0, tzinfo=timezone.utc),
        horizon_secs=300,
        expected_candles=5,
    )
    assert val["is_valid"] is False
    assert val["reason"] == "excess_candles"
    assert val["actual_candles"] == 6
    assert val["expected_candles"] == 5
    assert val["coverage_ratio"] == 1.0  # Clamped to 1.0, never > 100%

    # 2. Integration test via record_completed_reaction_from_candles:
    # 6 candles all fitting within a 5m window (all closing <= 300s)
    key = "excess_candles_event"
    temp_history.upsert_event({
        "event_key": key, "name": "Excess Candles Event",
        "release_time": "2026-10-15T12:30:00+00:00",
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })

    overlapping_6 = pd.DataFrame([
        {
            "Open Time": (rel_dt + timedelta(seconds=i * 45)).isoformat(),
            "Close Time": (rel_dt + timedelta(seconds=i * 45 + 60)).isoformat(),
            "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60010.0, "Volume": 2.0,
        }
        for i in range(6)
    ])

    success = temp_history.record_completed_reaction_from_candles(
        key, "5m", overlapping_6, now_dt=rel_dt + timedelta(minutes=10)
    )
    assert success is False

    with temp_history._connect() as con:
        rx = con.execute("SELECT * FROM fundamental_reactions WHERE event_key=? AND horizon='5m'", (key,)).fetchone()
        assert rx is not None
        assert rx["status"] == "MISSING_DATA"


def test_candle_timeframe_validation_fewer_candles_rejected(temp_history: FundamentalHistory):
    """Verify that actual_candles < expected_candles is strictly rejected."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "fewer_candles_event"
    temp_history.upsert_event({
        "event_key": key, "name": "Fewer Candles Event",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })

    # 4 candles for 5m horizon (expected 5)
    candles_4 = make_mock_candles(start_dt=rel_dt, n_minutes=4)
    success = temp_history.record_completed_reaction_from_candles(
        key, "5m", candles_4, now_dt=rel_dt + timedelta(minutes=10)
    )
    assert success is False

    with temp_history._connect() as con:
        rx = con.execute("SELECT * FROM fundamental_reactions WHERE event_key=? AND horizon='5m'", (key,)).fetchone()
        assert rx is not None
        assert rx["status"] == "MISSING_DATA"
        assert rx["candle_count"] == 4
        assert rx["expected_candle_count"] == 5


def test_candle_timeframe_validation_duplicate_timestamps_rejected(temp_history: FundamentalHistory):
    """Verify that duplicate timestamps are detected and rejected, never silently deduplicated."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "duplicate_candles_event"
    temp_history.upsert_event({
        "event_key": key, "name": "Duplicate Kline Event",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })

    # 5 candles with duplicate 12:31:00
    candles = pd.DataFrame([
        {"Open Time": "2026-10-15T12:30:00Z", "Close Time": "2026-10-15T12:31:00Z", "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60010.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:31:00Z", "Close Time": "2026-10-15T12:32:00Z", "Open": 60010.0, "High": 60060.0, "Low": 59960.0, "Close": 60020.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:31:00Z", "Close Time": "2026-10-15T12:32:00Z", "Open": 60010.0, "High": 60060.0, "Low": 59960.0, "Close": 60020.0, "Volume": 2.0},  # Duplicate
        {"Open Time": "2026-10-15T12:32:00Z", "Close Time": "2026-10-15T12:33:00Z", "Open": 60020.0, "High": 60070.0, "Low": 59970.0, "Close": 60030.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:33:00Z", "Close Time": "2026-10-15T12:34:00Z", "Open": 60030.0, "High": 60080.0, "Low": 59980.0, "Close": 60040.0, "Volume": 2.0},
    ])

    success = temp_history.record_completed_reaction_from_candles(
        key, "5m", candles, now_dt=rel_dt + timedelta(minutes=10)
    )
    assert success is False

    with temp_history._connect() as con:
        rx = con.execute("SELECT * FROM fundamental_reactions WHERE event_key=? AND horizon='5m'", (key,)).fetchone()
        assert rx is not None
        assert rx["status"] == "MISSING_DATA"


def test_candle_timeframe_validation_overlapping_candles_rejected(temp_history: FundamentalHistory):
    """Verify that overlapping candles (open[i+1] < close[i] - 2ms) are rejected."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "overlapping_candles_event"
    temp_history.upsert_event({
        "event_key": key, "name": "Overlapping Kline Event",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })

    # Candle 0 closes at 12:31:10, candle 1 opens at 12:31:00 (10s overlap)
    candles = pd.DataFrame([
        {"Open Time": "2026-10-15T12:30:10Z", "Close Time": "2026-10-15T12:31:10Z", "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60010.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:31:00Z", "Close Time": "2026-10-15T12:32:00Z", "Open": 60010.0, "High": 60060.0, "Low": 59960.0, "Close": 60020.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:32:00Z", "Close Time": "2026-10-15T12:33:00Z", "Open": 60020.0, "High": 60070.0, "Low": 59970.0, "Close": 60030.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:33:00Z", "Close Time": "2026-10-15T12:34:00Z", "Open": 60030.0, "High": 60080.0, "Low": 59980.0, "Close": 60040.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:34:00Z", "Close Time": "2026-10-15T12:35:00Z", "Open": 60040.0, "High": 60090.0, "Low": 59990.0, "Close": 60050.0, "Volume": 2.0},
    ])

    success = temp_history.record_completed_reaction_from_candles(
        key, "5m", candles, now_dt=rel_dt + timedelta(minutes=10)
    )
    assert success is False

    with temp_history._connect() as con:
        rx = con.execute("SELECT * FROM fundamental_reactions WHERE event_key=? AND horizon='5m'", (key,)).fetchone()
        assert rx is not None
        assert rx["status"] == "MISSING_DATA"


def test_candle_timeframe_validation_missing_interval_gaps_rejected(temp_history: FundamentalHistory):
    """Verify that gaps between candles (> 60.10s) are detected and rejected."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "gaps_candles_event"
    temp_history.upsert_event({
        "event_key": key, "name": "Gaps Kline Event",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })

    # Missing 12:32:00 bar (gap between 12:31 and 12:33 is 120s)
    candles = pd.DataFrame([
        {"Open Time": "2026-10-15T12:30:00Z", "Close Time": "2026-10-15T12:31:00Z", "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60010.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:31:00Z", "Close Time": "2026-10-15T12:32:00Z", "Open": 60010.0, "High": 60060.0, "Low": 59960.0, "Close": 60020.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:33:00Z", "Close Time": "2026-10-15T12:34:00Z", "Open": 60030.0, "High": 60080.0, "Low": 59980.0, "Close": 60040.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:34:00Z", "Close Time": "2026-10-15T12:35:00Z", "Open": 60040.0, "High": 60090.0, "Low": 59990.0, "Close": 60050.0, "Volume": 2.0},
    ])

    success = temp_history.record_completed_reaction_from_candles(
        key, "5m", candles, now_dt=rel_dt + timedelta(minutes=10)
    )
    assert success is False


def test_candle_timeframe_validation_out_of_order_rejected(temp_history: FundamentalHistory):
    """Verify that out-of-order candles are rejected rather than silently sorted."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "out_of_order_event"
    temp_history.upsert_event({
        "event_key": key, "name": "Out of Order Kline Event",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })

    # Shuffled bars (12:32 before 12:31)
    shuffled = pd.DataFrame([
        {"Open Time": "2026-10-15T12:30:00Z", "Close Time": "2026-10-15T12:31:00Z", "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60010.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:32:00Z", "Close Time": "2026-10-15T12:33:00Z", "Open": 60020.0, "High": 60070.0, "Low": 59970.0, "Close": 60030.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:31:00Z", "Close Time": "2026-10-15T12:32:00Z", "Open": 60010.0, "High": 60060.0, "Low": 59960.0, "Close": 60020.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:33:00Z", "Close Time": "2026-10-15T12:34:00Z", "Open": 60030.0, "High": 60080.0, "Low": 59980.0, "Close": 60040.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:34:00Z", "Close Time": "2026-10-15T12:35:00Z", "Open": 60040.0, "High": 60090.0, "Low": 59990.0, "Close": 60050.0, "Volume": 2.0},
    ])

    success = temp_history.record_completed_reaction_from_candles(
        key, "5m", shuffled, now_dt=rel_dt + timedelta(minutes=10)
    )
    assert success is False

    with temp_history._connect() as con:
        rx = con.execute("SELECT * FROM fundamental_reactions WHERE event_key=? AND horizon='5m'", (key,)).fetchone()
        assert rx is not None
        assert rx["status"] == "MISSING_DATA"


def test_candle_timeframe_validation_malformed_timestamps_rejected(temp_history: FundamentalHistory):
    """Verify that unparseable or corrupted timestamp strings are safely rejected."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "malformed_ts_event"
    temp_history.upsert_event({
        "event_key": key, "name": "Malformed Timestamp Event",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })

    # Non-timestamp string
    malformed = pd.DataFrame([
        {"Open Time": "invalid-datetime-string", "Close Time": "2026-10-15T12:31:00Z", "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60010.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:31:00Z", "Close Time": "2026-10-15T12:32:00Z", "Open": 60010.0, "High": 60060.0, "Low": 59960.0, "Close": 60020.0, "Volume": 2.0},
    ])

    success = temp_history.record_completed_reaction_from_candles(
        key, "5m", malformed, now_dt=rel_dt + timedelta(minutes=10)
    )
    assert success is False

    with temp_history._connect() as con:
        rx = con.execute("SELECT * FROM fundamental_reactions WHERE event_key=? AND horizon='5m'", (key,)).fetchone()
        assert rx is not None
        assert rx["status"] == "MISSING_DATA"


def test_candle_timeframe_validation_future_close_excluded(temp_history: FundamentalHistory):
    """Verify that a candle closing after target is excluded and cannot complete the horizon."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "future_close_event"
    temp_history.upsert_event({
        "event_key": key, "name": "Future Close Event",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })

    # 4 valid candles (12:30 to 12:34), 5th candle closes at 12:35:05 (> 12:35:00 target)
    candles = pd.DataFrame([
        {"Open Time": "2026-10-15T12:30:00Z", "Close Time": "2026-10-15T12:31:00Z", "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60010.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:31:00Z", "Close Time": "2026-10-15T12:32:00Z", "Open": 60010.0, "High": 60060.0, "Low": 59960.0, "Close": 60020.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:32:00Z", "Close Time": "2026-10-15T12:33:00Z", "Open": 60020.0, "High": 60070.0, "Low": 59970.0, "Close": 60030.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:33:00Z", "Close Time": "2026-10-15T12:34:00Z", "Open": 60030.0, "High": 60080.0, "Low": 59980.0, "Close": 60040.0, "Volume": 2.0},
        # 5th candle closes 5 seconds after 12:35:00 target!
        {"Open Time": "2026-10-15T12:34:05Z", "Close Time": "2026-10-15T12:35:05Z", "Open": 60040.0, "High": 60090.0, "Low": 59990.0, "Close": 60050.0, "Volume": 2.0},
    ])

    success = temp_history.record_completed_reaction_from_candles(
        key, "5m", candles, now_dt=rel_dt + timedelta(minutes=10)
    )
    # 5th candle is excluded by close_dt <= target_dt, leaving only 4 candles -> fails count check!
    assert success is False


def test_candle_timeframe_validation_pre_release_overlap_excluded(temp_history: FundamentalHistory):
    """Verify that a candle opening before release is strictly excluded."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 15, tzinfo=timezone.utc)
    key = "pre_release_overlap_event"
    temp_history.upsert_event({
        "event_key": key, "name": "Pre-Release Overlap Event",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })

    # Candle 12:30:00 - 12:31:00 opens BEFORE 12:30:15 -> MUST be excluded
    candles = pd.DataFrame([
        {"Open Time": "2026-10-15T12:30:00Z", "Close Time": "2026-10-15T12:31:00Z", "Open": 60000.0, "High": 60050.0, "Low": 59950.0, "Close": 60010.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:31:00Z", "Close Time": "2026-10-15T12:32:00Z", "Open": 60010.0, "High": 60060.0, "Low": 59960.0, "Close": 60020.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:32:00Z", "Close Time": "2026-10-15T12:33:00Z", "Open": 60020.0, "High": 60070.0, "Low": 59970.0, "Close": 60030.0, "Volume": 2.0},
        {"Open Time": "2026-10-15T12:33:00Z", "Close Time": "2026-10-15T12:34:00Z", "Open": 60030.0, "High": 60080.0, "Low": 59980.0, "Close": 60040.0, "Volume": 2.0},
    ])

    success = temp_history.record_completed_reaction_from_candles(
        key, "5m", candles, now_dt=rel_dt + timedelta(minutes=10)
    )
    # 12:30:00 is excluded, leaving 3 bars (12:31, 12:32, 12:33), but 4 are expected -> rejected!
    assert success is False


def test_candle_timeframe_validation_coverage_ratio_clamped():
    """Verify that coverage_ratio is strictly bounded between 0.0 and 1.0 (never > 100%)."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    tgt_dt = datetime(2026, 10, 15, 12, 35, 0, tzinfo=timezone.utc)

    # 1. 5 valid candles for 5m -> exactly 1.0
    candles_5 = make_mock_candles(start_dt=rel_dt, n_minutes=5)
    val_5 = validate_horizon_candles(candles_5, rel_dt, tgt_dt, horizon_secs=300, expected_candles=5)
    assert val_5["coverage_ratio"] == 1.0

    # 2. 3 candles for 5m -> 180s / 300s = 0.60
    candles_3 = make_mock_candles(start_dt=rel_dt, n_minutes=3)
    val_3 = validate_horizon_candles(candles_3, rel_dt, tgt_dt, horizon_secs=300, expected_candles=5)
    assert val_3["coverage_ratio"] == 0.60
    assert 0.0 <= val_3["coverage_ratio"] <= 1.0

    # 3. 0 candles -> 0.0
    val_0 = validate_horizon_candles(pd.DataFrame(), rel_dt, tgt_dt, horizon_secs=300, expected_candles=5)
    assert val_0["coverage_ratio"] == 0.0


def test_candle_timeframe_validation_valid_exact_and_subminute_complete(temp_history: FundamentalHistory):
    """Verify that clean Binance candles (59999ms and 60000ms duration) succeed for both :00 and :30 releases."""
    # 1. Minute-aligned (:00) with 60000ms duration
    rel_00 = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key_00 = "clean_00_event"
    temp_history.upsert_event({
        "event_key": key_00, "name": "Clean 00s Event",
        "release_time": rel_00.isoformat(),
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })
    candles_00 = make_mock_candles(start_dt=rel_00, n_minutes=5)
    ok_00 = temp_history.record_completed_reaction_from_candles(key_00, "5m", candles_00, now_dt=rel_00 + timedelta(minutes=10))
    assert ok_00 is True

    rx_00 = [r for r in temp_history.get_completed_reactions(horizon="5m") if r["event_key"] == key_00][0]
    assert rx_00["status"] == "COMPLETED"
    assert rx_00["candle_count"] == 5
    assert rx_00["expected_candle_count"] == 5
    assert rx_00["coverage_ratio"] == 1.0

    # 2. Sub-minute (:30) with 59999ms Binance duration
    rel_30 = datetime(2026, 10, 15, 12, 30, 30, tzinfo=timezone.utc)
    key_30 = "clean_30_event"
    temp_history.upsert_event({
        "event_key": key_30, "name": "Clean 30s Event",
        "release_time": rel_30.isoformat(),
        "baseline_price": 60000.0, "baseline_volume": 2.0, "timestamp_precision": "EXACT",
    })
    # Discrete 1m bars from 12:28 to 12:38
    base_t = datetime(2026, 10, 15, 12, 28, 0, tzinfo=timezone.utc)
    binance_stream = pd.DataFrame([
        {
            "Open Time": (base_t + timedelta(minutes=i)).isoformat(),
            "Close Time": (base_t + timedelta(minutes=i, seconds=59, milliseconds=999)).isoformat(),
            "Open": 60000.0 + i * 5.0, "High": 60050.0 + i * 5.0, "Low": 59950.0 + i * 5.0, "Close": 60020.0 + i * 5.0, "Volume": 2.0,
        }
        for i in range(10)
    ])
    ok_30 = temp_history.record_completed_reaction_from_candles(key_30, "5m", binance_stream, now_dt=rel_30 + timedelta(minutes=10))
    assert ok_30 is True

    rx_30 = [r for r in temp_history.get_completed_reactions(horizon="5m") if r["event_key"] == key_30][0]
    assert rx_30["status"] == "COMPLETED"
    assert rx_30["candle_count"] == 4
    assert rx_30["expected_candle_count"] == 4
    assert rx_30["coverage_ratio"] == 0.80


# =====================================================================
# PERSISTENCE SAFETY & IMMUTABILITY TESTS
# =====================================================================

def test_persistence_safety_completed_preserved_after_empty_candles(temp_history: FundamentalHistory):
    """Verify that a valid COMPLETED observation is never overwritten or downgraded by empty candles."""
    now = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    rel_dt = now - timedelta(hours=2)
    key = "safety_empty_candles_event"
    temp_history.upsert_event({
        "event_key": key,
        "name": "Persistence Safety Empty Test",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0,
        "baseline_volume": 10.0,
        "timestamp_precision": "EXACT",
    })

    # Complete the 15m horizon with valid candles
    candles = make_mock_candles(start_dt=rel_dt, n_minutes=15, base_price=60000.0)
    success = temp_history.record_completed_reaction_from_candles(
        event_key=key,
        horizon="15m",
        candles=candles,
        data_provenance="LIVE_COLLECTED",
        now_dt=rel_dt + timedelta(minutes=20),
    )
    assert success is True

    # Capture complete database record before any invalid attempt
    original_rec = temp_history.get_reaction(key, "15m")
    assert original_rec is not None
    assert original_rec["status"] == "COMPLETED"
    assert original_rec["price"] is not None
    assert original_rec["coverage_ratio"] == 1.0
    assert original_rec["candle_count"] == 15
    assert original_rec["data_provenance"] == "LIVE_COLLECTED"

    # Attempt to process empty DataFrame
    empty_df = pd.DataFrame()
    fail_res = temp_history.record_completed_reaction_from_candles(
        event_key=key,
        horizon="15m",
        candles=empty_df,
        data_provenance="HISTORICAL_BACKFILLED",
        now_dt=rel_dt + timedelta(minutes=25),
    )
    assert fail_res is False

    # Verify the entire database record remains completely unchanged
    after_rec = temp_history.get_reaction(key, "15m")
    assert after_rec == original_rec

    # Verify counts reflect 1 completed and 0 missing_data
    counts = temp_history.reaction_counts()
    assert counts["completed"] >= 1
    assert counts["missing_data"] == 0


def test_persistence_safety_completed_preserved_after_malformed_candles(temp_history: FundamentalHistory):
    """Verify that a valid COMPLETED observation is never overwritten or downgraded by malformed or irregular candles."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "safety_malformed_candles_event"
    temp_history.upsert_event({
        "event_key": key,
        "name": "Persistence Safety Malformed Test",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0,
        "baseline_volume": 10.0,
        "timestamp_precision": "EXACT",
    })

    # Complete the 5m horizon with valid candles
    valid_candles = make_mock_candles(start_dt=rel_dt, n_minutes=5, base_price=60000.0)
    assert temp_history.record_completed_reaction_from_candles(
        event_key=key,
        horizon="5m",
        candles=valid_candles,
        now_dt=rel_dt + timedelta(minutes=10),
    ) is True

    original_rec = temp_history.get_reaction(key, "5m")
    assert original_rec["status"] == "COMPLETED"
    assert original_rec["price"] is not None

    # Test 1: Irregular 30s candles
    bad_30s = pd.DataFrame([
        {
            "Open Time": (rel_dt + timedelta(seconds=i * 30)).isoformat(),
            "Close Time": (rel_dt + timedelta(seconds=i * 30 + 30)).isoformat(),
            "Open": 60000.0, "High": 60010.0, "Low": 59990.0, "Close": 60005.0, "Volume": 1.0,
        }
        for i in range(10)
    ])
    assert temp_history.record_completed_reaction_from_candles(key, "5m", bad_30s, now_dt=rel_dt + timedelta(minutes=10)) is False
    assert temp_history.get_reaction(key, "5m") == original_rec

    # Test 2: Duplicate timestamps
    dups = valid_candles.copy()
    dups.iloc[1] = dups.iloc[0]
    assert temp_history.record_completed_reaction_from_candles(key, "5m", dups, now_dt=rel_dt + timedelta(minutes=10)) is False
    assert temp_history.get_reaction(key, "5m") == original_rec

    # Test 3: Insufficient candles (missing interval)
    sparse = valid_candles.iloc[:2]
    assert temp_history.record_completed_reaction_from_candles(key, "5m", sparse, now_dt=rel_dt + timedelta(minutes=10)) is False
    assert temp_history.get_reaction(key, "5m") == original_rec


def test_persistence_safety_direct_save_reaction_cannot_downgrade(temp_history: FundamentalHistory):
    """Verify that a direct call to save_reaction(status='MISSING_DATA') cannot overwrite a COMPLETED record."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    target_dt = rel_dt + timedelta(minutes=5)
    key = "safety_direct_save_event"
    temp_history.upsert_event({
        "event_key": key,
        "name": "Persistence Safety Direct Save Test",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0,
        "timestamp_precision": "EXACT",
    })

    # Save a valid COMPLETED reaction directly
    temp_history.save_reaction(
        event_key=key,
        horizon="5m",
        target_time=target_dt.isoformat(),
        price=60500.0,
        baseline=60000.0,
        status="COMPLETED",
        data_provenance="MANUAL_AUDIT",
        candle_count=5,
        expected_candle_count=5,
        coverage_ratio=1.0,
    )

    original_rec = temp_history.get_reaction(key, "5m")
    assert original_rec["status"] == "COMPLETED"
    assert original_rec["price"] == 60500.0
    assert original_rec["data_provenance"] == "MANUAL_AUDIT"

    # Attempt direct downgrade to MISSING_DATA
    temp_history.save_reaction(
        event_key=key,
        horizon="5m",
        target_time=target_dt.isoformat(),
        price=None,
        baseline=60000.0,
        status="MISSING_DATA",
        data_provenance="CORRUPTED_STREAM",
        candle_count=0,
        expected_candle_count=5,
        coverage_ratio=0.0,
    )

    # Record must remain completely identical
    after_rec = temp_history.get_reaction(key, "5m")
    assert after_rec == original_rec
    assert after_rec["status"] == "COMPLETED"
    assert after_rec["price"] == 60500.0
    assert after_rec["data_provenance"] == "MANUAL_AUDIT"


def test_persistence_safety_repeated_valid_candles_idempotent(temp_history: FundamentalHistory):
    """Verify that repeated valid candle inputs remain idempotent and refresh metrics cleanly."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "safety_idempotent_event"
    temp_history.upsert_event({
        "event_key": key,
        "name": "Persistence Safety Idempotent Test",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0,
        "baseline_volume": 5.0,
        "timestamp_precision": "EXACT",
    })

    candles = make_mock_candles(start_dt=rel_dt, n_minutes=5, base_price=60000.0)
    now_dt = rel_dt + timedelta(minutes=10)

    # Call 1
    res1 = temp_history.record_completed_reaction_from_candles(key, "5m", candles, now_dt=now_dt)
    assert res1 is True
    rec1 = temp_history.get_reaction(key, "5m")
    assert rec1["status"] == "COMPLETED"
    assert rec1["price"] is not None

    # Call 2 (identical candles)
    res2 = temp_history.record_completed_reaction_from_candles(key, "5m", candles, now_dt=now_dt)
    assert res2 is True
    rec2 = temp_history.get_reaction(key, "5m")

    # Financial metrics and outcomes are identical
    assert rec1["status"] == rec2["status"] == "COMPLETED"
    assert rec1["price"] == rec2["price"]
    assert rec1["return_pct"] == rec2["return_pct"]
    assert rec1["window_high"] == rec2["window_high"]
    assert rec1["window_low"] == rec2["window_low"]
    assert rec1["candle_count"] == rec2["candle_count"] == 5
    assert rec1["coverage_ratio"] == rec2["coverage_ratio"] == 1.0


def test_persistence_safety_pending_and_missing_recovery_works(temp_history: FundamentalHistory):
    """Verify that normal PENDING -> MISSING_DATA and MISSING_DATA -> COMPLETED transitions work seamlessly."""
    rel_dt = datetime(2026, 10, 15, 12, 30, 0, tzinfo=timezone.utc)
    key = "safety_recovery_event"
    temp_history.upsert_event({
        "event_key": key,
        "name": "Persistence Safety Recovery Test",
        "release_time": rel_dt.isoformat(),
        "baseline_price": 60000.0,
        "baseline_volume": 5.0,
        "timestamp_precision": "EXACT",
    })

    now_dt = rel_dt + timedelta(minutes=20)

    # 1. Initially PENDING / READY
    init_rec = temp_history.get_reaction(key, "15m")
    assert init_rec["status"] in ("PENDING", "READY_FOR_CALCULATION")
    assert init_rec["price"] is None

    # 2. Empty candles supplied -> transitions to MISSING_DATA
    res_miss = temp_history.record_completed_reaction_from_candles(key, "15m", pd.DataFrame(), now_dt=now_dt)
    assert res_miss is False
    miss_rec = temp_history.get_reaction(key, "15m")
    assert miss_rec["status"] == "MISSING_DATA"
    assert miss_rec["price"] is None
    assert miss_rec["coverage_ratio"] == 0.0

    # 3. Valid complete candles arrive later -> transitions to COMPLETED (recovery)
    valid_candles = make_mock_candles(start_dt=rel_dt, n_minutes=15, base_price=60000.0)
    res_recov = temp_history.record_completed_reaction_from_candles(key, "15m", valid_candles, now_dt=now_dt)
    assert res_recov is True

    comp_rec = temp_history.get_reaction(key, "15m")
    assert comp_rec["status"] == "COMPLETED"
    assert comp_rec["price"] is not None
    assert comp_rec["coverage_ratio"] == 1.0
    assert comp_rec["candle_count"] == 15



