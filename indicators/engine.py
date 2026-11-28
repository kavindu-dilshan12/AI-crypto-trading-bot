from __future__ import annotations

from datetime import datetime, timezone, timedelta
import math
import pandas as pd

from config.settings import (
    CANDLE_PUBLICATION_GRACE_SECONDS,
    MAX_CANDLE_PUBLICATION_GRACE_SECONDS,
    validate_grace_seconds,
)


REQUIRED_COLUMNS = ["Open", "High", "Low", "Close", "Volume"]


def _wilder(series: pd.Series, length: int) -> pd.Series:
    return series.ewm(alpha=1.0 / float(length), adjust=False, min_periods=length).mean()


def _rsi(close: pd.Series, length: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = _wilder(gain, length)
    avg_loss = _wilder(loss, length)
    rs = avg_gain / avg_loss.replace(0.0, float("nan"))
    rsi = 100.0 - (100.0 / (1.0 + rs))
    # Correct flat / one-sided edge cases.
    rsi = rsi.where(~((avg_loss == 0) & (avg_gain > 0)), 100.0)
    rsi = rsi.where(~((avg_gain == 0) & (avg_loss > 0)), 0.0)
    rsi = rsi.where(~((avg_gain == 0) & (avg_loss == 0)), 50.0)
    return rsi


def _true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev_close = close.shift(1)
    parts = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    )
    return parts.max(axis=1)


def _atr(high: pd.Series, low: pd.Series, close: pd.Series, length: int = 14) -> pd.Series:
    return _wilder(_true_range(high, low, close), length)


def _adx(high: pd.Series, low: pd.Series, close: pd.Series, length: int = 14) -> pd.Series:
    up_move = high.diff()
    down_move = -low.diff()

    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)

    atr = _atr(high, low, close, length)
    plus_di = 100.0 * _wilder(plus_dm, length) / atr.replace(0.0, float("nan"))
    minus_di = 100.0 * _wilder(minus_dm, length) / atr.replace(0.0, float("nan"))
    denominator = (plus_di + minus_di).replace(0.0, float("nan"))
    dx = 100.0 * (plus_di - minus_di).abs() / denominator
    return _wilder(dx, length)


def calculate_all(df: pd.DataFrame) -> pd.DataFrame:
    """Calculate the indicators used by the strategy with pandas only.

    The implementation is causal: each row depends only on that row and
    earlier rows, so pre-computing the full history does not introduce future
    candle leakage in walk-forward backtests.
    """
    if df is None or df.empty:
        return df

    work = df.copy()
    missing = [name for name in REQUIRED_COLUMNS if name not in work.columns]
    if missing:
        raise ValueError("Missing required candle columns: " + ", ".join(missing))

    for column in REQUIRED_COLUMNS:
        work[column] = pd.to_numeric(work[column], errors="coerce")

    close = work["Close"]
    high = work["High"]
    low = work["Low"]
    volume = work["Volume"]

    for length in (20, 50, 100, 200):
        work[f"EMA{length}"] = close.ewm(span=length, adjust=False, min_periods=length).mean()

    work["SMA20"] = close.rolling(window=20, min_periods=20).mean()
    work["RSI"] = _rsi(close, 14)

    macd_fast = close.ewm(span=12, adjust=False, min_periods=12).mean()
    macd_slow = close.ewm(span=26, adjust=False, min_periods=26).mean()
    work["MACD"] = macd_fast - macd_slow
    work["MACD_SIGNAL"] = work["MACD"].ewm(span=9, adjust=False, min_periods=9).mean()
    work["MACD_HIST"] = work["MACD"] - work["MACD_SIGNAL"]

    bbm = close.rolling(window=20, min_periods=20).mean()
    bbstd = close.rolling(window=20, min_periods=20).std(ddof=0)
    work["BBM"] = bbm
    work["BBL"] = bbm - 2.0 * bbstd
    work["BBU"] = bbm + 2.0 * bbstd

    work["ATR"] = _atr(high, low, close, 14)
    work["ADX"] = _adx(high, low, close, 14)

    work["VOLUME_SMA20"] = volume.rolling(window=20, min_periods=20).mean()
    work["VOLUME_RATIO"] = volume / work["VOLUME_SMA20"].replace(0.0, float("nan"))

    direction = close.diff()
    signed_volume = volume.where(direction > 0, -volume.where(direction < 0, 0.0))
    work["OBV"] = signed_volume.fillna(0.0).cumsum()

    return work


def calculate_all_timeframes(data: dict) -> dict:
    result = {}
    for timeframe, df in data.items():
        if df is None or df.empty:
            result[timeframe] = df
            continue
        result[timeframe] = calculate_all(df)
    return result


def get_latest_indicators(df: pd.DataFrame) -> dict:
    if df is None or df.empty:
        return {}
    row = df.iloc[-1]
    columns = [
        "Close", "EMA20", "EMA50", "EMA100", "EMA200", "SMA20", "RSI",
        "MACD", "MACD_HIST", "MACD_SIGNAL", "BBL", "BBM", "BBU", "ATR",
        "ADX", "Volume", "VOLUME_SMA20", "VOLUME_RATIO", "OBV",
    ]
    output = {}
    for column in columns:
        if column in row.index:
            value = row[column]
            output[column] = None if pd.isna(value) else float(value)
    return output


def normalize_candle_timestamp(val) -> pd.Timestamp | None:
    """Normalize timestamp from Timestamp, datetime, ISO string, milliseconds, or seconds to UTC pd.Timestamp."""
    if val is None or pd.isna(val):
        return None
    if isinstance(val, (int, float)):
        try:
            fval = float(val)
            if not math.isfinite(fval) or fval <= 0:
                return None
            if fval > 1e11:
                return pd.to_datetime(fval, unit="ms", utc=True)
            elif fval > 1e8:
                return pd.to_datetime(fval, unit="s", utc=True)
            return None
        except Exception:
            return None
    try:
        ts = pd.to_datetime(val, utc=True, errors="coerce")
        if pd.isna(ts):
            return None
        return ts
    except Exception:
        return None


def get_expected_completed_candle_bounds(
    timeframe: str,
    now_dt: pd.Timestamp | datetime,
    grace_seconds: int = CANDLE_PUBLICATION_GRACE_SECONDS,
) -> dict | None:
    """Calculate exact calendar-aware UTC candle boundaries for expected completed and current in-progress candles."""
    grace_seconds = validate_grace_seconds(grace_seconds)
    now_utc = normalize_candle_timestamp(now_dt)
    if now_utc is None:
        return None

    tf = str(timeframe).strip()

    if tf == "1M":
        current_open = now_utc.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        elapsed = (now_utc - current_open).total_seconds()
        prev_year = current_open.year - 1 if current_open.month == 1 else current_open.year
        prev_month = 12 if current_open.month == 1 else current_open.month - 1
        expected_open = pd.Timestamp(datetime(prev_year, prev_month, 1, 0, 0, 0, tzinfo=timezone.utc))
        expected_close = current_open
        in_progress_open = current_open

        prev2_year = expected_open.year - 1 if expected_open.month == 1 else expected_open.year
        prev2_month = 12 if expected_open.month == 1 else expected_open.month - 1
        grace_open = pd.Timestamp(datetime(prev2_year, prev2_month, 1, 0, 0, 0, tzinfo=timezone.utc))
        return {
            "expected_open": expected_open,
            "expected_close": expected_close,
            "in_progress_open": in_progress_open,
            "in_grace_period": elapsed < grace_seconds,
            "grace_accepted_open": grace_open if elapsed < grace_seconds else None,
        }

    elif tf == "1w":
        weekday = now_utc.weekday()
        current_open = (now_utc - timedelta(days=weekday)).replace(hour=0, minute=0, second=0, microsecond=0)
        elapsed = (now_utc - current_open).total_seconds()
        expected_open = current_open - timedelta(days=7)
        expected_close = current_open
        in_progress_open = current_open
        grace_open = current_open - timedelta(days=14)
        return {
            "expected_open": expected_open,
            "expected_close": expected_close,
            "in_progress_open": in_progress_open,
            "in_grace_period": elapsed < grace_seconds,
            "grace_accepted_open": grace_open if elapsed < grace_seconds else None,
        }

    elif tf == "1d":
        current_open = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        elapsed = (now_utc - current_open).total_seconds()
        expected_open = current_open - timedelta(days=1)
        expected_close = current_open
        in_progress_open = current_open
        grace_open = current_open - timedelta(days=2)
        return {
            "expected_open": expected_open,
            "expected_close": expected_close,
            "in_progress_open": in_progress_open,
            "in_grace_period": elapsed < grace_seconds,
            "grace_accepted_open": grace_open if elapsed < grace_seconds else None,
        }

    elif tf == "4h":
        block_hour = (now_utc.hour // 4) * 4
        current_open = now_utc.replace(hour=block_hour, minute=0, second=0, microsecond=0)
        elapsed = (now_utc - current_open).total_seconds()
        expected_open = current_open - timedelta(hours=4)
        expected_close = current_open
        in_progress_open = current_open
        grace_open = current_open - timedelta(hours=8)
        return {
            "expected_open": expected_open,
            "expected_close": expected_close,
            "in_progress_open": in_progress_open,
            "in_grace_period": elapsed < grace_seconds,
            "grace_accepted_open": grace_open if elapsed < grace_seconds else None,
        }

    elif tf == "2h":
        block_hour = (now_utc.hour // 2) * 2
        current_open = now_utc.replace(hour=block_hour, minute=0, second=0, microsecond=0)
        elapsed = (now_utc - current_open).total_seconds()
        expected_open = current_open - timedelta(hours=2)
        expected_close = current_open
        in_progress_open = current_open
        grace_open = current_open - timedelta(hours=4)
        return {
            "expected_open": expected_open,
            "expected_close": expected_close,
            "in_progress_open": in_progress_open,
            "in_grace_period": elapsed < grace_seconds,
            "grace_accepted_open": grace_open if elapsed < grace_seconds else None,
        }

    elif tf == "1h":
        current_open = now_utc.replace(minute=0, second=0, microsecond=0)
        elapsed = (now_utc - current_open).total_seconds()
        expected_open = current_open - timedelta(hours=1)
        expected_close = current_open
        in_progress_open = current_open
        grace_open = current_open - timedelta(hours=2)
        return {
            "expected_open": expected_open,
            "expected_close": expected_close,
            "in_progress_open": in_progress_open,
            "in_grace_period": elapsed < grace_seconds,
            "grace_accepted_open": grace_open if elapsed < grace_seconds else None,
        }

    elif tf in ("30m", "15m", "5m", "1m"):
        mins = int(tf.replace("m", ""))
        block_min = (now_utc.minute // mins) * mins
        current_open = now_utc.replace(minute=block_min, second=0, microsecond=0)
        elapsed = (now_utc - current_open).total_seconds()
        expected_open = current_open - timedelta(minutes=mins)
        expected_close = current_open
        in_progress_open = current_open
        grace_open = current_open - timedelta(minutes=mins * 2)
        return {
            "expected_open": expected_open,
            "expected_close": expected_close,
            "in_progress_open": in_progress_open,
            "in_grace_period": elapsed < grace_seconds,
            "grace_accepted_open": grace_open if elapsed < grace_seconds else None,
        }

    return None


def validate_candle_data(
    df: pd.DataFrame,
    timeframe: str | None = None,
    now_dt: pd.Timestamp | datetime | None = None,
    grace_seconds: int = CANDLE_PUBLICATION_GRACE_SECONDS,
    min_candles: int = 51,
) -> dict:
    """Validate candle completeness, timestamps, chronological ordering, and freshness against calendar boundaries."""
    REQUIRED_INDICATORS = ["Close", "EMA20", "EMA50", "RSI", "MACD", "MACD_SIGNAL", "MACD_HIST", "BBM", "ADX"]

    valid_grace = validate_grace_seconds(grace_seconds)

    if df is None or not hasattr(df, "__len__") or len(df) == 0:
        return {"valid": False, "fresh": False, "ready": False, "status": "MISSING", "reason": "Candle data is missing or empty", "candles": 0}

    if len(df) < min_candles:
        return {"valid": False, "fresh": False, "ready": False, "status": "INSUFFICIENT_HISTORY", "reason": f"Fewer than {min_candles} candles: {len(df)}", "candles": len(df)}

    for col in REQUIRED_INDICATORS:
        if col not in df.columns:
            return {"valid": False, "fresh": False, "ready": False, "status": "UNREADY", "reason": f"Missing required indicator column: {col}", "candles": len(df)}

    # When timeframe is omitted AND now_dt is omitted, execute indicator-only checks (backwards compatibility for pure math unit tests)
    if timeframe is None and now_dt is None:
        try:
            r1 = df.iloc[-1]
            r2 = df.iloc[-2]
            for col in REQUIRED_INDICATORS:
                v1 = float(r1[col])
                v2 = float(r2[col])
                if not math.isfinite(v1) or not math.isfinite(v2):
                    return {"valid": False, "fresh": False, "ready": False, "status": "UNREADY", "reason": f"Non-finite indicator value in column '{col}'", "candles": len(df)}
            return {"valid": True, "fresh": True, "ready": True, "status": "READY", "candles": len(df), "completed_df": df}
        except Exception as exc:
            return {"valid": False, "fresh": False, "ready": False, "status": "UNREADY", "reason": str(exc), "candles": len(df)}

    if now_dt is None:
        now_utc = pd.Timestamp.now(tz="UTC")
    else:
        now_utc = normalize_candle_timestamp(now_dt)
        if now_utc is None:
            return {"valid": False, "fresh": False, "ready": False, "status": "INVALID_EVAL_TIME", "reason": "Evaluation timestamp is invalid or unparsable", "candles": len(df)}

    if "Open Time" not in df.columns:
        return {"valid": False, "fresh": False, "ready": False, "status": "INVALID_TIMESTAMPS", "reason": "Missing Open Time column", "candles": len(df)}

    try:
        raw_opens = df["Open Time"]
        open_times = pd.to_datetime(raw_opens, utc=True, errors="coerce")
    except Exception as exc:
        return {"valid": False, "fresh": False, "ready": False, "status": "INVALID_TIMESTAMPS", "reason": f"Failed parsing Open Time: {exc}", "candles": len(df)}

    if open_times.isna().any():
        return {"valid": False, "fresh": False, "ready": False, "status": "INVALID_TIMESTAMPS", "reason": "One or more Open Time values could not be parsed", "candles": len(df)}

    if not open_times.is_monotonic_increasing or open_times.duplicated().any():
        return {"valid": False, "fresh": False, "ready": False, "status": "INVALID_TIMESTAMPS", "reason": "Candle timestamps are out of order or contain duplicates", "candles": len(df)}

    last_open = open_times.iloc[-1]
    if last_open > now_utc:
        return {"valid": False, "fresh": False, "ready": False, "status": "FUTURE_DATED", "reason": f"Latest candle open time ({last_open.isoformat()}) is in the future relative to {now_utc.isoformat()}", "candles": len(df)}

    bounds = get_expected_completed_candle_bounds(timeframe, now_utc, valid_grace)
    if bounds is None:
        return {"valid": False, "fresh": False, "ready": False, "status": "UNSUPPORTED_TIMEFRAME", "reason": f"Unknown timeframe '{timeframe}'", "candles": len(df)}

    # Determine if the last row is an in-progress candle
    is_in_progress = False
    if "Close Time" in df.columns:
        try:
            last_close = normalize_candle_timestamp(df["Close Time"].iloc[-1])
            if last_close is not None and last_close > now_utc:
                is_in_progress = True
        except Exception:
            pass

    if not is_in_progress and last_open == bounds["in_progress_open"]:
        is_in_progress = True

    if is_in_progress:
        completed_df = df.iloc[:-1].copy()
        completed_opens = open_times.iloc[:-1]
    else:
        completed_df = df
        completed_opens = open_times

    if len(completed_df) < min_candles:
        return {"valid": False, "fresh": False, "ready": False, "status": "INSUFFICIENT_HISTORY", "reason": f"Fewer than {min_candles} completed candles: {len(completed_df)}", "candles": len(completed_df)}

    latest_completed_open = completed_opens.iloc[-1]

    # Freshness evaluation against expected boundary
    is_fresh = False
    if latest_completed_open == bounds["expected_open"]:
        is_fresh = True
    elif bounds["in_grace_period"] and bounds.get("grace_accepted_open") and latest_completed_open == bounds["grace_accepted_open"]:
        is_fresh = True

    if not is_fresh:
        return {
            "valid": True,
            "fresh": False,
            "ready": False,
            "status": "STALE",
            "reason": f"STALE: Latest completed candle ({latest_completed_open.isoformat()}) is older than expected ({bounds['expected_open'].isoformat()})",
            "latest_completed_time": latest_completed_open.isoformat(),
            "expected_completed_time": bounds["expected_open"].isoformat(),
            "candles": len(completed_df),
        }

    # Indicators finite check on the completed candles
    try:
        r1 = completed_df.iloc[-1]
        r2 = completed_df.iloc[-2]
        for col in REQUIRED_INDICATORS:
            v1 = float(r1[col])
            v2 = float(r2[col])
            if not math.isfinite(v1) or not math.isfinite(v2):
                return {
                    "valid": True,
                    "fresh": True,
                    "ready": False,
                    "status": "UNREADY",
                    "reason": f"Non-finite indicator value in column '{col}'",
                    "latest_completed_time": latest_completed_open.isoformat(),
                    "expected_completed_time": bounds["expected_open"].isoformat(),
                    "candles": len(completed_df),
                }
    except Exception as exc:
        return {"valid": True, "fresh": True, "ready": False, "status": "UNREADY", "reason": str(exc), "candles": len(completed_df)}

    return {
        "valid": True,
        "fresh": True,
        "ready": True,
        "status": "READY",
        "latest_completed_time": latest_completed_open.isoformat(),
        "expected_completed_time": bounds["expected_open"].isoformat(),
        "candles": len(completed_df),
        "completed_df": completed_df,
    }
