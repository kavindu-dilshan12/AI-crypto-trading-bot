# execution/safety.py


# ==========================================================
# EXECUTION SAFETY ENGINE
# ==========================================================

import math

from config.settings import (
    FEE_RATE,
    HARD_RISK_CEILING_PERCENT,
    MIN_CONFIDENCE,
    MIN_RISK_REWARD,
    MODELED_RISK_TARGET_PERCENT,
    RISK_PERCENT,
    RISK_SAFETY_BUFFER_PERCENT,
    SLIPPAGE_BPS,
    SLIPPAGE_ENABLED,
    SPREAD_BPS,
    SPREAD_ENABLED,
    TRADING_COSTS_ENABLED,
)


# ==========================================================
# BASIC SIGNAL CHECK
# ==========================================================

def validate_signal(signal):
    """
    Validate trading signal.

    Allowed:
        BUY
        SELL
        HOLD
    """

    if signal is None:
        return False, "Signal is missing."

    signal = str(signal).upper().strip()

    if signal not in ("BUY", "SELL", "HOLD"):
        return False, f"Invalid signal: {signal}"

    return True, "Signal valid."


# ==========================================================
# CONFIDENCE CHECK
# ==========================================================

def validate_confidence(confidence):
    """
    Check whether strategy confidence is high enough.
    """

    try:
        confidence = float(confidence)
    except (TypeError, ValueError, OverflowError):
        return False, "Invalid confidence value."

    if not math.isfinite(confidence) or confidence < 0:
        return False, "Confidence must be a non-negative finite value."

    if confidence < MIN_CONFIDENCE:
        return (
            False,
            f"Confidence too low: {confidence:.2f}% "
            f"(minimum {MIN_CONFIDENCE:.2f}%)."
        )

    return True, "Confidence acceptable."


# ==========================================================
# RISK / REWARD CHECK
# ==========================================================

def validate_risk_reward(risk_reward, min_risk_reward=None):
    """
    Check minimum risk/reward ratio.
    """

    min_rr = MIN_RISK_REWARD if min_risk_reward is None else min_risk_reward

    try:
        risk_reward = float(risk_reward)
        min_rr = float(min_rr)
    except (TypeError, ValueError, OverflowError):
        return False, "Invalid risk/reward value."

    if not math.isfinite(risk_reward) or risk_reward <= 0:
        return False, "Risk/Reward must be a positive finite value."

    if not math.isfinite(min_rr) or min_rr <= 0:
        return False, "Minimum risk/reward threshold must be a positive finite value."

    if risk_reward < min_rr:
        return (
            False,
            f"Risk/Reward too low: {risk_reward:.2f} "
            f"(minimum {min_rr:.2f})."
        )

    return True, "Risk/Reward acceptable."


# ==========================================================
# MODELED NET RISK / REWARD CHECK (S6.4.2)
# ==========================================================

def validate_net_risk_reward(net_risk_reward, min_risk_reward=None):
    """
    Check minimum modeled net risk/reward ratio (S6.4.2).
    """
    min_rr = MIN_RISK_REWARD if min_risk_reward is None else min_risk_reward

    try:
        net_rr = float(net_risk_reward)
        min_rr = float(min_rr)
    except (TypeError, ValueError, OverflowError):
        return False, "Invalid modeled net risk/reward value."

    if not math.isfinite(net_rr) or net_rr <= 0:
        return False, "Modeled net Risk/Reward must be a positive finite value."

    if not math.isfinite(min_rr) or min_rr <= 0:
        return False, "Minimum risk/reward threshold must be a positive finite value."

    if net_rr < min_rr:
        return (
            False,
            f"Modeled net Risk/Reward too low: {net_rr:.2f} (minimum {min_rr:.2f})."
        )

    return True, "Modeled net Risk/Reward acceptable."


# ==========================================================
# PRICE VALIDATION
# ==========================================================

def validate_prices(
    signal,
    entry,
    stop_loss,
    take_profit
):
    """
    Validate Entry / Stop Loss / Take Profit.

    BUY:
        SL < Entry < TP

    SELL:
        TP < Entry < SL
    """

    try:
        entry = float(entry)
        stop_loss = float(stop_loss)
        take_profit = float(take_profit)
    except (TypeError, ValueError, OverflowError):
        return False, "Invalid price values."

    if not all(math.isfinite(v) and v > 0 for v in (entry, stop_loss, take_profit)):
        if not all(math.isfinite(v) for v in (entry, stop_loss, take_profit)):
            return False, "Prices must be finite numbers."
        if entry <= 0:
            return False, "Entry price must be greater than zero."
        if stop_loss <= 0:
            return False, "Stop Loss must be greater than zero."
        if take_profit <= 0:
            return False, "Take Profit must be greater than zero."

    signal = str(signal).upper().strip()

    # ------------------------------------------------------
    # BUY
    # ------------------------------------------------------

    if signal == "BUY":

        if not (
            stop_loss < entry < take_profit
        ):
            return (
                False,
                "Invalid BUY prices. "
                "Expected: SL < Entry < TP."
            )

    # ------------------------------------------------------
    # SELL
    # ------------------------------------------------------

    elif signal == "SELL":

        if not (
            take_profit < entry < stop_loss
        ):
            return (
                False,
                "Invalid SELL prices. "
                "Expected: TP < Entry < SL."
            )

    # ------------------------------------------------------
    # HOLD
    # ------------------------------------------------------

    elif signal == "HOLD":

        return False, "Signal is HOLD."

    return True, "Prices valid."


# ==========================================================
# POSITION SIZE VALIDATION
# ==========================================================

def validate_position_size(position_size):
    """
    Make sure position size is valid.
    """

    try:
        position_size = float(position_size)
    except (TypeError, ValueError, OverflowError):
        return False, "Invalid position size."

    if not math.isfinite(position_size) or position_size <= 0:
        return False, "Position size must be greater than zero."

    return True, "Position size valid."


# ==========================================================
# BALANCE VALIDATION
# ==========================================================

def validate_balance(balance):
    """
    Make sure account balance is valid.
    """

    try:
        balance = float(balance)
    except (TypeError, ValueError, OverflowError):
        return False, "Invalid account balance."

    if not math.isfinite(balance) or balance <= 0:
        return False, "Account balance must be greater than zero."

    return True, "Account balance valid."


# ==========================================================
# ALL-IN RISK BUDGET VALIDATION (Fix R2)
# ==========================================================

def validate_all_in_risk(
    signal,
    entry,
    stop_loss,
    position_size,
    balance,
    *,
    risk_percent=None,
    trading_costs_enabled=None,
    fee_rate=None,
    spread_enabled=None,
    spread_bps=None,
    slippage_enabled=None,
    slippage_bps=None,
    tolerance=1e-6,
):
    """
    Validate that the modeled maximum all-in stop-loss risk does not exceed
    the configured risk budget for Spot BUY or Paper SELL entries (Risk Policy R2).
    """
    side = str(signal or "").upper().strip()
    if side not in ("BUY", "SELL"):
        return True, f"All-in risk validation skipped for non-directional signal ({side})"

    try:
        ep = float(entry)
        sl = float(stop_loss)
        size = float(position_size)
        b = float(balance)
        rp = float(RISK_PERCENT if risk_percent is None else risk_percent)
    except (TypeError, ValueError, OverflowError):
        return False, "Invalid numeric values for all-in risk validation."

    if not all(math.isfinite(v) for v in (ep, sl, size, b, rp)):
        return False, "All-in risk inputs must be finite numbers."

    if ep <= 0 or sl <= 0 or size <= 0 or b <= 0 or rp <= 0:
        return False, "All-in risk inputs (prices, size, balance, risk_percent) must be greater than zero."

    if side == "BUY" and sl >= ep:
        return False, f"Invalid BUY stop-loss ({sl:.2f}): must be strictly below entry price ({ep:.2f})."
    if side == "SELL" and sl <= ep:
        return False, f"Invalid SELL stop-loss ({sl:.2f}): must be strictly above entry price ({ep:.2f})."

    tc_enabled = bool(TRADING_COSTS_ENABLED if trading_costs_enabled is None else trading_costs_enabled)
    sp_enabled = bool(SPREAD_ENABLED if spread_enabled is None else spread_enabled)
    sl_enabled = bool(SLIPPAGE_ENABLED if slippage_enabled is None else slippage_enabled)

    raw_fee_rate = FEE_RATE if fee_rate is None else fee_rate
    raw_spread_bps = SPREAD_BPS if spread_bps is None else spread_bps
    raw_slippage_bps = SLIPPAGE_BPS if slippage_bps is None else slippage_bps

    try:
        f_rate = float(raw_fee_rate)
        sp_bps = float(raw_spread_bps)
        sl_bps = float(raw_slippage_bps)
    except (TypeError, ValueError, OverflowError):
        return False, "Invalid cost parameters for all-in risk validation."

    if not all(math.isfinite(v) for v in (f_rate, sp_bps, sl_bps)):
        return False, "Cost parameters must be finite."
    if f_rate < 0.0 or sp_bps < 0.0 or sl_bps < 0.0:
        return False, "Cost parameters cannot be negative."

    half_spread = (sp_bps / 20000.0) if sp_enabled else 0.0
    slip_frac = (sl_bps / 10000.0) if sl_enabled else 0.0
    adverse_fraction = half_spread + slip_frac

    effective_fee_rate = f_rate if tc_enabled else 0.0

    if side == "BUY":
        expected_entry_fill = round(ep * (1.0 + adverse_fraction), 8)
        expected_stop_fill = round(sl * (1.0 - adverse_fraction), 8)
        if expected_stop_fill >= expected_entry_fill:
            return False, "Adverse fill calculation results in stop fill >= entry fill."
        gross_loss = (expected_entry_fill - expected_stop_fill) * size
    else:
        # SELL: entry is selling at bid - slip; stop exit is buying back at ask + slip
        expected_entry_fill = round(ep * (1.0 - adverse_fraction), 8)
        expected_stop_fill = round(sl * (1.0 + adverse_fraction), 8)
        if expected_stop_fill <= expected_entry_fill:
            return False, "Adverse fill calculation results in stop fill <= entry fill for SELL."
        gross_loss = (expected_stop_fill - expected_entry_fill) * size

    executed_notional = expected_entry_fill * size
    entry_fee = round(executed_notional * effective_fee_rate, 8) if tc_enabled else 0.0

    exit_notional = expected_stop_fill * size
    exit_fee = round(exit_notional * effective_fee_rate, 8) if tc_enabled else 0.0

    modeled_loss = round(gross_loss + entry_fee + exit_fee, 8)

    # S6.4.1 Hard Risk Ceiling & Target Enforcement
    hard_ceiling_pct = float(HARD_RISK_CEILING_PERCENT)
    hard_ceiling_budget = round(b * (hard_ceiling_pct / 100.0), 8)
    risk_budget = round(b * (rp / 100.0), 8)

    direction_name = "Long BUY" if side == "BUY" else "Short SELL"
    if modeled_loss > (hard_ceiling_budget + tolerance):
        return (
            False,
            f"Modeled all-in stop-loss risk ({modeled_loss:.4f} USDT) exceeds allowed risk budget / hard ceiling "
            f"({hard_ceiling_budget:.4f} USDT, {hard_ceiling_pct:.2f}% of balance) for {direction_name}.",
        )

    if modeled_loss > (risk_budget + tolerance):
        return (
            False,
            f"Modeled all-in stop-loss risk ({modeled_loss:.4f} USDT) exceeds allowed risk budget "
            f"({risk_budget:.4f} USDT, {rp:.2f}% of balance) for {direction_name}.",
        )

    return True, "All-in stop-loss risk within budget."


# ==========================================================
# COMPLETE EXECUTION CHECK
# ==========================================================

def check_execution(
    signal,
    confidence,
    entry,
    stop_loss,
    take_profit,
    position_size,
    risk_reward,
    balance=None,
    *,
    modeled_net_rr=None,
    risk_percent=None,
    trading_costs_enabled=None,
    fee_rate=None,
    spread_enabled=None,
    spread_bps=None,
    slippage_enabled=None,
    slippage_bps=None,
    partial_tp_enabled=None,
    partial_tp_r=None,
    partial_close_fraction=None,
    min_risk_reward=None,
):
    """
    Complete execution safety check.

    Returns:

        {
            "allowed": True/False,
            "signal": "BUY",
            "reason": "...",
            "checks": {...}
        }

    This function DOES NOT place an order.
    It only decides whether execution is safe.
    """

    signal = (
        str(signal)
        .upper()
        .strip()
        if signal is not None
        else None
    )

    checks = {}

    # ------------------------------------------------------
    # SIGNAL
    # ------------------------------------------------------

    valid, message = validate_signal(signal)

    checks["signal"] = {
        "passed": valid,
        "message": message
    }

    if not valid:

        return {
            "allowed": False,
            "signal": signal,
            "reason": message,
            "checks": checks
        }

    if signal == "HOLD":

        return {
            "allowed": False,
            "signal": signal,
            "reason": "Signal is HOLD.",
            "checks": checks
        }

    # ------------------------------------------------------
    # CONFIDENCE
    # ------------------------------------------------------

    valid, message = validate_confidence(
        confidence
    )

    checks["confidence"] = {
        "passed": valid,
        "message": message
    }

    if not valid:

        return {
            "allowed": False,
            "signal": signal,
            "reason": message,
            "checks": checks
        }

    # ------------------------------------------------------
    # PRICE
    # ------------------------------------------------------

    valid, message = validate_prices(
        signal,
        entry,
        stop_loss,
        take_profit
    )

    checks["prices"] = {
        "passed": valid,
        "message": message
    }

    if not valid:

        return {
            "allowed": False,
            "signal": signal,
            "reason": message,
            "checks": checks
        }

    # ------------------------------------------------------
    # POSITION SIZE
    # ------------------------------------------------------

    valid, message = validate_position_size(
        position_size
    )

    checks["position_size"] = {
        "passed": valid,
        "message": message
    }

    if not valid:

        return {
            "allowed": False,
            "signal": signal,
            "reason": message,
            "checks": checks
        }

    # ------------------------------------------------------
    # RISK / REWARD (NOMINAL)
    # ------------------------------------------------------

    valid, message = validate_risk_reward(
        risk_reward,
        min_risk_reward=min_risk_reward,
    )

    checks["risk_reward"] = {
        "passed": valid,
        "message": message
    }

    if not valid:

        return {
            "allowed": False,
            "signal": signal,
            "reason": message,
            "checks": checks
        }

    # ------------------------------------------------------
    # MODELED NET RISK / REWARD (S6.4.2)
    # ------------------------------------------------------

    if modeled_net_rr is not None:
        valid_net, msg_net = validate_net_risk_reward(
            modeled_net_rr,
            min_risk_reward=min_risk_reward,
        )

        checks["net_risk_reward"] = {
            "passed": valid_net,
            "message": msg_net,
            "value": modeled_net_rr,
        }

        if not valid_net:
            return {
                "allowed": False,
                "signal": signal,
                "reason": msg_net,
                "checks": checks,
            }

    # ------------------------------------------------------
    # BALANCE
    # ------------------------------------------------------

    if balance is not None:

        valid, message = validate_balance(
            balance
        )

        checks["balance"] = {
            "passed": valid,
            "message": message
        }

        if not valid:

            return {
                "allowed": False,
                "signal": signal,
                "reason": message,
                "checks": checks
            }

    # ------------------------------------------------------
    # ALL-IN RISK BUDGET (FOR SPOT BUY)
    # ------------------------------------------------------

    if balance is not None and signal == "BUY":
        valid, message = validate_all_in_risk(
            signal=signal,
            entry=entry,
            stop_loss=stop_loss,
            position_size=position_size,
            balance=balance,
            risk_percent=risk_percent,
            trading_costs_enabled=trading_costs_enabled,
            fee_rate=fee_rate,
            spread_enabled=spread_enabled,
            spread_bps=spread_bps,
            slippage_enabled=slippage_enabled,
            slippage_bps=slippage_bps,
        )

        checks["all_in_risk"] = {
            "passed": valid,
            "message": message
        }

        if not valid:
            return {
                "allowed": False,
                "signal": signal,
                "reason": message,
                "checks": checks
            }

    # ------------------------------------------------------
    # ALL CHECKS PASSED
    # ------------------------------------------------------

    return {
        "allowed": True,
        "signal": signal,
        "reason": "All execution safety checks passed.",
        "checks": checks
    }


# ==========================================================
# EXECUTION ENTRY POINT
# ==========================================================

def can_execute(
    signal,
    confidence=None,
    score=None,
    entry_price=None,
    stop_loss=None,
    take_profit=None,
    position_size=None,
    risk_reward=None,
    balance=None,
    *,
    modeled_net_rr=None,
    risk_percent=None,
    trading_costs_enabled=None,
    fee_rate=None,
    spread_enabled=None,
    spread_bps=None,
    slippage_enabled=None,
    slippage_bps=None,
    partial_tp_enabled=None,
    partial_tp_r=None,
    partial_close_fraction=None,
    min_risk_reward=None,
):
    """
    Execution safety entry point.

    Supports both the old two-argument call:

        can_execute(signal, confidence)

    and the full safety call used by main.py.

    When complete trade-plan values are supplied, ALL safety checks
    are enforced. This prevents the old TypeError fallback from
    accidentally bypassing SELL/BUY price validation.
    """

    if confidence is None:
        confidence = score

    full_plan_supplied = all(
        value is not None
        for value in (
            entry_price,
            stop_loss,
            take_profit,
            position_size,
            risk_reward,
        )
    )

    if full_plan_supplied:
        result = check_execution(
            signal=signal,
            confidence=confidence,
            entry=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            position_size=position_size,
            risk_reward=risk_reward,
            balance=balance,
            modeled_net_rr=modeled_net_rr,
            risk_percent=risk_percent,
            trading_costs_enabled=trading_costs_enabled,
            fee_rate=fee_rate,
            spread_enabled=spread_enabled,
            spread_bps=spread_bps,
            slippage_enabled=slippage_enabled,
            slippage_bps=slippage_bps,
            partial_tp_enabled=partial_tp_enabled,
            partial_tp_r=partial_tp_r,
            partial_close_fraction=partial_close_fraction,
            min_risk_reward=min_risk_reward,
        )

        return (
            bool(result.get("allowed", False)),
            str(result.get("reason", "Safety check completed.")),
        )

    # Backward-compatible minimal check.
    signal = (
        str(signal).upper().strip()
        if signal is not None
        else None
    )

    if signal == "HOLD":
        return False, "Signal is HOLD"

    if signal not in ("BUY", "SELL"):
        return False, "Invalid trading signal"

    try:
        confidence = float(confidence)
    except (TypeError, ValueError, OverflowError):
        return False, "Invalid confidence score"

    if not math.isfinite(confidence):
        return False, "Invalid confidence score"

    if confidence < MIN_CONFIDENCE:
        return (
            False,
            f"Confidence too low: {confidence:.2f}% "
            f"(minimum {MIN_CONFIDENCE:.2f}%)"
        )

    return True, "Trade Allowed"


# ==========================================================
# TEST
# ==========================================================

if __name__ == "__main__":

    print("=" * 60)
    print("🛡️ EXECUTION SAFETY TEST")
    print("=" * 60)

    result = check_execution(

        signal="BUY",

        confidence=85.0,

        entry=65000.0,

        stop_loss=63700.0,

        take_profit=67600.0,

        position_size=0.153846,

        risk_reward=2.0,

        balance=10000.0

    )

    print()

    print(
        f"Allowed    : {result['allowed']}"
    )

    print(
        f"Signal     : {result['signal']}"
    )

    print(
        f"Reason     : {result['reason']}"
    )

    print()

    print("Checks:")

    for name, check in result["checks"].items():

        status = (
            "✅ PASS"
            if check["passed"]
            else "❌ FAIL"
        )

        print(
            f"  {status} | "
            f"{name:<15} | "
            f"{check['message']}"
        )

    print()

    print("=" * 60)
    print("✅ EXECUTION SAFETY TEST COMPLETE")
    print("=" * 60)