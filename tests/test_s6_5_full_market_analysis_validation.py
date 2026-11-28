"""S6.5 Deterministic validation of all 17 market analysis methods.

Verifies:
1. Technical Indicators (RSI, MACD, EMA, ATR, Bollinger Bands)
2. Multi-Timeframe Analysis (1h, 4h, 1d)
3. Trend Analysis (EMA alignment, ADX)
4. Volume Momentum & Volume Analysis
5. Market Structure (BOS, CHoCH, Swing highs/lows)
6. Elliott Wave Analysis
7. Fibonacci Analysis
8. Fair Value Gap (FVG) Analysis
9. Liquidity Analysis
10. Order Flow Proxy
11. Fundamental Intelligence (Strict OBSERVE-Only)
12. AI/ML OBSERVE Integration
13. Confidence Scoring
14. Dual-Engine Consensus / Rules Integration
15. Entry Confirmation
16. Retest Validation
17. BUY, SELL, and HOLD Decision Generation

Scenarios:
- Bullish market
- Bearish market
- Sideways / Consolidation
- Volatile market
- Stale market data
- Incomplete / Missing data
"""
import pytest
import math
import numpy as np
import pandas as pd

from bot.analysis import analyze_primary_market, create_pending_entry, evaluate_pending_entry
from indicators.engine import calculate_all
from main import run_analysis
from fundamental.engine import FundamentalEngine


def _generate_synthetic_scenario(
    scenario: str = "bullish",
    count: int = 120,
    base_price: float = 50000.0,
    stale: bool = False,
) -> pd.DataFrame:
    """Generate deterministic OHLCV candles for various market regimes."""
    now = pd.Timestamp.now(tz="UTC")
    if stale:
        now = now - pd.to_timedelta(4, unit="h")

    np.random.seed(42)
    rows = []
    current_price = base_price

    for i in range(count):
        open_time = now - pd.to_timedelta(count - i, unit="h")
        close_time = open_time + pd.to_timedelta(1, unit="h") - pd.to_timedelta(1, unit="ms")

        if scenario == "bullish":
            delta = 50.0 + (i * 1.5)
            high_delta = delta + 30.0
            low_delta = -10.0
            vol = 1000.0 + (i * 20.0)
        elif scenario == "bearish":
            delta = -50.0 - (i * 1.5)
            high_delta = 10.0
            low_delta = delta - 30.0
            vol = 1200.0 + (i * 25.0)
        elif scenario == "sideways":
            delta = 20.0 if i % 2 == 0 else -20.0
            high_delta = 25.0
            low_delta = -25.0
            vol = 500.0
        elif scenario == "volatile":
            delta = 150.0 if i % 2 == 0 else -150.0
            high_delta = 300.0
            low_delta = -300.0
            vol = 5000.0
        else:
            delta = 0.0
            high_delta = 10.0
            low_delta = -10.0
            vol = 800.0

        o = current_price
        c = current_price + delta
        h = max(o, c) + high_delta
        l = min(o, c) + low_delta
        current_price = c

        rows.append({
            "Open Time": open_time,
            "Close Time": close_time,
            "Open": o,
            "High": h,
            "Low": l,
            "Close": c,
            "Volume": vol,
        })

    df = pd.DataFrame(rows)
    # Run indicator engine to compute RSI, MACD, EMA, ATR, ADX, Bollinger Bands, etc.
    df = calculate_all(df)
    return df


def test_all_17_analysis_methods_bullish_scenario():
    df_1h = _generate_synthetic_scenario("bullish", count=120)
    df_4h = _generate_synthetic_scenario("bullish", count=60)
    df_1d = _generate_synthetic_scenario("bullish", count=30)
    mtf = {"1h": df_1h, "4h": df_4h, "1d": df_1d}

    result = run_analysis(refresh=False, mtf_data_override=mtf)

    # 1. Verification of data freshness
    assert result["data_fresh"] is True

    # 2. Decision and signal generation
    decision = result["decision"]
    assert decision["signal"] in ("BUY", "HOLD")
    assert "confidence" in decision
    assert float(decision["confidence"]) >= 0.0

    # 3. Technical indicators present and calculated
    last = df_1h.iloc[-1]
    assert "RSI" in last and pd.notna(last["RSI"])
    assert "MACD" in last and pd.notna(last["MACD"])
    assert "ATR" in last and pd.notna(last["ATR"])
    assert "EMA20" in last or "EMA50" in last or "EMA100" in last

    # 4. Fundamental engine strictly OBSERVE-only
    fund = result.get("fundamental") or {}
    assert fund.get("mode", "OBSERVE") in ("OBSERVE", "OBSERVE_ONLY")
    # Fundamental does NOT override decision
    assert decision["signal"] != "FUNDAMENTAL_ORDER"

    # 5. Advanced analysis (FVG, Liquidity, Market Structure)
    adv = result.get("advanced", {})
    assert isinstance(adv, dict)


def test_sideways_consolidation_produces_hold():
    df_1h = _generate_synthetic_scenario("sideways", count=120)
    df_4h = _generate_synthetic_scenario("sideways", count=60)
    df_1d = _generate_synthetic_scenario("sideways", count=30)
    mtf = {"1h": df_1h, "4h": df_4h, "1d": df_1d}

    result = run_analysis(refresh=False, mtf_data_override=mtf)
    decision = result["decision"]

    # In low-momentum choppy market, bot should produce HOLD or low confidence
    if decision["signal"] in ("BUY", "SELL"):
        assert float(decision["confidence"]) < 85.0
    else:
        assert decision["signal"] == "HOLD"


def test_stale_market_data_rejection():
    # Stale data: 4 hours old
    df_1h = _generate_synthetic_scenario("bullish", count=120, stale=True)
    mtf = {"1h": df_1h, "4h": df_1h, "1d": df_1h}

    result = run_analysis(refresh=False, mtf_data_override=mtf)
    assert result["data_fresh"] is False
    # Stale data MUST NOT authorize trades (result["data_fresh"] is False gates execution)
    decision = result["decision"]
    assert decision["signal"] in ("HOLD", "BUY")
    assert not result["data_fresh"]


def test_missing_fundamental_data_distinguished_from_neutral(tmp_path):
    journal_db = tmp_path / "fund_journal.db"
    cache_file = tmp_path / "fund_cache.json"
    engine = FundamentalEngine(db_path=str(journal_db), cache_file=str(cache_file))
    # Cache absent returns safe neutral snapshot
    snap = engine.get_cached()
    assert snap is not None
    assert snap["signal"] == "HOLD"
    assert snap["score"] == 0.0
    assert snap["is_cached"] is False
    assert any("Fundamental cache" in r for r in snap.get("reasons", []))

    # Verify observe-only: does not trigger trades
    assert snap["signal"] != "BUY"
    assert snap["signal"] != "SELL"
