from indicators.engine import calculate_all

from market_analyzer.trend_score import calculate as trend_score
from market_analyzer.momentum_score import calculate as momentum_score
from market_analyzer.signal_generator import generate


# ==========================================================
# REQUIRED INDICATORS
# ==========================================================

REQUIRED_INDICATORS = [
    "EMA20",
    "EMA50",
    "EMA100",
    "EMA200",
    "SMA20",

    "RSI",

    "MACD",
    "MACD_SIGNAL",
    "MACD_HIST",

    "BBL",
    "BBM",
    "BBU",

    "ATR",
    "ADX",

    "VOLUME_SMA20",
    "VOLUME_RATIO",

    "OBV"
]


# ==========================================================
# EMPTY RESULT
# ==========================================================

def empty_result():
    """
    Return safe default analyzer result.
    """

    return {
        "trend": 0.0,
        "momentum": 0.0,
        "total": 0.0,
        "signal": "HOLD"
    }


# ==========================================================
# CHECK INDICATORS
# ==========================================================

def check_indicators(df):
    """
    Return missing required indicators.
    """

    return [
        column
        for column in REQUIRED_INDICATORS
        if column not in df.columns
    ]


# ==========================================================
# MARKET ANALYZER
# ==========================================================

def analyze(df):
    """
    Analyze one timeframe market data.

    Pipeline:

        Raw OHLCV
             ↓
        Technical Indicators
             ↓
        Trend Score
             ↓
        Momentum Score
             ↓
        Total Score
             ↓
        Market Signal

    Expected input columns:

        Open
        High
        Low
        Close
        Volume

    The analyzer also accepts a DataFrame that already
    contains calculated indicators.
    """

    # ------------------------------------------------------
    # SAFETY CHECK
    # ------------------------------------------------------

    if df is None or df.empty:

        return empty_result()

    # ------------------------------------------------------
    # COPY DATA
    # ------------------------------------------------------

    df = df.copy()

    # ------------------------------------------------------
    # CALCULATE INDICATORS IF NEEDED
    # ------------------------------------------------------

    missing_indicators = check_indicators(df)

    if missing_indicators:

        print(
            "\n🧮 Missing indicators detected:"
        )

        for indicator in missing_indicators:

            print(
                f"   ⚠️ {indicator}"
            )

        print(
            "\n🧮 Calculating indicators..."
        )

        try:

            df = calculate_all(df)

            print(
                "✅ Indicators recalculated"
            )

        except Exception as e:

            print(
                f"❌ Indicator calculation error: {e}"
            )

            return empty_result()

    # ------------------------------------------------------
    # VERIFY INDICATORS AFTER CALCULATION
    # ------------------------------------------------------

    still_missing = check_indicators(df)

    if still_missing:

        print(
            "\n❌ Required indicators still missing:"
        )

        for indicator in still_missing:

            print(
                f"   ❌ {indicator}"
            )

        return empty_result()

    # ------------------------------------------------------
    # VERIFY DATA
    # ------------------------------------------------------

    if df.empty:

        return empty_result()

    # ------------------------------------------------------
    # TREND ANALYSIS
    # ------------------------------------------------------

    try:

        trend = float(
            trend_score(df)
        )

    except Exception as e:

        print(
            f"⚠️ Trend analysis error: {e}"
        )

        trend = 0.0

    # ------------------------------------------------------
    # MOMENTUM ANALYSIS
    # ------------------------------------------------------

    try:

        momentum = float(
            momentum_score(df)
        )

    except Exception as e:

        print(
            f"⚠️ Momentum analysis error: {e}"
        )

        momentum = 0.0

    # ------------------------------------------------------
    # TOTAL SCORE
    # ------------------------------------------------------

    total = trend + momentum

    # ------------------------------------------------------
    # SIGNAL GENERATION
    # ------------------------------------------------------

    try:

        signal = generate(total)

    except Exception as e:

        print(
            f"⚠️ Signal generation error: {e}"
        )

        signal = "HOLD"

    # ------------------------------------------------------
    # RESULT
    # ------------------------------------------------------

    return {
        "trend": round(
            trend,
            2
        ),

        "momentum": round(
            momentum,
            2
        ),

        "total": round(
            total,
            2
        ),

        "signal": signal
    }


# ==========================================================
# TEST
# ==========================================================

if __name__ == "__main__":

    from collector.database import load_candles

    print("=" * 60)
    print("📊 MARKET ANALYZER TEST")
    print("=" * 60)

    # ------------------------------------------------------
    # PRIMARY TIMEFRAME
    # ------------------------------------------------------

    timeframe = "1h"

    print(
        f"\n📥 Loading {timeframe} data..."
    )

    # EMA200 needs enough historical candles.
    # Use 300 candles for the analyzer test.
    df = load_candles(
        timeframe,
        limit=300
    )

    if df is None or df.empty:

        print(
            "❌ No market data available."
        )

        raise SystemExit(1)

    print(
        f"✅ Loaded {len(df)} candles"
    )

    # ------------------------------------------------------
    # CALCULATE INDICATORS
    # ------------------------------------------------------

    print(
        "\n🧮 Calculating indicators..."
    )

    try:

        df = calculate_all(df)

        print(
            "✅ Indicators ready"
        )

    except Exception as e:

        print(
            f"❌ Indicator calculation failed: {e}"
        )

        raise SystemExit(1)

    # ------------------------------------------------------
    # INDICATOR AVAILABILITY
    # ------------------------------------------------------

    print(
        "\n🔎 Indicator availability:"
    )

    for indicator in [
        "EMA20",
        "EMA50",
        "EMA100",
        "EMA200",
        "SMA20",
        "RSI",
        "MACD",
        "MACD_SIGNAL",
        "MACD_HIST",
        "BBL",
        "BBM",
        "BBU",
        "ATR",
        "ADX",
        "VOLUME_SMA20",
        "VOLUME_RATIO",
        "OBV"
    ]:

        if indicator in df.columns:

            print(
                f"   ✅ {indicator}"
            )

        else:

            print(
                f"   ❌ {indicator}"
            )

    # ------------------------------------------------------
    # RUN ANALYSIS
    # ------------------------------------------------------

    print(
        "\n🧠 Running market analysis..."
    )

    result = analyze(df)

    # ------------------------------------------------------
    # DISPLAY RESULT
    # ------------------------------------------------------

    print(
        "\n" + "-" * 60
    )

    print(
        f"Timeframe : {timeframe}"
    )

    print(
        f"Close     : {df.iloc[-1]['Close']}"
    )

    print(
        f"Trend     : {result['trend']}"
    )

    print(
        f"Momentum  : {result['momentum']}"
    )

    print(
        f"Total     : {result['total']}"
    )

    print(
        f"Signal    : {result['signal']}"
    )

    print(
        "-" * 60
    )

    print(
        "\n✅ MARKET ANALYZER TEST COMPLETE"
    )

    print(
        "=" * 60
    )