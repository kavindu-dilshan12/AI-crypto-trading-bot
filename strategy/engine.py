import pandas as pd


# ==========================================================
# STRATEGY CONFIGURATION
# ==========================================================

TIMEFRAME_WEIGHTS = {
    "1M": 2.0,
    "1w": 2.5,
    "1d": 3.0,
    "4h": 3.5,
    "2h": 3.5,
    "1h": 5.0,   # primary trading timeframe
    "30m": 3.0,
    "15m": 2.5,
    "5m": 2.0,
    "1m": 0.5,   # confirmation only
}

TIMEFRAMES = [
    "1M", "1w", "1d", "4h", "2h",
    "1h", "30m", "15m", "5m", "1m",
]

PRIMARY_TIMEFRAME = "1h"
TIMEFRAME_SIGNAL_THRESHOLD = 25.0

# Final direction is deliberately conservative. A trade direction must
# agree with the 1h primary timeframe; daily/weekly scores are not allowed
# to override a clearly opposite 1h structure by themselves.
MIN_DIRECTIONAL_CONFIRMATIONS = 2
MAX_OPPOSITE_CONFIRMATIONS = 2


def value(row, column, default=None):
    if row is None:
        return default
    try:
        if column not in row.index:
            return default
        result = row[column]
        if pd.isna(result):
            return default
        return float(result)
    except Exception:
        return default


def has_valid_data(data, timeframe):
    df = data.get(timeframe)
    return df is not None and not df.empty


def analyze_timeframe(df, timeframe):
    """Analyze one completed-candle timeframe."""

    if df is None or df.empty:
        return {
            "timeframe": timeframe,
            "buy": 0.0,
            "sell": 0.0,
            "buy_score": 0.0,
            "sell_score": 0.0,
            "signal": "HOLD",
            "confidence": 0.0,
            "buy_reasons": [],
            "sell_reasons": [],
        }

    row = df.iloc[-1]
    previous = df.iloc[-2] if len(df) >= 2 else None
    weight = TIMEFRAME_WEIGHTS.get(timeframe, 1.0)

    buy_score = 0.0
    sell_score = 0.0
    buy_reasons = []
    sell_reasons = []

    close = value(row, "Close")
    ema20 = value(row, "EMA20")
    ema50 = value(row, "EMA50")
    rsi = value(row, "RSI")
    macd = value(row, "MACD")
    macd_signal = value(row, "MACD_SIGNAL")
    macd_hist = value(row, "MACD_HIST")
    bbm = value(row, "BBM")
    adx = value(row, "ADX")

    prev_close = value(previous, "Close") if previous is not None else None
    prev_ema20 = value(previous, "EMA20") if previous is not None else None
    prev_macd_hist = value(previous, "MACD_HIST") if previous is not None else None

    # ------------------------------------------------------
    # Trend structure: EMA relationship + price location
    # ------------------------------------------------------
    if ema20 is not None and ema50 is not None:
        if ema20 > ema50:
            buy_score += 10 * weight
            buy_reasons.append("EMA20 above EMA50")
        elif ema20 < ema50:
            sell_score += 10 * weight
            sell_reasons.append("EMA20 below EMA50")

    if close is not None and ema20 is not None:
        if close > ema20:
            buy_score += 5 * weight
            buy_reasons.append("Price above EMA20")
        elif close < ema20:
            sell_score += 5 * weight
            sell_reasons.append("Price below EMA20")

    # EMA slope helps avoid treating an old crossover as a current signal.
    if ema20 is not None and prev_ema20 is not None:
        if ema20 > prev_ema20:
            buy_score += 4 * weight
            buy_reasons.append("EMA20 rising")
        elif ema20 < prev_ema20:
            sell_score += 4 * weight
            sell_reasons.append("EMA20 falling")

    # ------------------------------------------------------
    # MACD momentum
    # ------------------------------------------------------
    if macd is not None and macd_signal is not None:
        if macd > macd_signal:
            buy_score += 9 * weight
            buy_reasons.append("MACD bullish")
        elif macd < macd_signal:
            sell_score += 9 * weight
            sell_reasons.append("MACD bearish")

    if macd_hist is not None:
        if macd_hist > 0:
            buy_score += 4 * weight
            buy_reasons.append("MACD histogram positive")
        elif macd_hist < 0:
            sell_score += 4 * weight
            sell_reasons.append("MACD histogram negative")

        if prev_macd_hist is not None:
            if macd_hist > prev_macd_hist:
                buy_score += 2 * weight
                buy_reasons.append("MACD momentum improving")
            elif macd_hist < prev_macd_hist:
                sell_score += 2 * weight
                sell_reasons.append("MACD momentum weakening")

    # ------------------------------------------------------
    # RSI. Neutral zone intentionally produces no direction.
    # ------------------------------------------------------
    if rsi is not None:
        if rsi >= 55:
            buy_score += 7 * weight
            buy_reasons.append("RSI bullish")
        elif rsi <= 45:
            sell_score += 7 * weight
            sell_reasons.append("RSI bearish")

    # ------------------------------------------------------
    # Bollinger midline
    # ------------------------------------------------------
    if close is not None and bbm is not None:
        if close > bbm:
            buy_score += 4 * weight
            buy_reasons.append("Price above Bollinger middle")
        elif close < bbm:
            sell_score += 4 * weight
            sell_reasons.append("Price below Bollinger middle")

    # ------------------------------------------------------
    # Simple candle direction, low weight
    # ------------------------------------------------------
    if close is not None and prev_close is not None:
        if close > prev_close:
            buy_score += 2 * weight
            buy_reasons.append("Latest close rising")
        elif close < prev_close:
            sell_score += 2 * weight
            sell_reasons.append("Latest close falling")

    # ------------------------------------------------------
    # ADX only reinforces an already dominant side.
    # ------------------------------------------------------
    if adx is not None and adx >= 25:
        if buy_score > sell_score:
            buy_score += 4 * weight
            buy_reasons.append("ADX confirms bullish trend")
        elif sell_score > buy_score:
            sell_score += 4 * weight
            sell_reasons.append("ADX confirms bearish trend")

    total = buy_score + sell_score

    if total <= 0:
        signal = "HOLD"
        confidence = 0.0
    else:
        edge = abs(buy_score - sell_score) / total * 100.0
        confidence = edge
        if edge < TIMEFRAME_SIGNAL_THRESHOLD:
            signal = "HOLD"
        elif buy_score > sell_score:
            signal = "BUY"
        elif sell_score > buy_score:
            signal = "SELL"
        else:
            signal = "HOLD"

    return {
        "timeframe": timeframe,
        "buy": round(buy_score, 2),
        "sell": round(sell_score, 2),
        "buy_score": round(buy_score, 2),
        "sell_score": round(sell_score, 2),
        "signal": signal,
        "confidence": round(confidence, 2),
        "buy_reasons": buy_reasons,
        "sell_reasons": sell_reasons,
    }


def _count_direction(results, timeframes, direction):
    return sum(
        1
        for tf in timeframes
        if results.get(tf, {}).get("signal") == direction
    )


def analyze(data):
    """
    Conservative multi-timeframe strategy.

    Important safety rule:
    - 1h is the primary direction gate.
    - Lower/medium timeframes confirm entry direction.
    - Daily/weekly/monthly context can veto strong conflict, but it cannot
      independently force a BUY against a SELL 1h (or vice versa).
    - 1m is confirmation only and never creates a trade.
    """

    results = {
        timeframe: analyze_timeframe(data.get(timeframe), timeframe)
        for timeframe in TIMEFRAMES
    }

    total_buy = sum(result["buy"] for result in results.values())
    total_sell = sum(result["sell"] for result in results.values())
    total_score = total_buy + total_sell

    primary = results.get(PRIMARY_TIMEFRAME, {})
    primary_signal = primary.get("signal", "HOLD")
    primary_confidence = float(primary.get("confidence", 0.0))

    entry_timeframes = ["5m", "15m", "30m", "1h", "2h", "4h"]
    higher_timeframes = ["1d", "1w", "1M"]

    buy_confirmations = _count_direction(results, TIMEFRAMES, "BUY")
    sell_confirmations = _count_direction(results, TIMEFRAMES, "SELL")

    medium_buy = _count_direction(results, entry_timeframes, "BUY")
    medium_sell = _count_direction(results, entry_timeframes, "SELL")
    higher_buy = _count_direction(results, higher_timeframes, "BUY")
    higher_sell = _count_direction(results, higher_timeframes, "SELL")

    one_minute_signal = results.get("1m", {}).get("signal", "HOLD")

    final_signal = "HOLD"
    reason = "Primary 1h direction is not confirmed."

    # Primary timeframe is mandatory. This removes the previous behaviour
    # where large 1d/1w scores could push the bot opposite to the current 1h.
    if primary_signal == "BUY":
        same = medium_buy
        opposite = medium_sell

        if higher_sell >= 3:
            reason = "BUY blocked by strong higher-timeframe SELL conflict."
        elif same >= MIN_DIRECTIONAL_CONFIRMATIONS and opposite <= MAX_OPPOSITE_CONFIRMATIONS:
            if one_minute_signal == "SELL" and same < 4:
                reason = "BUY waiting: 1m opposes weak medium confirmation."
            else:
                final_signal = "BUY"
                reason = "1h BUY confirmed by current-market timeframes."
        else:
            reason = "1h BUY lacks enough lower/medium confirmation."

    elif primary_signal == "SELL":
        same = medium_sell
        opposite = medium_buy

        if higher_buy >= 3:
            reason = "SELL blocked by strong higher-timeframe BUY conflict."
        elif same >= MIN_DIRECTIONAL_CONFIRMATIONS and opposite <= MAX_OPPOSITE_CONFIRMATIONS:
            if one_minute_signal == "BUY" and same < 4:
                reason = "SELL waiting: 1m opposes weak medium confirmation."
            else:
                final_signal = "SELL"
                reason = "1h SELL confirmed by current-market timeframes."
        else:
            reason = "1h SELL lacks enough lower/medium confirmation."

    # Directional confidence is not allowed to jump to 100 simply because
    # one timeframe has 100% confidence. It combines primary strength,
    # confirmation agreement and total score share.
    if final_signal in ("BUY", "SELL"):
        direction = final_signal
        direction_score = total_buy if direction == "BUY" else total_sell
        score_share = (direction_score / total_score * 100.0) if total_score > 0 else 0.0

        non_hold = buy_confirmations + sell_confirmations
        same_confirmations = buy_confirmations if direction == "BUY" else sell_confirmations
        confirmation_share = (
            same_confirmations / non_hold * 100.0
            if non_hold > 0
            else 0.0
        )

        confidence = (
            primary_confidence * 0.50
            + confirmation_share * 0.30
            + score_share * 0.20
        )
    else:
        # HOLD confidence is only informational.
        if total_score > 0:
            confidence = abs(total_buy - total_sell) / total_score * 100.0
        else:
            confidence = 0.0
        confidence = min(confidence, 30.0)

    return {
        "signal": final_signal,
        "buy_score": round(total_buy, 2),
        "sell_score": round(total_sell, 2),
        "confidence": round(confidence, 2),
        "buy_confirmations": buy_confirmations,
        "sell_confirmations": sell_confirmations,
        "market_buy_confirmations": buy_confirmations,
        "market_sell_confirmations": sell_confirmations,
        "higher_buy_confirmations": higher_buy,
        "higher_sell_confirmations": higher_sell,
        "medium_buy_confirmations": medium_buy,
        "medium_sell_confirmations": medium_sell,
        "primary_timeframe": PRIMARY_TIMEFRAME,
        "primary_signal": primary_signal,
        "primary_confidence": round(primary_confidence, 2),
        "one_minute_signal": one_minute_signal,
        "reason": reason,
        "timeframes": results,
    }


def calculate_strategy(data):
    return analyze(data)


def strategy_analyze(data):
    return analyze(data)


def print_report(result):
    print()
    print("=" * 60)
    print("🧠 MULTI-TIMEFRAME STRATEGY")
    print("=" * 60)

    for timeframe in TIMEFRAMES:
        tf = result.get("timeframes", {}).get(timeframe)
        if not tf:
            continue
        print(
            f"{timeframe:>3} : {tf['signal']:<4} | "
            f"BUY {tf['buy']:>7.2f} | "
            f"SELL {tf['sell']:>7.2f} | "
            f"Confidence {tf['confidence']:>6.2f}%"
        )

    print("-" * 60)
    print(f"BUY Score  : {result.get('buy_score', 0):.2f}")
    print(f"SELL Score : {result.get('sell_score', 0):.2f}")
    print(f"Confidence : {result.get('confidence', 0):.2f}%")
    print(f"FINAL      : {result.get('signal', 'HOLD')}")
    print(f"Reason     : {result.get('reason', 'N/A')}")
    print("=" * 60)


if __name__ == "__main__":
    from collector.database import load_all_timeframes
    from indicators.engine import calculate_all_timeframes

    print("=" * 60)
    print("🧠 MULTI-TIMEFRAME STRATEGY TEST")
    print("=" * 60)

    data = load_all_timeframes(limit=300)
    data = calculate_all_timeframes(data)
    result = analyze(data)
    print_report(result)
