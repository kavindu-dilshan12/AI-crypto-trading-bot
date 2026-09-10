# ==========================================================
# MARKET MOMENTUM SCORE
# ==========================================================

def calculate(df):
    """
    Calculate momentum score.

    Score range:
        +100 = Strong bullish momentum
        0    = Neutral
        -100 = Strong bearish momentum

    Uses:
        - RSI
        - MACD
        - MACD Signal
        - MACD Histogram
    """

    if df is None or df.empty:
        return 0.0

    last = df.iloc[-1]

    score = 0.0

    # ======================================================
    # READ VALUES SAFELY
    # ======================================================

    rsi = last.get("RSI")
    macd = last.get("MACD")
    macd_signal = last.get("MACD_SIGNAL")
    macd_hist = last.get("MACD_HIST")

    # ======================================================
    # RSI MOMENTUM
    # ======================================================

    if rsi is not None:

        # Strong bullish momentum
        if 55 <= rsi < 70:

            score += 30

        # Mild bullish momentum
        elif 50 <= rsi < 55:

            score += 15

        # Strong overbought
        elif rsi >= 70:

            score += 10

        # Strong bearish momentum
        elif 30 < rsi <= 45:

            score -= 15

        # Very bearish momentum
        elif rsi <= 30:

            score -= 30

        # 45 - 50 = neutral
        else:

            score += 0

    # ======================================================
    # MACD vs SIGNAL
    # ======================================================

    if (
        macd is not None
        and macd_signal is not None
    ):

        # Bullish MACD crossover / momentum
        if macd > macd_signal:

            score += 30

        # Bearish MACD crossover / momentum
        elif macd < macd_signal:

            score -= 30

    # ======================================================
    # MACD ZERO LINE
    # ======================================================

    if macd is not None:

        # MACD above zero = bullish environment
        if macd > 0:

            score += 20

        # MACD below zero = bearish environment
        elif macd < 0:

            score -= 20

    # ======================================================
    # MACD HISTOGRAM
    # ======================================================

    if macd_hist is not None:

        # Positive histogram
        if macd_hist > 0:

            score += 20

        # Negative histogram
        elif macd_hist < 0:

            score -= 20

    # ======================================================
    # LIMIT SCORE
    # ======================================================

    score = max(
        -100.0,
        min(100.0, score)
    )

    return round(score, 2)


# ==========================================================
# TEST
# ==========================================================

if __name__ == "__main__":

    from collector.database import load_candles
    from indicators.engine import calculate_all

    print("=" * 60)
    print("📈 MOMENTUM SCORE TEST")
    print("=" * 60)

    print("\n📥 Loading 1h data...")

    df = load_candles(
        timeframe="1h",
        limit=100
    )

    if df is None or df.empty:

        print("❌ No data available.")

        raise SystemExit(1)

    print(
        f"✅ Loaded {len(df)} candles"
    )

    print("\n🧮 Calculating indicators...")

    df = calculate_all(df)

    print("✅ Indicators ready")

    score = calculate(df)

    last = df.iloc[-1]

    print("\n" + "-" * 60)

    print(
        f"RSI          : "
        f"{last.get('RSI')}"
    )

    print(
        f"MACD         : "
        f"{last.get('MACD')}"
    )

    print(
        f"MACD Signal  : "
        f"{last.get('MACD_SIGNAL')}"
    )

    print(
        f"MACD Hist    : "
        f"{last.get('MACD_HIST')}"
    )

    print(
        f"Momentum     : "
        f"{score}"
    )

    if score >= 60:

        signal = "STRONG BULLISH MOMENTUM"

    elif score > 0:

        signal = "BULLISH MOMENTUM"

    elif score <= -60:

        signal = "STRONG BEARISH MOMENTUM"

    elif score < 0:

        signal = "BEARISH MOMENTUM"

    else:

        signal = "NEUTRAL MOMENTUM"

    print(
        f"Signal       : "
        f"{signal}"
    )

    print("-" * 60)

    print(
        "\n✅ MOMENTUM SCORE TEST COMPLETE"
    )

    print("=" * 60)