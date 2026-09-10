from risk_management.position_size import calculate as position_size
from risk_management.risk_reward import calculate as risk_reward


# ==========================================================
# COMPLETE TRADE PLAN
# ==========================================================

def analyze(
    balance,
    entry_price,
    signal="BUY",
    risk_percent=2.0,
    reward_multiple=2.0,
):
    """
    Create a direction-aware risk-managed trade plan.

    BUY:
        stop_loss  < entry < take_profit

    SELL:
        take_profit < entry < stop_loss

    `signal` defaults to BUY for backward compatibility.
    """

    if balance is None:
        raise ValueError("Balance is required.")

    if entry_price is None:
        raise ValueError("Entry price is required.")

    balance = float(balance)
    entry_price = float(entry_price)
    risk_percent = float(risk_percent)
    reward_multiple = float(reward_multiple)
    signal = str(signal).upper().strip()

    if balance <= 0:
        raise ValueError("Balance must be greater than 0.")

    if entry_price <= 0:
        raise ValueError("Entry price must be greater than 0.")

    if risk_percent <= 0:
        raise ValueError("Risk percent must be greater than 0.")

    if reward_multiple <= 0:
        raise ValueError("Reward multiple must be greater than 0.")

    if signal not in ("BUY", "SELL"):
        raise ValueError("Signal must be BUY or SELL.")

    risk_distance = entry_price * (risk_percent / 100.0)

    if signal == "BUY":
        sl = entry_price - risk_distance
        tp = entry_price + (risk_distance * reward_multiple)
    else:
        sl = entry_price + risk_distance
        tp = entry_price - (risk_distance * reward_multiple)

    sl = round(sl, 2)
    tp = round(tp, 2)

    lot = position_size(
        balance,
        risk_percent,
        entry_price,
        sl,
    )

    rr = risk_reward(
        entry_price,
        sl,
        tp,
    )

    return {
        "signal": signal,
        "entry": float(entry_price),
        "stop_loss": float(sl),
        "take_profit": float(tp),
        "position_size": float(lot),
        "risk_reward": rr,
        "risk_percent": float(risk_percent),
    }


if __name__ == "__main__":
    print("=" * 60)
    print("🛡️ RISK MANAGEMENT TEST")
    print("=" * 60)

    for side in ("BUY", "SELL"):
        plan = analyze(10000.0, 65000.0, signal=side)
        print()
        print(f"Signal        : {side}")
        print(f"Entry Price   : {plan['entry']}")
        print(f"Stop Loss     : {plan['stop_loss']}")
        print(f"Take Profit   : {plan['take_profit']}")
        print(f"Position Size : {plan['position_size']}")
        print(f"Risk/Reward   : {plan['risk_reward']}")

    print()
    print("✅ RISK MANAGEMENT TEST COMPLETE")
