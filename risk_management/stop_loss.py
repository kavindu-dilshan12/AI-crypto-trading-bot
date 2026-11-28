def calculate(entry_price, risk_percent=2, signal="BUY"):
    """
    Calculate Stop Loss Price for BUY (Long) or SELL (Short).

    BUY:  stop_loss = entry_price * (1 - risk_percent / 100)  (SL < Entry)
    SELL: stop_loss = entry_price * (1 + risk_percent / 100)  (SL > Entry)
    """
    side = str(signal or "BUY").strip().upper()
    if side == "SELL":
        stop_loss = entry_price * (1 + risk_percent / 100)
    else:
        stop_loss = entry_price * (1 - risk_percent / 100)

    return round(stop_loss, 2)