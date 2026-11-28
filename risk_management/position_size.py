from decimal import Decimal, ROUND_DOWN
import math

from config.settings import (
    FEE_RATE,
    HARD_RISK_CEILING_PERCENT,
    MODELED_RISK_TARGET_PERCENT,
    RISK_SAFETY_BUFFER_PERCENT,
    SLIPPAGE_BPS,
    SLIPPAGE_ENABLED,
    SPREAD_BPS,
    SPREAD_ENABLED,
    TRADING_COSTS_ENABLED,
)


def calculate(
    balance,
    risk_percent=None,
    entry_price=0.0,
    stop_loss=0.0,
    *,
    signal: str = "BUY",
    trading_costs_enabled: bool | None = None,
    fee_rate: float | None = None,
    spread_enabled: bool | None = None,
    spread_bps: float | None = None,
    slippage_enabled: bool | None = None,
    slippage_bps: float | None = None,
    risk_ceiling_percent: float | None = None,
    risk_safety_buffer_percent: float | None = None,
    step_size: float | Decimal | None = None,
):
    """
    Calculate Position Size with safe step-size floor quantization and cost-aware cash/collateral cap (S6.4.1 Hardened).

    Applies Risk Policy R2 with Configurable Safety Buffer to BOTH BUY (Long) and SELL (Short) entries:
    1. Hard modeled risk ceiling: modeled maximum loss at initial stop-loss <= 2.00% equity.
    2. Default modeled risk target: 1.90% equity (when risk_safety_buffer_percent is specified or risk_percent is default).
    3. Quantized quantity never rounds up (floor quantization to step_size or 6 decimals).
    4. Conservative 1x simulated exposure: quantity bounded by available balance.
    5. Nonfinite, negative, or invalid inputs safely return 0.0.
    6. Post-quantization defense-in-depth: verifies exact all-in modeled risk <= target risk budget.
    """

    try:
        b = float(balance)
        ep = float(entry_price)
        sl = float(stop_loss)
    except (TypeError, ValueError, OverflowError):
        return 0.0

    if not (math.isfinite(b) and math.isfinite(ep) and math.isfinite(sl)):
        return 0.0

    if b <= 0 or ep <= 0 or sl <= 0:
        return 0.0

    risk_per_coin = abs(ep - sl)
    if risk_per_coin == 0:
        return 0.0

    # Risk Management Hardening (S6.4.1): Configurable safety buffer and hard ceiling
    try:
        raw_ceiling = HARD_RISK_CEILING_PERCENT if risk_ceiling_percent is None else float(risk_ceiling_percent)
    except (TypeError, ValueError, OverflowError):
        return 0.0

    if not math.isfinite(raw_ceiling) or raw_ceiling <= 0.0:
        return 0.0

    # Determine risk target percentage
    if risk_percent is None:
        target_rp = float(MODELED_RISK_TARGET_PERCENT)
    else:
        try:
            target_rp = float(risk_percent)
        except (TypeError, ValueError, OverflowError):
            return 0.0

    if not math.isfinite(target_rp) or target_rp <= 0.0:
        return 0.0

    # Apply safety buffer if specified or configured
    if risk_safety_buffer_percent is not None:
        try:
            buf = float(risk_safety_buffer_percent)
        except (TypeError, ValueError, OverflowError):
            return 0.0
        if not math.isfinite(buf) or buf < 0.0 or buf >= raw_ceiling:
            return 0.0
        target_rp = min(target_rp, raw_ceiling - buf)

    # Strictly enforce hard risk ceiling
    target_rp = min(target_rp, raw_ceiling)
    if target_rp <= 0.0:
        return 0.0

    risk_amount = b * (target_rp / 100.0)
    ceiling_amount = b * (raw_ceiling / 100.0)
    raw_size = risk_amount / risk_per_coin

    if not math.isfinite(raw_size) or raw_size <= 0:
        return 0.0

    side = str(signal or "BUY").strip().upper()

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
        return 0.0

    if not (math.isfinite(f_rate) and math.isfinite(sp_bps) and math.isfinite(sl_bps)):
        return 0.0
    if f_rate < 0.0 or sp_bps < 0.0 or sl_bps < 0.0:
        return 0.0

    half_spread = (sp_bps / 20000.0) if sp_enabled else 0.0
    slip_frac = (sl_bps / 10000.0) if sl_enabled else 0.0
    adverse_fraction = half_spread + slip_frac
    effective_fee_rate = f_rate if tc_enabled else 0.0

    # Step size configuration (defaults to 6 decimals)
    step_d = Decimal(str(step_size)) if step_size is not None else Decimal("0.000001")
    if step_d <= 0:
        step_d = Decimal("0.000001")

    # Risk Policy R2: Cost-aware sizing cap applies to both Long (BUY) and Short (SELL) entries.
    if side == "BUY" and sl < ep:
        expected_entry_fill = round(ep * (1.0 + adverse_fraction), 8)
        expected_stop_fill = round(sl * (1.0 - adverse_fraction), 8)
        if not math.isfinite(expected_entry_fill) or expected_entry_fill <= 0.0:
            return 0.0
        if not math.isfinite(expected_stop_fill) or expected_stop_fill <= 0.0:
            return 0.0
        if expected_stop_fill >= expected_entry_fill:
            return 0.0

        # R2 All-in stop-loss risk per unit: price drop + entry commission + exit commission
        price_loss_per_unit = expected_entry_fill - expected_stop_fill
        entry_fee_per_unit = expected_entry_fill * effective_fee_rate
        exit_fee_per_unit = expected_stop_fill * effective_fee_rate
        all_in_risk_per_unit = price_loss_per_unit + entry_fee_per_unit + exit_fee_per_unit

        if not math.isfinite(all_in_risk_per_unit) or all_in_risk_per_unit <= 0.0:
            return 0.0

        raw_risk_size = risk_amount / all_in_risk_per_unit
        if not math.isfinite(raw_risk_size) or raw_risk_size <= 0.0:
            return 0.0

        cost_per_unit = expected_entry_fill * (1.0 + effective_fee_rate)
        if not math.isfinite(cost_per_unit) or cost_per_unit <= 0.0:
            return 0.0

        raw_affordable_size = b / cost_per_unit
        if not math.isfinite(raw_affordable_size) or raw_affordable_size <= 0.0:
            return 0.0

        target_raw = min(raw_risk_size, raw_affordable_size)

    elif side == "SELL" and sl > ep:
        # SHORT: Entry is selling at bid - slip; Stop exit is buying back at ask + slip
        expected_entry_fill = round(ep * (1.0 - adverse_fraction), 8)
        expected_stop_fill = round(sl * (1.0 + adverse_fraction), 8)
        if not math.isfinite(expected_entry_fill) or expected_entry_fill <= 0.0:
            return 0.0
        if not math.isfinite(expected_stop_fill) or expected_stop_fill <= 0.0:
            return 0.0
        if expected_stop_fill <= expected_entry_fill:
            return 0.0

        # R2 All-in stop-loss risk per unit: price rise + entry commission + exit commission
        price_loss_per_unit = expected_stop_fill - expected_entry_fill
        entry_fee_per_unit = expected_entry_fill * effective_fee_rate
        exit_fee_per_unit = expected_stop_fill * effective_fee_rate
        all_in_risk_per_unit = price_loss_per_unit + entry_fee_per_unit + exit_fee_per_unit

        if not math.isfinite(all_in_risk_per_unit) or all_in_risk_per_unit <= 0.0:
            return 0.0

        raw_risk_size = risk_amount / all_in_risk_per_unit
        if not math.isfinite(raw_risk_size) or raw_risk_size <= 0.0:
            return 0.0

        # 1x simulated exposure collateral requirement
        cost_per_unit = expected_entry_fill * (1.0 + effective_fee_rate)
        if not math.isfinite(cost_per_unit) or cost_per_unit <= 0.0:
            return 0.0

        raw_affordable_size = b / cost_per_unit
        if not math.isfinite(raw_affordable_size) or raw_affordable_size <= 0.0:
            return 0.0

        target_raw = min(raw_risk_size, raw_affordable_size)

    else:
        target_raw = raw_size

    dec_size = Decimal(str(target_raw))
    # Step-size floor quantization (always round down, never round up)
    quantized = (dec_size // step_d) * step_d
    qty = float(quantized)

    # Extra defense-in-depth: recalculate exact cash affordability AND all-in stop-loss risk
    # Ensure post-quantization modeled risk <= target risk budget AND <= hard ceiling
    if side == "BUY" and sl < ep and qty > 0:
        while qty > 0:
            executed_notional = expected_entry_fill * qty
            entry_fee = round(executed_notional * effective_fee_rate, 8) if tc_enabled else 0.0
            total_required = executed_notional + entry_fee

            exit_notional = expected_stop_fill * qty
            exit_fee = round(exit_notional * effective_fee_rate, 8) if tc_enabled else 0.0
            gross_loss = (expected_entry_fill - expected_stop_fill) * qty
            modeled_loss = round(gross_loss + entry_fee + exit_fee, 8)

            if (
                round(total_required, 8) <= round(b, 8)
                and round(modeled_loss, 8) <= round(risk_amount, 8)
                and round(modeled_loss, 8) <= round(ceiling_amount, 8)
            ):
                break
            qty = float(Decimal(str(qty)) - step_d)

    elif side == "SELL" and sl > ep and qty > 0:
        while qty > 0:
            executed_notional = expected_entry_fill * qty
            entry_fee = round(executed_notional * effective_fee_rate, 8) if tc_enabled else 0.0
            total_required = executed_notional + entry_fee

            exit_notional = expected_stop_fill * qty
            exit_fee = round(exit_notional * effective_fee_rate, 8) if tc_enabled else 0.0
            gross_loss = (expected_stop_fill - expected_entry_fill) * qty
            modeled_loss = round(gross_loss + entry_fee + exit_fee, 8)

            if (
                round(total_required, 8) <= round(b, 8)
                and round(modeled_loss, 8) <= round(risk_amount, 8)
                and round(modeled_loss, 8) <= round(ceiling_amount, 8)
            ):
                break
            qty = float(Decimal(str(qty)) - step_d)

    return max(0.0, qty)
