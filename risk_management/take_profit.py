def calculate(entry_price, risk_reward=2, risk_percent=2, signal="BUY"):
    """
    Calculate Take Profit Price for BUY (Long) or SELL (Short).

    BUY:  take_profit = entry_price + (risk * risk_reward)  (TP > Entry)
    SELL: take_profit = entry_price - (risk * risk_reward)  (TP < Entry)
    """
    risk = entry_price * (risk_percent / 100)
    side = str(signal or "BUY").strip().upper()
    if side == "SELL":
        take_profit = entry_price - (risk * risk_reward)
    else:
        take_profit = entry_price + (risk * risk_reward)

    return round(take_profit, 2)