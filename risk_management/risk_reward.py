# risk_management/risk_reward.py
"""
risk_management/risk_reward.py

S6.4.2 Pre-Entry Net Risk-to-Reward (Net RR) Validation Engine.
Calculates reference_rr, executed_gross_rr, modeled_net_rr (full and partial exit),
and enforces fail-closed pre-entry eligibility.
"""
from __future__ import annotations

import math

from config.settings import (
    FEE_RATE,
    MIN_RISK_REWARD,
    PARTIAL_CLOSE_FRACTION,
    PARTIAL_TP_ENABLED,
    PARTIAL_TP_R,
    SLIPPAGE_BPS,
    SLIPPAGE_ENABLED,
    SPREAD_BPS,
    SPREAD_ENABLED,
    TRADING_COSTS_ENABLED,
)


def calculate(entry_price, stop_loss, take_profit):
    """
    Calculate Reference (Nominal) Risk Reward Ratio.
    Preserved for backward compatibility.
    """
    try:
        ep = float(entry_price)
        sl = float(stop_loss)
        tp = float(take_profit)
    except (TypeError, ValueError, OverflowError):
        return 0.0

    if not all(math.isfinite(v) for v in (ep, sl, tp)):
        return 0.0

    risk = abs(ep - sl)
    reward = abs(tp - ep)

    if risk <= 0:
        return 0.0

    return round(reward / risk, 2)


def calculate_net_rr(
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    signal: str = "BUY",
    position_size: float = 1.0,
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
    min_risk_reward: float | None = None,
) -> dict:
    """
    Calculate cost-aware Net Risk-to-Reward ratio for BUY or SELL entries (S6.4.2).

    Returns a comprehensive dictionary with:
      - reference_rr: nominal |TP - entry| / |entry - SL|
      - executed_gross_rr: adverse-execution fill gross RR
      - modeled_full_net_reward: net profit if 100% exited at TP
      - modeled_partial_net_reward: net profit under configured partial-TP policy
      - modeled_all_in_risk: total all-in stop-loss loss including adverse execution and commissions
      - modeled_full_net_rr: net full reward / all-in stop risk
      - modeled_partial_net_rr: net partial reward / all-in stop risk
      - modeled_net_rr: effective net RR applied (partial net RR if partial TP active, else full)
      - effective_net_rr: alias of modeled_net_rr
      - is_eligible: boolean whether effective_net_rr >= min_risk_reward and all checks pass
      - rejection_reason: detailed reason if ineligible, None if eligible
      - details: dictionary with fill prices, fees, and unit metrics
    """
    side = str(signal or "").upper().strip()
    if side not in ("BUY", "SELL"):
        raise ValueError(f"Invalid signal for net RR calculation: {signal!r}. Must be BUY or SELL.")

    try:
        ep = float(entry_price)
        sl = float(stop_loss)
        tp = float(take_profit)
        qty = float(position_size)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Invalid numeric values for net RR calculation: {exc}") from exc

    if not all(math.isfinite(v) for v in (ep, sl, tp, qty)):
        raise ValueError("Prices and position size must be finite numbers.")

    if ep <= 0 or sl <= 0 or tp <= 0:
        raise ValueError("Prices must be strictly positive.")

    if qty < 0:
        raise ValueError("Position size cannot be negative.")

    if side == "BUY":
        if not (sl < ep < tp):
            raise ValueError(f"Invalid BUY prices: stop_loss ({sl:.4f}) must be < entry ({ep:.4f}) < take_profit ({tp:.4f}).")
    else:
        if not (tp < ep < sl):
            raise ValueError(f"Invalid SELL prices: take_profit ({tp:.4f}) must be < entry ({ep:.4f}) < stop_loss ({sl:.4f}).")

    # Resolve settings
    tc_enabled = bool(TRADING_COSTS_ENABLED if trading_costs_enabled is None else trading_costs_enabled)
    sp_enabled = bool(SPREAD_ENABLED if spread_enabled is None else spread_enabled)
    sl_enabled = bool(SLIPPAGE_ENABLED if slippage_enabled is None else slippage_enabled)

    raw_fee = FEE_RATE if fee_rate is None else fee_rate
    raw_sp = SPREAD_BPS if spread_bps is None else spread_bps
    raw_sl = SLIPPAGE_BPS if slippage_bps is None else slippage_bps

    try:
        f_rate = float(raw_fee)
        sp_bps = float(raw_sp)
        sl_bps = float(raw_sl)
        min_rr = float(MIN_RISK_REWARD if min_risk_reward is None else min_risk_reward)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Invalid cost or threshold parameters for net RR calculation: {exc}") from exc

    if not all(math.isfinite(v) for v in (f_rate, sp_bps, sl_bps, min_rr)):
        raise ValueError("Cost and threshold parameters must be finite.")
    if f_rate < 0.0 or sp_bps < 0.0 or sl_bps < 0.0 or min_rr <= 0.0:
        raise ValueError("Cost parameters cannot be negative and min_risk_reward must be > 0.")

    p_tp_enabled = bool(PARTIAL_TP_ENABLED if partial_tp_enabled is None else partial_tp_enabled)
    raw_ptp_r = PARTIAL_TP_R if partial_tp_r is None else partial_tp_r
    raw_pfrac = PARTIAL_CLOSE_FRACTION if partial_close_fraction is None else partial_close_fraction

    try:
        p_tp_r = float(raw_ptp_r)
        p_fraction = float(raw_pfrac)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Invalid partial TP parameters: {exc}") from exc

    if not all(math.isfinite(v) for v in (p_tp_r, p_fraction)):
        raise ValueError("Partial TP parameters must be finite.")
    if p_tp_enabled and not (0.0 < p_fraction < 1.0):
        raise ValueError(f"Partial close fraction must be between 0 and 1, got {p_fraction}.")
    if p_tp_r <= 0.0:
        raise ValueError(f"Partial TP R multiple must be > 0, got {p_tp_r}.")

    # Execution friction
    half_spread = (sp_bps / 20000.0) if sp_enabled else 0.0
    slip_frac = (sl_bps / 10000.0) if sl_enabled else 0.0
    adverse = half_spread + slip_frac
    eff_fee = f_rate if tc_enabled else 0.0

    # Adverse fills
    if side == "BUY":
        entry_fill = round(ep * (1.0 + adverse), 8)
        stop_fill = round(sl * (1.0 - adverse), 8)
        tp_fill = round(tp * (1.0 - adverse), 8)
        gross_loss_unit = entry_fill - stop_fill
        gross_tp_reward_unit = tp_fill - entry_fill
    else:
        entry_fill = round(ep * (1.0 - adverse), 8)
        stop_fill = round(sl * (1.0 + adverse), 8)
        tp_fill = round(tp * (1.0 + adverse), 8)
        gross_loss_unit = stop_fill - entry_fill
        gross_tp_reward_unit = entry_fill - tp_fill

    if gross_loss_unit <= 0:
        raise ValueError("Adverse execution inverted or eliminated stop loss distance.")

    # Commission per unit
    entry_fee_unit = round(entry_fill * eff_fee, 8)
    stop_fee_unit = round(stop_fill * eff_fee, 8)
    tp_fee_unit = round(tp_fill * eff_fee, 8)

    # All-in stop risk
    unit_all_in_risk = round(gross_loss_unit + entry_fee_unit + stop_fee_unit, 8)
    if unit_all_in_risk <= 0:
        raise ValueError("Modeled all-in stop loss risk must be positive.")
    modeled_all_in_risk = round(qty * unit_all_in_risk, 8)

    # Full position net reward
    unit_full_net_reward = round(gross_tp_reward_unit - entry_fee_unit - tp_fee_unit, 8)
    modeled_full_net_reward = round(qty * unit_full_net_reward, 8)

    # Partial position net reward
    partial_ref = None
    partial_fill = None
    partial_fee_unit = None
    if p_tp_enabled:
        risk_dist = abs(ep - sl)
        if side == "BUY":
            partial_ref = ep + (risk_dist * p_tp_r)
            partial_fill = round(partial_ref * (1.0 - adverse), 8)
            gross_p1_unit = partial_fill - entry_fill
        else:
            partial_ref = ep - (risk_dist * p_tp_r)
            partial_fill = round(partial_ref * (1.0 + adverse), 8)
            gross_p1_unit = entry_fill - partial_fill

        partial_fee_unit = round(partial_fill * eff_fee, 8)
        net_p1_unit = round(gross_p1_unit - entry_fee_unit - partial_fee_unit, 8)

        unit_partial_net_reward = round(
            (p_fraction * net_p1_unit) + ((1.0 - p_fraction) * unit_full_net_reward),
            8,
        )
        modeled_partial_net_reward = round(qty * unit_partial_net_reward, 8)
    else:
        unit_partial_net_reward = unit_full_net_reward
        modeled_partial_net_reward = modeled_full_net_reward

    # Ratios
    reference_rr = round(abs(tp - ep) / abs(ep - sl), 4)
    executed_gross_rr = round(gross_tp_reward_unit / gross_loss_unit, 4)
    modeled_full_net_rr = round(unit_full_net_reward / unit_all_in_risk, 4)
    modeled_partial_net_rr = round(unit_partial_net_reward / unit_all_in_risk, 4)

    # Effective Net RR
    effective_net_rr = modeled_partial_net_rr if p_tp_enabled else modeled_full_net_rr
    modeled_net_rr = effective_net_rr

    # Eligibility evaluation
    rejection_reason = None
    if qty == 0.0:
        rejection_reason = "Position size is zero (below minimum notional or lot size)."
    elif unit_full_net_reward <= 0:
        rejection_reason = f"Modeled full net reward is non-positive ({unit_full_net_reward:.4f} USDT/unit)."
    elif p_tp_enabled and unit_partial_net_reward <= 0:
        rejection_reason = f"Modeled partial net reward is non-positive ({unit_partial_net_reward:.4f} USDT/unit)."
    elif effective_net_rr < min_rr:
        if p_tp_enabled and modeled_full_net_rr >= min_rr:
            rejection_reason = (
                f"Modeled partial net Risk/Reward ({effective_net_rr:.2f}) is below minimum {min_rr:.2f}, "
                f"despite full-position RR ({modeled_full_net_rr:.2f}) meeting threshold."
            )
        else:
            rejection_reason = (
                f"Modeled net Risk/Reward ({effective_net_rr:.2f}) is below minimum threshold of {min_rr:.2f}."
            )

    is_eligible = (rejection_reason is None)

    return {
        "reference_rr": reference_rr,
        "executed_gross_rr": executed_gross_rr,
        "modeled_full_net_reward": modeled_full_net_reward,
        "modeled_partial_net_reward": modeled_partial_net_reward,
        "modeled_all_in_risk": modeled_all_in_risk,
        "modeled_full_net_rr": modeled_full_net_rr,
        "modeled_partial_net_rr": modeled_partial_net_rr,
        "modeled_net_rr": modeled_net_rr,
        "effective_net_rr": effective_net_rr,
        "is_eligible": is_eligible,
        "rejection_reason": rejection_reason,
        "partial_tp_enabled": p_tp_enabled,
        "partial_tp_r": p_tp_r,
        "partial_close_fraction": p_fraction,
        "details": {
            "entry_reference": ep,
            "stop_reference": sl,
            "tp_reference": tp,
            "partial_reference": partial_ref,
            "entry_fill": entry_fill,
            "stop_fill": stop_fill,
            "tp_fill": tp_fill,
            "partial_fill": partial_fill,
            "adverse_fraction": adverse,
            "effective_fee_rate": eff_fee,
            "entry_fee_unit": entry_fee_unit,
            "stop_fee_unit": stop_fee_unit,
            "tp_fee_unit": tp_fee_unit,
            "partial_fee_unit": partial_fee_unit,
            "unit_all_in_risk": unit_all_in_risk,
            "unit_full_net_reward": unit_full_net_reward,
            "unit_partial_net_reward": unit_partial_net_reward,
        },
    }
