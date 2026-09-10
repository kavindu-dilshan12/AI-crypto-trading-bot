from __future__ import annotations

import os

from binance.client import Client
from dotenv import load_dotenv

load_dotenv()

BINANCE_API_KEY = os.getenv("BINANCE_API_KEY")
BINANCE_SECRET_KEY = os.getenv("BINANCE_SECRET_KEY")

# Public market data never requires credentials. This lets paper mode run with
# no .env file at all.
market_client = Client()

# Testnet trading remains optional and is not used by main.py paper mode.
trade_client = None
if BINANCE_API_KEY and BINANCE_SECRET_KEY:
    trade_client = Client(
        api_key=BINANCE_API_KEY,
        api_secret=BINANCE_SECRET_KEY,
        testnet=True,
    )


def get_trade_client() -> Client:
    """Return the Binance TESTNET client or raise a clear configuration error."""
    if trade_client is None:
        raise RuntimeError(
            "Binance TESTNET credentials are not configured. Paper mode does not need them. "
            "Set BINANCE_API_KEY and BINANCE_SECRET_KEY only if you intentionally use TESTNET execution modules."
        )
    return trade_client
