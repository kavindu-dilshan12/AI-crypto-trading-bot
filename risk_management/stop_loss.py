def calculate(entry_price, risk_percent=2):
    """
    Calculate Stop Loss Price
    """

    stop_loss = entry_price * (1 - risk_percent / 100)

    return round(stop_loss, 2)