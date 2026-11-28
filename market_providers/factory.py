from __future__ import annotations

from config.settings import MARKET_PROVIDER
from .binance_provider import BinanceMarketProvider
from .oanda_provider import OandaMarketProvider


def get_market_provider(name: str | None = None):
    provider = (name or MARKET_PROVIDER or "BINANCE").upper()
    if provider == "BINANCE":
        return BinanceMarketProvider()
    if provider == "OANDA":
        return OandaMarketProvider()
    raise ValueError(f"Unsupported BOT_MARKET_PROVIDER: {provider}")
