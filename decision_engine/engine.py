def _normalize_market_signal(signal):
    signal = str(signal or "HOLD").upper().strip()
    if signal in ("BUY", "STRONG BUY"):
        return "BUY"
    if signal in ("SELL", "STRONG SELL"):
        return "SELL"
    return "HOLD"


def make_decision(market_result, strategy_result):
    """Combine independent market and strategy confirmation conservatively."""

    market_signal = market_result.get("signal", "HOLD")
    market_direction = _normalize_market_signal(market_signal)
    strategy_signal = str(
        strategy_result.get("signal", "HOLD")
    ).upper().strip()

    market_score = float(market_result.get("total", 0.0) or 0.0)
    buy_score = float(strategy_result.get("buy_score", 0.0) or 0.0)
    sell_score = float(strategy_result.get("sell_score", 0.0) or 0.0)
    strategy_confidence = float(strategy_result.get("confidence", 0.0) or 0.0)

    # main.py market score normally ranges around -150..+150.
    market_confidence = min(abs(market_score) / 150.0 * 100.0, 100.0)

    final_signal = "HOLD"
    reason = "No sufficient confirmation."

    if market_direction == "BUY" and strategy_signal == "BUY":
        final_signal = "BUY"
        reason = "Market and Strategy agree on BUY."
    elif market_direction == "SELL" and strategy_signal == "SELL":
        final_signal = "SELL"
        reason = "Market and Strategy agree on SELL."
    elif market_direction == "BUY" and strategy_signal == "SELL":
        reason = "Market BUY and Strategy SELL conflict."
    elif market_direction == "SELL" and strategy_signal == "BUY":
        reason = "Market SELL and Strategy BUY conflict."
    elif market_direction == "BUY" and strategy_signal == "HOLD":
        reason = "Market is bullish but Strategy confirmation is insufficient."
    elif market_direction == "SELL" and strategy_signal == "HOLD":
        reason = "Market is bearish but Strategy confirmation is insufficient."
    elif market_direction == "HOLD" and strategy_signal in ("BUY", "SELL"):
        reason = "Strategy has direction but primary market confirmation is HOLD."

    if final_signal in ("BUY", "SELL"):
        # Agreement helps, but does not turn a weak strategy into fake 100% confidence.
        confidence = (
            strategy_confidence * 0.75
            + market_confidence * 0.25
        )
    else:
        confidence = min(strategy_confidence * 0.5, 30.0)

    return {
        "signal": final_signal,
        "confidence": round(confidence, 2),
        "reason": reason,
        "market_signal": market_signal,
        "strategy_signal": strategy_signal,
        "market_score": market_score,
        "market_confidence": round(market_confidence, 2),
        "buy_score": buy_score,
        "sell_score": sell_score,
    }
