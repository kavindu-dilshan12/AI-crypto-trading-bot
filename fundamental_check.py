from __future__ import annotations

from datetime import datetime, timezone

from config.settings import (
    BEA_API_KEY, BLS_API_KEY, CME_FEDWATCH_API_TOKEN, CME_FEDWATCH_API_URL,
    COINMARKETCAL_API_KEY, FMP_API_KEY, FRED_API_KEY, FUNDAMENTAL_ENABLED,
    FUNDAMENTAL_MODE, TRADING_ECONOMICS_API_KEY, CFTC_COT_ENABLED,
    CFTC_COT_APP_TOKEN, GDELT_NEWS_ENABLED,
)
from fundamental.engine import FundamentalEngine


def yn(value) -> str:
    return "YES" if bool(value) else "NO"


def main() -> None:
    print("=" * 86)
    print("FUNDAMENTAL PROVIDER / DATA HEALTH CHECK — NO TRADES ARE PLACED")
    print("=" * 86)
    print(f"Time UTC             : {datetime.now(timezone.utc).isoformat(timespec='seconds')}")
    print(f"Fundamental enabled  : {FUNDAMENTAL_ENABLED}")
    print(f"Fundamental mode     : {FUNDAMENTAL_MODE}")
    print("-" * 86)
    print("CONFIGURATION (values are never printed)")
    print(f"Trading Economics    : {yn(TRADING_ECONOMICS_API_KEY)}")
    print(f"FRED                 : {yn(FRED_API_KEY)}")
    print(f"BLS registration key : {yn(BLS_API_KEY)} (optional; public API works without one)")
    print(f"BEA                  : {yn(BEA_API_KEY)}")
    print(f"CoinMarketCal        : {yn(COINMARKETCAL_API_KEY)}")
    print(f"FMP                  : {yn(FMP_API_KEY)}")
    print(f"CME FedWatch licensed: {yn(CME_FEDWATCH_API_URL and CME_FEDWATCH_API_TOKEN)}")
    print(f"CFTC COT enabled     : {yn(CFTC_COT_ENABLED)} | App token {yn(CFTC_COT_APP_TOKEN)}")
    print(f"GDELT News enabled   : {yn(GDELT_NEWS_ENABLED)} | API key required: NO")
    print("-" * 86)

    engine = FundamentalEngine()
    try:
        snapshot = engine.refresh(live_price=None)
    except Exception as exc:
        print(f"Fundamental engine refresh failed: {exc}")
        raise SystemExit(1)

    print(engine.health_monitor.format_report())

    print("-" * 86)
    nxt = snapshot.get("next_event") or {}
    print(f"Macro signal          : {snapshot.get('signal')} | score {float(snapshot.get('score',0)):+.2f} | confidence {float(snapshot.get('confidence',0)):.2f}%")
    print(f"Data quality          : {float(snapshot.get('data_quality',0)):.1f}%")
    cot = snapshot.get("cot_context") or {}
    print(f"COT markets          : {len(cot.get('markets') or {})} | score {float(snapshot.get('cot_score', 0.0)):+.2f}")
    gdelt = snapshot.get("crypto_context", {}).get("gdelt_meta") or {}
    print(f"GDELT articles       : {gdelt.get('article_count', 0)}")
    if nxt:
        print(f"Next event            : {nxt.get('name')}")
        print(f"Release UTC           : {nxt.get('release_time')}")
        print(f"Importance            : {nxt.get('importance')}")
        print(f"Consensus / estimate  : {nxt.get('consensus')} / {nxt.get('estimate')}")
    else:
        print("Next event            : unavailable (unified calendar sources may be unconfigured/down)")

    rx = snapshot.get("reaction_summary") or {}
    counts = rx.get("counts") or {}
    print("-" * 86)
    print("ECONOMIC EVENT REACTION TRACKING (OBSERVE MODE)")
    print(f"Total observations    : {counts.get('total', 0)}")
    print(f"Completed             : {counts.get('completed', 0)}")
    print(f"Ready for calculation : {counts.get('ready', 0)}")
    print(f"Pending               : {counts.get('pending', 0)}")
    print(f"Missing data          : {counts.get('missing_data', 0)}")
    q_val = counts.get("data_quality_pct")
    q_str = f"{float(q_val):.1f}%" if q_val is not None else "N/A"
    print(f"Data quality          : {q_str}")
    upcoming_events = snapshot.get("upcoming_events") or []
    recent_events = snapshot.get("recent_events") or []
    print(f"Upcoming events       : {len(upcoming_events)}")
    print(f"Recent events         : {len(recent_events)}")
    recent_rx = rx.get("recent_completed") or []
    if recent_rx:
        print("Recent completed reactions:")
        for r in recent_rx[:3]:
            print(f"  - {r.get('name')} [{r.get('horizon')}]: {float(r.get('return_pct', 0)):+.2f}% | "
                  f"Dir: {r.get('directional_reaction')} | Provenance: {r.get('data_provenance')}")
    print("-" * 86)
    print(engine.history.format_reaction_report(horizon="1h"))
    print("=" * 86)
    print("This check only reads data and writes the local fundamental cache/journal. It never opens a trade.")


if __name__ == "__main__":
    main()
