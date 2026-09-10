from __future__ import annotations

from copy import deepcopy

from . import elliott, fibonacci, fvg, liquidity, market_structure, order_flow
from .common import score_signal


_COMPONENT_WEIGHTS = {
    "structure_4h": 0.18,
    "structure_1h": 0.22,
    "liquidity_1h": 0.18,
    "liquidity_15m": 0.10,
    "fibonacci_1h": 0.10,
    "fvg_15m": 0.07,
    "order_flow_5m": 0.10,
    "elliott_1h": 0.05,
}


def _empty_component() -> dict:
    return {"signal": "HOLD", "score": 0.0, "confidence": 0.0, "reasons": []}


def _run(mtf_data: dict, tf: str, fn) -> dict:
    df = mtf_data.get(tf)
    if df is None or df.empty:
        return _empty_component()
    try:
        return fn(df)
    except Exception as exc:
        return {**_empty_component(), "error": str(exc)}


def analyze(mtf_data: dict) -> dict:
    """Analyze completed candles using price-action / liquidity confluence.

    Components are intentionally independent of the classic EMA/MACD/RSI
    strategy.  The aggregate therefore acts as a useful second opinion rather
    than simply re-counting the same indicators.
    """
    components = {
        "structure_4h": _run(mtf_data, "4h", market_structure.analyze),
        "structure_1h": _run(mtf_data, "1h", market_structure.analyze),
        "liquidity_1h": _run(mtf_data, "1h", liquidity.analyze),
        "liquidity_15m": _run(mtf_data, "15m", liquidity.analyze),
        "fibonacci_1h": _run(mtf_data, "1h", fibonacci.analyze),
        "fvg_15m": _run(mtf_data, "15m", fvg.analyze),
        "order_flow_5m": _run(mtf_data, "5m", order_flow.analyze),
        "elliott_1h": _run(mtf_data, "1h", elliott.analyze),
    }

    weighted = 0.0
    available_weight = 0.0
    bullish = []
    bearish = []
    warnings = []

    for name, result in components.items():
        weight = _COMPONENT_WEIGHTS[name]
        if result.get("error"):
            warnings.append(f"{name}: {result['error']}")
            continue
        score = float(result.get("score", 0.0) or 0.0)
        weighted += score * weight
        available_weight += weight
        if score >= 20:
            bullish.append(name)
        elif score <= -20:
            bearish.append(name)

    aggregate_score = weighted / available_weight if available_weight > 0 else 0.0
    aggregate_score = max(-100.0, min(100.0, aggregate_score))
    signal, raw_confidence = score_signal(aggregate_score, threshold=18.0)

    # Agreement coverage matters: a single strong component should not produce
    # an artificially high confidence number.
    directional_count = len(bullish) + len(bearish)
    if signal == "BUY":
        agreement = len(bullish) / directional_count if directional_count else 0.0
    elif signal == "SELL":
        agreement = len(bearish) / directional_count if directional_count else 0.0
    else:
        agreement = 0.0
    confidence = min(100.0, raw_confidence * 0.65 + agreement * 100.0 * 0.35)

    reasons: list[str] = []
    for name, result in components.items():
        if result.get("signal") == signal and signal in {"BUY", "SELL"}:
            for reason in result.get("reasons", [])[:2]:
                reasons.append(f"{name}: {reason}")
    if not reasons:
        reasons.append("advanced components are mixed or neutral")

    return {
        "signal": signal,
        "score": round(aggregate_score, 2),
        "confidence": round(confidence, 2),
        "bullish_components": bullish,
        "bearish_components": bearish,
        "reasons": reasons[:8],
        "warnings": warnings,
        "components": components,
        "method_note": (
            "ICT-style concepts are implemented as objective liquidity sweeps, confirmed market structure, "
            "fair-value gaps and Fibonacci confluence. Order flow is an OHLCV proxy, not a true price-level footprint."
        ),
    }


def apply_to_decision(
    decision: dict,
    advanced: dict,
    *,
    mode: str = "OBSERVE",
    block_opposite_confidence: float = 65.0,
    confirm_bonus_max: float = 8.0,
) -> dict:
    """Optionally apply advanced confluence without ever forcing a new side.

    OBSERVE: no trading impact; collect/display/journal only.
    GATE: a strong opposite advanced signal can turn BUY/SELL into HOLD.
    WEIGHT: matching confluence can add a small confidence bonus; strong
            opposition can subtract it, but cannot flip direction.
    """
    out = deepcopy(decision)
    mode = str(mode or "OBSERVE").strip().upper()
    if mode not in {"OBSERVE", "GATE", "WEIGHT"}:
        mode = "OBSERVE"

    side = str(out.get("signal", "HOLD")).upper()
    adv_side = str(advanced.get("signal", "HOLD")).upper()
    adv_conf = float(advanced.get("confidence", 0.0) or 0.0)
    out["advanced_mode"] = mode
    out["advanced_signal"] = adv_side
    out["advanced_confidence"] = adv_conf

    if side not in {"BUY", "SELL"}:
        return out

    opposite = adv_side in {"BUY", "SELL"} and adv_side != side
    matching = adv_side == side

    if mode == "GATE" and opposite and adv_conf >= float(block_opposite_confidence):
        original = out.get("reason", "")
        out["signal"] = "HOLD"
        out["confidence"] = min(float(out.get("confidence", 0.0) or 0.0), 49.0)
        out["reason"] = (
            f"{original} Advanced liquidity/price-action gate blocked {side}: "
            f"{adv_side} confluence {adv_conf:.1f}%."
        ).strip()
    elif mode == "WEIGHT":
        confidence = float(out.get("confidence", 0.0) or 0.0)
        bonus = min(float(confirm_bonus_max), adv_conf / 100.0 * float(confirm_bonus_max))
        if matching:
            out["confidence"] = min(100.0, confidence + bonus)
            out["reason"] = (out.get("reason", "") + f" Advanced confluence confirms {side} (+{bonus:.1f} confidence).").strip()
        elif opposite:
            out["confidence"] = max(0.0, confidence - bonus)
            out["reason"] = (out.get("reason", "") + f" Advanced confluence opposes {side} (-{bonus:.1f} confidence).").strip()

    return out
