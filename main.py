from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from api.market_data import get_live_price
from advanced_analysis.engine import analyze as advanced_analyze, apply_to_decision as apply_advanced_to_decision
from bot.analysis import analyze_primary_market, create_pending_entry, evaluate_pending_entry
from bot.runtime_state import RuntimeState
from collector.database import load_candles
from collector.live_collector import update_all_timeframes
from config.settings import (
    ADVANCED_ANALYSIS_ENABLED,
    ADVANCED_ANALYSIS_MODE,
    ADVANCED_BLOCK_OPPOSITE_CONFIDENCE,
    ADVANCED_CONFIRM_BONUS_MAX,
    ANALYSIS_INTERVAL_SECONDS,
    BREAK_EVEN_TRIGGER_R,
    CANDLE_LIMIT,
    DASHBOARD_INTERVAL_SECONDS,
    DATA_TIMEFRAMES,
    INITIAL_PAPER_BALANCE,
    NETWORK_RETRY_SECONDS,
    PAPER_STATE_FILE,
    PARTIAL_CLOSE_FRACTION,
    PARTIAL_TP_R,
    PENDING_EXPIRY_SECONDS,
    PRICE_POLL_SECONDS,
    PRIMARY_MAX_AGE_SECONDS,
    PRIMARY_TIMEFRAME,
    REQUIRED_SIGNAL_CYCLES,
    REWARD_MULTIPLE,
    RISK_PERCENT,
    RUNTIME_STATE_FILE,
    RUNTIME_STATUS_FILE,
    SYMBOL,
    TRAILING_DISTANCE_R,
    TRAILING_TRIGGER_R,
)
from decision_engine.engine import make_decision
from execution.safety import can_execute
from indicators.engine import calculate_all
from journal.trade_journal import TradeJournal
from paper_trading.engine import PaperTradingEngine
from risk_management.risk_manager import analyze as risk_analyze
from strategy.engine import analyze as strategy_analyze
from validation.paper_validation import evaluate_paper_performance
from validation.runtime_tracker import RuntimeTracker


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    temp.replace(path)


def load_market_data(refresh: bool = True) -> tuple[dict, pd.Timestamp, pd.Timestamp, pd.Timedelta, bool]:
    """Refresh completed Binance candles and calculate strategy indicators."""
    if refresh:
        # Quiet refresh: failures are handled by freshness checks below so an
        # intermittent network problem does not crash an already-open position.
        update_all_timeframes(verbose=False)

    data: dict[str, pd.DataFrame] = {}
    for timeframe in DATA_TIMEFRAMES:
        df = load_candles(timeframe=timeframe, limit=CANDLE_LIMIT)
        if df is None or df.empty:
            continue
        calculated = calculate_all(df)
        if calculated is not None and not calculated.empty:
            data[timeframe] = calculated

    if PRIMARY_TIMEFRAME not in data:
        raise RuntimeError("Primary 1h timeframe is unavailable.")

    latest_open = pd.Timestamp(data[PRIMARY_TIMEFRAME].iloc[-1]["Open Time"])
    if latest_open.tzinfo is None:
        latest_open = latest_open.tz_localize("UTC")
    else:
        latest_open = latest_open.tz_convert("UTC")

    latest_close = latest_open + pd.Timedelta(hours=1)
    now = pd.Timestamp.now(tz="UTC")
    age = max(now - latest_close, pd.Timedelta(0))
    fresh = age.total_seconds() <= PRIMARY_MAX_AGE_SECONDS
    return data, latest_open, latest_close, age, fresh


def run_analysis(refresh: bool = True) -> dict:
    mtf_data, latest_open, latest_close, age, fresh = load_market_data(refresh=refresh)
    strategy = strategy_analyze(mtf_data)
    market = analyze_primary_market(mtf_data)
    base_decision = make_decision(market, strategy)

    if ADVANCED_ANALYSIS_ENABLED:
        advanced = advanced_analyze(mtf_data)
        decision = apply_advanced_to_decision(
            base_decision,
            advanced,
            mode=ADVANCED_ANALYSIS_MODE,
            block_opposite_confidence=ADVANCED_BLOCK_OPPOSITE_CONFIDENCE,
            confirm_bonus_max=ADVANCED_CONFIRM_BONUS_MAX,
        )
    else:
        advanced = {
            "signal": "HOLD", "score": 0.0, "confidence": 0.0,
            "reasons": ["advanced analysis disabled"], "components": {}, "warnings": [],
        }
        decision = base_decision
        decision["advanced_mode"] = "DISABLED"

    return {
        "mtf_data": mtf_data,
        "latest_primary": latest_open,
        "latest_primary_close": latest_close,
        "data_age": age,
        "data_fresh": fresh,
        "strategy": strategy,
        "market": market,
        "base_decision": base_decision,
        "advanced": advanced,
        "advanced_mode": ADVANCED_ANALYSIS_MODE if ADVANCED_ANALYSIS_ENABLED else "DISABLED",
        "decision": decision,
    }


def _fmt_pf(value) -> str:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return "0.00"
    if value == float("inf"):
        return "inf"
    return f"{value:.2f}"




def _safe_log_trade(journal: TradeJournal, event: dict, position=None, balance=None) -> str | None:
    try:
        journal.log_trade_event(event, position=position, balance=balance)
        return None
    except Exception as exc:
        return f"Journal trade-event warning: {exc}"


def _safe_log_signal(journal: TradeJournal, **kwargs) -> str | None:
    try:
        journal.log_signal(**kwargs)
        return None
    except Exception as exc:
        return f"Journal signal warning: {exc}"

def _duration_text(seconds: float) -> str:
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days}d {hours:02d}h {minutes:02d}m"
    return f"{hours:02d}h {minutes:02d}m {secs:02d}s"


def print_dashboard(
    paper: PaperTradingEngine,
    live_price: float | None,
    analysis: dict | None,
    pending: dict | None,
    stable_signal: str | None,
    stable_count: int,
    message: str = "",
    session_started: float | None = None,
    clear_screen: bool = True,
) -> None:
    if clear_screen:
        os.system("cls" if os.name == "nt" else "clear")

    account = paper.get_account_snapshot(live_price)
    stats = paper.get_statistics()
    validation = evaluate_paper_performance(paper)

    print("=" * 82)
    print("AI CRYPTO TRADING BOT — LIVE PAPER MODE — COMPLETE + ADVANCED BUILD")
    print("=" * 82)
    print(f"Time UTC          : {_utc_now().isoformat(timespec='seconds')}")
    print(f"Symbol            : {SYMBOL}")
    print(f"Live Price        : {live_price:.2f}" if live_price else "Live Price        : N/A")
    if session_started:
        print(f"Session Uptime    : {_duration_text(time.time() - session_started)}")

    print("-" * 82)
    print("ACCOUNT")
    print(f"Starting Balance  : {account['initial_balance']:.2f} USDT")
    print(f"Realized Balance  : {account['balance']:.2f} USDT")
    print(f"Equity            : {account['equity']:.2f} USDT")
    print(f"Realized P&L      : {account['realized_pnl']:+.4f} USDT")
    print(f"Unrealized P&L    : {account['unrealized_pnl']:+.4f} USDT")
    print(f"Equity ROI        : {account['roi']:+.3f}%")
    print(f"Realized ROI      : {account['realized_roi']:+.3f}%")

    if analysis:
        strategy = analysis["strategy"]
        market = analysis["market"]
        decision = analysis["decision"]
        print("-" * 82)
        print("ANALYSIS")
        print(f"1h Candle Open    : {analysis['latest_primary']}")
        print(f"1h Candle Closed  : {analysis['latest_primary_close']}")
        print(f"Data Age          : {analysis['data_age']}")
        print(f"Data Fresh        : {analysis['data_fresh']}")
        print(f"Market Signal     : {market['signal']:<11} | Score {market['total']:.2f}")
        print(f"Strategy          : {strategy['signal']:<4} | Confidence {strategy['confidence']:.2f}%")
        print(f"Final Signal      : {decision['signal']:<4} | Confidence {decision['confidence']:.2f}%")
        print(f"Reason            : {decision['reason']}")
        print(f"BUY / SELL Score  : {strategy['buy_score']:.2f} / {strategy['sell_score']:.2f}")
        print(f"Stable Signal     : {stable_signal or 'NONE'} ({stable_count}/{REQUIRED_SIGNAL_CYCLES})")

        advanced = analysis.get("advanced", {})
        components = advanced.get("components", {})
        print("-" * 82)
        print("ADVANCED PRICE-ACTION / LIQUIDITY CONFLUENCE")
        print(f"Mode              : {analysis.get('advanced_mode', 'OBSERVE')}" + (" (does not affect entries)" if analysis.get('advanced_mode') == 'OBSERVE' else ""))
        print(f"Advanced Signal   : {advanced.get('signal', 'HOLD'):<4} | Score {float(advanced.get('score', 0.0) or 0.0):+.2f} | Confidence {float(advanced.get('confidence', 0.0) or 0.0):.2f}%")
        s1 = components.get("structure_1h", {})
        s4 = components.get("structure_4h", {})
        l1 = components.get("liquidity_1h", {})
        l15 = components.get("liquidity_15m", {})
        fib = components.get("fibonacci_1h", {})
        gap = components.get("fvg_15m", {})
        flow = components.get("order_flow_5m", {})
        wave = components.get("elliott_1h", {})
        print(f"Structure 1h/4h  : {s1.get('structure', 'N/A')} / {s4.get('structure', 'N/A')} | BOS {s1.get('bos', 'NONE')} | Shift {s1.get('shift', 'NONE')}")
        print(f"Liquidity 1h/15m : {l1.get('recent_sweep', 'NONE')} / {l15.get('recent_sweep', 'NONE')}")
        print(f"FVG / Fibonacci   : {gap.get('signal', 'HOLD')} / {fib.get('signal', 'HOLD')}")
        print(f"Order-flow Proxy  : {flow.get('signal', 'HOLD')} | Delta ratio {float(flow.get('delta_ratio', 0.0) or 0.0):+.3f} (OHLCV proxy, not true footprint)")
        print(f"Wave Heuristic    : {wave.get('pattern', 'UNDEFINED')} (low weight)")
        adv_reasons = advanced.get("reasons", [])
        if adv_reasons:
            print(f"Advanced Reason   : {adv_reasons[0]}")
        if advanced.get("warnings"):
            print(f"Advanced Warning  : {advanced['warnings'][0]}")

    print("-" * 82)
    print("POSITION / ENTRY")
    position = paper.get_open_position()
    if position:
        entry = float(position["entry_price"])
        current = float(position.get("current_price", live_price or entry))
        risk = max(float(position.get("initial_risk_distance", 0.0)), 1e-12)
        progress_r = (current - entry) / risk if position["signal"] == "BUY" else (entry - current) / risk
        remaining = float(position.get("remaining_position_size", position.get("position_size", 0.0)))
        original = float(position.get("original_position_size", remaining))
        print("Status            : OPEN")
        print(f"Side / Trade ID   : {position['signal']} / #{position['trade_id']}")
        print(f"Entry / Current   : {entry:.2f} / {current:.2f}")
        partial_r = float(position.get("partial_tp_r", PARTIAL_TP_R))
        partial_target = entry + risk * partial_r if position["signal"] == "BUY" else entry - risk * partial_r
        print(f"Stop / Final TP   : {float(position['stop_loss']):.2f} / {float(position['take_profit']):.2f}")
        print(f"Partial TP Target : {partial_target:.2f} ({partial_r:.2f}R, {float(position.get('partial_close_fraction', PARTIAL_CLOSE_FRACTION)) * 100:.0f}% size)")
        print(f"Size Orig/Remain  : {original:.8f} / {remaining:.8f} BTC")
        print(f"Remaining Notional: {remaining * current:.2f} USDT")
        print(f"Trade Progress    : {progress_r:+.3f} R")
        print(f"Partial TP        : {'DONE' if position.get('partial_taken') else 'WAITING'}")
        print(f"Break-even        : {'ACTIVE' if position.get('break_even_activated') else 'WAITING'} @ {float(position.get('break_even_trigger_r', BREAK_EVEN_TRIGGER_R)):.2f}R")
        print(f"Trailing Stop     : {'ACTIVE' if position.get('trailing_activated') else 'WAITING'} @ {float(position.get('trailing_trigger_r', TRAILING_TRIGGER_R)):.2f}R / distance {float(position.get('trailing_distance_r', TRAILING_DISTANCE_R)):.2f}R")
        print(f"Position Realized : {float(position.get('realized_pnl', 0.0)):+.4f} USDT")
        print(f"Position Unreal.  : {float(position.get('unrealized_pnl', 0.0)):+.4f} USDT")
    elif pending:
        print("Status            : WAITING FOR ENTRY")
        print(f"Side              : {pending['signal']}")
        print(f"Entry State       : {pending.get('status', 'WAITING')}")
        print(f"Anchor            : {float(pending.get('anchor', pending.get('trigger', 0.0))):.2f}")
        print(f"Signal Confidence : {float(pending.get('confidence', 0.0)):.2f}%")
        print(f"ATR               : {float(pending.get('atr', 0.0)):.2f}")
        print(f"Retest Seen       : {bool(pending.get('retest_seen', False))}")
        print(f"Entry Note        : {pending.get('last_reason', '')}")
    else:
        print("Status            : No open/pending position")

    print("-" * 82)
    print("PERFORMANCE")
    print(
        f"Trades {stats['total_trades']} | Wins {stats['wins']} | Losses {stats['losses']} | "
        f"BE {stats['breakevens']} | Win rate {stats['win_rate']:.2f}%"
    )
    print(
        f"Profit Factor {_fmt_pf(stats['profit_factor'])} | Expectancy {stats['expectancy']:+.4f} USDT/trade | "
        f"Max DD {stats['max_drawdown']:.2f}%"
    )

    recent = paper.get_recent_trades(3)
    if recent:
        print("Recent Trades     :")
        for trade in reversed(recent):
            print(
                f"  #{trade.get('trade_id')} {trade.get('signal')} | "
                f"{float(trade.get('entry_price', 0.0)):.2f}->{float(trade.get('exit_price', 0.0)):.2f} | "
                f"P&L {float(trade.get('realized_pnl', 0.0)):+.4f} | {trade.get('close_reason', '')}"
            )

    print("-" * 82)
    print("LONG-RUN PAPER VALIDATION")
    print(
        f"Sample            : {stats['total_trades']}/{validation['minimum_trades']} closed trades | "
        f"Active {validation['runtime_hours']:.2f}/{validation['minimum_runtime_hours']:.2f}h | "
        f"Gates {validation['passed_checks']}/{validation['total_checks']} | "
        f"Status {'PASSED' if validation['ready'] else 'KEEP PAPER TRADING'}"
    )
    if message:
        print(f"Message           : {message}")
    print("Journal           : data/trading_journal.db + signals.csv + advanced_signals.csv + trades.csv")
    print("Press CTRL+C to stop safely. Paper and runtime state are persisted.")
    print("=" * 82)


def _write_runtime_status(*, started: float, live_price, message: str, paper: PaperTradingEngine, pending, analysis) -> None:
    account = paper.get_account_snapshot(live_price)
    payload = {
        "updated_at": _utc_now().isoformat(),
        "session_started_at": datetime.fromtimestamp(started, tz=timezone.utc).isoformat(),
        "uptime_seconds": max(0.0, time.time() - started),
        "symbol": SYMBOL,
        "live_price": live_price,
        "message": message,
        "account": account,
        "open_position": paper.get_open_position(),
        "pending": pending,
        "last_signal": analysis.get("decision") if analysis else None,
        "advanced": analysis.get("advanced") if analysis else None,
        "advanced_mode": analysis.get("advanced_mode") if analysis else None,
    }
    _atomic_json(RUNTIME_STATUS_FILE, payload)


def main(once: bool = False) -> None:
    paper = PaperTradingEngine(initial_balance=INITIAL_PAPER_BALANCE, state_file=PAPER_STATE_FILE)
    runtime = RuntimeState(RUNTIME_STATE_FILE)
    validation_runtime = RuntimeTracker()
    journal = TradeJournal()

    saved_runtime = runtime.load()
    pending = saved_runtime.get("pending")
    stable_signal = saved_runtime.get("stable_signal")
    stable_count = int(saved_runtime.get("stable_count", 0) or 0)

    if paper.has_open_position():
        pending = None
        stable_signal = None
        stable_count = 0
        runtime.clear()
    elif pending:
        try:
            if time.time() - float(pending.get("created_at", 0.0)) > PENDING_EXPIRY_SECONDS:
                pending = None
                stable_signal = None
                stable_count = 0
                runtime.clear()
        except Exception:
            pending = None
            stable_signal = None
            stable_count = 0
            runtime.clear()

    analysis = None
    live_price = None
    next_analysis = 0.0
    next_dashboard = 0.0
    last_message = "Bot started."
    session_started = time.time()

    while True:
        try:
            now = time.time()
            validation_runtime.heartbeat(now)

            try:
                live_price = get_live_price(SYMBOL)
            except Exception as exc:
                last_message = f"Market price error: {exc}; retrying."
                _write_runtime_status(
                    started=session_started,
                    live_price=live_price,
                    message=last_message,
                    paper=paper,
                    pending=pending,
                    analysis=analysis,
                )
                if once:
                    print_dashboard(
                        paper, live_price, analysis, pending, stable_signal, stable_count,
                        last_message, session_started, clear_screen=False,
                    )
                    return
                time.sleep(max(1.0, NETWORK_RETRY_SECONDS))
                continue

            # Monitor an existing position on every price poll.
            if paper.has_open_position():
                update = paper.update_price(live_price)
                for event in update.get("events", []):
                    warning = _safe_log_trade(
                        journal, event,
                        position=update.get("trade") or update.get("position") or paper.get_open_position(),
                        balance=paper.get_balance(),
                    )
                    if warning:
                        last_message = warning
                if update.get("status") == "CLOSED":
                    last_message = (
                        f"Position closed: {update.get('reason')} | "
                        f"total P&L {update.get('pnl', 0.0):+.4f} USDT"
                    )
                elif update.get("events"):
                    last_message = "Trade management: " + ", ".join(e.get("type", "EVENT") for e in update["events"])

            if now >= next_analysis:
                action_for_journal = ""
                try:
                    analysis = run_analysis(refresh=True)
                    next_analysis = now + ANALYSIS_INTERVAL_SECONDS

                    decision = analysis["decision"]
                    signal = str(decision.get("signal", "HOLD")).upper()
                    confidence = float(decision.get("confidence", 0.0) or 0.0)

                    if not analysis["data_fresh"]:
                        signal = "HOLD"
                        action_for_journal = "STALE_BLOCK"
                        last_message = "Signal blocked: primary data is stale."

                    if paper.has_open_position():
                        # Never build another entry while already in a trade.
                        pending = None
                        stable_signal = None
                        stable_count = 0
                    elif signal in {"BUY", "SELL"}:
                        # A pending setup becomes invalid if the confirmed side flips.
                        if pending and pending.get("signal") != signal:
                            pending = None
                            action_for_journal = "PENDING_CANCEL_SIDE_FLIP"

                        if stable_signal == signal:
                            stable_count = min(stable_count + 1, REQUIRED_SIGNAL_CYCLES)
                        else:
                            stable_signal = signal
                            stable_count = 1

                        if stable_count >= REQUIRED_SIGNAL_CYCLES and pending is None:
                            pending = create_pending_entry(signal, confidence, analysis["market"], now)
                            action_for_journal = "PENDING_CREATED"
                            last_message = (
                                f"{signal} stable; waiting for pullback/retest around "
                                f"{pending['anchor']:.2f}, then confirmation."
                            )
                    else:
                        stable_signal = None
                        stable_count = 0
                        if pending is not None:
                            pending = None
                            action_for_journal = "PENDING_CANCEL_SIGNAL"
                            last_message = "Pending entry cancelled because confirmation returned to HOLD/conflict."

                    runtime.save(pending=pending, stable_signal=stable_signal, stable_count=stable_count)
                    warning = _safe_log_signal(
                        journal,
                        symbol=SYMBOL,
                        live_price=live_price,
                        analysis=analysis,
                        action=action_for_journal,
                        pending_status=pending.get("status", "") if pending else "",
                    )
                    if warning:
                        last_message = warning
                except Exception as exc:
                    next_analysis = now + 15.0
                    last_message = f"Analysis error: {exc}"

            # Pending pullback/retest/confirmation watcher.
            if pending and not paper.has_open_position():
                if now - float(pending.get("created_at", now)) > PENDING_EXPIRY_SECONDS:
                    pending = None
                    stable_signal = None
                    stable_count = 0
                    runtime.clear()
                    last_message = "Pending entry expired."
                else:
                    check = evaluate_pending_entry(
                        pending,
                        live_price,
                        analysis.get("mtf_data") if analysis else None,
                    )
                    pending = check["pending"]
                    action = check["action"]

                    if action == "CANCEL":
                        last_message = check["reason"]
                        pending = None
                        stable_signal = None
                        stable_count = 0
                        runtime.clear()
                    elif action == "ENTER":
                        plan = risk_analyze(
                            paper.get_balance(),
                            live_price,
                            signal=pending["signal"],
                            risk_percent=RISK_PERCENT,
                            reward_multiple=REWARD_MULTIPLE,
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
                        )
                        if allowed:
                            opened = paper.open_trade(
                                signal=pending["signal"],
                                entry_price=plan["entry"],
                                stop_loss=plan["stop_loss"],
                                take_profit=plan["take_profit"],
                                position_size=plan["position_size"],
                                confidence=pending["confidence"],
                                risk_reward=plan["risk_reward"],
                                timeframe=PRIMARY_TIMEFRAME,
                                entry_reason=(
                                    f"{analysis['decision'].get('reason', '')} "
                                    f"Entry confirmation: {check.get('reason', '')}"
                                ).strip(),
                            )
                            last_message = opened["reason"]
                            for event in opened.get("events", []):
                                warning = _safe_log_trade(journal, event, position=opened.get("position"), balance=paper.get_balance())
                                if warning:
                                    last_message = warning
                            if opened.get("success"):
                                pending = None
                                stable_signal = None
                                stable_count = 0
                                runtime.clear()
                        else:
                            last_message = f"Entry confirmation reached but safety blocked trade: {safety_reason}"
                    else:
                        # Persist retest_seen/status transitions across restarts.
                        runtime.save(pending=pending, stable_signal=stable_signal, stable_count=stable_count)

            if once:
                _write_runtime_status(
                    started=session_started,
                    live_price=live_price,
                    message=last_message,
                    paper=paper,
                    pending=pending,
                    analysis=analysis,
                )
                print_dashboard(
                    paper, live_price, analysis, pending, stable_signal, stable_count,
                    last_message, session_started, clear_screen=False,
                )
                return

            if now >= next_dashboard:
                _write_runtime_status(
                    started=session_started,
                    live_price=live_price,
                    message=last_message,
                    paper=paper,
                    pending=pending,
                    analysis=analysis,
                )
                print_dashboard(
                    paper, live_price, analysis, pending, stable_signal, stable_count,
                    last_message, session_started, clear_screen=True,
                )
                next_dashboard = now + DASHBOARD_INTERVAL_SECONDS

            time.sleep(max(0.2, PRICE_POLL_SECONDS))

        except KeyboardInterrupt:
            runtime.save(pending=pending, stable_signal=stable_signal, stable_count=stable_count)
            _write_runtime_status(
                started=session_started,
                live_price=live_price,
                message="Bot stopped safely by user.",
                paper=paper,
                pending=pending,
                analysis=analysis,
            )
            print("\nBot stopped safely. Paper position, pending entry, and journal are saved.")
            break
        except Exception as exc:
            last_message = f"Runtime error: {exc}"
            time.sleep(max(1.0, NETWORK_RETRY_SECONDS))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Persistent BTCUSDT paper-trading bot")
    parser.add_argument("--once", action="store_true", help="Run one diagnostic cycle and exit.")
    args = parser.parse_args()
    main(once=args.once)
