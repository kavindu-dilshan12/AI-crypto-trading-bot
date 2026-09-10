from execution.order_manager import market_buy
from execution.order_manager import market_sell
from execution.safety import can_execute


def execute(signal, score, symbol, quantity):

    allowed, reason = can_execute(signal, score)

    if not allowed:
        print(f"❌ Trade Blocked : {reason}")
        return None

    print("✅ Safety Check Passed")

    if signal in ["BUY", "STRONG BUY"]:
        return market_buy(symbol, quantity)

    if signal in ["SELL", "STRONG SELL"]:
        return market_sell(symbol, quantity)

    return None