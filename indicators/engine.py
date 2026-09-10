from __future__ import annotations

import pandas as pd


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
