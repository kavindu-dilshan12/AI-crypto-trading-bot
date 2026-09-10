def calculate(entry_price, risk_reward=2, risk_percent=2):
    """
    Calculate Take Profit Price
    """

    risk = entry_price * (risk_percent / 100)

    take_profit = entry_price + (risk * risk_reward)

    return round(take_profit, 2)