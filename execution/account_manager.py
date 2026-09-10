from api.binance_client import get_trade_client


def get_account_balance(asset="USDT"):
    """Get account balance from Binance Testnet when credentials are configured."""
    try:
        balances = get_trade_client().get_account()["balances"]
        for balance in balances:
            if balance["asset"] == asset:
                return float(balance["free"])
        return 0.0
    except Exception as exc:
        print("Account Error:", exc)
        return None
