from __future__ import annotations

import time
import pandas as pd

from api.market_data import get_candles
from collector.database import create_database, save_candles, get_database_status, SUPPORTED_TIMEFRAMES
from config.settings import SYMBOL

CANDLE_LIMIT = 100
UPDATE_SECONDS = 60


def download_candles(timeframe, limit=CANDLE_LIMIT, verbose=True):
    try:
        df = get_candles(symbol=SYMBOL, interval=timeframe, limit=limit, closed_only=True)
        if df is None or df.empty:
            if verbose:
                print(f"No Binance data received [{timeframe}]")
            return pd.DataFrame()
        return df
    except Exception as exc:
        if verbose:
            print(f"Download error [{timeframe}]: {exc}")
        return pd.DataFrame()


def update_timeframe(timeframe, verbose=True):
    if verbose:
        print(f"Downloading {SYMBOL} {timeframe} candles...")
    df = download_candles(timeframe=timeframe, verbose=verbose)
    if df.empty:
        return 0
    try:
        saved = save_candles(df, timeframe)
    except Exception as exc:
        if verbose:
            print(f"Database save error [{timeframe}]: {exc}")
        return 0
    if verbose:
        latest = df.iloc[-1]
        print(f"{timeframe} updated | Candles: {saved} | Latest: {latest['Open Time']} | Close: {latest['Close']}")
    return saved


def update_all_timeframes(verbose=True):
    successful = 0
    for timeframe in SUPPORTED_TIMEFRAMES:
        if update_timeframe(timeframe, verbose=verbose) > 0:
            successful += 1
    if verbose:
        try:
            get_database_status()
        except Exception as exc:
            print(f"Database status error: {exc}")
        print(f"Updated timeframes: {successful}/{len(SUPPORTED_TIMEFRAMES)}")
    return successful


def main():
    create_database()
    print(f"Live collector | Symbol {SYMBOL} | Timeframes: {', '.join(SUPPORTED_TIMEFRAMES)}")
    while True:
        try:
            update_all_timeframes(verbose=True)
            time.sleep(UPDATE_SECONDS)
        except KeyboardInterrupt:
            print("\nLive collector stopped.")
            break
        except Exception as exc:
            print(f"Collector error: {exc}; retrying in 10 seconds...")
            time.sleep(10)


if __name__ == "__main__":
    main()
