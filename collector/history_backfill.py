from __future__ import annotations

import argparse

from api.market_data import get_historical_candles
from collector.database import save_candles
from config.settings import SYMBOL

# Different lookbacks give execution timeframes enough test history while also
# warming up weekly/monthly indicators without downloading millions of 1m bars.
DEFAULT_LOOKBACKS = {
    "1m": "30 days ago UTC",
    "5m": "365 days ago UTC",
    "15m": "365 days ago UTC",
    "30m": "365 days ago UTC",
    "1h": "730 days ago UTC",
    "2h": "730 days ago UTC",
    "4h": "1095 days ago UTC",
    "1d": "1500 days ago UTC",
    "1w": "8 years ago UTC",
    "1M": "10 years ago UTC",
}


def backfill(timeframes=None) -> dict[str, int]:
    selected = timeframes or list(DEFAULT_LOOKBACKS)
    results = {}
    for tf in selected:
        if tf not in DEFAULT_LOOKBACKS:
            raise ValueError(f"Unsupported backfill timeframe: {tf}")
        start = DEFAULT_LOOKBACKS[tf]
        print(f"Backfilling {SYMBOL} {tf} from {start}...")
        df = get_historical_candles(SYMBOL, tf, start_str=start)
        saved = save_candles(df, tf)
        results[tf] = saved
        print(f"  saved {saved} closed candles")
    return results


def main():
    parser = argparse.ArgumentParser(description="One-time Binance historical candle backfill")
    parser.add_argument(
        "--timeframes",
        nargs="*",
        help="Optional subset, e.g. --timeframes 5m 15m 1h 4h 1d 1w 1M",
    )
    args = parser.parse_args()
    backfill(args.timeframes)


if __name__ == "__main__":
    main()
