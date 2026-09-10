def calculate(balance, risk_percent, entry_price, stop_loss):
    """
    Calculate Position Size
    """

    risk_amount = balance * (risk_percent / 100)

    risk_per_coin = abs(entry_price - stop_loss)

    if risk_per_coin == 0:
        return 0

    position_size = risk_amount / risk_per_coin

    return round(position_size, 6)