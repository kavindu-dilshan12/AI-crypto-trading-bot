# execution/safety.py


# ==========================================================
# EXECUTION SAFETY ENGINE
# ==========================================================

from config.settings import MIN_CONFIDENCE, MIN_RISK_REWARD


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

    except (TypeError, ValueError):
        return False, "Invalid confidence value."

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

def validate_risk_reward(risk_reward):
    """
    Check minimum risk/reward ratio.
    """

    try:
        risk_reward = float(risk_reward)

    except (TypeError, ValueError):
        return False, "Invalid risk/reward value."

    if risk_reward < MIN_RISK_REWARD:
        return (
            False,
            f"Risk/Reward too low: {risk_reward:.2f} "
            f"(minimum {MIN_RISK_REWARD:.2f})."
        )

    return True, "Risk/Reward acceptable."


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

    except (TypeError, ValueError):

        return False, "Invalid price values."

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

    except (TypeError, ValueError):
        return False, "Invalid position size."

    if position_size <= 0:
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

    except (TypeError, ValueError):
        return False, "Invalid account balance."

    if balance <= 0:
        return False, "Account balance must be greater than zero."

    return True, "Account balance valid."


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
    balance=None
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
    # RISK / REWARD
    # ------------------------------------------------------

    valid, message = validate_risk_reward(
        risk_reward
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
    except (TypeError, ValueError):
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