def calculate(entry_price, stop_loss, take_profit):
    """
    Calculate Risk Reward Ratio
    """

    risk = abs(entry_price - stop_loss)

    reward = abs(take_profit - entry_price)

    if risk == 0:
        return 0

    return round(reward / risk, 2)