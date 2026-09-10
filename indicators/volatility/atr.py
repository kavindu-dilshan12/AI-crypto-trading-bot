from indicators.engine import _atr


def calculate(df):
    df = df.copy()
    df["ATR"] = _atr(df["High"], df["Low"], df["Close"], 14)
    return df
