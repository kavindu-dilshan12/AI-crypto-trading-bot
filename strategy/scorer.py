def decide(buy_score, sell_score):

    # Strong BUY
    if buy_score >= 80 and buy_score > sell_score:
        return "BUY"

    # Strong SELL
    if sell_score >= 80 and sell_score > buy_score:
        return "SELL"

    # Otherwise
    return "HOLD"