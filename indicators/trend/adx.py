from indicators.engine import _adx


def calculate(df):
    df = df.copy()
    df["ADX"] = _adx(df["High"], df["Low"], df["Close"], 14)
    return df
