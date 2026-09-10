# ==========================================================
# MARKET TREND SCORE
# ==========================================================


def calculate(df):
    """
    Calculate market trend score.

    Score range:

        +100 = Strong bullish trend
        0    = Neutral trend
        -100 = Strong bearish trend

    Uses:

        EMA20
        EMA50
        EMA100
        EMA200
        SMA20
        Close
    """

    if df is None or df.empty:

        return 0.0

    last = df.iloc[-1]

    score = 0.0

    # ======================================================
    # HELPER
    # ======================================================

    def valid(value):

        if value is None:
            return False

        try:

            return value == value

        except Exception:

            return False

    # ======================================================
    # GET VALUES
    # ======================================================

    close = last.get(
        "Close"
    )

    ema20 = last.get(
        "EMA20"
    )

    ema50 = last.get(
        "EMA50"
    )

    ema100 = last.get(
        "EMA100"
    )

    ema200 = last.get(
        "EMA200"
    )

    sma20 = last.get(
        "SMA20"
    )

    # ======================================================
    # EMA20 VS EMA50
    # ======================================================

    if (
        valid(ema20)
        and valid(ema50)
    ):

        if ema20 > ema50:

            score += 20

        elif ema20 < ema50:

            score -= 20

    # ======================================================
    # EMA50 VS EMA100
    # ======================================================

    if (
        valid(ema50)
        and valid(ema100)
    ):

        if ema50 > ema100:

            score += 20

        elif ema50 < ema100:

            score -= 20

    # ======================================================
    # EMA100 VS EMA200
    # ======================================================

    if (
        valid(ema100)
        and valid(ema200)
    ):

        if ema100 > ema200:

            score += 20

        elif ema100 < ema200:

            score -= 20

    # ======================================================
    # PRICE VS EMA20
    # ======================================================

    if (
        valid(close)
        and valid(ema20)
    ):

        if close > ema20:

            score += 20

        elif close < ema20:

            score -= 20

    # ======================================================
    # PRICE VS SMA20
    # ======================================================

    if (
        valid(close)
        and valid(sma20)
    ):

        if close > sma20:

            score += 20

        elif close < sma20:

            score -= 20

    # ======================================================
    # LIMIT SCORE
    # ======================================================

    score = max(
        -100.0,
        min(100.0, score)
    )

    return round(
        score,
        2
    )


# ==========================================================
# TEST
# ==========================================================

if __name__ == "__main__":

    from collector.database import load_candles
    from indicators.engine import calculate_all

    print("=" * 60)
    print("📊 TREND SCORE TEST")
    print("=" * 60)

    # ======================================================
    # LOAD DATA
    # ======================================================

    print(
        "\n📥 Loading 1h data..."
    )

    df = load_candles(
        timeframe="1h",
        limit=300
    )

    if df is None or df.empty:

        print(
            "❌ No data available."
        )

        raise SystemExit(1)

    print(
        f"✅ Loaded {len(df)} candles"
    )

    # ======================================================
    # CALCULATE INDICATORS
    # ======================================================

    print(
        "\n🧮 Calculating indicators..."
    )

    df = calculate_all(
        df
    )

    print(
        "✅ Indicators ready"
    )

    # ======================================================
    # INDICATOR AVAILABILITY
    # ======================================================

    print(
        "\n🔎 Indicator availability:"
    )

    required_indicators = [
        "EMA20",
        "EMA50",
        "EMA100",
        "EMA200",
        "SMA20"
    ]

    for column in required_indicators:

        if column not in df.columns:

            print(
                f"   ❌ {column} missing"
            )

            continue

        value = df.iloc[-1].get(
            column
        )

        if value == value:

            print(
                f"   ✅ {column}"
            )

        else:

            print(
                f"   ⚠️ {column} = NaN"
            )

    # ======================================================
    # CALCULATE TREND
    # ======================================================

    score = calculate(
        df
    )

    last = df.iloc[-1]

    print(
        "\n" + "-" * 60
    )

    # ======================================================
    # VALUES
    # ======================================================

    print(
        f"Close        : "
        f"{last.get('Close')}"
    )

    print(
        f"EMA20        : "
        f"{last.get('EMA20')}"
    )

    print(
        f"EMA50        : "
        f"{last.get('EMA50')}"
    )

    print(
        f"EMA100       : "
        f"{last.get('EMA100')}"
    )

    print(
        f"EMA200       : "
        f"{last.get('EMA200')}"
    )

    print(
        f"SMA20        : "
        f"{last.get('SMA20')}"
    )

    print(
        f"Trend Score  : "
        f"{score}"
    )

    # ======================================================
    # TREND SIGNAL
    # ======================================================

    if score >= 60:

        signal = (
            "STRONG BULLISH TREND"
        )

    elif score > 0:

        signal = (
            "BULLISH TREND"
        )

    elif score <= -60:

        signal = (
            "STRONG BEARISH TREND"
        )

    elif score < 0:

        signal = (
            "BEARISH TREND"
        )

    else:

        signal = (
            "NEUTRAL TREND"
        )

    print(
        f"Trend Signal : "
        f"{signal}"
    )

    print(
        "-" * 60
    )

    # ======================================================
    # COMPLETE
    # ======================================================

    print(
        "\n✅ TREND SCORE TEST COMPLETE"
    )

    print(
        "=" * 60
    )