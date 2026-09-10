from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import timedelta

from risk_management.risk_manager import analyze as risk_analyze


@dataclass(frozen=True)
class BacktestSettings:
    risk_percent: float = 2.0
    reward_multiple: float = 2.0
    min_confidence: float = 80.0
    pending_expiry_seconds: int = 3 * 60 * 60
    entry_retest_tolerance_atr: float = 0.05
    entry_max_retest_distance_atr: float = 0.50
    entry_confirm_atr: float = 0.05
    entry_max_chase_atr: float = 0.50
    entry_invalidation_atr: float = 0.75
    partial_tp_enabled: bool = True
    partial_tp_r: float = 1.0
    partial_close_fraction: float = 0.50
    break_even_enabled: bool = True
    break_even_trigger_r: float = 1.0
    break_even_offset_r: float = 0.0
    trailing_stop_enabled: bool = True
    trailing_trigger_r: float = 1.5
    trailing_distance_r: float = 0.75


def create_pending(signal: str, confidence: float, anchor: float, atr: float, created_time) -> dict:
    return {
        "signal": str(signal).upper(),
        "confidence": float(confidence),
        "anchor": float(anchor),
        "atr": max(float(atr), float(anchor) * 0.0001),
        "created_time": created_time,
        "retest_seen": False,
    }


def process_pending_bar(pending: dict, bar, current_time, ltf_aligned: bool, settings: BacktestSettings) -> dict:
    """Evaluate one fully closed execution candle for a pending setup.

    Entry occurs only at the candle close after the retest has occurred. This
    avoids using unknown intrabar ordering for the confirmation fill.
    """
    p = deepcopy(pending)
    if (current_time - p["created_time"]).total_seconds() > settings.pending_expiry_seconds:
        return {"action": "CANCEL", "reason": "EXPIRED", "pending": p}

    side = p["signal"]
    anchor = float(p["anchor"])
    atr = float(p["atr"])
    high = float(bar["High"])
    low = float(bar["Low"])
    close = float(bar["Close"])

    invalid = atr * settings.entry_invalidation_atr
    tol = atr * settings.entry_retest_tolerance_atr
    retest_max = atr * settings.entry_max_retest_distance_atr
    confirm = atr * settings.entry_confirm_atr
    chase = atr * settings.entry_max_chase_atr

    if side == "BUY":
        if low <= anchor - invalid:
            return {"action": "CANCEL", "reason": "INVALIDATED", "pending": p}
        zone_touched = low <= anchor + tol and high >= anchor - retest_max
        if zone_touched:
            p["retest_seen"] = True
        confirmed = close >= anchor + confirm
        not_chasing = close <= anchor + chase
    else:
        if high >= anchor + invalid:
            return {"action": "CANCEL", "reason": "INVALIDATED", "pending": p}
        zone_touched = high >= anchor - tol and low <= anchor + retest_max
        if zone_touched:
            p["retest_seen"] = True
        confirmed = close <= anchor - confirm
        not_chasing = close >= anchor - chase

    if p["retest_seen"] and confirmed and not_chasing and ltf_aligned:
        return {"action": "ENTER", "reason": "RETEST_CONFIRMED", "pending": p, "entry_price": close}
    return {"action": "WAIT", "reason": "WAITING", "pending": p}


def open_position(balance: float, signal: str, entry_price: float, open_time, settings: BacktestSettings, confidence: float = 0.0) -> dict:
    plan = risk_analyze(
        balance,
        entry_price,
        signal=signal,
        risk_percent=settings.risk_percent,
        reward_multiple=settings.reward_multiple,
    )
    size = min(float(plan["position_size"]), float(balance) / float(entry_price))
    risk_distance = abs(float(entry_price) - float(plan["stop_loss"]))
    risk_amount = risk_distance * size
    return {
        "signal": signal,
        "entry_price": float(entry_price),
        "stop_loss": float(plan["stop_loss"]),
        "take_profit": float(plan["take_profit"]),
        "initial_stop_loss": float(plan["stop_loss"]),
        "initial_risk_distance": risk_distance,
        "original_position_size": size,
        "remaining_position_size": size,
        "partial_taken": False,
        "break_even_activated": False,
        "trailing_activated": False,
        "partial_realized_pnl": 0.0,
        "open_time": open_time,
        "confidence": float(confidence),
        "balance_before": float(balance),
        "initial_risk_amount": risk_amount,
        "highest_price": float(entry_price),
        "lowest_price": float(entry_price),
        "events": [],
    }


def _pnl(signal: str, entry: float, exit_price: float, size: float) -> float:
    return (exit_price - entry) * size if signal == "BUY" else (entry - exit_price) * size


def _close_position(position: dict, exit_price: float, close_time, reason: str, balance: float) -> dict:
    p = deepcopy(position)
    final_pnl = _pnl(p["signal"], p["entry_price"], exit_price, p["remaining_position_size"])
    new_balance = balance + final_pnl
    total_pnl = p["partial_realized_pnl"] + final_pnl
    risk_amount = max(float(p.get("initial_risk_amount", 0.0)), 1e-12)
    percentage = total_pnl / max(float(p["balance_before"]), 1e-12) * 100.0
    return {
        "entry": float(p["entry_price"]),
        "exit": float(exit_price),
        "signal": p["signal"],
        "profit": float(total_pnl),
        "percentage": float(percentage),
        "balance": float(new_balance),
        "status": "CLOSED",
        "open_time": p["open_time"],
        "close_time": close_time,
        "close_reason": reason,
        "confidence": p.get("confidence", 0.0),
        "position_size": p["original_position_size"],
        "partial_taken": p["partial_taken"],
        "partial_realized_pnl": p["partial_realized_pnl"],
        "final_leg_pnl": final_pnl,
        "initial_risk_amount": p["initial_risk_amount"],
        "r_multiple": total_pnl / risk_amount,
        "events": p.get("events", []),
    }


def process_position_bar(position: dict, bar, current_time, balance: float, settings: BacktestSettings) -> dict:
    """Process a fully closed OHLC execution bar conservatively.

    If both the stop and a profit target are inside the same candle, the stop
    is assumed to have happened first. Newly tightened BE/trailing stops only
    become effective on the next bar, avoiding intrabar look-ahead.
    """
    p = deepcopy(position)
    side = p["signal"]
    entry = float(p["entry_price"])
    high = float(bar["High"])
    low = float(bar["Low"])
    open_price = float(bar["Open"])
    stop_at_bar_start = float(p["stop_loss"])

    stop_hit = low <= stop_at_bar_start if side == "BUY" else high >= stop_at_bar_start
    if stop_hit:
        # A candle that opens through the stop gets the worse opening price.
        if side == "BUY":
            fill = min(stop_at_bar_start, open_price) if open_price <= stop_at_bar_start else stop_at_bar_start
        else:
            fill = max(stop_at_bar_start, open_price) if open_price >= stop_at_bar_start else stop_at_bar_start
        trade = _close_position(p, fill, current_time, "STOP_LOSS", balance)
        return {"status": "CLOSED", "balance": trade["balance"], "trade": trade, "position": None}

    p["highest_price"] = max(float(p["highest_price"]), high)
    p["lowest_price"] = min(float(p["lowest_price"]), low)
    risk = float(p["initial_risk_distance"])
    favorable_extreme = p["highest_price"] if side == "BUY" else p["lowest_price"]
    favorable_r = (favorable_extreme - entry) / risk if side == "BUY" else (entry - favorable_extreme) / risk
    new_balance = float(balance)

    if settings.partial_tp_enabled and not p["partial_taken"] and favorable_r >= settings.partial_tp_r:
        target = entry + risk * settings.partial_tp_r if side == "BUY" else entry - risk * settings.partial_tp_r
        qty = min(p["remaining_position_size"], p["original_position_size"] * settings.partial_close_fraction)
        leg = _pnl(side, entry, target, qty)
        new_balance += leg
        p["remaining_position_size"] -= qty
        p["partial_realized_pnl"] += leg
        p["partial_taken"] = True
        p["events"].append({"type": "PARTIAL_TP", "time": current_time, "price": target, "pnl": leg})

    if settings.break_even_enabled and not p["break_even_activated"] and favorable_r >= settings.break_even_trigger_r:
        offset = risk * settings.break_even_offset_r
        candidate = entry + offset if side == "BUY" else entry - offset
        if side == "BUY":
            p["stop_loss"] = max(float(p["stop_loss"]), candidate)
        else:
            p["stop_loss"] = min(float(p["stop_loss"]), candidate)
        p["break_even_activated"] = True
        p["events"].append({"type": "BREAK_EVEN", "time": current_time, "price": p["stop_loss"], "pnl": 0.0})

    if settings.trailing_stop_enabled and favorable_r >= settings.trailing_trigger_r:
        distance = risk * settings.trailing_distance_r
        candidate = p["highest_price"] - distance if side == "BUY" else p["lowest_price"] + distance
        if side == "BUY" and candidate > float(p["stop_loss"]):
            p["stop_loss"] = candidate
            p["trailing_activated"] = True
            p["events"].append({"type": "TRAILING_STOP", "time": current_time, "price": candidate, "pnl": 0.0})
        elif side == "SELL" and candidate < float(p["stop_loss"]):
            p["stop_loss"] = candidate
            p["trailing_activated"] = True
            p["events"].append({"type": "TRAILING_STOP", "time": current_time, "price": candidate, "pnl": 0.0})

    tp = float(p["take_profit"])
    tp_hit = high >= tp if side == "BUY" else low <= tp
    if tp_hit:
        trade = _close_position(p, tp, current_time, "TAKE_PROFIT", new_balance)
        return {"status": "CLOSED", "balance": trade["balance"], "trade": trade, "position": None}

    return {"status": "OPEN", "balance": new_balance, "position": p, "trade": None}


def close_at_end(position: dict, final_price: float, final_time, balance: float) -> dict:
    return _close_position(position, float(final_price), final_time, "END_OF_DATA", balance)


# Backward-compatible one-candle directional simulator retained for any old
# imports. The new engine does not use it.
def simulate(balance, entry, exit_price, signal="BUY"):
    entry = float(entry)
    exit_price = float(exit_price)
    if signal == "HOLD":
        return {"entry": entry, "exit": exit_price, "signal": signal, "profit": 0.0, "percentage": 0.0, "balance": balance, "status": "NO_TRADE"}
    profit_pct = ((exit_price - entry) / entry * 100.0) if signal == "BUY" else ((entry - exit_price) / entry * 100.0)
    profit = float(balance) * profit_pct / 100.0
    return {"entry": entry, "exit": exit_price, "signal": signal, "profit": profit, "percentage": profit_pct, "balance": float(balance) + profit, "status": "CLOSED"}
