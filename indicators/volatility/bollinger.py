def calculate(df):
    df = df.copy()
    middle = df["Close"].rolling(20, min_periods=20).mean()
    std = df["Close"].rolling(20, min_periods=20).std(ddof=0)
    df["BBM"] = middle
    df["BBL"] = middle - 2.0 * std
    df["BBU"] = middle + 2.0 * std
    return df
