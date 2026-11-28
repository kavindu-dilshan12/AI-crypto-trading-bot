from risk_management.position_size import calculate as position_size
from risk_management.risk_reward import calculate as risk_reward, calculate_net_rr


# ==========================================================
# COMPLETE TRADE PLAN
# ==========================================================

def analyze(
    balance,
    entry_price,
    signal="BUY",
    risk_percent=2.0,
    reward_multiple=2.0,
    *,
    trading_costs_enabled: bool | None = None,
    fee_rate: float | None = None,
    spread_enabled: bool | None = None,
    spread_bps: float | None = None,
    slippage_enabled: bool | None = None,
    slippage_bps: float | None = None,
    partial_tp_enabled: bool | None = None,
    partial_tp_r: float | None = None,
    partial_close_fraction: float | None = None,
    return_net_rr: bool = False,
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
        signal=signal,
        trading_costs_enabled=trading_costs_enabled,
        fee_rate=fee_rate,
        spread_enabled=spread_enabled,
        spread_bps=spread_bps,
        slippage_enabled=slippage_enabled,
        slippage_bps=slippage_bps,
    )

    rr = risk_reward(
        entry_price,
        sl,
        tp,
    )

    net_rr_dict = calculate_net_rr(
        entry_price=entry_price,
        stop_loss=sl,
        take_profit=tp,
        signal=signal,
        position_size=float(lot),
        trading_costs_enabled=trading_costs_enabled,
        fee_rate=fee_rate,
        spread_enabled=spread_enabled,
        spread_bps=spread_bps,
        slippage_enabled=slippage_enabled,
        slippage_bps=slippage_bps,
        partial_tp_enabled=partial_tp_enabled,
        partial_tp_r=partial_tp_r,
        partial_close_fraction=partial_close_fraction,
    )

    res = {
        "signal": signal,
        "entry": float(entry_price),
        "stop_loss": float(sl),
        "take_profit": float(tp),
        "position_size": float(lot),
        "risk_reward": rr,
        "risk_percent": float(risk_percent),
    }

    if return_net_rr:
        res.update({
            "reference_rr": net_rr_dict["reference_rr"],
            "executed_gross_rr": net_rr_dict["executed_gross_rr"],
            "modeled_net_rr": net_rr_dict["effective_net_rr"],
            "modeled_full_net_rr": net_rr_dict["modeled_full_net_rr"],
            "modeled_partial_net_rr": net_rr_dict["modeled_partial_net_rr"],
            "modeled_all_in_risk": net_rr_dict["modeled_all_in_risk"],
            "modeled_net_reward": net_rr_dict["modeled_partial_net_reward" if net_rr_dict.get("partial_tp_enabled") else "modeled_full_net_reward"],
            "is_net_rr_eligible": net_rr_dict["is_eligible"],
            "net_rr_rejection_reason": net_rr_dict["rejection_reason"],
        })

    return res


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
