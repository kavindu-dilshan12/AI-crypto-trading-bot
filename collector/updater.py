from __future__ import annotations

from collector.database import save_candles


def save_dataframe(df, timeframe):
    """Backward-compatible save wrapper using the canonical data/market_data.db."""
    saved = save_candles(df, timeframe)
    print(f"Saved {saved} candles [{timeframe}]")
    return saved
