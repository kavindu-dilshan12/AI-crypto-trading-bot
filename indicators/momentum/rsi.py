from indicators.engine import _rsi


def calculate(df):
    df = df.copy()
    df["RSI"] = _rsi(df["Close"], 14)
    return df
