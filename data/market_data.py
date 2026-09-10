from __future__ import annotations

from api.market_data import get_candles


def get_historical_data(symbol="BTCUSDT", interval="1h", limit=500):
    """Backward-compatible wrapper for recent CLOSED Binance candles."""
    return get_candles(symbol=symbol, interval=interval, limit=limit, closed_only=True)


def save_to_csv(df, filename):
    df.to_csv(filename, index=False)
    print(f"Saved: {filename}")
