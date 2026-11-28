from __future__ import annotations

import math
import re


def number(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace(",", "").strip()
    m = re.search(r"[-+]?\d+(?:\.\d+)?", text)
    return float(m.group(0)) if m else None


def classify_event(name: str) -> tuple[str, float, int]:
    """Return (category, scale, btc_sign_for_positive_surprise).

    sign -1 means a hotter/stronger positive surprise is usually hawkish / BTC
    negative in the short macro reaction model; +1 is the mirror. This is a
    context model, not a claim that every release moves BTC the same way.
    """
    n = (name or "").lower()
    if any(k in n for k in ("core cpi", "consumer price", "cpi", "core pce", "pce price", "ppi", "inflation")):
        return "INFLATION", 0.20, -1
    if any(k in n for k in ("non farm", "nonfarm", "payroll", "average hourly", "wage")):
        return "EMPLOYMENT_HOT", 75.0 if "payroll" in n or "nonfarm" in n else 0.20, -1
    if "unemployment" in n or "jobless rate" in n:
        return "UNEMPLOYMENT", 0.20, +1
    if any(k in n for k in ("jobless claims", "unemployment claims")):
        return "CLAIMS", 25.0, +1
    if any(k in n for k in ("fed interest rate", "federal funds", "interest rate decision", "fomc")):
        return "FED", 0.25, -1
    if any(k in n for k in ("gdp", "retail sales", "ism", "pmi")):
        return "GROWTH", 0.50, -1
    return "OTHER", 1.0, 0


def importance_value(raw) -> int:
    if isinstance(raw, (int, float)):
        return max(0, min(3, int(raw)))
    s = str(raw or "").lower()
    if "high" in s: return 3
    if "medium" in s: return 2
    if "low" in s: return 1
    try: return max(0, min(3, int(float(s))))
    except Exception: return 0


def event_score(event: dict, *, pre_release: bool) -> dict:
    name = str(event.get("Event") or event.get("event") or event.get("title") or "")
    category, scale, sign = classify_event(name)
    consensus = number(event.get("Forecast") if "Forecast" in event else event.get("forecast"))
    te_forecast = number(event.get("TEForecast") if "TEForecast" in event else event.get("te_forecast"))
    actual = number(event.get("Actual") if "Actual" in event else event.get("actual"))
    previous = number(event.get("Previous") if "Previous" in event else event.get("previous"))
    importance = importance_value(event.get("Importance") if "Importance" in event else event.get("importance"))

    reference = consensus
    observed = (te_forecast if te_forecast is not None else previous) if pre_release else actual
    if observed is None or reference is None or sign == 0:
        return {"name": name, "category": category, "score": 0.0, "confidence": 0.0, "consensus": consensus,
                "estimate": te_forecast, "actual": actual, "previous": previous, "importance": importance, "reason": "insufficient structured surprise data"}
    z = (observed - reference) / max(abs(scale), 1e-9)
    z = max(-3.0, min(3.0, z))
    score = max(-100.0, min(100.0, sign * z * 33.3333))
    confidence = min(95.0, abs(z) * 30.0 + importance * 8.0)
    label = "pre-release estimate vs consensus" if pre_release else "actual vs consensus"
    return {"name": name, "category": category, "score": score, "confidence": confidence, "consensus": consensus,
            "estimate": te_forecast, "actual": actual, "previous": previous, "importance": importance,
            "reason": f"{label}: {observed} vs {reference}"}


def news_risk_score(items: list[dict]) -> tuple[float, list[str]]:
    negative = ("hack", "exploit", "breach", "lawsuit", "ban", "crackdown", "liquidation", "insolv", "bankrupt", "depeg", "outage")
    positive = ("approval", "approved", "adoption", "launch", "inflow", "reserve", "partnership")
    score = 0.0; reasons = []
    for item in items[:30]:
        text = " ".join(str(item.get(k, "")) for k in ("title", "text", "description")).lower()
        neg = sum(1 for k in negative if k in text); pos = sum(1 for k in positive if k in text)
        if neg or pos:
            delta = (pos - neg) * 6.0
            score += delta
            reasons.append(str(item.get("title") or item.get("name") or "crypto news")[:120])
    return max(-30.0, min(30.0, score)), reasons[:5]
