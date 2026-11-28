from __future__ import annotations

import argparse
from datetime import timedelta
import json
from math import isfinite

import pandas as pd

from advanced_analysis.engine import analyze as advanced_analyze, apply_to_decision as apply_advanced_to_decision
from backtesting.metrics import calculate
from backtesting.report import show
from backtesting.simulator import (
    BacktestSettings,
    close_at_end,
    create_pending,
    open_position,
    process_pending_bar,
    process_position_bar,
)
from bot.analysis import analyze_primary_market, lower_timeframe_confirmation
from collector.database import load_all_timeframes
from config.settings import (
    ADVANCED_ANALYSIS_ENABLED,
    ADVANCED_ANALYSIS_MODE,
    ADVANCED_BLOCK_OPPOSITE_CONFIDENCE,
    ADVANCED_CONFIRM_BONUS_MAX,
    BACKTEST_INITIAL_BALANCE,
    BACKTEST_LIMIT,
    BACKTEST_REPORT_JSON,
    BACKTEST_RESULTS_CSV,
    BREAK_EVEN_ENABLED,
    BREAK_EVEN_OFFSET_R,
    BREAK_EVEN_TRIGGER_R,
    ENTRY_CONFIRM_ATR,
    ENTRY_INVALIDATION_ATR,
    ENTRY_MAX_CHASE_ATR,
    ENTRY_MAX_RETEST_DISTANCE_ATR,
    ENTRY_RETEST_TOLERANCE_ATR,
    MIN_CONFIDENCE,
    PARTIAL_CLOSE_FRACTION,
    PARTIAL_TP_ENABLED,
    PARTIAL_TP_R,
    PENDING_EXPIRY_SECONDS,
    REWARD_MULTIPLE,
    RISK_PERCENT,
    TRAILING_DISTANCE_R,
    TRAILING_STOP_ENABLED,
    TRAILING_TRIGGER_R,
)
from decision_engine.engine import make_decision
from indicators.engine import calculate_all_timeframes
from strategy.engine import analyze as strategy_analyze

PRIMARY_TIMEFRAME = "1h"
PREFERRED_EXECUTION_TIMEFRAMES = ("5m", "15m", "1h")
TIMEFRAMES = ["1m", "5m", "15m", "30m", "1h", "2h", "4h", "1d", "1w", "1M"]

_DELTAS = {
    "1m": timedelta(minutes=1),
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "30m": timedelta(minutes=30),
    "1h": timedelta(hours=1),
    "2h": timedelta(hours=2),
    "4h": timedelta(hours=4),
    "1d": timedelta(days=1),
    "1w": timedelta(days=7),
}


def default_settings(**overrides) -> BacktestSettings:
    values = {
        "risk_percent": RISK_PERCENT,
        "reward_multiple": REWARD_MULTIPLE,
        "min_confidence": MIN_CONFIDENCE,
        "pending_expiry_seconds": PENDING_EXPIRY_SECONDS,
        "entry_retest_tolerance_atr": ENTRY_RETEST_TOLERANCE_ATR,
        "entry_max_retest_distance_atr": ENTRY_MAX_RETEST_DISTANCE_ATR,
        "entry_confirm_atr": ENTRY_CONFIRM_ATR,
        "entry_max_chase_atr": ENTRY_MAX_CHASE_ATR,
        "entry_invalidation_atr": ENTRY_INVALIDATION_ATR,
        "partial_tp_enabled": PARTIAL_TP_ENABLED,
        "partial_tp_r": PARTIAL_TP_R,
        "partial_close_fraction": PARTIAL_CLOSE_FRACTION,
        "break_even_enabled": BREAK_EVEN_ENABLED,
        "break_even_trigger_r": BREAK_EVEN_TRIGGER_R,
        "break_even_offset_r": BREAK_EVEN_OFFSET_R,
        "trailing_stop_enabled": TRAILING_STOP_ENABLED,
        "trailing_trigger_r": TRAILING_TRIGGER_R,
        "trailing_distance_r": TRAILING_DISTANCE_R,
    }
    values.update(overrides)
    return BacktestSettings(**values)


def _normalize(df: pd.DataFrame) -> pd.DataFrame:
    work = df.copy()
    work["Open Time"] = pd.to_datetime(work["Open Time"], format="mixed", utc=True, errors="coerce")
    work = work.dropna(subset=["Open Time"]).sort_values("Open Time").reset_index(drop=True)
    return work


def _close_times(df: pd.DataFrame, timeframe: str) -> pd.Series:
    if timeframe == "1M":
        return df["Open Time"] + pd.offsets.MonthBegin(1)
    delta = _DELTAS.get(timeframe)
    if delta is None:
        raise ValueError(f"Unsupported timeframe for close-time alignment: {timeframe}")
    return df["Open Time"] + delta


def _closed_before(df: pd.DataFrame, timeframe: str, current_time: pd.Timestamp) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    mask = _close_times(df, timeframe) <= current_time
    return df.loc[mask].copy()


def _snapshot(normalized: dict[str, pd.DataFrame], current_time: pd.Timestamp) -> dict[str, pd.DataFrame]:
    snap = {}
    for timeframe in TIMEFRAMES:
        df = normalized.get(timeframe)
        if df is None or df.empty:
            continue
        hist = _closed_before(df, timeframe, current_time)
        if not hist.empty:
            snap[timeframe] = hist
    return snap


def prepare_data(limit: int = BACKTEST_LIMIT) -> dict[str, pd.DataFrame]:
    raw = load_all_timeframes(limit=limit)
    normalized = {tf: _normalize(df) for tf, df in raw.items() if df is not None and not df.empty}
    return calculate_all_timeframes(normalized)


def _choose_execution_tf(data: dict[str, pd.DataFrame]) -> str:
    for tf in PREFERRED_EXECUTION_TIMEFRAMES:
        if tf in data and data[tf] is not None and not data[tf].empty:
            return tf
    raise RuntimeError("Backtest needs at least 5m, 15m, or 1h candle data.")


def _json_safe(value):
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, float) and not isfinite(value):
        return "inf" if value > 0 else "-inf"
    return value


def run(
    data: dict[str, pd.DataFrame],
    settings: BacktestSettings | None = None,
    initial_balance: float = BACKTEST_INITIAL_BALANCE,
    quiet: bool = False,
    save_outputs: bool = True,
    start_time=None,
    end_time=None,
) -> dict:
    """Walk-forward backtest with causal MTF signals and 5m execution.

    Signal decisions only see candles that have fully closed at that point.
    Pending entries execute on a later closed execution candle after a retest
    and confirmation. Position management uses OHLC with conservative same-bar
    ordering (stop first when both stop and profit levels are touched).
    """
    settings = settings or default_settings()
    normalized = {tf: _normalize(df) for tf, df in data.items() if df is not None and not df.empty}
    if PRIMARY_TIMEFRAME not in normalized:
        raise RuntimeError("Backtest primary 1h data is unavailable.")

    execution_tf = _choose_execution_tf(normalized)
    execution = normalized[execution_tf].copy()
    if start_time is not None:
        start_ts = pd.Timestamp(start_time)
        start_ts = start_ts.tz_localize("UTC") if start_ts.tzinfo is None else start_ts.tz_convert("UTC")
        execution = execution.loc[execution["Open Time"] >= start_ts].reset_index(drop=True)
    if end_time is not None:
        end_ts = pd.Timestamp(end_time)
        end_ts = end_ts.tz_localize("UTC") if end_ts.tzinfo is None else end_ts.tz_convert("UTC")
        execution = execution.loc[execution["Open Time"] < end_ts].reset_index(drop=True)
    if len(execution) < 50:
        raise RuntimeError(f"Not enough {execution_tf} candles for a meaningful backtest.")

    balance = float(initial_balance)
    position = None
    pending = None
    trades: list[dict] = []
    decision_count = 0
    pending_count = 0
    cancel_count = 0

    primary = normalized[PRIMARY_TIMEFRAME]
    primary_close_times = list(_close_times(primary, PRIMARY_TIMEFRAME))
    primary_pointer = 0
    start_marker = pd.Timestamp(execution.iloc[0]["Open Time"])
    start_marker = start_marker.tz_localize("UTC") if start_marker.tzinfo is None else start_marker.tz_convert("UTC")
    while primary_pointer < len(primary_close_times) and primary_close_times[primary_pointer] < start_marker:
        primary_pointer += 1
    last_processed_primary_close = None

    if not quiet:
        print("=" * 72)
        print("NO-LOOKAHEAD MULTI-TIMEFRAME BACKTEST")
        print("=" * 72)
        print(f"Execution timeframe : {execution_tf}")
        print(f"Execution candles   : {len(execution)}")
        print(f"Initial balance     : {balance:.2f} USDT")

    for i, bar in execution.iterrows():
        current_time = pd.Timestamp(bar["Open Time"]) + (_DELTAS[execution_tf] if execution_tf != "1M" else pd.offsets.MonthBegin(1))

        # 1) Existing position experiences this execution candle.
        if position is not None:
            result = process_position_bar(position, bar, current_time, balance, settings)
            balance = float(result["balance"])
            position = result["position"]
            if result["status"] == "CLOSED":
                trade = result["trade"]
                trades.append(trade)

        # 2) Existing pending entry gets a chance during this candle, using
        # only lower-timeframe candles closed by current_time.
        if position is None and pending is not None:
            ltf = {}
            for tf in ("5m", "15m"):
                df = normalized.get(tf)
                if df is not None and not df.empty:
                    hist = _closed_before(df, tf, current_time)
                    if not hist.empty:
                        ltf[tf] = hist
            aligned, _, _ = lower_timeframe_confirmation(ltf, pending["signal"])
            check = process_pending_bar(pending, bar, current_time, aligned, settings)
            pending = check["pending"]
            if check["action"] == "CANCEL":
                pending = None
                cancel_count += 1
            elif check["action"] == "ENTER":
                position = open_position(
                    balance,
                    pending["signal"],
                    check["entry_price"],
                    current_time,
                    settings,
                    confidence=pending["confidence"],
                )
                pending = None

        # 3) At candle close, process every newly available closed 1h candle.
        # Usually this loop runs zero or one time; while handles data gaps.
        while primary_pointer < len(primary_close_times) and primary_close_times[primary_pointer] <= current_time:
            primary_close_time = pd.Timestamp(primary_close_times[primary_pointer])
            if last_processed_primary_close is None or primary_close_time > last_processed_primary_close:
                snap = _snapshot(normalized, primary_close_time)
                if PRIMARY_TIMEFRAME in snap:
                    try:
                        strategy = strategy_analyze(snap, now_dt=primary_close_time)
                        market = analyze_primary_market(snap)
                        base_decision = make_decision(market, strategy)
                        # OBSERVE mode has no execution effect, so the normal
                        # backtest intentionally skips the expensive advanced
                        # calculation.  GATE/WEIGHT use the exact same causal
                        # wrapper as live trading.  OBSERVE signals are reviewed
                        # separately with validation.advanced_review.
                        if ADVANCED_ANALYSIS_ENABLED and ADVANCED_ANALYSIS_MODE in {"GATE", "WEIGHT"}:
                            advanced = advanced_analyze(snap)
                            decision = apply_advanced_to_decision(
                                base_decision, advanced,
                                mode=ADVANCED_ANALYSIS_MODE,
                                block_opposite_confidence=ADVANCED_BLOCK_OPPOSITE_CONFIDENCE,
                                confirm_bonus_max=ADVANCED_CONFIRM_BONUS_MAX,
                            )
                        else:
                            decision = base_decision
                        decision_count += 1
                        signal = str(decision.get("signal", "HOLD")).upper()
                        confidence = float(decision.get("confidence", 0.0) or 0.0)

                        if position is None:
                            if pending is not None and signal != pending["signal"]:
                                pending = None
                                cancel_count += 1
                            if pending is None and signal in {"BUY", "SELL"} and confidence >= settings.min_confidence:
                                pending = create_pending(
                                    signal,
                                    confidence,
                                    float(market["close"]),
                                    float(market["atr"] or 0.0),
                                    primary_close_time,
                                )
                                pending_count += 1
                    except Exception:
                        # A partially warmed-up indicator snapshot simply has no
                        # actionable decision; it must not stop the backtest.
                        pass
                last_processed_primary_close = primary_close_time
            primary_pointer += 1

    # Close remaining position at final observed execution close so report and
    # balance are complete. Pending setups are simply discarded.
    if position is not None:
        last_bar = execution.iloc[-1]
        last_time = pd.Timestamp(last_bar["Open Time"]) + _DELTAS[execution_tf]
        trade = close_at_end(position, float(last_bar["Close"]), last_time, balance)
        balance = float(trade["balance"])
        trades.append(trade)

    report = calculate(trades, initial_balance=initial_balance)
    report.update({
        "execution_timeframe": execution_tf,
        "decision_count": decision_count,
        "pending_setups": pending_count,
        "pending_cancellations": cancel_count,
        "data_start": str(execution.iloc[0]["Open Time"]),
        "data_end": str(execution.iloc[-1]["Open Time"]),
    })

    if save_outputs:
        BACKTEST_RESULTS_CSV.parent.mkdir(parents=True, exist_ok=True)
        flat_rows = []
        for trade in trades:
            flat_rows.append({k: v for k, v in trade.items() if k != "events"})
        pd.DataFrame(flat_rows).to_csv(BACKTEST_RESULTS_CSV, index=False)
        payload = {
            "report": _json_safe(report),
            "settings": _json_safe(settings.__dict__),
            "method": {
                "signal_alignment": "Only fully closed candles are visible at decision time.",
                "execution": f"{execution_tf} closed-candle retest/confirmation.",
                "same_bar_rule": "Stop is assumed first if stop and profit levels are both touched.",
                "advanced_analysis": (f"{ADVANCED_ANALYSIS_MODE} mode; GATE/WEIGHT use the same causal advanced confluence code as live. " "OBSERVE is journal-reviewed separately and does not alter this backtest."),
            },
        }
        BACKTEST_REPORT_JSON.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    if not quiet:
        show(report)
        print(f"Trade CSV         : {BACKTEST_RESULTS_CSV}")
        print(f"Report JSON       : {BACKTEST_REPORT_JSON}")

    return {"trades": trades, "report": report, "settings": settings}


def run_backtest(limit: int = BACKTEST_LIMIT) -> dict:
    print("Loading historical data and calculating causal indicators...")
    data = prepare_data(limit=limit)
    return run(data, settings=default_settings(), initial_balance=BACKTEST_INITIAL_BALANCE, quiet=False, save_outputs=True)


def _cli() -> None:
    parser = argparse.ArgumentParser(description="Run no-lookahead multi-timeframe paper-strategy backtest")
    parser.add_argument(
        "--limit",
        type=int,
        default=BACKTEST_LIMIT,
        help=f"Maximum candles loaded per timeframe (default: {BACKTEST_LIMIT}; env BOT_BACKTEST_LIMIT overrides default).",
    )
    args = parser.parse_args()
    if args.limit < 200:
        parser.error("--limit must be at least 200")
    run_backtest(limit=args.limit)


if __name__ == "__main__":
    _cli()
