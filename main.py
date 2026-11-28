from __future__ import annotations

import argparse
import threading
import csv
import json
import math
import os
import sqlite3
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from api.market_data import get_live_price
from advanced_analysis.engine import analyze as advanced_analyze, apply_to_decision as apply_advanced_to_decision
from bot.analysis import analyze_primary_market, create_pending_entry, evaluate_pending_entry
from bot.runtime_state import RuntimeState
from collector.database import load_candles
from collector.live_collector import update_all_timeframes
from config.settings import (
    ADVANCED_ANALYSIS_ENABLED, ADVANCED_ANALYSIS_MODE, ADVANCED_BLOCK_OPPOSITE_CONFIDENCE,
    ADVANCED_CONFIRM_BONUS_MAX, ALLOW_SYNTHETIC_SELL, ANALYSIS_INTERVAL_SECONDS, BREAK_EVEN_TRIGGER_R, CANDLE_LIMIT,
    DASHBOARD_INTERVAL_SECONDS, DATA_TIMEFRAMES, FUNDAMENTAL_ENABLED, FUNDAMENTAL_MODE,
    FUNDAMENTAL_FAST_REFRESH_SECONDS, FUNDAMENTAL_FAST_WINDOW_MINUTES, FUNDAMENTAL_REFRESH_SECONDS,
    INITIAL_PAPER_BALANCE, JOURNAL_DB_FILE, NETWORK_RETRY_SECONDS, PAPER_STATE_FILE,
    PARTIAL_CLOSE_FRACTION, PARTIAL_TP_R, PENDING_EXPIRY_SECONDS, PRICE_POLL_SECONDS,
    PRIMARY_MAX_AGE_SECONDS, PRIMARY_TIMEFRAME, REQUIRED_SIGNAL_CYCLES, REWARD_MULTIPLE,
    RISK_PERCENT, RUNTIME_STATE_FILE, RUNTIME_STATUS_FILE, SIGNAL_STATE_FILE, SYMBOL, TRADES_CSV_FILE,
    TRAILING_DISTANCE_R, TRAILING_TRIGGER_R, VALIDATION_RUNTIME_FILE,
)
from decision_engine.engine import make_decision
from execution.safety import can_execute
from fundamental.engine import FundamentalEngine, apply_to_decision as apply_fundamental_to_decision
from indicators.engine import calculate_all
from journal.trade_journal import TradeJournal
from lifecycle.reconciler import check_and_record_reconciliation_latency_gap, reconcile_open_position
from lifecycle.signal_store import SignalLifecycleStore
from lifecycle.operator_console import PilotOperatorConsole
from paper_trading.engine import PaperTradingEngine
from risk_management.risk_manager import analyze as risk_analyze
from strategy.engine import analyze as strategy_analyze
from validation.paper_validation import evaluate_paper_performance
from validation.runtime_tracker import RuntimeTracker

STRATEGY_VERSION = "btc-advanced-fundamental-v1"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    temp.replace(path)


def _duration_text(seconds: float) -> str:
    seconds = max(0, int(seconds)); days, rem = divmod(seconds, 86400); hours, rem = divmod(rem, 3600); minutes, secs = divmod(rem, 60)
    return f"{days}d {hours:02d}h {minutes:02d}m" if days else f"{hours:02d}h {minutes:02d}m {secs:02d}s"


def _age_text(iso_value) -> str:
    if not iso_value:
        return "N/A"
    try:
        dt = datetime.fromisoformat(str(iso_value).replace("Z", "+00:00"))
        if dt.tzinfo is None: dt = dt.replace(tzinfo=timezone.utc)
        return _duration_text((_utc_now() - dt.astimezone(timezone.utc)).total_seconds())
    except Exception:
        return "N/A"


def _fmt_pf(value) -> str:
    try: value = float(value)
    except Exception: return "0.00"
    return "inf" if value == float("inf") else f"{value:.2f}"


def load_market_data(refresh: bool = True) -> tuple[dict, pd.Timestamp, pd.Timestamp, pd.Timedelta, bool]:
    if refresh:
        update_all_timeframes(verbose=False)
    data: dict[str, pd.DataFrame] = {}
    for timeframe in DATA_TIMEFRAMES:
        df = load_candles(timeframe=timeframe, limit=CANDLE_LIMIT)
        if df is None or df.empty: continue
        calculated = calculate_all(df)
        if calculated is not None and not calculated.empty: data[timeframe] = calculated
    if PRIMARY_TIMEFRAME not in data:
        raise RuntimeError("Primary 1h timeframe is unavailable.")
    latest_open = pd.Timestamp(data[PRIMARY_TIMEFRAME].iloc[-1]["Open Time"])
    latest_open = latest_open.tz_localize("UTC") if latest_open.tzinfo is None else latest_open.tz_convert("UTC")
    latest_close = latest_open + timedelta(hours=1)
    now = pd.Timestamp.now(tz="UTC"); age = max(now - latest_close, timedelta(0)); fresh = age.total_seconds() <= PRIMARY_MAX_AGE_SECONDS
    return data, latest_open, latest_close, age, fresh


def run_analysis(refresh: bool = True, fundamental: dict | None = None, now_dt: pd.Timestamp | datetime | None = None,
                 *, mtf_data_override: dict | None = None) -> dict:
    """Original S6.3 decision pipeline; optional independent per-symbol candle input.

    The override is used only by the isolated multi-coin runner. Legacy BTC
    collector/analysis behavior remains unchanged when it is not provided.
    """
    if mtf_data_override is None:
        mtf_data, latest_open, latest_close, age, fresh = load_market_data(refresh=refresh)
    else:
        mtf_data = mtf_data_override
        if PRIMARY_TIMEFRAME not in mtf_data or mtf_data[PRIMARY_TIMEFRAME].empty:
            raise RuntimeError("Primary 1h timeframe is unavailable.")
        latest_open = pd.Timestamp(mtf_data[PRIMARY_TIMEFRAME].iloc[-1]["Open Time"])
        latest_open = latest_open.tz_localize("UTC") if latest_open.tzinfo is None else latest_open.tz_convert("UTC")
        latest_close = latest_open + timedelta(hours=1)
        age = max(pd.Timestamp.now(tz="UTC") - latest_close, timedelta(0))
        fresh = age.total_seconds() <= PRIMARY_MAX_AGE_SECONDS
    if now_dt is not None:
        eval_now = pd.Timestamp(now_dt)
        eval_now = eval_now.tz_localize("UTC") if eval_now.tzinfo is None else eval_now.tz_convert("UTC")
        age = max(eval_now - latest_close, timedelta(0))
        fresh = age.total_seconds() <= PRIMARY_MAX_AGE_SECONDS
    else:
        eval_now = pd.Timestamp.now(tz="UTC")
    strategy = strategy_analyze(mtf_data, now_dt=eval_now); market = analyze_primary_market(mtf_data); base_decision = make_decision(market, strategy)
    if ADVANCED_ANALYSIS_ENABLED:
        advanced = advanced_analyze(mtf_data)
        advanced_decision = apply_advanced_to_decision(base_decision, advanced, mode=ADVANCED_ANALYSIS_MODE,
            block_opposite_confidence=ADVANCED_BLOCK_OPPOSITE_CONFIDENCE, confirm_bonus_max=ADVANCED_CONFIRM_BONUS_MAX)
    else:
        advanced = {"signal":"HOLD","score":0.0,"confidence":0.0,"reasons":["advanced analysis disabled"],"components":{},"warnings":[]}
        advanced_decision = dict(base_decision); advanced_decision["advanced_mode"] = "DISABLED"
    if FUNDAMENTAL_ENABLED:
        decision = apply_fundamental_to_decision(advanced_decision, fundamental, mode="OBSERVE", advanced=advanced, market=market)
    else:
        decision = dict(advanced_decision); decision["fundamental_mode"] = "DISABLED"
    return {"mtf_data":mtf_data,"latest_primary":latest_open,"latest_primary_close":latest_close,"data_age":age,"data_fresh":fresh,
            "strategy":strategy,"market":market,"base_decision":base_decision,"advanced":advanced,
            "advanced_mode":ADVANCED_ANALYSIS_MODE if ADVANCED_ANALYSIS_ENABLED else "DISABLED",
            "fundamental":fundamental,"decision":decision}


def _safe_log_trade(journal: TradeJournal, event: dict, position=None, balance=None) -> str | None:
    try: journal.log_trade_event(event, position=position, balance=balance); return None
    except Exception as exc: return f"Journal trade-event warning: {exc}"


def _safe_log_signal(journal: TradeJournal, **kwargs) -> str | None:
    try: journal.log_signal(**kwargs); return None
    except Exception as exc: return f"Journal signal warning: {exc}"


def _event_countdown(event: dict | None) -> str:
    if not event: return "N/A"
    secs = float(event.get("seconds_to_release", 0.0) or 0.0)
    if secs < 0: return f"released {_duration_text(abs(secs))} ago"
    return _duration_text(secs)



def _fundamental_refresh_delay(snapshot: dict | None) -> float:
    """Use rapid calendar polling only close to high-impact releases."""
    normal = max(15.0, float(FUNDAMENTAL_REFRESH_SECONDS))
    fast = max(5.0, float(FUNDAMENTAL_FAST_REFRESH_SECONDS))
    window = max(1.0, float(FUNDAMENTAL_FAST_WINDOW_MINUTES)) * 60.0
    snap = snapshot or {}
    events = []
    if snap.get("next_event"):
        events.append(snap["next_event"])
    events.extend(snap.get("recent_events") or [])
    for event in events:
        try:
            importance = int(event.get("importance", 0) or 0)
            seconds = float(event.get("seconds_to_release", 1e18) or 0.0)
        except Exception:
            continue
        if importance >= 3 and abs(seconds) <= window:
            return fast
    return normal


def print_dashboard(paper: PaperTradingEngine, live_price: float | None, analysis: dict | None, pending: dict | None,
                    stable_signal: str | None, stable_count: int, signal_lifecycle: dict | None = None,
                    fundamental: dict | None = None, message: str = "", session_started: float | None = None,
                    clear_screen: bool = True) -> None:
    if clear_screen: os.system("cls" if os.name == "nt" else "clear")
    account = paper.get_account_snapshot(live_price); stats = paper.get_statistics(); validation = evaluate_paper_performance(paper)
    print("="*92); print("AI CRYPTO TRADING BOT — FINAL BTC PAPER BUILD — TECHNICAL + ADVANCED + FUNDAMENTAL"); print("="*92)
    print(f"Time UTC          : {_utc_now().isoformat(timespec='seconds')}"); print(f"Symbol            : {SYMBOL}")
    print(f"Live Price        : {live_price:.2f}" if live_price else "Live Price        : N/A")
    if session_started: print(f"Process Uptime    : {_duration_text(time.time()-session_started)}")
    if signal_lifecycle:
        print(f"Active Signal     : {signal_lifecycle.get('signal_id')} / {signal_lifecycle.get('side')} / {signal_lifecycle.get('status')}")
        print(f"Signal Generated  : {signal_lifecycle.get('generated_at')}"); print(f"Signal Age        : {_age_text(signal_lifecycle.get('generated_at'))}")

    print("-"*92); print("ACCOUNT")
    print(f"Starting Balance  : {account['initial_balance']:.2f} USDT"); print(f"Realized Balance  : {account['balance']:.2f} USDT")
    print(f"Equity            : {account['equity']:.2f} USDT"); print(f"Realized P&L      : {account['realized_pnl']:+.4f} USDT")
    print(f"Unrealized P&L    : {account['unrealized_pnl']:+.4f} USDT"); print(f"Equity ROI        : {account['roi']:+.3f}%")

    if analysis:
        strategy=analysis["strategy"]; market=analysis["market"]; decision=analysis["decision"]
        print("-"*92); print("LIVE ANALYSIS")
        print(f"1h Candle Open    : {analysis['latest_primary']}"); print(f"1h Candle Closed  : {analysis['latest_primary_close']}")
        print(f"Data Age / Fresh  : {analysis['data_age']} / {analysis['data_fresh']}")
        print(f"Market Signal     : {market['signal']:<11} | Score {market['total']:.2f}")
        print(f"Strategy          : {strategy['signal']:<4} | Confidence {strategy['confidence']:.2f}%")
        print(f"Final Signal      : {decision['signal']:<4} | Confidence {float(decision.get('confidence',0)):.2f}%")
        print(f"Reason            : {decision.get('reason','')}"); print(f"BUY / SELL Score  : {strategy['buy_score']:.2f} / {strategy['sell_score']:.2f}")
        print(f"Stable Signal     : {stable_signal or 'NONE'} ({stable_count}/{REQUIRED_SIGNAL_CYCLES})")
        stale_tfs = [tf for tf, r in strategy.get("timeframes", {}).items() if r.get("freshness_status") == "STALE" or r.get("status") == "STALE"]
        if stale_tfs:
            stale_descs = [f"{tf} (closed {strategy['timeframes'][tf].get('latest_completed_time')}, exp {strategy['timeframes'][tf].get('expected_completed_time')})" for tf in stale_tfs]
            print(f"Stale Timeframes  : {', '.join(stale_descs)} [EXCLUDED from scoring/vetoes]")
        if strategy.get("timeframes", {}).get(PRIMARY_TIMEFRAME, {}).get("freshness_status") == "STALE":
            print(f"PRIMARY STATUS    : PRIMARY TIMEFRAME ({PRIMARY_TIMEFRAME}) STALE — Trading Halted — HOLD — Confidence 0.00%")
        advanced=analysis.get("advanced",{}); comp=advanced.get("components",{})
        print("-"*92); print("ADVANCED PRICE-ACTION / LIQUIDITY")
        print(f"Mode / Signal     : {analysis.get('advanced_mode')} / {advanced.get('signal','HOLD')} | Score {float(advanced.get('score',0)):+.2f} | Conf {float(advanced.get('confidence',0)):.2f}%")
        s1=comp.get("structure_1h",{}); s4=comp.get("structure_4h",{}); l1=comp.get("liquidity_1h",{}); l15=comp.get("liquidity_15m",{})
        flow=comp.get("order_flow_5m",{}); fib=comp.get("fibonacci_1h",{}); gap=comp.get("fvg_15m",{})
        print(f"Structure 1h/4h   : {s1.get('structure','N/A')} / {s4.get('structure','N/A')} | BOS {s1.get('bos','NONE')}")
        print(f"Liquidity 1h/15m  : {l1.get('recent_sweep','NONE')} / {l15.get('recent_sweep','NONE')}")
        print(f"FVG / Fibonacci   : {gap.get('signal','HOLD')} / {fib.get('signal','HOLD')}")
        print(f"Order-flow Proxy  : {flow.get('signal','HOLD')} | Delta {float(flow.get('delta_ratio',0) or 0):+.3f}")

    if fundamental:
        nxt=fundamental.get("next_event") or {}; health=fundamental.get("source_health") or []; healthy=sum(1 for h in health if h.get("ok")); configured=sum(1 for h in health if h.get("configured"))
        print("-"*92); print("FUNDAMENTAL / MACRO INTELLIGENCE")
        print(f"Mode / Signal     : {fundamental.get('mode')} / {fundamental.get('signal')} | Score {float(fundamental.get('score',0)):+.2f} | Conf {float(fundamental.get('confidence',0)):.2f}%")
        print(f"Data Quality      : {float(fundamental.get('data_quality',0)):.1f}% | Sources healthy {healthy}/{configured}")
        print(f"Event Guard       : {'ACTIVE' if fundamental.get('event_guard') else 'OFF'}")
        if fundamental.get("event_guard_reason"): print(f"Guard Reason      : {fundamental.get('event_guard_reason')}")
        cot = fundamental.get("cot_context") or {}
        if cot.get("markets"):
            print(f"COT Context       : {len(cot.get('markets') or {})} markets | score {float(fundamental.get('cot_score',0.0)):+.2f}")
        gdelt = (fundamental.get("crypto_context") or {}).get("gdelt_meta") or {}
        if gdelt:
            print(f"GDELT News        : {gdelt.get('article_count',0)} deduped articles")
        fng = (fundamental.get("crypto_context") or {}).get("crypto_fear_greed") or {}
        if fng and fng.get("current"):
            cur = fng["current"]
            chg = f" ({fng['change']:+d})" if fng.get("change") is not None else ""
            print(f"Fear & Greed      : {cur.get('value')} [{cur.get('classification')}]{chg} (Observation Context)")
        if nxt:
            pre=nxt.get("pre") or {}
            print(f"Next Event        : {nxt.get('name')} | Importance {nxt.get('importance')} | {_event_countdown(nxt)}")
            print(f"Release UTC       : {nxt.get('release_time')}")
            est_source = nxt.get("estimate_source") or "Trading Economics/provider forecast"
            print(f"Consensus/Estimate: {nxt.get('consensus')} / {nxt.get('estimate')} | Pre-score {float(pre.get('score',0)):+.2f}")
            print(f"Estimate Source    : {est_source}")
            hist=fundamental.get("historical_similar_1h") or {}
            print(f"Similar 1h History: n={hist.get('count',0)} | median {float(hist.get('median_return_pct',0)):+.3f}%")
        else: print("Next Event        : unavailable (configure Trading Economics for calendar/consensus)")
        rx = fundamental.get("reaction_summary") or {}
        if rx:
            counts = rx.get("counts") or {}
            c_cnt = counts.get("completed", rx.get("completed_count", 0))
            r_cnt = counts.get("ready", rx.get("ready_count", 0))
            p_cnt = counts.get("pending", rx.get("pending_count", 0))
            m_cnt = counts.get("missing_data", rx.get("missing_count", 0))
            q_val = counts.get("data_quality_pct")
            if q_val is None:
                q_val = rx.get("data_quality_pct")
            q_str = f"{float(q_val):.1f}%" if q_val is not None else "N/A"
            print(f"Reaction Tracking : {c_cnt} completed | {r_cnt} ready | {p_cnt} pending | {m_cnt} missing (Quality {q_str})")
            recent_completed = rx.get("recent_completed") or []
            if recent_completed:
                r0 = recent_completed[0]
                dir_str = r0.get("directional_reaction", "NEUTRAL")
                prov = r0.get("data_provenance", "LIVE")
                print(f"Latest Reaction   : {r0.get('name','')} [{r0.get('horizon')}] {float(r0.get('return_pct',0)):+.2f}% ({dir_str}, {prov})")
        if fundamental.get("reasons"): print(f"Macro Reason      : {fundamental['reasons'][0]}")

    print("-"*92); print("POSITION / ENTRY")
    position=paper.get_open_position()
    if position:
        entry=float(position["entry_price"]); current=float(position.get("current_price",live_price or entry)); risk=max(float(position.get("initial_risk_distance",0)),1e-12)
        progress=(current-entry)/risk if position["signal"]=="BUY" else (entry-current)/risk; remaining=float(position.get("remaining_position_size",0)); original=float(position.get("original_position_size",remaining))
        print(f"Status            : OPEN | {position['signal']} / Trade #{position['trade_id']}")
        print(f"Original Signal   : {position.get('signal_id') or 'LEGACY'} | Generated {position.get('signal_generated_at')}")
        print(f"Trade Entry Time  : {position.get('open_time')} | Trade Age {_age_text(position.get('open_time'))}")
        print(f"Entry / Current   : {entry:.2f} / {current:.2f}"); print(f"Stop / Final TP   : {float(position['stop_loss']):.2f} / {float(position['take_profit']):.2f}")
        partial_r=float(position.get("partial_tp_r",PARTIAL_TP_R)); partial_target=entry+risk*partial_r if position["signal"]=="BUY" else entry-risk*partial_r
        print(f"Partial TP Target : {partial_target:.2f} ({partial_r:.2f}R, {float(position.get('partial_close_fraction',PARTIAL_CLOSE_FRACTION))*100:.0f}% size)")
        print(f"Size Orig/Remain  : {original:.8f} / {remaining:.8f} BTC | Progress {progress:+.3f}R")
        print(f"Partial / BE      : {'DONE' if position.get('partial_taken') else 'WAITING'} / {'ACTIVE' if position.get('break_even_activated') else 'WAITING'}")
        print(f"Trailing Stop     : {'ACTIVE' if position.get('trailing_activated') else 'WAITING'} @ {float(position.get('trailing_trigger_r',TRAILING_TRIGGER_R)):.2f}R / {float(position.get('trailing_distance_r',TRAILING_DISTANCE_R)):.2f}R")
        print(f"Position P&L      : realized {float(position.get('realized_pnl',0)):+.4f} | unrealized {float(position.get('unrealized_pnl',0)):+.4f}")
        print(f"Last Market Check : {position.get('last_market_check_time')} | reconciled candles {int(position.get('reconciliation_count',0) or 0)}")
    elif pending:
        print(f"Status            : WAITING FOR ENTRY | {pending['signal']} | {pending.get('status')}")
        print(f"Signal ID         : {pending.get('signal_id')} | Generated {pending.get('signal_generated_at')}")
        print(f"Anchor / ATR      : {float(pending.get('anchor',0)):.2f} / {float(pending.get('atr',0)):.2f}")
        print(f"Retest Seen       : {bool(pending.get('retest_seen',False))} | {pending.get('last_reason','')}")
    else: print("Status            : No open/pending position")

    print("-"*92); print("PERFORMANCE / HISTORY")
    print(f"Trades {stats['total_trades']} | Wins {stats['wins']} | Losses {stats['losses']} | BE {stats['breakevens']} | Win rate {stats['win_rate']:.2f}%")
    print(f"Profit Factor {_fmt_pf(stats['profit_factor'])} | Expectancy {stats['expectancy']:+.4f} USDT/trade | Max DD {stats['max_drawdown']:.2f}%")
    for trade in reversed(paper.get_recent_trades(3)):
        print(f"  #{trade.get('trade_id')} {trade.get('signal')} {float(trade.get('entry_price',0)):.2f}->{float(trade.get('exit_price',0)):.2f} | {trade.get('close_reason')} | P&L {float(trade.get('realized_pnl',0)):+.4f} | {_duration_text(float(trade.get('duration_seconds') or 0))}")
    print("-"*92); print("LONG-RUN PAPER VALIDATION")
    print(f"Sample            : {stats['total_trades']}/{validation['minimum_trades']} | Active {validation['runtime_hours']:.2f}/{validation['minimum_runtime_hours']:.2f}h | Gates {validation['passed_checks']}/{validation['total_checks']} | {'PASSED' if validation['ready'] else 'KEEP PAPER TRADING'}")
    if message: print(f"Message           : {message}")
    print("History           : python main.py --history 20   |   python main.py --trade <id>")
    print("Press CTRL+C to stop safely. Paper, signal lifecycle, journal and runtime state are persisted."); print("="*92)


def _write_runtime_status(*, started, live_price, message, paper, pending, analysis, signal_lifecycle, fundamental, runtime_status_file=None, **extra):
    payload = {
        "updated_at": _utc_now().isoformat(),
        "session_started_at": datetime.fromtimestamp(started, tz=timezone.utc).isoformat() if started else None,
        "uptime_seconds": max(0, time.time() - started) if started else 0,
        "symbol": SYMBOL,
        "live_price": live_price,
        "message": message,
        "account": paper.get_account_snapshot(live_price) if paper else None,
        "open_position": paper.get_open_position() if paper else None,
        "pending": pending,
        "active_signal": signal_lifecycle,
        "last_signal": analysis.get("decision") if analysis else None,
        "advanced": analysis.get("advanced") if analysis else None,
        "fundamental": fundamental,
    }
    payload.update(extra)
    status_target = Path(runtime_status_file) if runtime_status_file else RUNTIME_STATUS_FILE
    _atomic_json(status_target, payload)


def _finalize_closed_trade(update: dict, *, journal: TradeJournal, signals: SignalLifecycleStore) -> None:
    trade=update.get("trade")
    if not trade: return
    try: journal.sync_closed_trade(trade,SYMBOL)
    except Exception: pass
    signals.close_active(update.get("reason") or trade.get("close_reason") or "CLOSED", trade_id=trade.get("trade_id"), closed_at=trade.get("close_time"))


class JournalRecoveryError(RuntimeError):
    """Raised when startup journal mirror recovery fails or cannot be verified."""

    def __init__(
        self,
        message: str,
        stage: str = "UNKNOWN",
        error_category: str = "UNKNOWN",
        original_exc: Exception | None = None,
        details: dict | None = None,
    ):
        super().__init__(message)
        self.stage = stage
        self.error_category = error_category
        self.original_exc = original_exc
        self.details = details or {}


def recover_journal_mirrors(
    paper,
    journal,
    symbol: str = SYMBOL,
    raise_on_failure: bool = False,
    read_only: bool = False,
) -> dict:
    """Idempotently synchronize canonical closed trades from state.json to SQLite and CSV mirrors on startup.

    Fail-closed policy: If any required mirror recovery fails or cannot be verified,
    records the failing stage and category, returns safe_to_start=False (and optionally raises JournalRecoveryError).
    """
    recovered_sqlite = 0
    recovered_csv = 0

    def _sanitize_error(msg: object) -> str:
        s = str(msg)
        for secret_kw in ("password", "api_key", "secret", "token"):
            if secret_kw in s.lower():
                return f"[REDACTED_EXCEPTION: {type(msg).__name__}]"
        return s

    def _make_result(
        success: bool,
        stage: str,
        trades_checked: int,
        rec_sqlite: int,
        rec_csv: int,
        skipped: int,
        error_category: str | None = None,
        error_msg: str | None = None,
        exc: Exception | None = None,
    ) -> dict:
        safe = bool(success and error_category is None)
        res = {
            "success": success,
            "stage": stage,
            "trades_checked": trades_checked,
            "recovered_sqlite": rec_sqlite,
            "recovered_csv": rec_csv,
            "recovered_event_count": rec_sqlite + rec_csv,
            "skipped_existing_count": skipped,
            "error_category": error_category,
            "error_message": _sanitize_error(error_msg) if error_msg else None,
            "safe_to_start": safe,
        }
        if not safe and raise_on_failure:
            raise JournalRecoveryError(
                message=res["error_message"] or f"Journal recovery failed at stage {stage}",
                stage=stage,
                error_category=error_category or "UNKNOWN",
                original_exc=exc,
                details=res,
            )
        return res

    # 0. Canonical validation
    try:
        trades = paper.get_trade_history()
    except Exception as exc:
        return _make_result(False, "CANONICAL_CHECK", 0, 0, 0, 0, "CANONICAL_ERROR", f"Failed reading canonical trade history: {exc}", exc)

    if trades is None or not isinstance(trades, list):
        return _make_result(False, "CANONICAL_CHECK", 0, 0, 0, 0, "CANONICAL_ERROR", "Canonical trade history is invalid or not a list")

    if not trades:
        return _make_result(True, "CLEAN_START", 0, 0, 0, 0)

    # Validate individual canonical trades
    valid_trades = []
    for trade in trades:
        if not isinstance(trade, dict):
            return _make_result(False, "CANONICAL_VALIDATION", len(trades), 0, 0, 0, "CANONICAL_ERROR", f"Canonical trade entry is not a dict: {type(trade).__name__}")
        t_id = trade.get("trade_id")
        if t_id is None:
            return _make_result(False, "CANONICAL_VALIDATION", len(trades), 0, 0, 0, "CANONICAL_ERROR", "Canonical trade missing required trade_id")
        try:
            tid_int = int(t_id)
        except (ValueError, TypeError) as exc:
            return _make_result(False, "CANONICAL_VALIDATION", len(trades), 0, 0, 0, "CANONICAL_ERROR", f"Canonical trade_id cannot be converted to int: {t_id!r}", exc)

        for num_field in ("realized_pnl", "gross_realized_pnl", "net_realized_pnl", "balance_after"):
            if num_field in trade and trade[num_field] is not None:
                try:
                    fval = float(trade[num_field])
                    if not math.isfinite(fval):
                        return _make_result(False, "CANONICAL_VALIDATION", len(trades), 0, 0, 0, "CANONICAL_ERROR", f"Non-finite {num_field} in canonical trade #{tid_int}: {fval}")
                except (ValueError, TypeError) as exc:
                    return _make_result(False, "CANONICAL_VALIDATION", len(trades), 0, 0, 0, "CANONICAL_ERROR", f"Invalid numeric {num_field} in canonical trade #{tid_int}", exc)

        valid_trades.append((tid_int, trade))

    # 1. Recover SQLite trades table and trade_events
    existing_sqlite_ids = set()
    try:
        for summary in journal.closed_trade_summaries(limit=len(trades) + 100):
            if summary.get("trade_id") is not None:
                existing_sqlite_ids.add(int(summary["trade_id"]))
    except PermissionError as exc:
        return _make_result(False, "SQLITE_CHECK", len(trades), 0, 0, 0, "PERMISSION_ERROR", f"Permission denied reading SQLite summaries: {exc}", exc)
    except sqlite3.Error as exc:
        return _make_result(False, "SQLITE_CHECK", len(trades), 0, 0, 0, "SQLITE_ERROR", f"SQLite read error on summaries: {exc}", exc)
    except Exception as exc:
        return _make_result(False, "SQLITE_CHECK", len(trades), 0, 0, 0, "CORRUPT_DATA", f"Error reading SQLite trade summaries: {exc}", exc)

    existing_sqlite_close_event_ids = set()
    try:
        with journal._connect() as con:
            for row in con.execute("SELECT trade_id FROM trade_events WHERE event_type='CLOSE'").fetchall():
                if row[0] is not None:
                    try:
                        existing_sqlite_close_event_ids.add(int(row[0]))
                    except (ValueError, TypeError):
                        pass
    except PermissionError as exc:
        return _make_result(False, "SQLITE_CHECK", len(trades), 0, 0, 0, "PERMISSION_ERROR", f"Permission denied querying trade_events: {exc}", exc)
    except sqlite3.Error as exc:
        return _make_result(False, "SQLITE_CHECK", len(trades), 0, 0, 0, "SQLITE_ERROR", f"SQLite error querying trade_events: {exc}", exc)
    except Exception as exc:
        return _make_result(False, "SQLITE_CHECK", len(trades), 0, 0, 0, "CORRUPT_DATA", f"Error querying SQLite trade_events: {exc}", exc)

    for tid_int, trade in valid_trades:
        events = trade.get("management_events") or []
        close_event = None
        for e in reversed(events):
            if str(e.get("type") or e.get("event_type")).upper() == "CLOSE":
                close_event = e
                break

        details_dict = {
            "recovered": True,
            "trade_id": tid_int,
            "gross_pnl": trade.get("gross_realized_pnl", trade.get("realized_pnl", 0.0)),
            "net_pnl": trade.get("net_realized_pnl", trade.get("realized_pnl", 0.0)),
            "entry_fee": trade.get("entry_fee", 0.0),
            "exit_fee": trade.get("exit_fee", 0.0),
            "total_fees": trade.get("total_fees", 0.0),
        }
        if close_event:
            for k, v in close_event.items():
                if k not in ("time", "timestamp"):
                    details_dict[k] = v
            details_dict["recovered"] = True
            details_dict["trade_id"] = tid_int
        else:
            for k in (
                "entry_reference_price", "entry_price", "exit_reference_price", "exit_price",
                "spread_enabled", "spread_bps", "slippage_enabled", "slippage_bps",
            ):
                if k in trade:
                    details_dict[k] = trade[k]

        if tid_int not in existing_sqlite_ids:
            if read_only:
                return _make_result(False, "SQLITE_RECOVERY", len(trades), recovered_sqlite, 0, 0, "READ_ONLY_RECOVERY_BLOCKED", f"Trade #{tid_int} missing from SQLite mirror; recovery write blocked in read-only mode.")
            try:
                journal.sync_closed_trade(trade, trade.get("symbol", symbol))
                recovered_sqlite += 1
                existing_sqlite_ids.add(tid_int)
            except PermissionError as exc:
                return _make_result(False, "SQLITE_RECOVERY", len(trades), recovered_sqlite, 0, 0, "PERMISSION_ERROR", f"Permission denied writing trade #{tid_int} to SQLite: {exc}", exc)
            except sqlite3.Error as exc:
                return _make_result(False, "SQLITE_RECOVERY", len(trades), recovered_sqlite, 0, 0, "SQLITE_ERROR", f"SQLite error syncing trade #{tid_int}: {exc}", exc)
            except Exception as exc:
                return _make_result(False, "SQLITE_RECOVERY", len(trades), recovered_sqlite, 0, 0, "CORRUPT_DATA", f"Error syncing trade #{tid_int} to SQLite: {exc}", exc)

        if tid_int not in existing_sqlite_close_event_ids:
            if read_only:
                return _make_result(False, "SQLITE_RECOVERY", len(trades), recovered_sqlite, 0, 0, "READ_ONLY_RECOVERY_BLOCKED", f"CLOSE event for trade #{tid_int} missing from SQLite; recovery write blocked in read-only mode.")
            try:
                ts = (close_event.get("time") if close_event else None) or trade.get("close_time") or _utc_now().isoformat()
                with journal._connect() as con:
                    con.execute(
                        """
                        INSERT INTO trade_events (
                            timestamp, trade_id, event_type, signal, price, quantity, pnl, balance, reason, details
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ts,
                            tid_int,
                            "CLOSE",
                            trade.get("signal"),
                            trade.get("exit_price"),
                            trade.get("original_position_size") or trade.get("position_size"),
                            trade.get("realized_pnl", 0.0),
                            trade.get("balance_after"),
                            trade.get("close_reason", "RECOVERED_CLOSE"),
                            json.dumps(details_dict, default=str, sort_keys=True),
                        ),
                    )
                existing_sqlite_close_event_ids.add(tid_int)
            except PermissionError as exc:
                return _make_result(False, "SQLITE_RECOVERY", len(trades), recovered_sqlite, 0, 0, "PERMISSION_ERROR", f"Permission denied inserting CLOSE event for trade #{tid_int}: {exc}", exc)
            except sqlite3.Error as exc:
                return _make_result(False, "SQLITE_RECOVERY", len(trades), recovered_sqlite, 0, 0, "SQLITE_ERROR", f"SQLite error inserting CLOSE event for trade #{tid_int}: {exc}", exc)
            except Exception as exc:
                return _make_result(False, "SQLITE_RECOVERY", len(trades), recovered_sqlite, 0, 0, "CORRUPT_DATA", f"Error inserting CLOSE event for trade #{tid_int}: {exc}", exc)

    # 2. Recover CSV mirror (trades_csv)
    existing_close_ids = set()
    trades_csv_path = Path(journal.trades_csv) if hasattr(journal, "trades_csv") and journal.trades_csv else None
    if trades_csv_path and trades_csv_path.exists() and trades_csv_path.stat().st_size > 0:
        try:
            with trades_csv_path.open("r", newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    if not isinstance(row, dict):
                        continue
                    event_type = str(row.get("event_type") or "").strip().upper()
                    if event_type == "CLOSE":
                        tid = row.get("trade_id")
                        if tid is not None and str(tid).strip():
                            try:
                                existing_close_ids.add(int(tid))
                            except (ValueError, TypeError):
                                pass
        except PermissionError as exc:
            return _make_result(False, "CSV_CHECK", len(trades), recovered_sqlite, 0, 0, "PERMISSION_ERROR", f"Permission denied reading CSV mirror: {exc}", exc)
        except csv.Error as exc:
            return _make_result(False, "CSV_CHECK", len(trades), recovered_sqlite, 0, 0, "CORRUPT_DATA", f"CSV mirror corrupted: {exc}", exc)
        except Exception as exc:
            return _make_result(False, "CSV_CHECK", len(trades), recovered_sqlite, 0, 0, "CSV_ERROR", f"Error reading CSV mirror: {exc}", exc)

    def _ensure_trailing_newline(path: Path) -> None:
        try:
            if path.exists() and path.stat().st_size > 0:
                with path.open("rb+") as f:
                    f.seek(-1, os.SEEK_END)
                    last_byte = f.read(1)
                    if last_byte not in (b"\n", b"\r"):
                        f.seek(0, os.SEEK_END)
                        f.write(b"\n")
        except Exception:
            pass

    csv_fields = ["timestamp", "trade_id", "event_type", "signal", "price", "quantity", "pnl", "balance", "reason", "details"]
    for tid_int, trade in valid_trades:
        if tid_int not in existing_close_ids and trades_csv_path:
            if read_only:
                return _make_result(False, "CSV_RECOVERY", len(trades), recovered_sqlite, recovered_csv, 0, "READ_ONLY_RECOVERY_BLOCKED", f"Trade #{tid_int} missing from CSV mirror; recovery write blocked in read-only mode.")
            events = trade.get("management_events") or []
            close_event = None
            for e in reversed(events):
                if str(e.get("type") or e.get("event_type")).upper() == "CLOSE":
                    close_event = e
                    break

            details_dict = {
                "recovered": True,
                "trade_id": tid_int,
                "gross_pnl": trade.get("gross_realized_pnl", trade.get("realized_pnl", 0.0)),
                "net_pnl": trade.get("net_realized_pnl", trade.get("realized_pnl", 0.0)),
                "entry_fee": trade.get("entry_fee", 0.0),
                "exit_fee": trade.get("exit_fee", 0.0),
                "total_fees": trade.get("total_fees", 0.0),
            }
            if close_event:
                for k, v in close_event.items():
                    if k not in ("time", "timestamp"):
                        details_dict[k] = v
                details_dict["recovered"] = True
                details_dict["trade_id"] = tid_int
            else:
                for k in (
                    "entry_reference_price", "entry_price", "exit_reference_price", "exit_price",
                    "spread_enabled", "spread_bps", "slippage_enabled", "slippage_bps",
                ):
                    if k in trade:
                        details_dict[k] = trade[k]

            row = {
                "timestamp": (close_event.get("time") if close_event else None) or trade.get("close_time") or _utc_now().isoformat(),
                "trade_id": tid_int,
                "event_type": "CLOSE",
                "signal": trade.get("signal"),
                "price": trade.get("exit_price"),
                "quantity": trade.get("original_position_size") or trade.get("position_size"),
                "pnl": trade.get("realized_pnl", 0.0),
                "balance": trade.get("balance_after"),
                "reason": trade.get("close_reason", "RECOVERED_CLOSE"),
                "details": json.dumps(details_dict, default=str, sort_keys=True),
            }
            try:
                _ensure_trailing_newline(trades_csv_path)
                from journal.trade_journal import TradeJournal
                TradeJournal._append_csv(trades_csv_path, csv_fields, row)
                recovered_csv += 1
                existing_close_ids.add(tid_int)
            except PermissionError as exc:
                return _make_result(False, "CSV_RECOVERY", len(trades), recovered_sqlite, recovered_csv, 0, "PERMISSION_ERROR", f"Permission denied writing CSV mirror for trade #{tid_int}: {exc}", exc)
            except OSError as exc:
                return _make_result(False, "CSV_RECOVERY", len(trades), recovered_sqlite, recovered_csv, 0, "CSV_ERROR", f"Filesystem error writing CSV mirror for trade #{tid_int}: {exc}", exc)
            except Exception as exc:
                return _make_result(False, "CSV_RECOVERY", len(trades), recovered_sqlite, recovered_csv, 0, "CSV_ERROR", f"Error writing CSV mirror for trade #{tid_int}: {exc}", exc)

    skipped_count = len(valid_trades) - max(recovered_sqlite, recovered_csv)
    return _make_result(
        success=True,
        stage="COMPLETE",
        trades_checked=len(valid_trades),
        rec_sqlite=recovered_sqlite,
        rec_csv=recovered_csv,
        skipped=max(0, skipped_count),
    )


def print_history(limit: int = 20) -> None:
    paper=PaperTradingEngine(initial_balance=INITIAL_PAPER_BALANCE,state_file=PAPER_STATE_FILE,journal_db=JOURNAL_DB_FILE,trades_csv=TRADES_CSV_FILE,allow_synthetic_sell=ALLOW_SYNTHETIC_SELL); journal=TradeJournal(); trades=paper.get_recent_trades(limit)
    print("="*100); print(f"CLOSED TRADE HISTORY — last {limit}"); print("="*100)
    if not trades: print("No fully closed paper trades yet."); return
    for t in reversed(trades):
        print(f"#{t.get('trade_id')} {t.get('signal')} | signal {t.get('signal_id') or 'LEGACY'} | {t.get('open_time')} -> {t.get('close_time')}")
        print(f"  Entry {float(t.get('entry_price',0)):.2f} | Exit {float(t.get('exit_price',0)):.2f} | Reason {t.get('close_reason')} | P&L {float(t.get('realized_pnl',0)):+.4f} USDT")
        print(f"  Duration {_duration_text(float(t.get('duration_seconds') or 0))} | Balance after {float(t.get('balance_after',0)):.2f}")


def print_trade(trade_id: int) -> None:
    paper=PaperTradingEngine(initial_balance=INITIAL_PAPER_BALANCE,state_file=PAPER_STATE_FILE,journal_db=JOURNAL_DB_FILE,trades_csv=TRADES_CSV_FILE,allow_synthetic_sell=ALLOW_SYNTHETIC_SELL); journal=TradeJournal(); trade=paper.get_trade(trade_id)
    if not trade: print(f"Trade #{trade_id} not found."); return
    print(json.dumps({k:v for k,v in trade.items() if k!="management_events"},indent=2,default=str)); print("\nEVENT TIMELINE")
    # Merge durable SQLite events with the position's own management_events so
    # a legacy/migrated trade still exposes every event even if its early
    # events pre-date the journal schema.
    events=[]; seen=set()
    for e in list(trade.get("management_events",[]) or []) + list(journal.trade_timeline(trade_id) or []):
        key=(str(e.get("timestamp") or e.get("time")), str(e.get("event_type") or e.get("type")), str(e.get("price")), str(e.get("pnl")))
        if key in seen: continue
        seen.add(key); events.append(e)
    events.sort(key=lambda e: str(e.get("timestamp") or e.get("time") or ""))
    for e in events: print(f"{e.get('timestamp') or e.get('time')} | {e.get('event_type') or e.get('type')} | price {e.get('price')} | pnl {e.get('pnl')} | {e.get('reason','')}")


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except (OSError, PermissionError, ProcessLookupError):
        if sys.platform == "win32":
            try:
                import ctypes
                kernel32 = ctypes.windll.kernel32
                handle = kernel32.OpenProcess(0x1000, False, pid)
                if handle:
                    kernel32.CloseHandle(handle)
                    return True
            except Exception:
                pass
        return False


# Lock files are persistent coordination points. Never unlink them: doing so can
# create a second inode and allow two processes to own different locks.
_SESSION_LOCK_HANDLES: dict[str, tuple[int, int]] = {}
_SESSION_LOCK_GUARD = threading.Lock()


def _session_lock_key(lock_path: Path) -> str:
    return str(Path(lock_path).resolve())


def _acquire_session_lock(lock_path: Path) -> bool:
    """Nonblocking OS-held cross-process lock, released on crash/handle close.

    Windows uses msvcrt.locking on byte zero; POSIX uses flock. The lock file
    intentionally remains on disk after release. Its content/PID is NOT used
    to establish ownership. Only the OS lock grants financial-write authority.
    """
    lock_path = Path(lock_path)
    key = _session_lock_key(lock_path)
    with _SESSION_LOCK_GUARD:
        if key in _SESSION_LOCK_HANDLES:
            return False
        fd = None
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
            if sys.platform == "win32":
                import msvcrt
                # msvcrt locks a byte range. Ensure byte zero exists; no
                # ownership data is ever inferred from its contents.
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\0")
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _SESSION_LOCK_HANDLES[key] = (fd, os.getpid())
            return True
        except (OSError, PermissionError):
            if fd is not None:
                os.close(fd)
            return False


def _release_session_lock(lock_path: Path) -> bool:
    """Release only the OS lock owned by this process; never unlink its file."""
    key = _session_lock_key(Path(lock_path))
    with _SESSION_LOCK_GUARD:
        owned = _SESSION_LOCK_HANDLES.get(key)
        if owned is None or owned[1] != os.getpid():
            return False
        fd, _ = owned
        try:
            if sys.platform == "win32":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            _SESSION_LOCK_HANDLES.pop(key, None)
            os.close(fd)
        return True


def _steal_stale_lock(lock_path: Path) -> bool:
    """Compatibility wrapper: OS locks auto-release on crash; NEVER unlink."""
    return _acquire_session_lock(lock_path)


def _print_diagnostic_exit_notice(paper: PaperTradingEngine | None = None) -> None:
    print("\n" + "=" * 92)
    if paper is not None and paper.has_open_position():
        pos = paper.get_open_position()
        print(f"⚠️  CRITICAL DIAGNOSTIC WARNING: A PAPER POSITION (#{pos.get('trade_id')}) IS CURRENTLY OPEN ON DISK!")
        print("⚠️  --once IS A SINGLE-CYCLE DIAGNOSTIC RUN AND DOES NOT ACTIVELY MONITOR STOPS.")
        print("⚠️  NO ACTIVE SL/TP OR TRAILING MONITORING CONTINUES AFTER THIS PROCESS EXITS!")
        print("⚠️  TO RESUME ACTIVE REAL-TIME MONITORING AND PROTECTION, RUN: python main.py")
    else:
        print("DIAGNOSTIC RUN COMPLETE: 100% read-only single cycle. No paper positions created.")
        print("Active stop-loss monitoring does NOT continue after process exit.")
    print("=" * 92)


def _emergency_close_under_lock(
    *,
    p_state: Path,
    lock_path: Path,
    p_db: Path,
    p_csv: Path,
    symbol: str,
    live_price: float | None = None,
    price_fetcher=None,
    runtime_state_file: Path | str | None = None,
    runtime_status_file: Path | str | None = None,
    signal_state_file: Path | str | None = None,
    paper: PaperTradingEngine | None = None,
    journal: TradeJournal | None = None,
    signals: SignalLifecycleStore | None = None,
    runtime: RuntimeState | None = None,
) -> dict:
    """Complete a paper-only close while the caller owns the session OS lock.

    This private function MUST NOT be called without exclusive lock ownership.
    CLI acquires it before calling; the active pilot owns it for its lifetime.
    """
    owned = _SESSION_LOCK_HANDLES.get(_session_lock_key(lock_path))
    if owned is None or owned[1] != os.getpid():
        raise RuntimeError("Emergency close requires ownership of the matching OS session lock")
    if not p_state.exists():
        return {
            "success": False,
            "reason": "NO_STATE_FILE",
            "message": f"State file {p_state} does not exist.",
        }

    paper = paper or PaperTradingEngine(
        initial_balance=INITIAL_PAPER_BALANCE,
        state_file=p_state,
        journal_db=p_db,
        trades_csv=p_csv,
        allow_synthetic_sell=ALLOW_SYNTHETIC_SELL,
    )
    if not paper.has_open_position():
        return {
            "success": False,
            "reason": "NO_OPEN_POSITION",
            "message": "No open paper position found to close.",
        }

    pos = paper.get_open_position()
    pos_id = pos.get("trade_id")
    pos_symbol = pos.get("symbol", symbol)
    if str(pos_symbol).upper() != str(symbol).upper():
        return {
            "success": False,
            "reason": "SYMBOL_MISMATCH",
            "message": f"Open position symbol ({pos_symbol}) does not match requested symbol ({symbol}).",
        }

    # ---------------------------------------------------------------------
    # Step 4 — Price acquisition
    # ---------------------------------------------------------------------
    price = None
    if live_price is not None:
        try:
            price = float(live_price)
        except (TypeError, ValueError, OverflowError):
            return {"success": False, "reason": "INVALID_PRICE", "message": f"Provided live_price is invalid: {live_price}"}
    elif price_fetcher is not None:
        try:
            t0 = time.monotonic()
            price = float(price_fetcher(symbol))
            fetch_latency = time.monotonic() - t0
            if fetch_latency > 5.0:
                return {"success": False, "reason": "STALE_PRICE", "message": f"Price fetch latency ({fetch_latency:.2f}s) exceeded safety maximum of 5.0s."}
        except Exception as exc:
            return {"success": False, "reason": "PRICE_FETCH_FAILED", "message": f"Price fetcher error: {exc}"}
    else:
        try:
            t0 = time.monotonic()
            price = float(get_live_price(symbol))
            fetch_latency = time.monotonic() - t0
            if fetch_latency > 5.0:
                return {"success": False, "reason": "STALE_PRICE", "message": f"Price fetch latency ({fetch_latency:.2f}s) exceeded safety maximum of 5.0s."}
        except Exception as exc:
            return {"success": False, "reason": "PRICE_FETCH_FAILED", "message": f"Failed fetching market price for {symbol}: {exc}"}

    if price is None or not math.isfinite(price) or price <= 0.0:
        return {"success": False, "reason": "INVALID_PRICE", "message": f"Price must be a positive finite number. Got: {price}"}

    # ---------------------------------------------------------------------
    # Step 5 — Close trade (JSON is authoritative; written atomically by engine)
    # ---------------------------------------------------------------------
    close_result = paper.close_trade(price, reason="OPERATOR_EMERGENCY_CLOSE", is_reference_price=True)
    if close_result.get("status") != "CLOSED":
        return {"success": False, "reason": "CLOSE_FAILED", "message": close_result.get("reason", "Unknown engine error")}

    closed_trade = close_result.get("trade")

    # ---------------------------------------------------------------------
    # Step 6 — Mirror synchronization (non-authoritative; partial failure is safe)
    # ---------------------------------------------------------------------
    sync_errors: list[str] = []
    try:
        journal = journal or TradeJournal(db_path=p_db, trades_csv=p_csv)
    except Exception as exc:
        # JSON has already been closed; journal constructor failures must be
        # reported as PARTIAL_SYNC rather than escaping as an ambiguous error.
        journal = None
        sync_errors.append(f"Journal initialization failed [{type(exc).__name__}]: trade #{pos_id}")

    if journal is not None:
        try:
            journal.sync_closed_trade(closed_trade, symbol=symbol)
        except Exception as exc:
            sync_errors.append(f"SQLite sync failed [{type(exc).__name__}]: trade #{pos_id}")

        for ev in close_result.get("events", []):
            try:
                journal.log_trade_event(ev, position=None, balance=paper.get_balance())
            except Exception as exc:
                sync_errors.append(f"Event log failed [{type(exc).__name__}]: {ev.get('type', 'unknown')}")

    try:
        sig_store = signals or SignalLifecycleStore(signal_state_file or SIGNAL_STATE_FILE)
        sig_store.close_active("OPERATOR_EMERGENCY_CLOSE", trade_id=pos_id, closed_at=closed_trade.get("close_time"))
    except Exception:
        pass

    try:
        r_state = runtime or RuntimeState(runtime_state_file or RUNTIME_STATE_FILE)
        r_state.clear()
    except Exception:
        pass

    try:
        _write_runtime_status(
            started=None,
            live_price=price,
            message=f"Operator emergency close executed for trade #{pos_id}.",
            paper=paper,
            pending=None,
            analysis=None,
            signal_lifecycle=None,
            fundamental=None,
            runtime_status_file=runtime_status_file or RUNTIME_STATUS_FILE,
        )
    except Exception:
        pass

    # ---------------------------------------------------------------------
    # Step 7 — Return result with PARTIAL_SYNC warning if mirrors incomplete
    # ---------------------------------------------------------------------
    if sync_errors:
        warning_lines = "\n".join(f"  ⚠  {e}" for e in sync_errors)
        warning_msg = (
            f"⚠⚠⚠  PARTIAL SYNC — RECOVERY REQUIRED  ⚠⚠⚠\n"
            f"Trade #{pos_id} is CLOSED in paper_state.json (authoritative).\n"
            f"However, the following mirror synchronization errors occurred:\n"
            f"{warning_lines}\n"
            f"On the NEXT bot startup, mirror recovery will automatically re-sync.\n"
            f"Do NOT open a new position until a clean startup confirms recovery."
        )
        print(warning_msg, file=sys.stderr)
        return {
            "success": True,
            "status": "PARTIAL_SYNC",
            "reason": "PARTIAL_SYNC",
            "partial_sync": True,
            "recovery_required": True,
            "mirrors_synced": False,
            "sync_errors": sync_errors,
            "trade": closed_trade,
            "pnl": close_result.get("pnl"),
            "balance": paper.get_balance(),
            "message": (
                f"Trade #{pos_id} closed in JSON at {closed_trade.get('exit_price')} "
                f"(PnL {close_result.get('pnl'):+.4f} USDT) but mirror sync incomplete. "
                f"Recovery required on next startup. Details: {sync_errors}"
            ),
        }

    return {
        "success": True,
        "status": "COMPLETED",
        "reason": "EMERGENCY_CLOSED",
        "partial_sync": False,
        "recovery_required": False,
        "mirrors_synced": True,
        "trade": closed_trade,
        "pnl": close_result.get("pnl"),
        "balance": paper.get_balance(),
        "message": f"Trade #{pos_id} successfully emergency closed at {closed_trade.get('exit_price')} with PnL {close_result.get('pnl'):+.4f} USDT.",
    }



def emergency_paper_close(
    *,
    paper_state_file: Path | str | None = None,
    journal_db_file: Path | str | None = None,
    trades_csv_file: Path | str | None = None,
    runtime_state_file: Path | str | None = None,
    runtime_status_file: Path | str | None = None,
    signal_state_file: Path | str | None = None,
    confirm: bool = False,
    symbol: str = SYMBOL,
    live_price: float | None = None,
    price_fetcher=None,
    lock_file: Path | str | None = None,
) -> dict:
    """Operator-confirmed, paper-only close; OS lock excludes other writers."""
    if not confirm:
        return {"success": False, "reason": "CONFIRMATION_REQUIRED",
                "message": "Emergency paper close requires --confirm."}
    p_state = Path(paper_state_file or PAPER_STATE_FILE)
    p_db = Path(journal_db_file or JOURNAL_DB_FILE)
    p_csv = Path(trades_csv_file or TRADES_CSV_FILE)
    p_lock = Path(lock_file) if lock_file else p_state.parent / "pilot_session.lock"
    if not _acquire_session_lock(p_lock):
        return {"success": False, "reason": "CONCURRENT_PROCESS_ACTIVE", "pilot_active": True,
                "message": ("A process holds the OS session lock. No financial files were changed. "
                            "If a supervised pilot is active, enter 'CLOSE <trade_id> CONFIRM' "
                            "in that pilot's terminal; do not terminate the monitor while a position is open.")}
    try:
        return _emergency_close_under_lock(
            p_state=p_state, lock_path=p_lock, p_db=p_db, p_csv=p_csv, symbol=symbol,
            live_price=live_price, price_fetcher=price_fetcher,
            runtime_state_file=runtime_state_file, runtime_status_file=runtime_status_file,
            signal_state_file=signal_state_file,
        )
    finally:
        _release_session_lock(p_lock)



def main(
    once: bool = False,
    pilot: bool = False,
    pilot_duration: float = 120.0,
    entry_cutoff: float = 90.0,
    min_runway: float = 15.0,
    *,
    paper_state_file: Path | str | None = None,
    journal_db_file: Path | str | None = None,
    trades_csv_file: Path | str | None = None,
    runtime_state_file: Path | str | None = None,
    runtime_status_file: Path | str | None = None,
    signal_state_file: Path | str | None = None,
    validation_runtime_file: Path | str | None = None,
    max_cycles: int | None = None,
    operator_console: PilotOperatorConsole | None = None,
) -> None:
    if once and pilot:
        raise ValueError("Conflicting modes: --once and --pilot cannot be combined.")
    if pilot:
        try:
            p_dur = float(pilot_duration)
            e_cut = float(entry_cutoff)
            m_run = float(min_runway)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Pilot timing arguments must be numeric: {exc}") from exc
        if not (math.isfinite(p_dur) and math.isfinite(e_cut) and math.isfinite(m_run)):
            raise ValueError("Pilot timing arguments must be finite numbers.")
        if p_dur <= 0.0:
            raise ValueError(f"Pilot duration must be positive (> 0). Got: {p_dur}")
        if e_cut <= 0.0:
            raise ValueError(f"Entry cutoff must be positive (> 0). Got: {e_cut}")
        if e_cut >= p_dur:
            raise ValueError(f"Entry cutoff ({e_cut}m) must be strictly less than pilot duration ({p_dur}m).")
        if m_run < 0.0 or m_run > e_cut:
            raise ValueError(f"Minimum runway ({m_run}m) must be non-negative and <= entry cutoff ({e_cut}m).")

    p_state = Path(paper_state_file or PAPER_STATE_FILE)
    p_db = Path(journal_db_file or JOURNAL_DB_FILE)
    p_csv = Path(trades_csv_file or TRADES_CSV_FILE)
    p_rstate = Path(runtime_state_file or RUNTIME_STATE_FILE)
    p_rstatus = Path(runtime_status_file or RUNTIME_STATUS_FILE)
    p_lock = p_state.parent / "pilot_session.lock"

    if pilot:
        operator_console = operator_console or PilotOperatorConsole()
        if max_cycles is None and not operator_console.enabled:
            raise RuntimeError("Supervised paper pilot requires an interactive local terminal for operator emergency close.")
        if operator_console.enabled:
            print("PAPER PILOT OPERATOR CONTROL: type CLOSE <trade_id> CONFIRM then Enter "
                  "to request an immediate paper-only close in this monitor.")

    if not once and not _acquire_session_lock(p_lock):
        print("FATAL: OS session lock unavailable; another bot/close process may be active.", file=sys.stderr)
        sys.exit(1)

    try:
        paper = PaperTradingEngine(INITIAL_PAPER_BALANCE, state_file=p_state, journal_db=p_db, trades_csv=p_csv, allow_synthetic_sell=ALLOW_SYNTHETIC_SELL, read_only=once)
        runtime = RuntimeState(p_rstate, read_only=once)
        validation_runtime = RuntimeTracker(validation_runtime_file or VALIDATION_RUNTIME_FILE, read_only=once)
        journal = TradeJournal(db_path=p_db, trades_csv=p_csv, read_only=once)
        signals = SignalLifecycleStore(signal_state_file or SIGNAL_STATE_FILE, read_only=once)
        recovery = recover_journal_mirrors(paper, journal, symbol=SYMBOL, read_only=once)
        if not recovery.get("safe_to_start", False):
            error_msg = f"Startup journal mirror recovery FAILED at stage '{recovery.get('stage')}': [{recovery.get('error_category')}] {recovery.get('error_message')}"
            has_pos = paper.has_open_position()
            pos_warning = ""
            if has_pos:
                pos = paper.get_open_position()
                pos_warning = (
                    f"\nCRITICAL SAFETY ALERT: An open position exists (#{pos.get('trade_id')}) "
                    f"and is NOT being actively monitored by the stopped process. "
                    f"Stop-loss protection is NOT active while process is halted. Operator intervention required!"
                )
            full_msg = f"FATAL: {error_msg}. New entries blocked; startup halted.{pos_warning}"
            print(full_msg, file=sys.stderr)
            raise JournalRecoveryError(
                message=full_msg,
                stage=recovery.get("stage", "UNKNOWN"),
                error_category=recovery.get("error_category", "UNKNOWN"),
                details=recovery,
            )
        fundamental_engine = FundamentalEngine(db_path=p_db, read_only=once) if FUNDAMENTAL_ENABLED else None
        saved = runtime.load()
        pending = saved.get("pending")
        stable_signal = saved.get("stable_signal")
        stable_count = int(saved.get("stable_count", 0) or 0)
        if paper.has_open_position():
            if not once:
                signals.restore_from_position(paper.get_open_position())
            pending = None
            stable_signal = None
            stable_count = 0
            if not once:
                runtime.clear()
        elif pending:
            try:
                if time.time() - float(pending.get("created_at", 0)) > PENDING_EXPIRY_SECONDS:
                    pending = None
                    stable_signal = None
                    stable_count = 0
                    if not once:
                        runtime.clear()
                        signals.close_active("PENDING_EXPIRED", status="CANCELLED")
            except Exception:
                pending = None
                stable_signal = None
                stable_count = 0
                if not once:
                    runtime.clear()

        analysis = None
        fundamental = fundamental_engine.get_cached() if fundamental_engine else None
        live_price = None
        next_analysis = 0.0
        next_fundamental = 0.0
        next_dashboard = 0.0
        last_message = "Bot started."
        session_started = time.time()
        session_start_mono = time.monotonic()
        pilot_duration_seconds = float(pilot_duration) * 60.0 if pilot else 0.0
        entry_cutoff_seconds = float(entry_cutoff) * 60.0 if pilot else 0.0
        min_runway_seconds = float(min_runway) * 60.0 if pilot else 0.0
        overtime_monitoring = False
        cycle_count = 0
        emergency_entry_freeze = False

        while True:
            try:
                now = time.time()
                now_mono = time.monotonic()
                if not once:
                    validation_runtime.heartbeat(now)
                cycle_count += 1
                if max_cycles is not None and cycle_count > max_cycles:
                    break

                elapsed_seconds = now_mono - session_start_mono

                # Operator commands are consumed only by the lock-owning pilot
                # monitor thread. The console reader never writes financial files.
                if pilot and operator_console is not None:
                    command = operator_console.poll()
                    if command:
                        position = paper.get_open_position()
                        expected = (f"CLOSE {position.get('trade_id')} CONFIRM"
                                    if position else None)
                        if expected is None:
                            print("Operator close ignored: no open paper position.", file=sys.stderr)
                        elif command.upper().split() != expected.upper().split():
                            print(f"Operator command rejected. To close trade #{position.get('trade_id')}, "
                                  f"type exactly: {expected}", file=sys.stderr)
                        else:
                            emergency_entry_freeze = True
                            # The pilot still owns the OS session lock here.
                            # Use a fresh price, not a cached ticker.
                            try:
                                result = _emergency_close_under_lock(
                                    p_state=p_state, lock_path=p_lock, p_db=p_db,
                                    p_csv=p_csv, symbol=SYMBOL, price_fetcher=get_live_price,
                                    runtime_state_file=p_rstate, runtime_status_file=p_rstatus,
                                    signal_state_file=signal_state_file or SIGNAL_STATE_FILE,
                                    paper=paper, journal=journal, signals=signals, runtime=runtime,
                                )
                            except Exception as exc:
                                print(f"EMERGENCY CLOSE ERROR: {type(exc).__name__}. "
                                      "Pilot remains active; new entries disabled.", file=sys.stderr)
                                continue
                            if result.get("success"):
                                exit_code = _report_emergency_close_cli_result(result)
                                if exit_code == 2:
                                    raise SystemExit(2)
                                return  # Flat account; do not open a new trade.
                            print(f"EMERGENCY CLOSE NOT COMPLETED: {result.get('message', result.get('reason'))}. "
                                  "Monitoring continues; new entries disabled.", file=sys.stderr)

                # Pilot Phase 2: Entry Cutoff Calculation
                pilot_cutoff_reached = emergency_entry_freeze
                if pilot:
                    time_to_cutoff = entry_cutoff_seconds - elapsed_seconds
                    if elapsed_seconds >= entry_cutoff_seconds or time_to_cutoff < min_runway_seconds:
                        pilot_cutoff_reached = True

                # Pilot Phase 3: Window Expiry
                if pilot and (elapsed_seconds >= pilot_duration_seconds):
                    if not paper.has_open_position():
                        if not once:
                            _write_runtime_status(
                                started=session_started,
                                live_price=live_price,
                                message="Supervised pilot session duration elapsed with flat account. Clean shutdown complete.",
                                paper=paper,
                                pending=None,
                                analysis=analysis,
                                signal_lifecycle=signals.active(),
                                fundamental=fundamental,
                                runtime_status_file=p_rstatus,
                                pilot_status="COMPLETED_FLAT",
                            )
                        print("\n" + "=" * 92)
                        print("Supervised pilot session duration elapsed with flat account. Clean shutdown complete.")
                        print("=" * 92)
                        return
                    else:
                        overtime_monitoring = True

                # Stage S1: Reconcile offline/network gaps FIRST before fetching live price for position management
                if paper.has_open_position() and not once:
                    try:
                        rec = reconcile_open_position(paper, symbol=SYMBOL, journal=journal)
                        if rec.get("processed", 0):
                            last_message = f"Reconciled {rec['processed']} missed 1m candles."
                        if rec.get("status") == "CLOSED":
                            _finalize_closed_trade(rec, journal=journal, signals=signals)
                            stable_signal = None
                            stable_count = 0
                            pending = None
                            runtime.clear()
                            last_message = f"Offline-gap reconciliation closed trade: {rec.get('reason')} | P&L {rec.get('pnl', 0):+.4f} USDT"
                    except Exception as exc:
                        last_message = f"Reconciliation warning: {exc}; live monitoring continues."

                # Fetch fresh live price for this iteration
                try:
                    live_price = get_live_price(SYMBOL)
                except Exception as exc:
                    last_message = f"Market price error: {exc}; retrying without changing trade state."
                    if not once:
                        _write_runtime_status(started=session_started, live_price=live_price, message=last_message, paper=paper, pending=pending, analysis=analysis, signal_lifecycle=signals.active(), fundamental=fundamental, runtime_status_file=p_rstatus)
                    if once:
                        print(f"FATAL: Diagnostic run failed fetching market price: {exc}", file=sys.stderr)
                        print_dashboard(paper, live_price, analysis, pending, stable_signal, stable_count, signals.active(), fundamental, last_message, session_started, False)
                        _print_diagnostic_exit_notice(paper)
                        sys.exit(1)
                    time.sleep(max(1.0, NETWORK_RETRY_SECONDS))
                    continue

                # Apply only freshly fetched live price to the position IF STILL OPEN (continuous/pilot mode only)
                if paper.has_open_position() and not once:
                    tick_time = _utc_now()
                    if not check_and_record_reconciliation_latency_gap(paper, tick_time=tick_time):
                        last_message = "Latency gap persistence error; aborting price update to preserve retryable state."
                        _write_runtime_status(started=session_started, live_price=live_price, message=last_message, paper=paper, pending=pending, analysis=analysis, signal_lifecycle=signals.active(), fundamental=fundamental, runtime_status_file=p_rstatus)
                        time.sleep(max(1.0, NETWORK_RETRY_SECONDS))
                        continue

                    update = paper.update_price(live_price, event_time=tick_time)
                    for event in update.get("events", []):
                        warning = _safe_log_trade(journal, event, position=update.get("trade") or update.get("position") or paper.get_open_position(), balance=paper.get_balance())
                        if warning:
                            last_message = warning
                    if update.get("status") == "CLOSED":
                        _finalize_closed_trade(update, journal=journal, signals=signals)
                        pending = None
                        stable_signal = None
                        stable_count = 0
                        runtime.clear()
                        last_message = f"Position closed: {update.get('reason')} | total P&L {update.get('pnl', 0):+.4f} USDT"
                    elif update.get("events"):
                        last_message = "Trade management: " + ", ".join(e.get("type", "EVENT") for e in update["events"])

                if fundamental_engine and not once and now >= next_fundamental:
                    try:
                        fundamental = fundamental_engine.refresh(live_price=live_price)
                        journal.log_fundamental_snapshot(fundamental)
                        next_fundamental = now + _fundamental_refresh_delay(fundamental)
                    except Exception as exc:
                        next_fundamental = now + min(60, FUNDAMENTAL_REFRESH_SECONDS)
                        last_message = f"Fundamental refresh warning: {exc}"

                if now >= next_analysis:
                    action = ""
                    try:
                        analysis = run_analysis(refresh=True, fundamental=fundamental)
                        next_analysis = now + ANALYSIS_INTERVAL_SECONDS
                        decision = analysis["decision"]
                        side = str(decision.get("signal", "HOLD")).upper()
                        confidence = float(decision.get("confidence", 0) or 0)
                        if not analysis["data_fresh"]:
                            side = "HOLD"
                            action = "STALE_BLOCK"
                            last_message = "Signal blocked: primary data is stale."
                        elif side == "SELL" and not ALLOW_SYNTHETIC_SELL:
                            side = "HOLD"
                            action = "SELL_BLOCKED_POLICY_A"
                            last_message = "Signal blocked: synthetic SELL entries are disabled by policy (Spot Long + Cash only)."
                        elif pilot_cutoff_reached:
                            side = "HOLD"
                            action = "PILOT_ENTRY_CUTOFF_BLOCKED"
                            last_message = "Signal blocked: pilot entry cutoff reached (new entries prohibited)."

                        if paper.has_open_position():
                            pos = paper.get_open_position()
                            if side in {"BUY", "SELL"} and side != pos.get("signal"):
                                action = "OPPOSITE_SIGNAL_IGNORED_POSITION_ACTIVE"
                                last_message = f"Opposite {side} signal ignored: {pos.get('signal')} position #{pos.get('trade_id')} is currently active."
                            pending = None
                            stable_signal = None
                            stable_count = 0
                        elif side in {"BUY", "SELL"}:
                            active = signals.active()
                            if active and active.get("side") != side:
                                if not once:
                                    signals.close_active("SIGNAL_SIDE_FLIP", status="INVALIDATED")
                                pending = None
                                stable_signal = None
                                stable_count = 0
                                active = None
                            if not active and not once:
                                created = signals.ensure_detected(
                                    symbol=SYMBOL,
                                    side=side,
                                    primary_candle_time=analysis["latest_primary_close"],
                                    confidence=confidence,
                                    reason=decision.get("reason", ""),
                                    strategy_version=STRATEGY_VERSION,
                                    market_score=analysis["market"].get("total"),
                                    advanced=analysis.get("advanced"),
                                    fundamental=fundamental,
                                )
                                if created.get("blocked"):
                                    side = "HOLD"
                                    action = "SIGNAL_ALREADY_TRADED"
                                    last_message = "Duplicate signal fingerprint blocked; waiting for a fresh primary candle/setup."
                                else:
                                    active = created
                                    action = "SIGNAL_DETECTED"

                            if side in {"BUY", "SELL"}:
                                if pending and pending.get("signal") != side:
                                    pending = None
                                    action = "PENDING_CANCEL_SIDE_FLIP"
                                stable_count = min(stable_count + 1, REQUIRED_SIGNAL_CYCLES) if stable_signal == side else 1
                                stable_signal = side
                                if stable_count >= REQUIRED_SIGNAL_CYCLES and pending is None:
                                    pending = create_pending_entry(side, confidence, analysis["market"], now)
                                    active = signals.active() or {}
                                    pending["signal_id"] = active.get("signal_id")
                                    pending["signal_generated_at"] = active.get("generated_at")
                                    pending["signal_fingerprint"] = active.get("fingerprint")
                                    if not once:
                                        signals.update_status("PENDING_ENTRY", pending_created_at=_utc_now().isoformat())
                                    action = "PENDING_CREATED"
                                    last_message = f"{side} stable; waiting for pullback/retest around {pending['anchor']:.2f}, then confirmation."
                        else:
                            stable_signal = None
                            stable_count = 0
                            if pending is not None:
                                pending = None
                                action = "PENDING_CANCEL_SIGNAL"
                            active = signals.active()
                            if active and active.get("status") != "IN_TRADE" and not once:
                                signals.close_active("SIGNAL_RETURNED_HOLD", status="INVALIDATED")

                        if not once:
                            runtime.save(pending=pending, stable_signal=stable_signal, stable_count=stable_count)
                            warning = _safe_log_signal(journal, symbol=SYMBOL, live_price=live_price, analysis=analysis, action=action, pending_status=pending.get("status", "") if pending else "")
                            if warning:
                                last_message = warning
                    except Exception as exc:
                        next_analysis = now + 15
                        last_message = f"Analysis error: {exc}"
                        if once:
                            print(f"FATAL: Diagnostic market analysis failed: {exc}", file=sys.stderr)
                            print_dashboard(paper, live_price, analysis, pending, stable_signal, stable_count, signals.active(), fundamental, last_message, session_started, False)
                            _print_diagnostic_exit_notice(paper)
                            sys.exit(1)

                if pending and not paper.has_open_position():
                    if pilot_cutoff_reached:
                        pending = None
                        stable_signal = None
                        stable_count = 0
                        if not once:
                            runtime.clear()
                            signals.close_active("PILOT_ENTRY_CUTOFF_REACHED", status="CANCELLED")
                        last_message = "Pilot entry cutoff reached; active pending entry safely cancelled."
                    elif now - float(pending.get("created_at", now)) > PENDING_EXPIRY_SECONDS:
                        pending = None
                        stable_signal = None
                        stable_count = 0
                        if not once:
                            runtime.clear()
                            signals.close_active("PENDING_EXPIRED", status="CANCELLED")
                        last_message = "Pending entry expired."
                    else:
                        check = evaluate_pending_entry(pending, live_price, analysis.get("mtf_data") if analysis else None)
                        pending = check["pending"]
                        action = check["action"]
                        if action == "CANCEL":
                            last_message = check["reason"]
                            pending = None
                            stable_signal = None
                            stable_count = 0
                            if not once:
                                runtime.clear()
                                signals.close_active("ENTRY_INVALIDATED", status="CANCELLED")
                        elif action == "ENTER":
                            if once:
                                last_message = f"Diagnostic --once mode: {pending['signal']} entry confirmed in analysis but execution blocked (read-only mode)."
                            elif pending["signal"] == "SELL" and not ALLOW_SYNTHETIC_SELL:
                                last_message = "Entry confirmation reached but synthetic SELL blocked by policy (Spot Long + Cash only)."
                                pending = None
                                stable_signal = None
                                stable_count = 0
                                runtime.clear()
                                signals.close_active("ENTRY_BLOCKED_POLICY_A", status="CANCELLED")
                            else:
                                plan = risk_analyze(
                                    paper.get_balance(),
                                    live_price,
                                    signal=pending["signal"],
                                    risk_percent=RISK_PERCENT,
                                    reward_multiple=REWARD_MULTIPLE,
                                    trading_costs_enabled=paper.trading_costs_enabled,
                                    fee_rate=paper.fee_rate,
                                    spread_enabled=paper.spread_enabled,
                                    spread_bps=paper.spread_bps,
                                    slippage_enabled=paper.slippage_enabled,
                                    slippage_bps=paper.slippage_bps,
                                )
                                allowed, safety_reason = can_execute(
                                    signal=pending["signal"],
                                    confidence=pending["confidence"],
                                    entry_price=plan["entry"],
                                    stop_loss=plan["stop_loss"],
                                    take_profit=plan["take_profit"],
                                    position_size=plan["position_size"],
                                    risk_reward=plan["risk_reward"],
                                    balance=paper.get_balance(),
                                    risk_percent=RISK_PERCENT,
                                    trading_costs_enabled=paper.trading_costs_enabled,
                                    fee_rate=paper.fee_rate,
                                    spread_enabled=paper.spread_enabled,
                                    spread_bps=paper.spread_bps,
                                    slippage_enabled=paper.slippage_enabled,
                                    slippage_bps=paper.slippage_bps,
                                )
                                if allowed:
                                    active = signals.active() or {}
                                    opened = paper.open_trade(
                                        signal=pending["signal"],
                                        entry_price=plan["entry"],
                                        stop_loss=plan["stop_loss"],
                                        take_profit=plan["take_profit"],
                                        position_size=plan["position_size"],
                                        confidence=pending["confidence"],
                                        risk_reward=plan["risk_reward"],
                                        timeframe=PRIMARY_TIMEFRAME,
                                        entry_reason=(f"{analysis['decision'].get('reason','')} Entry confirmation: {check.get('reason','')}").strip(),
                                        signal_id=active.get("signal_id"),
                                        signal_generated_at=active.get("generated_at"),
                                        signal_fingerprint=active.get("fingerprint"),
                                        signal_reason=active.get("original_reason"),
                                        fundamental_snapshot=fundamental,
                                    )
                                    last_message = opened["reason"]
                                    for event in opened.get("events", []):
                                        _safe_log_trade(journal, event, position=opened.get("position"), balance=paper.get_balance())
                                    if opened.get("success"):
                                        signals.link_trade(opened["position"]["trade_id"])
                                        pending = None
                                        stable_signal = None
                                        stable_count = 0
                                        runtime.clear()
                                else:
                                    last_message = f"Entry confirmation reached but safety blocked trade: {safety_reason}"
                        else:
                            if not once:
                                runtime.save(pending=pending, stable_signal=stable_signal, stable_count=stable_count)

                if once:
                    print_dashboard(paper, live_price, analysis, pending, stable_signal, stable_count, signals.active(), fundamental, last_message, session_started, False)
                    _print_diagnostic_exit_notice(paper)
                    return

                if overtime_monitoring:
                    pos = paper.get_open_position()
                    last_message = f"*** OVERTIME MONITORING: Pilot window expired but position #{pos.get('trade_id') if pos else 'N/A'} remains OPEN. Monitoring active. ***"

                if now >= next_dashboard:
                    _write_runtime_status(started=session_started, live_price=live_price, message=last_message, paper=paper, pending=pending, analysis=analysis, signal_lifecycle=signals.active(), fundamental=fundamental, runtime_status_file=p_rstatus, overtime_monitoring=overtime_monitoring)
                    print_dashboard(paper, live_price, analysis, pending, stable_signal, stable_count, signals.active(), fundamental, last_message, session_started, True)
                    if overtime_monitoring:
                        print("=" * 92)
                        print("⚠️  PILOT SUPERVISION WINDOW EXPIRED — POSITION REMAINS OPEN — OVERTIME ACTIVE")
                        print("⚠️  Active price polling, stop-loss and take-profit monitoring continues.")
                        print("=" * 92)
                    next_dashboard = now + DASHBOARD_INTERVAL_SECONDS
                time.sleep(max(0.2, PRICE_POLL_SECONDS))
            except KeyboardInterrupt:
                has_pos = paper.has_open_position()
                if has_pos:
                    pos = paper.get_open_position()
                    pos_id = pos.get("trade_id", "UNKNOWN")
                    msg = f"OPERATOR SHUTDOWN: Process halted while position #{pos_id} is OPEN! Local stop-loss and take-profit protection is NOT ACTIVE while process is stopped."
                    if not once:
                        runtime.save(pending=pending, stable_signal=stable_signal, stable_count=stable_count)
                        _write_runtime_status(started=session_started, live_price=live_price, message=msg, paper=paper, pending=pending, analysis=analysis, signal_lifecycle=signals.active(), fundamental=fundamental, unmonitored_position_warning=True, runtime_status_file=p_rstatus)
                    print("\n" + "=" * 92)
                    print(f"⚠️  CRITICAL OPERATIONAL ALERT: BOT HALTED WHILE POSITION #{pos_id} IS STILL OPEN!")
                    print("⚠️  Local stop-loss and take-profit monitoring is NO LONGER ACTIVE while the process is stopped.")
                    print("⚠️  To restore real-time position monitoring, immediately restart: python main.py")
                    print("=" * 92)
                else:
                    msg = "Bot stopped cleanly by operator with flat account (zero open positions)."
                    if not once:
                        runtime.save(pending=pending, stable_signal=stable_signal, stable_count=stable_count)
                        _write_runtime_status(started=session_started, live_price=live_price, message=msg, paper=paper, pending=pending, analysis=analysis, signal_lifecycle=signals.active(), fundamental=fundamental, unmonitored_position_warning=False, runtime_status_file=p_rstatus)
                    print("\n" + "=" * 92)
                    print("Bot stopped cleanly by operator. Account is flat; persistent states saved.")
                    print("=" * 92)
                break
            except Exception as exc:
                last_message = f"Runtime error: {exc}"
                if once:
                    print(f"FATAL: Diagnostic run encountered unhandled error: {exc}", file=sys.stderr)
                    traceback.print_exc(file=sys.stderr)
                    _print_diagnostic_exit_notice(paper if 'paper' in locals() else None)
                    sys.exit(1)
                time.sleep(max(1.0, NETWORK_RETRY_SECONDS))
    finally:
        if not once:
            _release_session_lock(p_lock)


def _report_emergency_close_cli_result(res: dict) -> int:
    """Return an unambiguous exit code: 0 synced, 1 rejected, 2 partial."""
    if not res.get("success"):
        print(f"EMERGENCY CLOSE REJECTED: {res.get('message', res.get('reason'))}", file=sys.stderr)
        return 1
    if res.get("partial_sync") or res.get("status") == "PARTIAL_SYNC":
        print("WARNING: PAPER POSITION CLOSED, BUT JOURNAL/CSV MIRRORS INCOMPLETE. "
              "RECOVERY REQUIRED. DO NOT RETRY CLOSE BLINDLY.", file=sys.stderr)
        return 2
    trade = res.get("trade") or {}
    print(f"Paper emergency close synchronized: trade #{trade.get('trade_id')} "
          f"at {trade.get('exit_price')}; PnL {res.get('pnl')} USDT")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Persistent BTCUSDT paper-trading bot")
    parser.add_argument("--once", action="store_true", help="Run one pure read-only diagnostic cycle and exit.")
    parser.add_argument("--pilot", action="store_true", help="Run in supervised paper pilot mode.")
    parser.add_argument("--pilot-duration", type=float, default=120.0, help="Pilot duration in minutes (default: 120.0).")
    parser.add_argument("--entry-cutoff", type=float, default=90.0, help="Entry cutoff in minutes (default: 90.0).")
    parser.add_argument("--min-runway", type=float, default=15.0, help="Minimum entry runway in minutes (default: 15.0).")
    parser.add_argument("--emergency-close", action="store_true", help="Request emergency close of current open paper position.")
    parser.add_argument("--confirm", action="store_true", help="Confirm emergency close.")
    parser.add_argument("--history", nargs="?", const=20, type=int, help="Show closed trade history; optional row count.")
    parser.add_argument("--trade", type=int, help="Show one trade and its full event timeline.")
    args = parser.parse_args()

    modes_selected = sum([bool(args.once), bool(args.pilot), bool(args.emergency_close)])
    if modes_selected > 1:
        parser.error("Conflicting modes: --once, --pilot, and --emergency-close cannot be combined.")

    if args.history is not None:
        print_history(args.history)
    elif args.trade is not None:
        print_trade(args.trade)
    elif args.emergency_close:
        sys.exit(_report_emergency_close_cli_result(emergency_paper_close(confirm=args.confirm)))
    else:
        try:
            main(
                once=args.once,
                pilot=args.pilot,
                pilot_duration=args.pilot_duration,
                entry_cutoff=args.entry_cutoff,
                min_runway=args.min_runway,
            )
        except (JournalRecoveryError, SystemExit):
            raise
        except Exception as exc:
            if args.once:
                print(f"FATAL: Diagnostic run failed with error: {exc}", file=sys.stderr)
                sys.exit(1)
            raise
