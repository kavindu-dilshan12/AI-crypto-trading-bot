from api.binance_client import get_trade_client


def market_buy(symbol, quantity):
    try:
        return get_trade_client().order_market_buy(symbol=symbol, quantity=quantity)
    except Exception as exc:
        print("BUY ERROR:", exc)
        return None


def market_sell(symbol, quantity):
    try:
        return get_trade_client().order_market_sell(symbol=symbol, quantity=quantity)
    except Exception as exc:
        print("SELL ERROR:", exc)
        return None
