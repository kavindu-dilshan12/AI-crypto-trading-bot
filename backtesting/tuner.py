from __future__ import annotations

import argparse
from dataclasses import asdict
import itertools
import json
from math import isfinite

import pandas as pd

from backtesting.engine import default_settings, prepare_data, run, _choose_execution_tf
from config.settings import BACKTEST_INITIAL_BALANCE, BACKTEST_LIMIT, BACKTEST_TUNING_JSON


def _score(report: dict) -> float:
    trades = int(report.get("trades", 0))
    if trades <= 0:
        return -1e9
    pf = float(report.get("profit_factor", 0.0))
    if not isfinite(pf):
        pf = 3.0
    pf = min(pf, 3.0)
    roi = float(report.get("profit", 0.0))
    dd = float(report.get("max_drawdown", 0.0))
    avg_r = float(report.get("average_r", 0.0))
    sample_factor = min(1.0, trades / 20.0)
    return (roi - 0.50 * dd + 2.0 * avg_r + pf) * sample_factor


def _safe(value):
    if isinstance(value, dict):
        return {k: _safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_safe(v) for v in value]
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, float) and not isfinite(value):
        return "inf" if value > 0 else "-inf"
    return value


def main(limit: int = BACKTEST_LIMIT) -> dict:
    print("Preparing data once for train/validation tuning...")
    data = prepare_data(limit=limit)
    execution_tf = _choose_execution_tf(data)
    execution = data[execution_tf].sort_values("Open Time").reset_index(drop=True)
    if len(execution) < 200:
        raise RuntimeError("Need at least 200 execution candles for train/validation tuning.")

    split_index = max(100, int(len(execution) * 0.70))
    split_time = pd.Timestamp(execution.iloc[split_index]["Open Time"])
    start_time = pd.Timestamp(execution.iloc[0]["Open Time"])
    end_time = pd.Timestamp(execution.iloc[-1]["Open Time"]) + pd.Timedelta(minutes=5 if execution_tf == "5m" else 15 if execution_tf == "15m" else 60)

    # Small, deliberate grid: enough to compare conservative entry/trailing
    # behavior without turning the tool into a brute-force overfitting engine.
    candidates = []
    for confirm_atr, trailing_trigger, trailing_distance in itertools.product(
        (0.03, 0.05, 0.08),
        (1.25, 1.50),
        (0.50, 0.75),
    ):
        settings = default_settings(
            entry_confirm_atr=confirm_atr,
            trailing_trigger_r=trailing_trigger,
            trailing_distance_r=trailing_distance,
        )
        train = run(
            data,
            settings=settings,
            initial_balance=BACKTEST_INITIAL_BALANCE,
            quiet=True,
            save_outputs=False,
            start_time=start_time,
            end_time=split_time,
        )
        report = train["report"]
        candidates.append({
            "score": _score(report),
            "settings": asdict(settings),
            "train_report": report,
        })

    candidates.sort(key=lambda item: item["score"], reverse=True)
    best = candidates[0]
    best_settings = default_settings(**best["settings"])
    validation = run(
        data,
        settings=best_settings,
        initial_balance=BACKTEST_INITIAL_BALANCE,
        quiet=True,
        save_outputs=False,
        start_time=split_time,
        end_time=end_time,
    )

    train_sample_ok = int(best["train_report"].get("trades", 0)) >= 10
    validation_sample_ok = int(validation["report"].get("trades", 0)) >= 5
    sample_status = "ENOUGH_SAMPLE" if train_sample_ok and validation_sample_ok else "INSUFFICIENT_SAMPLE"

    payload = {
        "status": sample_status,
        "method": "70% chronological train / 30% chronological validation; live config is NOT auto-modified.",
        "execution_timeframe": execution_tf,
        "train_start": start_time,
        "validation_start": split_time,
        "validation_end": end_time,
        "best_settings": best["settings"],
        "train_report": best["train_report"],
        "validation_report": validation["report"],
        "top_candidates": candidates[:5],
    }
    BACKTEST_TUNING_JSON.write_text(json.dumps(_safe(payload), indent=2), encoding="utf-8")

    print("=" * 72)
    print("BACKTEST TUNER — CHRONOLOGICAL TRAIN / VALIDATION")
    print("=" * 72)
    print(f"Execution TF      : {execution_tf}")
    print(f"Train period ends : {split_time}")
    print(f"Sample status     : {sample_status}")
    print("Best observed parameters:")
    print(f"  entry_confirm_atr = {best_settings.entry_confirm_atr}")
    print(f"  trailing_trigger = {best_settings.trailing_trigger_r} R")
    print(f"  trailing_distance= {best_settings.trailing_distance_r} R")
    tr = best["train_report"]
    vr = validation["report"]
    print(f"Train  -> trades {tr['trades']}, ROI {tr['profit']:+.2f}%, PF {tr['profit_factor']}, DD {tr['max_drawdown']:.2f}%")
    print(f"Valid. -> trades {vr['trades']}, ROI {vr['profit']:+.2f}%, PF {vr['profit_factor']}, DD {vr['max_drawdown']:.2f}%")
    print(f"Saved tuning report: {BACKTEST_TUNING_JSON}")
    if sample_status == "INSUFFICIENT_SAMPLE":
        print("WARNING: too few trades for a reliable tuning recommendation; backfill more history first.")
    print("The tuner intentionally does not auto-apply the result to live paper settings.")
    print("=" * 72)
    return payload


def _cli() -> None:
    parser = argparse.ArgumentParser(description="Tune entry/trailing parameters with chronological train/validation")
    parser.add_argument(
        "--limit",
        type=int,
        default=BACKTEST_LIMIT,
        help=f"Maximum candles loaded per timeframe (default: {BACKTEST_LIMIT}; env BOT_BACKTEST_LIMIT overrides default).",
    )
    args = parser.parse_args()
    if args.limit < 200:
        parser.error("--limit must be at least 200")
    main(limit=args.limit)


if __name__ == "__main__":
    _cli()
