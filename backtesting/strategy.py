def get_signal(result):

    signal = result["signal"]

    if signal == "STRONG BUY":
        return "BUY"

    elif signal == "BUY":
        return "BUY"

    elif signal == "STRONG SELL":
        return "SELL"

    elif signal == "SELL":
        return "SELL"

    return "HOLD"