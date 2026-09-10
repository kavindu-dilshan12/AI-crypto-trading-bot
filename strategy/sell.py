def check(df):

    last = df.iloc[-1]

    score = 0

    # 1. Trend
    if last["EMA20"] < last["EMA50"]:
        score += 20

    # 2. RSI
    if last["RSI"] < 45:
        score += 20

    # 3. MACD
    if last["MACD"] < 0:
        score += 20

    # 4. ADX
    if last["ADX"] > 25:
        score += 20

    # 5. Bollinger middle band
    if last["Close"] < last["BBM"]:
        score += 20

    return score