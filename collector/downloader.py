from __future__ import annotations

from api.market_data import get_candles


def download(symbol="BTCUSDT", interval="1h", limit=1000):
    df = get_candles(symbol=symbol, interval=interval, limit=limit, closed_only=True)
    print(f"Downloaded {len(df)} closed candles [{interval}]")
    return df
