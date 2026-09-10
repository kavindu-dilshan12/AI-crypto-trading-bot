from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

from collector.database import load_candles
from config.settings import ADVANCED_SIGNALS_CSV_FILE, DATA_DIR

OUTPUT_JSON = DATA_DIR / "advanced_review.json"


def _pct(a: float, b: float) -> float:
    if a == 0:
        return 0.0
    return (b / a - 1.0) * 100.0


def review(signals_csv: Path = ADVANCED_SIGNALS_CSV_FILE, output_json: Path = OUTPUT_JSON) -> dict:
    path = Path(signals_csv)
    if not path.exists() or path.stat().st_size == 0:
        report = {
            "status": "NO_DATA",
            "message": "No advanced_signals.csv data yet. Run the paper bot in OBSERVE mode first.",
            "samples": 0,
        }
        output_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report

    signals = pd.read_csv(path)
    required = {"primary_candle_time", "advanced_signal", "advanced_score", "advanced_confidence"}
    missing = required - set(signals.columns)
    if missing:
        raise RuntimeError("Advanced signal CSV is missing columns: " + ", ".join(sorted(missing)))

    signals["primary_candle_time"] = pd.to_datetime(signals["primary_candle_time"], utc=True, errors="coerce")
    signals = signals.dropna(subset=["primary_candle_time"]).copy()
    # Bot logs once per analysis cycle.  Keep one observation per completed 1h
    # candle so a quiet hour is not overweighted simply because it was polled
    # more times.
    signals = signals.sort_values("timestamp" if "timestamp" in signals.columns else "primary_candle_time")
    signals = signals.drop_duplicates(subset=["primary_candle_time"], keep="last")
    signals["advanced_signal"] = signals["advanced_signal"].astype(str).str.upper().str.strip()
    signals = signals[signals["advanced_signal"].isin(["BUY", "SELL"])].copy()

    candles = load_candles("1h", limit=50000)
    if candles is None or candles.empty:
        raise RuntimeError("No 1h candle history available for advanced review.")
    candles = candles.copy()
    candles["Open Time"] = pd.to_datetime(candles["Open Time"], utc=True, errors="coerce")
    candles["Close"] = pd.to_numeric(candles["Close"], errors="coerce")
    candles = candles.dropna(subset=["Open Time", "Close"]).sort_values("Open Time").drop_duplicates("Open Time").reset_index(drop=True)
    index_by_time = {ts: i for i, ts in enumerate(candles["Open Time"])}

    rows = []
    for _, signal_row in signals.iterrows():
        ts = signal_row["primary_candle_time"]
        idx = index_by_time.get(ts)
        if idx is None:
            continue
        start = float(candles.iloc[idx]["Close"])
        side = signal_row["advanced_signal"]
        record = {
            "time": ts.isoformat(),
            "signal": side,
            "score": float(signal_row.get("advanced_score", 0.0) or 0.0),
            "confidence": float(signal_row.get("advanced_confidence", 0.0) or 0.0),
        }
        for horizon in (1, 4):
            j = idx + horizon
            if j >= len(candles):
                continue
            end = float(candles.iloc[j]["Close"])
            raw_return = _pct(start, end)
            signed_return = raw_return if side == "BUY" else -raw_return
            record[f"forward_{horizon}h_pct"] = raw_return
            record[f"signed_{horizon}h_pct"] = signed_return
            record[f"hit_{horizon}h"] = signed_return > 0
        rows.append(record)

    def horizon_stats(horizon: int) -> dict:
        key = f"signed_{horizon}h_pct"
        valid = [r for r in rows if key in r]
        if not valid:
            return {"samples": 0, "hit_rate": 0.0, "mean_signed_return_pct": 0.0, "median_signed_return_pct": 0.0}
        signed = pd.Series([r[key] for r in valid], dtype="float64")
        hits = sum(bool(r[f"hit_{horizon}h"]) for r in valid)
        return {
            "samples": len(valid),
            "hit_rate": round(hits / len(valid) * 100.0, 2),
            "mean_signed_return_pct": round(float(signed.mean()), 4),
            "median_signed_return_pct": round(float(signed.median()), 4),
        }

    count = len(rows)
    report = {
        "status": "ENOUGH_FOR_EARLY_REVIEW" if count >= 20 else "INSUFFICIENT_SAMPLE",
        "message": (
            "This is an observational forward-outcome review, not a profitability proof. "
            "Keep advanced mode OBSERVE until enough live paper samples are collected."
        ),
        "samples": count,
        "1h": horizon_stats(1),
        "4h": horizon_stats(4),
        "rows": rows[-200:],
    }
    output_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def _print(report: dict) -> None:
    print("=" * 72)
    print("ADVANCED CONFLUENCE — OBSERVATIONAL REVIEW")
    print("=" * 72)
    print(f"Status            : {report.get('status')}")
    print(f"Directional samples: {report.get('samples', 0)}")
    for horizon in ("1h", "4h"):
        stats = report.get(horizon, {})
        print(
            f"{horizon} outcome        : n={stats.get('samples', 0)} | "
            f"hit {stats.get('hit_rate', 0.0):.2f}% | "
            f"mean signed {stats.get('mean_signed_return_pct', 0.0):+.4f}%"
        )
    print(f"Report            : {OUTPUT_JSON}")
    print(report.get("message", ""))


def main() -> None:
    parser = argparse.ArgumentParser(description="Review advanced OBSERVE-mode signals against later 1h closes")
    parser.parse_args()
    _print(review())


if __name__ == "__main__":
    main()
