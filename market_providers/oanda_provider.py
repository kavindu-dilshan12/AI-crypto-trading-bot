from __future__ import annotations

from datetime import timezone
import requests
import pandas as pd

from config.settings import OANDA_ACCOUNT_ID, OANDA_API_TOKEN, OANDA_ENVIRONMENT
from .base import MarketDataProvider


_GRANULARITY = {
    "1m": "M1", "5m": "M5", "15m": "M15", "30m": "M30",
    "1h": "H1", "2h": "H2", "4h": "H4", "1d": "D", "1w": "W",
}


class OandaMarketProvider(MarketDataProvider):
    """OANDA v20 adapter prepared for the later Forex/Gold phase.

    It is intentionally not the default provider for the BTC build. Set
    BOT_MARKET_PROVIDER=OANDA and provide OANDA_API_TOKEN/OANDA_ACCOUNT_ID only
    after the strategy/data pipeline has been validated for the target instrument.
    """

    name = "OANDA"

    def __init__(self, token: str | None = None, account_id: str | None = None, environment: str | None = None):
        self.token = token or OANDA_API_TOKEN
        self.account_id = account_id or OANDA_ACCOUNT_ID
        self.environment = (environment or OANDA_ENVIRONMENT or "practice").lower()
        self.base_url = "https://api-fxpractice.oanda.com" if self.environment == "practice" else "https://api-fxtrade.oanda.com"

    def _headers(self):
        if not self.token:
            raise RuntimeError("OANDA_API_TOKEN is required for OANDA market data.")
        return {"Authorization": f"Bearer {self.token}", "Accept-Datetime-Format": "RFC3339"}

    def get_live_price(self, symbol: str) -> float:
        if not self.account_id:
            raise RuntimeError("OANDA_ACCOUNT_ID is required for OANDA pricing.")
        r = requests.get(
            f"{self.base_url}/v3/accounts/{self.account_id}/pricing",
            headers=self._headers(), params={"instruments": symbol}, timeout=10,
        )
        r.raise_for_status()
        prices = r.json().get("prices") or []
        if not prices:
            raise RuntimeError(f"No OANDA price returned for {symbol}.")
        p = prices[0]
        bids = p.get("bids") or []
        asks = p.get("asks") or []
        if bids and asks:
            return (float(bids[0]["price"]) + float(asks[0]["price"])) / 2.0
        return float(p.get("closeoutBid") or p.get("closeoutAsk"))

    def get_candles(self, symbol: str, interval: str, limit: int = 300, closed_only: bool = True) -> pd.DataFrame:
        granularity = _GRANULARITY.get(interval)
        if granularity is None:
            raise ValueError(f"Unsupported OANDA timeframe for this build: {interval}")
        r = requests.get(
            f"{self.base_url}/v3/instruments/{symbol}/candles",
            headers=self._headers(),
            params={"granularity": granularity, "count": min(int(limit) + (1 if closed_only else 0), 5000), "price": "M"},
            timeout=10,
        )
        r.raise_for_status()
        rows = []
        for c in r.json().get("candles") or []:
            if closed_only and not bool(c.get("complete", False)):
                continue
            mid = c.get("mid") or {}
            rows.append({
                "Open Time": pd.to_datetime(c.get("time"), utc=True),
                "Open": float(mid.get("o")), "High": float(mid.get("h")),
                "Low": float(mid.get("l")), "Close": float(mid.get("c")),
                "Volume": float(c.get("volume", 0.0)),
            })
        return pd.DataFrame(rows).tail(int(limit)).reset_index(drop=True)
