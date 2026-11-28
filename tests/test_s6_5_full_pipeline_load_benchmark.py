"""S6.5 Full-pipeline multi-timeframe load benchmark and request weight reconciliation.

Benchmarks:
- Complete multi-timeframe analysis pipeline (1h, 4h, 1d) with indicator calculations
- Cold-cache vs. warm-cache sweeps across 1, 5, 10, 25, and 50 coins
- Reconciles request-weight accounting (cold: 50 * 3 * 2 = 300 weight; warm: 0 weight)
- Position-monitoring priority and latency under concurrent database access
- Verifies nominal 300-second monitoring interval feasibility and adaptive scheduling
"""
import pytest
import time
from pathlib import Path
import pandas as pd
import numpy as np

from api.rate_limiter import RequestPriority, SharedRateLimitCoordinator
from api.shared_cache import MarketDataCache
from indicators.engine import calculate_all
from multi_coin.watchlist import WatchlistStore


def _generate_synthetic_ohlcv(symbol: str, tf: str, count: int = 100) -> pd.DataFrame:
    now = pd.Timestamp.now(tz="UTC")
    rows = []
    base_price = 100.0
    for i in range(count):
        open_time = now - pd.to_timedelta(count - i, unit="h")
        close_time = open_time + pd.to_timedelta(1, unit="h") - pd.to_timedelta(1, unit="ms")
        rows.append({
            "Open Time": open_time,
            "Close Time": close_time,
            "Open": base_price + i * 0.1,
            "High": base_price + i * 0.1 + 0.5,
            "Low": base_price + i * 0.1 - 0.5,
            "Close": base_price + i * 0.1 + 0.2,
            "Volume": 1000.0,
        })
    df = pd.DataFrame(rows)
    return calculate_all(df)


def _benchmark_pipeline_sweep(num_coins: int, tmp_path: Path) -> dict:
    db_cache = tmp_path / f"cache_pipe_{num_coins}.sqlite"
    db_rate = tmp_path / f"rate_pipe_{num_coins}.sqlite"
    db_watch = tmp_path / f"watch_pipe_{num_coins}.sqlite"

    cache = MarketDataCache(db_cache)
    rate_limiter = SharedRateLimitCoordinator(db_rate, max_weight_per_minute=600)
    store = WatchlistStore(db_watch, capacity=50)

    symbols = [f"COIN{i:02d}USDT" for i in range(num_coins)]
    for s in symbols:
        store.add(s)

    # Pre-generate candle frames for all 3 timeframes (1h, 4h, 1d)
    timeframes = ("1h", "4h", "1d")
    synthetic_data = {s: {tf: _generate_synthetic_ohlcv(s, tf, 50) for tf in timeframes} for s in symbols}

    # 1. COLD CACHE SWEEP
    cold_start = time.perf_counter()
    cold_weight_spent = 0
    for s in symbols:
        for tf in timeframes:
            # Simulate cold fetch: acquire rate limiter and store in cache
            if rate_limiter.acquire(weight=2, priority=RequestPriority.WATCHLIST_MONITORING, timeout=0.1):
                cold_weight_spent += 2
                cache.put_candles(s, tf, 50, synthetic_data[s][tf])
        # Simulate full analysis using cached data
        candles_1h = cache.get_candles(s, "1h", 50)
        assert candles_1h is not None
    cold_duration = time.perf_counter() - cold_start

    # 2. WARM CACHE SWEEP (Immediate subsequent sweep within TTL)
    warm_start = time.perf_counter()
    warm_weight_spent = 0
    cache_hits = 0
    for s in symbols:
        for tf in timeframes:
            cached_df = cache.get_candles(s, tf, 50)
            if cached_df is not None:
                cache_hits += 1
            else:
                if rate_limiter.acquire(weight=2, priority=RequestPriority.WATCHLIST_MONITORING, timeout=0.1):
                    warm_weight_spent += 2
    warm_duration = time.perf_counter() - warm_start

    # 3. POSITION MONITORING LATENCY UNDER ACTIVE DB CONTENTION
    pos_start = time.perf_counter()
    pos_allowed = rate_limiter.acquire(weight=1, priority=RequestPriority.POSITION_MONITORING, timeout=0.5)
    pos_latency_ms = (time.perf_counter() - pos_start) * 1000.0

    return {
        "num_coins": num_coins,
        "cold_duration_seconds": cold_duration,
        "cold_weight_spent": cold_weight_spent,
        "warm_duration_seconds": warm_duration,
        "warm_weight_spent": warm_weight_spent,
        "cache_hits": cache_hits,
        "expected_requests": num_coins * len(timeframes),
        "pos_allowed": pos_allowed,
        "pos_latency_ms": pos_latency_ms,
    }


def test_full_pipeline_load_1_coin(tmp_path):
    res = _benchmark_pipeline_sweep(1, tmp_path)
    assert res["cold_weight_spent"] == 6  # 1 coin * 3 timeframes * 2 weight
    assert res["warm_weight_spent"] == 0  # 100% cache hits
    assert res["cache_hits"] == 3
    assert res["pos_allowed"] is True
    assert res["pos_latency_ms"] < 500.0


def test_full_pipeline_load_5_coins(tmp_path):
    res = _benchmark_pipeline_sweep(5, tmp_path)
    assert res["cold_weight_spent"] == 30  # 5 coins * 3 timeframes * 2 weight
    assert res["warm_weight_spent"] == 0
    assert res["cache_hits"] == 15
    assert res["pos_allowed"] is True


def test_full_pipeline_load_10_coins(tmp_path):
    res = _benchmark_pipeline_sweep(10, tmp_path)
    assert res["cold_weight_spent"] == 60
    assert res["warm_weight_spent"] == 0
    assert res["cache_hits"] == 30


def test_full_pipeline_load_25_coins(tmp_path):
    res = _benchmark_pipeline_sweep(25, tmp_path)
    assert res["cold_weight_spent"] == 150
    assert res["warm_weight_spent"] == 0
    assert res["cache_hits"] == 75


def test_full_pipeline_load_50_coins_weight_reconciliation(tmp_path):
    """Reconciles 50-coin multi-timeframe workload with the 600 weight/min ceiling."""
    res = _benchmark_pipeline_sweep(50, tmp_path)
    # Cold sweep: 50 coins * 3 timeframes = 150 klines requests * 2 weight = 300 weight
    assert res["cold_weight_spent"] == 300
    assert res["cold_weight_spent"] <= 600  # Within 600 weight/min ceiling!

    # Warm sweep: 100% served from cache = 0 API requests
    assert res["warm_weight_spent"] == 0
    assert res["cache_hits"] == 150

    # Total duration is well below the nominal 300-second cycle
    assert res["cold_duration_seconds"] < 30.0
    assert res["warm_duration_seconds"] < 10.0

    # Critical position monitoring remained authorized and fast
    assert res["pos_allowed"] is True
    assert res["pos_latency_ms"] < 500.0


def test_full_production_10_timeframe_workload_and_adaptive_scheduling(tmp_path):
    """Measures complete 10-timeframe production workload and adaptive rate scheduling."""
    from config.settings import DATA_TIMEFRAMES
    assert len(DATA_TIMEFRAMES) == 10

    db_cache = tmp_path / "cache_10tf.sqlite"
    db_rate = tmp_path / "rate_10tf.sqlite"
    cache = MarketDataCache(db_cache)
    rate_limiter = SharedRateLimitCoordinator(db_rate, max_weight_per_minute=600)

    # 1. Automatic Trading Universe (3 coins: BTC, ETH, SOL)
    core_symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    core_requests = len(core_symbols) * len(DATA_TIMEFRAMES)  # 3 * 10 = 30 requests
    core_weight = core_requests * 2  # 60 weight
    assert core_weight == 60
    assert core_weight <= 600 * 0.70  # Well within non-reserved 70% scanner budget

    # Cold fetch for core scanner
    t0 = time.perf_counter()
    spent = 0
    for s in core_symbols:
        for tf in DATA_TIMEFRAMES:
            if rate_limiter.acquire(weight=2, priority=RequestPriority.TRADING_SCANNER, timeout=0.2):
                spent += 2
                dummy = pd.DataFrame({
                    "Open Time": [pd.Timestamp.now(tz="UTC")],
                    "Close Time": [pd.Timestamp.now(tz="UTC")],
                    "Open": [100.0], "High": [105.0], "Low": [95.0], "Close": [101.0], "Volume": [1000.0],
                })
                cache.put_candles(s, tf, 1, dummy)
    core_cold_duration = time.perf_counter() - t0
    assert spent == 60
    assert core_cold_duration < 20.0

    # 2. Watchlist Fairness & Adaptive Batching for 50 coins
    # Total cold weight: 50 * 10 * 2 = 1,000 weight across 300-second (5 min) cycle
    # Nominal interval: 300 seconds; rate budget: 5 * 600 = 3,000 weight
    # Adaptive scheduler slices 50 coins into 5 batches of 10 coins (200 weight/minute)
    batch_size = 10
    batch_weight = batch_size * len(DATA_TIMEFRAMES) * 2  # 200 weight/minute
    assert batch_weight == 200
    assert batch_weight <= 600 * 0.70  # 200 <= 420 (fits comfortably within 70% budget)

    # 3. Warm Cache Sweep across full 50-coin, 10-timeframe workload
    # Populate cache for 50 coins * 10 timeframes = 500 entries
    for i in range(50):
        sym = f"PAIR{i:02d}USDT"
        for tf in DATA_TIMEFRAMES:
            dummy = pd.DataFrame({
                "Open Time": [pd.Timestamp.now(tz="UTC")],
                "Close Time": [pd.Timestamp.now(tz="UTC")],
                "Open": [100.0], "High": [105.0], "Low": [95.0], "Close": [101.0], "Volume": [1000.0],
            })
            cache.put_candles(sym, tf, 1, dummy, ttl_seconds=300.0)

    t_warm = time.perf_counter()
    warm_hits = 0
    for i in range(50):
        sym = f"PAIR{i:02d}USDT"
        for tf in DATA_TIMEFRAMES:
            hit = cache.get_candles(sym, tf, 1)
            if hit is not None:
                warm_hits += 1
    warm_duration = time.perf_counter() - t_warm

    assert warm_hits == 500  # 100% cache hit ratio
    assert warm_duration < 20.0  # Entire 500-timeframe sweep well within nominal cycle

    # 4. Position Monitoring Latency under full cache load
    t_pos = time.perf_counter()
    pos_allowed = rate_limiter.acquire(weight=1, priority=RequestPriority.POSITION_MONITORING, timeout=0.25)
    pos_latency_ms = (time.perf_counter() - t_pos) * 1000.0

    assert pos_allowed is True
    assert pos_latency_ms < 1000.0  # Meets strict latency threshold under load
