def calculate(df):
    df = df.copy()
    close = df["Close"]
    for length in (20, 50, 100, 200):
        df[f"EMA{length}"] = close.ewm(span=length, adjust=False, min_periods=length).mean()
    return df
