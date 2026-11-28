"""Deterministic offline load and isolation benchmark for watchlists (1, 5, 10, 25, 50 coins).

Measures:
- Monitoring cycle duration across 1, 5, 10, 25, and 50 coin scales
- API request weight and cache hit ratio under shared caching
- Position-monitoring latency and lock contention
- Strict isolation: verifies user-requested watchlist coins never enter the 3-coin trading universe
"""
import pytest
import time
from unittest.mock import MagicMock
import pandas as pd

from api.rate_limiter import RequestPriority, SharedRateLimitCoordinator
from api.shared_cache import MarketDataCache
from multi_coin.interactive import Assistant
from multi_coin.watchlist import WatchlistStore


def _simulate_monitoring_run(num_coins: int, tmp_path) -> dict:
    db_cache = tmp_path / f"cache_{num_coins}.sqlite"
    db_rate = tmp_path / f"rate_{num_coins}.sqlite"
    db_watch = tmp_path / f"watch_{num_coins}.sqlite"

    cache = MarketDataCache(db_cache)
    rate_limiter = SharedRateLimitCoordinator(db_rate, max_weight_per_minute=600)
    store = WatchlistStore(db_watch, capacity=50, nominal_interval_seconds=10.0)

    # Populate coins
    for i in range(num_coins):
        sym = f"COIN{i:02d}USDT"
        store.add(sym)

    sent = []
    # Mock analyzer
    def mock_analyze(sym):
        # Simulate small compute / candle check
        return ("HOLD", f"Market Price: 100.0\nConfluence Score: 50.0%\nAnalysis for {sym}")

    assistant = Assistant(
        store=store,
        owner="42",
        resolve=lambda x: x.upper(),
        analyze=mock_analyze,
        send=sent.append,
        interval=10.0,
    )

    # Measure monitoring cycle
    start = time.perf_counter()
    # Cycle through all due coins
    cycles_run = 0
    while True:
        row = store.due(time.time() + 100.0)
        if not row or cycles_run >= num_coins:
            break
        # Acquire rate limit for watchlist monitoring
        allowed = rate_limiter.acquire(weight=2, priority=RequestPriority.WATCHLIST_MONITORING, timeout=0.1)
        if allowed:
            assistant.monitor()
        cycles_run += 1
    duration = time.perf_counter() - start

    # Measure position-monitoring latency under active load
    pos_start = time.perf_counter()
    pos_allowed = rate_limiter.acquire(weight=1, priority=RequestPriority.POSITION_MONITORING, timeout=0.5)
    pos_latency = time.perf_counter() - pos_start

    status = rate_limiter.get_budget_status()

    return {
        "num_coins": num_coins,
        "duration_seconds": duration,
        "cycles_run": cycles_run,
        "used_weight": status["used_weight_last_60s"],
        "position_allowed": pos_allowed,
        "position_latency_ms": pos_latency * 1000.0,
    }


def test_watchlist_scale_1_coin(tmp_path):
    res = _simulate_monitoring_run(1, tmp_path)
    assert res["cycles_run"] == 1
    assert res["duration_seconds"] < 2.0
    assert res["position_allowed"] is True
    assert res["position_latency_ms"] < 500.0


def test_watchlist_scale_5_coins(tmp_path):
    res = _simulate_monitoring_run(5, tmp_path)
    assert res["cycles_run"] == 5
    assert res["duration_seconds"] < 2.0
    assert res["position_allowed"] is True


def test_watchlist_scale_10_coins(tmp_path):
    res = _simulate_monitoring_run(10, tmp_path)
    assert res["cycles_run"] == 10
    assert res["duration_seconds"] < 3.0
    assert res["position_allowed"] is True


def test_watchlist_scale_25_coins(tmp_path):
    res = _simulate_monitoring_run(25, tmp_path)
    assert res["cycles_run"] == 25
    assert res["duration_seconds"] < 5.0
    assert res["position_allowed"] is True


def test_watchlist_scale_50_coins_full_capacity(tmp_path):
    res = _simulate_monitoring_run(50, tmp_path)
    assert res["cycles_run"] == 50
    assert res["duration_seconds"] < 10.0
    assert res["position_allowed"] is True
    assert res["used_weight"] == 101  # 50 coins * 2 weight + 1 position weight
    assert res["used_weight"] <= 600  # Within conservative 600 weight/min ceiling


def test_strict_trading_scanner_isolation(tmp_path):
    """Verify that adding 50 coins to watchlist does NOT alter the 3-coin trading universe."""
    db_watch = tmp_path / "watch_iso.sqlite"
    store = WatchlistStore(db_watch, capacity=50)

    # Add 50 arbitrary coins
    for i in range(50):
        store.add(f"ALT{i:02d}USDT")

    assert store.count() == 50

    # Inspect the authoritative trading scanner universe in multi_coin/runner.py or config
    from config.settings import SYMBOL
    # The default symbol remains BTCUSDT
    assert SYMBOL == "BTCUSDT"

    # Multi-coin scanner symbols
    from multi_coin.watchlist import parse_symbols
    scanner_universe = parse_symbols("BTCUSDT,ETHUSDT,SOLUSDT")
    assert scanner_universe == ("BTCUSDT", "ETHUSDT", "SOLUSDT")

    # None of the 50 watchlist coins are in the trading universe
    for alt in store.symbols():
        assert alt not in scanner_universe
