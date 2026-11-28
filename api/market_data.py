from __future__ import annotations

from typing import Any, Optional
import os

import pandas as pd

from api.binance_client import market_client
from api.shared_cache import shared_market_cache
from api.rate_limiter import shared_rate_limiter, RequestPriority


# ==========================================================
# SETTINGS
# ==========================================================

DEFAULT_SYMBOL = "BTCUSDT"

DEFAULT_CANDLE_LIMIT = 100


# ==========================================================
# SUPPORTED BINANCE INTERVALS
# ==========================================================

SUPPORTED_INTERVALS = (
    "1m",
    "3m",
    "5m",
    "15m",
    "30m",
    "1h",
    "2h",
    "4h",
    "6h",
    "8h",
    "12h",
    "1d",
    "3d",
    "1w",
    "1M",
)


# ==========================================================
# SAFE FLOAT
# ==========================================================

def _safe_float(
    value: Any,
    default: float = 0.0,
) -> float:

    try:

        result = float(value)

        if pd.isna(result):

            return default

        return result

    except (
        TypeError,
        ValueError,
    ):

        return default


# ==========================================================
# VALIDATE INTERVAL
# ==========================================================

def _validate_interval(
    interval: str,
) -> str:

    interval = str(interval).strip()

    if interval not in SUPPORTED_INTERVALS:

        raise ValueError(
            f"Unsupported Binance interval: {interval}"
        )

    return interval


# ==========================================================
# GET LIVE PRICE
# ==========================================================

def get_live_price(
    symbol: str = DEFAULT_SYMBOL,
    use_cache: bool = True,
    priority: int = 1,
    max_cache_age: Optional[float] = None,
) -> float:

    """
    Get the current Binance MAINNET market price.

    This function is for MARKET DATA only.
    It does not place any orders.
    """

    symbol = str(symbol).strip().upper()

    if use_cache:
        # High-priority position monitoring requires tight freshness (max 1.5s)
        # to ensure local SL/TP decisions never act on stale prices
        effective_max_age = max_cache_age if max_cache_age is not None else (1.5 if priority == 1 else 10.0)
        cached_price = shared_market_cache.get_ticker(symbol, max_age_seconds=effective_max_age)
        if cached_price is not None and cached_price > 0:
            return cached_price

    try:
        shared_rate_limiter.acquire(weight=1, priority=priority)

        ticker = market_client.get_symbol_ticker(
            symbol=symbol
        )

        if not ticker:

            raise RuntimeError(
                f"Empty ticker response for {symbol}"
            )

        price = ticker.get("price")

        if price is None:

            raise RuntimeError(
                f"Ticker response has no price for {symbol}"
            )

        val = _safe_float(
            price,
            default=0.0
        )
        if val > 0:
            shared_market_cache.put_ticker(symbol, val)
        return val

    except Exception as e:

        raise RuntimeError(
            f"Unable to get live price for "
            f"{symbol}: {e}"
        ) from e


# ==========================================================
# GET TICKER
# ==========================================================

def get_ticker(
    symbol: str = DEFAULT_SYMBOL,
) -> dict:

    """
    Return the complete Binance ticker response.
    """

    symbol = str(symbol).strip().upper()

    try:

        ticker = market_client.get_symbol_ticker(
            symbol=symbol
        )

        if not ticker:

            raise RuntimeError(
                f"Empty ticker response for {symbol}"
            )

        return ticker

    except Exception as e:

        raise RuntimeError(
            f"Unable to get ticker for "
            f"{symbol}: {e}"
        ) from e


# ==========================================================
# GET KLINES
# ==========================================================

def get_klines(
    symbol: str = DEFAULT_SYMBOL,
    interval: str = "1h",
    limit: int = DEFAULT_CANDLE_LIMIT,
) -> list:

    """
    Download raw Binance klines.

    Market data comes from the MAINNET market_client.
    """

    symbol = str(symbol).strip().upper()

    interval = _validate_interval(
        interval
    )

    try:

        limit = int(limit)

    except (
        TypeError,
        ValueError,
    ):

        raise ValueError(
            f"Invalid candle limit: {limit}"
        )

    if limit <= 0:

        raise ValueError(
            "Candle limit must be greater than 0."
        )

    if limit > 1000:

        raise ValueError(
            "Candle limit cannot exceed 1000."
        )

    try:

        klines = market_client.get_klines(

            symbol=symbol,

            interval=interval,

            limit=limit,

        )

        if not klines:

            return []

        return klines

    except Exception as e:

        raise RuntimeError(
            f"Unable to download "
            f"{symbol} {interval} candles: {e}"
        ) from e


# ==========================================================
# GET CANDLE DATAFRAME
# ==========================================================

def get_candles(
    symbol: str = DEFAULT_SYMBOL,
    interval: str = "1h",
    limit: int = DEFAULT_CANDLE_LIMIT,
    closed_only: bool = True,
    use_cache: bool = True,
    priority: int = 3,
) -> pd.DataFrame:

    """
    Download Binance klines and return a clean
    OHLCV pandas DataFrame.

    Columns:

        Open Time
        Open
        High
        Low
        Close
        Volume
    """

    if use_cache:
        cached_df = shared_market_cache.get_candles(symbol, interval, limit, closed_only=closed_only)
        if cached_df is not None and len(cached_df) >= min(int(limit), 5):
            return cached_df

    shared_rate_limiter.acquire(weight=2, priority=priority)

    # Request one extra candle when possible because Binance normally
    # includes the currently-forming candle as the last kline.
    request_limit = min(int(limit) + 1, 1000) if closed_only else int(limit)

    klines = get_klines(

        symbol=symbol,

        interval=interval,

        limit=request_limit,

    )

    if not klines:

        return pd.DataFrame(
            columns=[
                "Open Time",
                "Open",
                "High",
                "Low",
                "Close",
                "Volume",
            ]
        )

    rows = []

    for kline in klines:

        if len(kline) < 6:

            continue

        rows.append({

            "Open Time": pd.to_datetime(
                kline[0],
                unit="ms",
                utc=True,
            ),

            "Close Time": pd.to_datetime(
                kline[6],
                unit="ms",
                utc=True,
            ) if len(kline) > 6 else pd.NaT,

            "Open": _safe_float(
                kline[1]
            ),

            "High": _safe_float(
                kline[2]
            ),

            "Low": _safe_float(
                kline[3]
            ),

            "Close": _safe_float(
                kline[4]
            ),

            "Volume": _safe_float(
                kline[5]
            ),

        })

    if not rows:

        return pd.DataFrame(
            columns=[
                "Open Time",
                "Open",
                "High",
                "Low",
                "Close",
                "Volume",
            ]
        )

    df = pd.DataFrame(
        rows
    )

    # ------------------------------------------------------
    # Use CLOSED candles for strategy/indicator calculations.
    # The currently-forming Binance candle can repaint until its
    # close time and was a major source of unstable/false signals.
    # ------------------------------------------------------

    if closed_only and "Close Time" in df.columns:
        now_utc = pd.Timestamp.now(tz="UTC")
        df = df[
            df["Close Time"].notna()
            & (df["Close Time"] <= now_utc)
        ].copy()

    # Keep the requested number of completed candles.
    if len(df) > int(limit):
        df = df.tail(int(limit)).copy()

    # Close Time is only needed internally for the closed-candle filter.
    if "Close Time" in df.columns:
        df = df.drop(columns=["Close Time"])

    # ------------------------------------------------------
    # Ensure correct ordering
    # ------------------------------------------------------

    df = df.sort_values(
        "Open Time"
    )

    # ------------------------------------------------------
    # Remove duplicate candles
    # ------------------------------------------------------

    df = df.drop_duplicates(
        subset=["Open Time"],
        keep="last",
    )

    # ------------------------------------------------------
    # Reset index
    # ------------------------------------------------------

    df = df.reset_index(
        drop=True
    )

    if not df.empty and use_cache:
        shared_market_cache.put_candles(symbol, interval, limit, df, closed_only=closed_only)

    return df


# ==========================================================
# GET MULTI-TIMEFRAME CANDLES
# ==========================================================

def get_multi_timeframe_candles(
    symbol: str = DEFAULT_SYMBOL,
    timeframes: tuple | list | None = None,
    limit: int = DEFAULT_CANDLE_LIMIT,
) -> dict[str, pd.DataFrame]:

    """
    Download candle data for multiple timeframes.

    Returns:

        {
            "1m": DataFrame,
            "5m": DataFrame,
            ...
        }
    """

    if timeframes is None:

        timeframes = (
            "1m",
            "5m",
            "15m",
            "30m",
            "1h",
            "2h",
            "4h",
            "1d",
            "1w",
            "1M",
        )

    result = {}

    for timeframe in timeframes:

        try:

            df = get_candles(

                symbol=symbol,

                interval=timeframe,

                limit=limit,

            )

            if df.empty:

                print(
                    f"⚠️ No market data "
                    f"[{timeframe}]"
                )

                continue

            result[timeframe] = df

        except Exception as e:

            print(
                f"❌ Market data error "
                f"[{timeframe}]: {e}"
            )

    return result


# ==========================================================
# MARKET DATA HEALTH CHECK
# ==========================================================

def check_market_data(
    symbol: str = DEFAULT_SYMBOL,
) -> dict:

    """
    Basic Binance market-data health check.

    Does not perform any trading operation.
    """

    try:

        ticker = get_ticker(
            symbol
        )

        price = _safe_float(
            ticker.get("price")
        )

        if price <= 0:

            return {

                "ok": False,

                "symbol": symbol,

                "price": price,

                "reason": (
                    "Invalid market price."
                ),

            }

        return {

            "ok": True,

            "symbol": symbol,

            "price": price,

            "reason": (
                "Market data connection OK."
            ),

        }

    except Exception as e:

        return {

            "ok": False,

            "symbol": symbol,

            "price": 0.0,

            "reason": str(e),

        }


# ==========================================================
# TEST
# ==========================================================

if __name__ == "__main__":

    print("=" * 60)
    print("📡 BINANCE MARKET DATA TEST")
    print("=" * 60)

    print()

    try:

        price = get_live_price(
            DEFAULT_SYMBOL
        )

        print(
            f"Symbol     : {DEFAULT_SYMBOL}"
        )

        print(
            f"Live Price : {price}"
        )

    except Exception as e:

        print(
            f"❌ Live price error: {e}"
        )

    print()

    try:

        df = get_candles(

            symbol=DEFAULT_SYMBOL,

            interval="1h",

            limit=5,

        )

        print(
            f"1h Candles : {len(df)}"
        )

        if not df.empty:

            latest = df.iloc[-1]

            print(
                f"Latest     : "
                f"{latest['Open Time']}"
            )

            print(
                f"Close      : "
                f"{latest['Close']}"
            )

    except Exception as e:

        print(
            f"❌ Candle error: {e}"
        )

    print()

    health = check_market_data(
        DEFAULT_SYMBOL
    )

    print(
        f"Health     : "
        f"{health['ok']}"
    )

    print(
        f"Reason     : "
        f"{health['reason']}"
    )

    print("=" * 60)
# ==========================================================
# HISTORICAL BACKFILL
# ==========================================================

def get_historical_candles(
    symbol: str = DEFAULT_SYMBOL,
    interval: str = "1h",
    start_str: str = "30 days ago UTC",
    end_str: str | None = None,
) -> pd.DataFrame:
    """Download closed historical Binance candles across multiple API pages."""
    symbol = str(symbol).strip().upper()
    interval = _validate_interval(interval)
    try:
        klines = market_client.get_historical_klines(
            symbol=symbol,
            interval=interval,
            start_str=start_str,
            end_str=end_str,
            limit=1000,
        )
    except Exception as exc:
        raise RuntimeError(
            f"Unable to backfill {symbol} {interval} candles from {start_str}: {exc}"
        ) from exc

    rows = []
    now_utc = pd.Timestamp.now(tz="UTC")
    for kline in klines or []:
        if len(kline) < 7:
            continue
        close_time = pd.to_datetime(kline[6], unit="ms", utc=True)
        if close_time > now_utc:
            continue
        rows.append({
            "Open Time": pd.to_datetime(kline[0], unit="ms", utc=True),
            "Open": _safe_float(kline[1]),
            "High": _safe_float(kline[2]),
            "Low": _safe_float(kline[3]),
            "Close": _safe_float(kline[4]),
            "Volume": _safe_float(kline[5]),
        })

    if not rows:
        return pd.DataFrame(columns=["Open Time", "Open", "High", "Low", "Close", "Volume"])
    df = pd.DataFrame(rows)
    return (
        df.drop_duplicates(subset=["Open Time"], keep="last")
        .sort_values("Open Time")
        .reset_index(drop=True)
    )

# ==========================================================
# HISTORICAL RANGE (GAP RECONCILIATION)
# ==========================================================

def get_candles_between(
    symbol: str,
    interval: str,
    start_time,
    end_time=None,
    *,
    request_pause_seconds: float = 0.08,
) -> pd.DataFrame:
    """Fetch completed Binance candles across an arbitrary time range.

    This is used by the restart/network-gap reconciliation engine so a TP/SL
    touched while the bot was offline cannot be missed merely because price
    moved away before the next live tick.
    """
    import time as _time

    interval = _validate_interval(interval)
    start = pd.Timestamp(start_time)
    if start.tzinfo is None:
        start = start.tz_localize("UTC")
    else:
        start = start.tz_convert("UTC")
    end = pd.Timestamp.now(tz="UTC") if end_time is None else pd.Timestamp(end_time)
    if end.tzinfo is None:
        end = end.tz_localize("UTC")
    else:
        end = end.tz_convert("UTC")
    if end <= start:
        return pd.DataFrame(columns=["Open Time", "Close Time", "Open", "High", "Low", "Close", "Volume"])

    start_ms = int(start.timestamp() * 1000)
    end_ms = int(end.timestamp() * 1000)
    rows = []
    next_start = start_ms

    while next_start < end_ms:
        try:
            batch = market_client.get_klines(
                symbol=str(symbol).upper().strip(),
                interval=interval,
                startTime=next_start,
                endTime=end_ms,
                limit=1000,
            )
        except Exception as exc:
            raise RuntimeError(f"Unable to fetch reconciliation candles for {symbol} {interval}: {exc}") from exc
        if not batch:
            break
        for k in batch:
            if len(k) < 7:
                continue
            close_ms = int(k[6])
            if close_ms > end_ms:
                continue
            rows.append({
                "Open Time": pd.to_datetime(k[0], unit="ms", utc=True),
                "Close Time": pd.to_datetime(close_ms, unit="ms", utc=True),
                "Open": _safe_float(k[1]), "High": _safe_float(k[2]),
                "Low": _safe_float(k[3]), "Close": _safe_float(k[4]),
                "Volume": _safe_float(k[5]),
            })
        last_open = int(batch[-1][0])
        candidate = last_open + 1
        if candidate <= next_start:
            break
        next_start = candidate
        if len(batch) < 1000:
            break
        if request_pause_seconds > 0:
            _time.sleep(float(request_pause_seconds))

    if not rows:
        return pd.DataFrame(columns=["Open Time", "Close Time", "Open", "High", "Low", "Close", "Volume"])
    df = pd.DataFrame(rows).drop_duplicates(subset=["Open Time"], keep="last").sort_values("Open Time")
    return df.reset_index(drop=True)
