from __future__ import annotations

from api.market_data import get_candles, get_live_price
from .base import MarketDataProvider


class BinanceMarketProvider(MarketDataProvider):
    name = "BINANCE"

    def get_live_price(self, symbol: str) -> float:
        return get_live_price(symbol)

    def get_candles(self, symbol: str, interval: str, limit: int = 300, closed_only: bool = True):
        return get_candles(symbol=symbol, interval=interval, limit=limit, closed_only=closed_only)
