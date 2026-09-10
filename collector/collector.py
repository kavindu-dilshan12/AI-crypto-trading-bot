from __future__ import annotations

from collector.database import create_database
from collector.downloader import download
from collector.updater import save_dataframe


def run(symbol="BTCUSDT", timeframe="1h", limit=1000):
    create_database()
    df = download(symbol=symbol, interval=timeframe, limit=limit)
    save_dataframe(df, timeframe)
    print("Collector finished")
    return df


if __name__ == "__main__":
    run()
