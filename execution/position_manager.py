from api.binance_client import get_trade_client


def open_orders(symbol):
    try:
        return get_trade_client().get_open_orders(symbol=symbol)
    except Exception as exc:
        print("Position Error:", exc)
        return []
