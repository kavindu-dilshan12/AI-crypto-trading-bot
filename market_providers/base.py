from __future__ import annotations

from abc import ABC, abstractmethod
import pandas as pd


class MarketDataProvider(ABC):
    name = "BASE"

    @abstractmethod
    def get_live_price(self, symbol: str) -> float:
        raise NotImplementedError

    @abstractmethod
    def get_candles(self, symbol: str, interval: str, limit: int = 300, closed_only: bool = True) -> pd.DataFrame:
        raise NotImplementedError
