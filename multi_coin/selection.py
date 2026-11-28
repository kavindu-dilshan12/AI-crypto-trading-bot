"""Multi-symbol scanner helpers; original S6.3 signal/risk gates remain authoritative."""
from __future__ import annotations

from decimal import Decimal, ROUND_DOWN, ROUND_UP
import math

from api.market_data import get_candles
from config.settings import CANDLE_LIMIT, DATA_TIMEFRAMES, PRIMARY_MAX_AGE_SECONDS
from execution.safety import can_execute
from indicators.engine import calculate_all
from risk_management.position_size import calculate as position_size
from risk_management.risk_reward import calculate as risk_reward
from .watchlist import parse_symbols

def fetch_symbol_candles(symbol: str) -> dict:
    """Read public CLOSED candles independently; never write the BTC-only SQLite collector."""
    data = {}
    for tf in DATA_TIMEFRAMES:
        df = get_candles(symbol=symbol, interval=tf, limit=CANDLE_LIMIT, closed_only=True)
        if df is None or df.empty:
            continue
        calculated = calculate_all(df)
        if calculated is not None and not calculated.empty:
            data[tf] = calculated
    if "1h" not in data:
        raise RuntimeError(f"{symbol}: no completed 1h candles")
    return data


def load_symbol_rules(symbol: str) -> dict:
    """Public Binance symbol filters; fail closed if symbol or filters are unknown."""
    from api.binance_client import market_client
    info = market_client.get_symbol_info(symbol)
    if not info or info.get("status") != "TRADING":
        raise ValueError(f"{symbol}: symbol unavailable for spot market-data validation")
    if not info.get("isSpotTradingAllowed", True):
        raise ValueError(f"{symbol}: not a spot symbol")
    filters = {f.get("filterType"): f for f in info.get("filters", [])}
    lot = filters.get("LOT_SIZE") or {}
    price = filters.get("PRICE_FILTER") or {}
    notion = filters.get("NOTIONAL") or filters.get("MIN_NOTIONAL") or {}
    step = Decimal(str(lot.get("stepSize", "0")))
    tick = Decimal(str(price.get("tickSize", "0")))
    min_qty = Decimal(str(lot.get("minQty", "0")))
    min_notional = Decimal(str(notion.get("minNotional", "0")))
    if step <= 0 or tick <= 0 or min_qty <= 0 or min_notional <= 0:
        raise ValueError(f"{symbol}: missing public lot/price/notional filters")
    return {"step": step, "tick": tick, "min_qty": min_qty, "min_notional": min_notional}


def _step_round(value: Decimal, step: Decimal, rounding: str) -> Decimal:
    return (value / step).to_integral_value(rounding=rounding) * step


def build_paper_plan(symbol: str, signal: str, confidence: float, price: float, balance: float,
                     paper, rules: dict, risk_percent: float, reward_multiple: float) -> dict:
    """Original 2%-distance, R2 cost-aware 1x sizing, with per-symbol exchange precision.

    This does NOT claim that gaps or execution losses cannot exceed the modeled cap.
    """
    side = signal.upper()
    if side not in {"BUY", "SELL"} or not math.isfinite(price) or price <= 0:
        raise ValueError("Invalid signal or market price")
    if not math.isfinite(balance) or balance <= 0 or not 0 < risk_percent <= 2.0:
        raise ValueError("Invalid balance or risk cap (maximum 2%).")
    tick, step = rules["tick"], rules["step"]
    entry = Decimal(str(price))
    distance = entry * Decimal(str(risk_percent)) / Decimal("100")
    reward = distance * Decimal(str(reward_multiple))
    if side == "BUY":
        stop = _step_round(entry - distance, tick, ROUND_UP)
        target = _step_round(entry + reward, tick, ROUND_DOWN)
    else:
        stop = _step_round(entry + distance, tick, ROUND_DOWN)
        target = _step_round(entry - reward, tick, ROUND_UP)
    if stop <= 0 or target <= 0 or (side == "BUY" and not stop < entry < target) or (side == "SELL" and not target < entry < stop):
        raise ValueError(f"{symbol}: stop/target cannot be represented at tick precision")
    # S6.4.1 Hardened Modeled Risk Target
    from config.settings import HARD_RISK_CEILING_PERCENT, RISK_SAFETY_BUFFER_PERCENT
    target_rp = min(float(risk_percent), HARD_RISK_CEILING_PERCENT - RISK_SAFETY_BUFFER_PERCENT, HARD_RISK_CEILING_PERCENT)
    target_budget = balance * (target_rp / 100.0)
    hard_ceiling_budget = balance * (HARD_RISK_CEILING_PERCENT / 100.0)

    qty = position_size(balance, target_rp, price, float(stop), signal=side,
                        trading_costs_enabled=paper.trading_costs_enabled, fee_rate=paper.fee_rate,
                        spread_enabled=paper.spread_enabled, spread_bps=paper.spread_bps,
                        slippage_enabled=paper.slippage_enabled, slippage_bps=paper.slippage_bps,
                        step_size=step)
    qty_d = _step_round(Decimal(str(qty)), step, ROUND_DOWN)
    if qty_d < rules["min_qty"] or qty_d * entry < rules["min_notional"]:
        raise ValueError(f"{symbol}: below Binance quantity/minimum notional filters")

    half_spread = (paper.spread_bps / 20000.0) if paper.spread_enabled else 0.0
    slip_frac = (paper.slippage_bps / 10000.0) if paper.slippage_enabled else 0.0
    adverse = half_spread + slip_frac
    eff_fee = paper.fee_rate if paper.trading_costs_enabled else 0.0

    if side == "BUY":
        p_entry = round(float(price) * (1.0 + adverse), 8)
        p_stop = round(float(stop) * (1.0 - adverse), 8)
        unit_risk = (p_entry - p_stop) + (p_entry * eff_fee) + (p_stop * eff_fee)
    else:
        p_entry = round(float(price) * (1.0 - adverse), 8)
        p_stop = round(float(stop) * (1.0 + adverse), 8)
        unit_risk = (p_stop - p_entry) + (p_entry * eff_fee) + (p_stop * eff_fee)

    modeled_loss = float(qty_d) * unit_risk
    if modeled_loss > (target_budget + 1e-6) or modeled_loss > (hard_ceiling_budget + 1e-6):
        raise ValueError(
            f"{symbol}: post-rounding modeled risk ({modeled_loss:.4f} USDT) exceeds permitted risk budget "
            f"({target_budget:.4f} USDT, {target_rp:.2f}%) or ceiling ({hard_ceiling_budget:.4f} USDT)"
        )

    # S6.4.2 Pre-Entry Net Risk-to-Reward Validation
    from config.settings import PARTIAL_CLOSE_FRACTION, PARTIAL_TP_R
    from risk_management.risk_reward import calculate_net_rr

    p_tp_enabled = getattr(paper, "partial_tp_enabled", False)
    p_tp_r = getattr(paper, "partial_tp_r", PARTIAL_TP_R)
    p_frac = getattr(paper, "partial_close_fraction", PARTIAL_CLOSE_FRACTION)

    net_rr_res = calculate_net_rr(
        entry_price=price,
        stop_loss=float(stop),
        take_profit=float(target),
        signal=side,
        position_size=float(qty_d),
        trading_costs_enabled=paper.trading_costs_enabled,
        fee_rate=paper.fee_rate,
        spread_enabled=paper.spread_enabled,
        spread_bps=paper.spread_bps,
        slippage_enabled=paper.slippage_enabled,
        slippage_bps=paper.slippage_bps,
        partial_tp_enabled=p_tp_enabled,
        partial_tp_r=p_tp_r,
        partial_close_fraction=p_frac,
    )

    if not net_rr_res["is_eligible"]:
        raise ValueError(f"{symbol}: Net RR gate rejected entry: {net_rr_res['rejection_reason']}")

    rr = net_rr_res["reference_rr"]
    allowed, reason = can_execute(
        signal=side,
        confidence=confidence,
        entry_price=price,
        stop_loss=float(stop),
        take_profit=float(target),
        position_size=float(qty_d),
        risk_reward=rr,
        modeled_net_rr=net_rr_res["effective_net_rr"],
        balance=balance,
        risk_percent=target_rp,
        trading_costs_enabled=paper.trading_costs_enabled,
        fee_rate=paper.fee_rate,
        spread_enabled=paper.spread_enabled,
        spread_bps=paper.spread_bps,
        slippage_enabled=paper.slippage_enabled,
        slippage_bps=paper.slippage_bps,
        partial_tp_enabled=p_tp_enabled,
        partial_tp_r=p_tp_r,
        partial_close_fraction=p_frac,
    )
    if not allowed:
        raise ValueError(f"{symbol}: safety gate rejected entry: {reason}")
    return {
        "signal": side,
        "entry": price,
        "stop_loss": float(stop),
        "take_profit": float(target),
        "position_size": float(qty_d),
        "risk_reward": rr,
        "reference_rr": net_rr_res["reference_rr"],
        "executed_gross_rr": net_rr_res["executed_gross_rr"],
        "modeled_net_rr": net_rr_res["effective_net_rr"],
        "modeled_full_net_rr": net_rr_res["modeled_full_net_rr"],
        "modeled_partial_net_rr": net_rr_res["modeled_partial_net_rr"],
        "modeled_all_in_risk": net_rr_res["modeled_all_in_risk"],
        "modeled_net_reward": net_rr_res["modeled_partial_net_reward" if p_tp_enabled else "modeled_full_net_reward"],
        "risk_percent": risk_percent,
    }


def rank_candidates(rows: list[dict], *, allow_short: bool = True) -> list[dict]:
    """Same S6.3 confidence scale across symbols; deterministic tie-break.

    Only fresh, confirmed directional signals are ranked. Ranking is not a
    profitability prediction and cannot bypass risk/entry confirmation.
    """
    eligible = []
    for row in rows:
        decision = row.get("decision") or {}
        side = str(decision.get("signal", "HOLD")).upper()
        confidence = float(decision.get("confidence", 0) or 0)
        if not row.get("data_fresh") or side not in {"BUY", "SELL"}:
            continue
        if side == "SELL" and not allow_short:
            continue
        if not math.isfinite(confidence) or confidence < 0:
            continue
        eligible.append(row)
    return sorted(eligible, key=lambda r: (
        -float(r["decision"].get("confidence", 0)),
        -abs(float((r.get("market") or {}).get("total", 0) or 0)),
        r["symbol"],
    ))
