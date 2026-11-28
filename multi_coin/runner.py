"""Original S6.3 analysis + symbol-aware isolated PAPER monitor + Telegram alerts.

This module never calls an authenticated exchange client or creates real orders.
All persistence lives in an explicitly selected isolated session directory.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import time
import os
from pathlib import Path
from typing import Optional

from api.market_data import get_live_price
from bot.analysis import create_pending_entry, evaluate_pending_entry
from bot.runtime_state import RuntimeState
from config.settings import (
    ANALYSIS_INTERVAL_SECONDS, CANDLE_LIMIT, FUNDAMENTAL_ENABLED, FUNDAMENTAL_REFRESH_SECONDS,
    INITIAL_PAPER_BALANCE, NETWORK_RETRY_SECONDS, PRICE_POLL_SECONDS, REQUIRED_SIGNAL_CYCLES,
    REWARD_MULTIPLE, RISK_PERCENT,
)
from fundamental.engine import FundamentalEngine
from journal.trade_journal import TradeJournal
from lifecycle.reconciler import check_and_record_reconciliation_latency_gap, reconcile_open_position
from lifecycle.signal_store import SignalLifecycleStore
from main import STRATEGY_VERSION, _acquire_session_lock, _release_session_lock, recover_journal_mirrors, run_analysis
from paper_trading.engine import PaperTradingEngine
from .selection import build_paper_plan, fetch_symbol_candles, load_symbol_rules, rank_candidates
from .telegram import TelegramOutbox, _atomic_write, signal_alert, open_alert, close_alert, position_alert, retest_alert, shutdown_warning_alert
from .watchlist import WatchlistStore


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class MultiCoinPaperRunner:
    def __init__(self, *, directory: Path, symbols: tuple[str, ...], allow_short: bool,
                 telegram: TelegramOutbox, scan_seconds: float = ANALYSIS_INTERVAL_SECONDS,
                 poll_seconds: float = PRICE_POLL_SECONDS, alert_minutes: float = 15,
                 price_fetcher=None, candle_fetcher=None, rules_fetcher=None, clock=None,
                 watchlist_store: Optional[WatchlistStore] = None, dynamic_autotrade: bool = False):
        self.directory = Path(directory)
        self.symbols = symbols
        self.allow_short = bool(allow_short)
        self.telegram = telegram
        self.scan_seconds = max(30.0, float(scan_seconds))
        self.poll_seconds = max(1.0, float(poll_seconds))
        self.alert_seconds = max(60.0, float(alert_minutes) * 60.0)
        self.price_fetcher = price_fetcher or get_live_price
        self.candle_fetcher = candle_fetcher or fetch_symbol_candles
        self.rules_fetcher = rules_fetcher or load_symbol_rules
        self.clock = clock or time.time
        self.paper = PaperTradingEngine(
            INITIAL_PAPER_BALANCE, state_file=self.directory / "paper_state.json",
            journal_db=self.directory / "trading_journal.db", trades_csv=self.directory / "trades.csv",
            allow_synthetic_sell=self.allow_short,
        )
        self.journal = TradeJournal(db_path=self.directory / "trading_journal.db",
                                    signals_csv=self.directory / "signals.csv",
                                    trades_csv=self.directory / "trades.csv")
        self.signals = SignalLifecycleStore(self.directory / "signal_lifecycle.json")
        self.runtime = RuntimeState(self.directory / "multi_runtime.json")
        self.fundamental_engine = (FundamentalEngine(cache_file=self.directory / "fundamental_cache.json",
                                                    db_path=self.directory / "trading_journal.db")
                                   if FUNDAMENTAL_ENABLED else None)
        self.fundamental = self.fundamental_engine.get_cached() if self.fundamental_engine else None
        self.next_fundamental = 0.0
        self.next_scan = 0.0
        self.last_update_alert = 0.0
        self.last_monitor_failed = False
        self.last_scan_rows: list[dict] = []
        self.candle_cache: dict[str, dict] = {}
        self.rules_cache: dict[str, dict] = {}
        self.pending: dict | None = None
        self.stable_key: str | None = None
        self.stable_count = 0
        self.last_message = "Starting isolated multi-coin PAPER monitor"
        self.last_price: float | None = None
        self.entries_frozen = False
        self.lock_path = self.directory / "pilot_session.lock"
        self._locked = False
        self.dynamic_config_file = self.directory / "dynamic_trading_config.json"

        # Initialize or resolve WatchlistStore
        if watchlist_store is not None:
            self.watchlist_store = watchlist_store
        else:
            wl_path = Path(os.environ.get("BOT_WATCHLIST_PATH", str(self.directory / "watchlist.sqlite")))
            if not wl_path.exists() and not os.environ.get("BOT_WATCHLIST_PATH"):
                candidate_paths = [
                    self.directory.parent / "assistant_data" / "watchlist.sqlite",
                    self.directory.parent.parent / "assistant_data" / "watchlist.sqlite",
                    self.directory.parent / "runtime_assistant" / "assistant_data" / "watchlist.sqlite",
                ]
                for cp in candidate_paths:
                    if cp.exists():
                        wl_path = cp
                        break
            try:
                self.watchlist_store = WatchlistStore(wl_path)
            except Exception:
                self.watchlist_store = None

        if dynamic_autotrade:
            self.set_dynamic_autotrade_enabled(True)

    def is_dynamic_autotrade_enabled(self) -> bool:
        """Check whether dynamic watchlist automatic execution is explicitly enabled."""
        return bool(self.watchlist_store and self.watchlist_store.get_autotrade_enabled())

    def dynamic_eligible(self, symbol):
        return symbol in self.symbols or bool(self.is_dynamic_autotrade_enabled() and self.watchlist_store and symbol in self.watchlist_store.active_symbols())

    def set_dynamic_autotrade_enabled(self, enabled: bool) -> None:
        """Persist dynamic watchlist automatic execution setting."""
        val = bool(enabled)
        try:
            cfg = {}
            if self.dynamic_config_file.exists():
                cfg = json.loads(self.dynamic_config_file.read_text(encoding="utf-8"))
            cfg["dynamic_autotrade_enabled"] = val
            cfg["updated_at"] = utc_now()
            _atomic_write(self.dynamic_config_file, cfg)
        except Exception:
            pass
        if self.watchlist_store:
            try:
                self.watchlist_store.set_autotrade_enabled(val)
            except Exception:
                pass

    def initialize(self) -> None:
        if not _acquire_session_lock(self.lock_path):
            raise RuntimeError("Session already locked; do not start a second PAPER monitor")
        self._locked = True
        recovery = recover_journal_mirrors(self.paper, self.journal,
                                            symbol=self.symbols[0], read_only=False)
        if not recovery.get("safe_to_start"):
            raise RuntimeError("Journal mirror recovery failed; entries blocked")
        saved = self.runtime.load()
        self.pending = saved.get("pending")
        self.stable_key = saved.get("stable_key")
        self.stable_count = int(saved.get("stable_count", 0) or 0)
        valid_symbols = set(self.symbols)
        if self.watchlist_store:
            try:
                valid_symbols.update(self.watchlist_store.symbols())
            except Exception:
                pass
        if self.pending and self.pending.get("symbol") not in valid_symbols:
            raise RuntimeError("Pending entry symbol differs from locked session watchlist")
        if self.paper.has_open_position():
            position = self.paper.get_open_position()
            if not position.get("symbol"):
                # Legacy state is BTC-only; do not guess a symbol for another asset.
                raise RuntimeError("Open paper position has no symbol; manual review required")
            self.signals.restore_from_position(position)
            self.pending = None
            self.stable_key = None
            self.stable_count = 0
            self._persist()
            self.telegram.queue(f"restart-{position['trade_id']}-{int(self.clock())}",
                                f"S6.3 PAPER MONITOR RESTARTED\n"
                                f"Open {position['symbol']} {position['signal']} position #{position['trade_id']} recovered.\n"
                                f"Offline gaps may exist; local SL/TP is active only while monitor runs.")

    def close(self) -> None:
        if self._locked:
            _release_session_lock(self.lock_path)
            self._locked = False

    def _persist(self) -> None:
        self.runtime.save(pending=self.pending, stable_key=self.stable_key,
                          stable_count=self.stable_count)

    def _status(self, price: float | None = None) -> None:
        dynamic_symbols = self.watchlist_store.symbols() if self.watchlist_store else []
        paused_symbols = self.watchlist_store.paused_symbols() if self.watchlist_store else []
        active_symbols = self.watchlist_store.active_symbols() if self.watchlist_store else []
        dynamic_on = self.is_dynamic_autotrade_enabled()

        _atomic_write(self.directory / "multi_status.json", {
            "updated_at": utc_now(),
            "mode": "PAPER_ONLY",
            "watchlist": self.symbols,
            "core_watchlist": list(self.symbols),
            "dynamic_watchlist": dynamic_symbols,
            "dynamic_active": active_symbols,
            "dynamic_paused": paused_symbols,
            "dynamic_autotrade_enabled": dynamic_on,
            "short_enabled": self.allow_short,
            "message": self.last_message,
            "selected_pending": self.pending,
            "open_position": self.paper.get_open_position(),
            "account": self.paper.get_account_snapshot(price),
            "candidates": [
                {
                    "symbol": r["symbol"],
                    "group": r.get("group", "CORE"),
                    "signal": r["decision"].get("signal"),
                    "confidence": r["decision"].get("confidence"),
                    "fresh": r.get("data_fresh"),
                    "rr": {k: v for k, v in r.get("candidate_plan", {}).items() if "rr" in k or k.startswith("modeled_")},
                }
                for r in self.last_scan_rows
            ],
            "telegram_pending": len(self.telegram.state.get("pending", [])),
            "entries_frozen": self.entries_frozen,
            "fundamental_mode": "OBSERVE" if self.fundamental_engine else "DISABLED",
        })

    def _emit(self, key: str, message: str) -> None:
        self.telegram.queue(key, message)

    def _event_alerts(self, events: list[dict], position: dict | None, price: float) -> None:
        for event in events:
            kind = str(event.get("type", "EVENT"))
            if kind in {"OPEN", "CLOSE"}:
                continue
            trade_id = event.get("trade_id")
            key = f"trade-{trade_id}-{kind}-{event.get('time')}-{event.get('price')}"
            snap = self.paper.get_account_snapshot(price)
            self._emit(key, position_alert(position or {"trade_id": trade_id}, snap, price,
                                           label=f"{kind}: {event.get('reason', '')}", event=event))

    def _refresh_fundamental(self, now: float) -> None:
        if not self.fundamental_engine or now < self.next_fundamental:
            return
        self.next_fundamental = now + max(60, FUNDAMENTAL_REFRESH_SECONDS)
        try:
            # Original BTC/macro fundamental snapshot is observe-only for every symbol.
            btc_price = self.price_fetcher("BTCUSDT")
            self.fundamental = self.fundamental_engine.refresh(live_price=btc_price)
            self.journal.log_fundamental_snapshot(self.fundamental)
        except Exception:
            self.last_message = "Fundamental refresh unavailable; existing OBSERVE snapshot retained"

    def _scan(self, now: float) -> None:
        self._refresh_fundamental(now)
        rows = []
        scan_symbols = list(self.symbols)
        dynamic_enabled = self.is_dynamic_autotrade_enabled()
        dynamic_symbols = []
        if dynamic_enabled and self.watchlist_store:
            try:
                active_wl = self.watchlist_store.active_symbols()
                dynamic_symbols = [s for s in active_wl if s not in self.symbols]
                # Slice up to 10 dynamic symbols per scan to stay well within rate limiter budget
                offset = getattr(self, "_dynamic_offset", 0) % max(1, len(dynamic_symbols))
                rotated = dynamic_symbols[offset:] + dynamic_symbols[:offset]
                scan_symbols.extend(rotated[:10])
                self._dynamic_offset = offset + 10
                if self.pending and self.dynamic_eligible(self.pending["symbol"]) and self.pending["symbol"] not in scan_symbols:
                    scan_symbols.append(self.pending["symbol"])
            except Exception as wl_err:
                print(f"[SCAN] Dynamic watchlist read warning: {wl_err}")

        for symbol in scan_symbols:
            try:
                candles = self.candle_fetcher(symbol)
                analysis = run_analysis(refresh=False, fundamental=self.fundamental,
                                        mtf_data_override=candles)
                row = {**analysis, "symbol": symbol, "group": "CORE" if symbol in self.symbols else "DYNAMIC"}
                rows.append(row)
                self.candle_cache[symbol] = candles
                self.journal.log_signal(symbol=symbol, live_price=float(analysis["market"]["close"]),
                                        analysis=analysis, action="MULTI_SCAN", pending_status="")
                if self.watchlist_store and symbol in dynamic_symbols:
                    try:
                        self.watchlist_store.update_analysis(
                            symbol,
                            row["decision"]["signal"],
                            float(row["decision"].get("confidence", 0)),
                            float(row["market"]["close"]),
                            now=now,
                        )
                    except Exception:
                        pass
            except Exception as exc:
                # No stale cached data is allowed to create a new entry.
                self.candle_cache.pop(symbol, None)
                print(f"[SCAN] {symbol} unavailable: {type(exc).__name__}: {exc}")
        self.last_scan_rows = rows
        ranked = rank_candidates(rows, allow_short=True)
        # Validate actual exchange filters and risk for every candidate, then
        # choose the best ELIGIBLE opportunity across both groups.
        selected = None
        for row in ranked:
            symbol = row["symbol"]
            try:
                if symbol not in self.rules_cache:
                    self.rules_cache[symbol] = self.rules_fetcher(symbol)
                plan = build_paper_plan(symbol, row["decision"]["signal"],
                                        float(row["decision"].get("confidence", 0)),
                                        float(row["market"]["close"]), self.paper.get_balance(),
                                        self.paper, self.rules_cache[symbol], RISK_PERCENT, REWARD_MULTIPLE)
                row["candidate_plan"] = plan
                selected = row
                break
            except Exception as exc:
                print(f"[RISK] {symbol} rejected: {type(exc).__name__}: {exc}")
        if selected is None:
            if self.pending is not None:
                self.signals.close_active("SELECTED_SIGNAL_NO_LONGER_ELIGIBLE", status="INVALIDATED")
            self.pending = None
            self.stable_key = None
            self.stable_count = 0
            self._persist()
            self.last_message = "No confirmed eligible coin; no PAPER entry"
            return

        side = selected["decision"]["signal"]
        symbol = selected["symbol"]
        candle = str(selected["latest_primary_close"])
        key = f"{symbol}|{side}|{candle}"
        if key != self.stable_key:
            if self.pending is not None:
                self.signals.close_active("BEST_CANDIDATE_CHANGED", status="INVALIDATED")
            self.pending = None
            self.stable_key = key
            self.stable_count = 1
        else:
            self.stable_count = min(self.stable_count + 1, REQUIRED_SIGNAL_CYCLES)

        if self.stable_count >= REQUIRED_SIGNAL_CYCLES and self.pending is None:
            created = self.signals.ensure_detected(
                symbol=symbol, side=side, primary_candle_time=selected["latest_primary_close"],
                confidence=float(selected["decision"].get("confidence", 0)),
                reason=selected["decision"].get("reason", ""), strategy_version=STRATEGY_VERSION,
                market_score=selected["market"].get("total"), advanced=selected.get("advanced"),
                fundamental=self.fundamental,
            )
            if not created.get("blocked"):
                self.pending = create_pending_entry(side, float(selected["decision"].get("confidence", 0)),
                                                    selected["market"], now)
                self.pending.update({"symbol": symbol, "signal_id": created.get("signal_id"),
                                     "signal_fingerprint": created.get("fingerprint"),
                                     "signal_generated_at": created.get("generated_at")})
                self.signals.update_status("PENDING_ENTRY", pending_created_at=utc_now())
                self._emit(f"signal-{created.get('fingerprint')}", signal_alert(selected))
                self.last_message = f"{symbol} {side} confirmed; awaiting original retest/entry gate"
            else:
                self.last_message = f"{symbol} duplicate signal already traded; no re-entry"
        self._persist()

    def _manage_pending(self, now: float) -> None:
        if not self.pending or self.paper.has_open_position():
            return
        from config.settings import PENDING_EXPIRY_SECONDS
        symbol = self.pending["symbol"]
        if not self.dynamic_eligible(symbol):
            self._cancel_pending("DYNAMIC_DISABLED_OR_REMOVED")
            return
        if now - float(self.pending.get("created_at", now)) > PENDING_EXPIRY_SECONDS:
            self._cancel_pending("PENDING_EXPIRED")
            return
        if symbol not in self.candle_cache:
            return  # no fresh candle data for this symbol, fail closed
        # Never use an old scan after a prolonged network outage.
        if now - self.next_scan > self.scan_seconds:
            return
        price = float(self.price_fetcher(symbol))
        if not math.isfinite(price) or price <= 0:
            raise ValueError("Invalid fresh ticker price")
        result = evaluate_pending_entry(self.pending, price, self.candle_cache[symbol])
        self.pending = result["pending"]
        if self.pending.get("retest_seen") and not self.pending.get("retest_alerted"):
            self.pending["retest_alerted"] = True
            self._emit(f"retest-{self.pending.get('signal_fingerprint')}",
                       retest_alert(self.pending, price))
        if result["action"] == "CANCEL":
            self._cancel_pending("ENTRY_INVALIDATED")
            return
        if result["action"] != "ENTER":
            self._persist()
            return
        if self.pending["signal"] == "SELL" and not self.allow_short:
            self._emit(f"blocked-short-{self.pending.get('signal_fingerprint')}",
                       f"S6.3 SELL SIGNAL — PAPER SHORT BLOCKED\n"
                       f"Pair: {symbol} | Direction: SELL\n"
                       f"Signal and retest confirmed, but synthetic SHORT execution is OFF.\n"
                       f"No simulated trade opened. Restart with --paper-short and BOT_ALLOW_SYNTHETIC_SELL=true to enable.")
            self._cancel_pending("SELL_BLOCKED_POLICY_A")
            return
        rules = self.rules_cache[symbol]
        plan = build_paper_plan(symbol, self.pending["signal"], self.pending["confidence"],
                                price, self.paper.get_balance(), self.paper, rules,
                                RISK_PERCENT, REWARD_MULTIPLE)
        active = self.signals.active() or {}
        if active.get("fingerprint") != self.pending.get("signal_fingerprint"):
            self._cancel_pending("SIGNAL_LIFECYCLE_MISMATCH")
            return
        if not self.dynamic_eligible(symbol):
            self._cancel_pending("DYNAMIC_DISABLED_OR_REMOVED")
            return
        opened = self.paper.open_trade(
            signal=self.pending["signal"], entry_price=plan["entry"],
            stop_loss=plan["stop_loss"], take_profit=plan["take_profit"],
            position_size=plan["position_size"], confidence=self.pending["confidence"],
            risk_reward=plan["risk_reward"], timeframe="1h", symbol=symbol,
            entry_reason=f"{active.get('original_reason', '')} | {result.get('reason', '')}",
            signal_id=active.get("signal_id"), signal_generated_at=active.get("generated_at"),
            signal_fingerprint=active.get("fingerprint"), signal_reason=active.get("original_reason"),
            fundamental_snapshot=self.fundamental,
        )
        if not opened.get("success"):
            self.last_message = f"Paper entry rejected: {opened.get('reason')}"
            self._persist()
            return
        pos = opened["position"]
        self._emit(f"open-{pos['trade_id']}", open_alert(pos, plan))
        self.signals.link_trade(pos["trade_id"])
        for event in opened.get("events", []):
            try:
                self.journal.log_trade_event(event, position=pos, balance=self.paper.get_balance())
            except Exception:
                self.entries_frozen = True
                self.last_message = "Paper OPEN journal error: new entries frozen pending recovery"
        self.pending = None
        self.stable_key = None
        self.stable_count = 0
        self._persist()
        self.last_update_alert = now
        self.last_message = f"Opened PAPER {symbol} {pos['signal']} #{pos['trade_id']}"

    def _cancel_pending(self, reason: str) -> None:
        self.signals.close_active(reason, status="CANCELLED")
        self.pending = None
        self.stable_key = None
        self.stable_count = 0
        self._persist()
        self.last_message = reason

    def _monitor_position(self, now: float) -> None:
        position = self.paper.get_open_position()
        symbol = position.get("symbol")
        if not symbol:
            raise RuntimeError("Open position has no symbol: refusing wrong-coin price update")
        rec = reconcile_open_position(self.paper, symbol=symbol, journal=self.journal)
        if rec.get("status") == "CLOSED":
            self._close_result(rec)
            return
        if rec.get("status") == "ERROR":
            self.last_message = "Reconciliation gap unresolved; position coverage uncertain"
        try:
            price = float(self.price_fetcher(symbol))
            if not math.isfinite(price) or price <= 0:
                raise ValueError("Non-finite/invalid ticker")
        except Exception:
            if not self.last_monitor_failed:
                self._emit(f"monitor-failure-{position['trade_id']}-{int(now // 300)}",
                           f"S6.3 CRITICAL PAPER MONITORING WARNING\n"
                           f"{symbol} trade #{position['trade_id']} price unavailable.\n"
                           f"SL/TP cannot be evaluated until valid market data returns. Manual attention required.")
            self.last_monitor_failed = True
            last = position.get("last_market_check_time") or position.get("open_time")
            if last:
                self.paper.record_unverified_gap(last, datetime.now(timezone.utc), reason="API_FAILURE")
            self.last_message = f"CRITICAL: {symbol} price unavailable; PAPER SL/TP monitoring interrupted"
            return
        if self.last_monitor_failed:
            self._emit(f"monitor-recovered-{position['trade_id']}-{int(now // 300)}",
                       f"S6.3 PAPER MONITORING RECOVERED\n{symbol} price feed restored; missed candles require reconciliation.")
            self.last_monitor_failed = False
        if not check_and_record_reconciliation_latency_gap(self.paper, tick_time=datetime.now(timezone.utc)):
            self.last_message = "Latency gap persistence failed; price update skipped"
            return
        update = self.paper.update_price(price, event_time=datetime.now(timezone.utc))
        for event in update.get("events", []):
            try:
                self.journal.log_trade_event(event, position=update.get("trade") or update.get("position") or self.paper.get_open_position(),
                                             balance=self.paper.get_balance())
            except Exception:
                self.entries_frozen = True
                self.last_message = "Paper management journal error: new entries frozen"
        if update.get("status") == "CLOSED":
            self._close_result(update)
            return
        current = self.paper.get_open_position()
        self._event_alerts(update.get("events", []), current, price)
        if now - self.last_update_alert >= self.alert_seconds:
            snap = self.paper.get_account_snapshot(price)
            self._emit(f"update-{current['trade_id']}-{int(now // self.alert_seconds)}",
                       position_alert(current, snap, price))
            self.last_update_alert = now
        self.last_message = f"Monitoring PAPER {symbol} #{current['trade_id']} at {price:.8g}"
        self.last_price = price

    def _close_result(self, result: dict) -> None:
        trade = result.get("trade")
        if not trade:
            raise RuntimeError("Closed PAPER result missing trade payload")
        self._emit(f"close-{trade['trade_id']}", close_alert(trade, snapshot=self.paper.get_account_snapshot()))
        try:
            self.journal.sync_closed_trade(trade, symbol=trade.get("symbol", "BTCUSDT"))
        except Exception:
            self.entries_frozen = True
            self.last_message = "PAPER close mirror sync failed: new entries frozen until recovery"
        self.signals.close_active(result.get("reason") or trade.get("close_reason") or "CLOSED",
                                  trade_id=trade.get("trade_id"), closed_at=trade.get("close_time"))
        self.pending = None
        self.stable_key = None
        self.stable_count = 0
        self._persist()
        self.last_price = None
        self.last_message = f"PAPER trade #{trade['trade_id']} CLOSED: {trade.get('close_reason')}"

    def tick(self, now: float | None = None) -> None:
        t = self.clock() if now is None else now
        if self.paper.has_open_position():
            self._monitor_position(t)
        else:
            if self.entries_frozen:
                self.last_message = "NEW PAPER ENTRIES FROZEN: journal mirror failure; operator review required"
            elif t >= self.next_scan:
                self.next_scan = t + self.scan_seconds
                self._scan(t)
            if self.pending and not self.entries_frozen:
                try:
                    self._manage_pending(t)
                except Exception as exc:
                    self.last_message = f"Pending entry paused: {type(exc).__name__}: {exc}"
        self._status(self.last_price if self.paper.has_open_position() else None)
        self.telegram.flush(now=t)

    def run(self) -> None:
        try:
            self.initialize()
            print(f"S6.3 MULTI-COIN PAPER MONITOR | {', '.join(self.symbols)} | short={self.allow_short}")
            print("PAPER ONLY. Binance real orders are NEVER sent. CTRL+C to stop.")
            while True:
                if os.getenv("BOT_STOP_FILE") and Path(os.environ["BOT_STOP_FILE"]).exists():
                    raise KeyboardInterrupt
                try:
                    self.tick()
                except Exception as exc:
                    self.last_message = f"RUNTIME ERROR: {type(exc).__name__}: {exc}"
                    print(self.last_message)
                    if self.paper.has_open_position():
                        p = self.paper.get_open_position()
                        self._emit(f"runtime-error-{p['trade_id']}-{int(self.clock() // 300)}",
                                   f"S6.3 PAPER MONITOR ERROR\nTrade #{p['trade_id']} {p.get('symbol')} may be unmonitored. Inspect PC.")
                    self.telegram.flush()
                time.sleep(self.poll_seconds)
        except KeyboardInterrupt:
            if self.paper.has_open_position():
                p = self.paper.get_open_position()
                self._emit(f"shutdown-{p['trade_id']}-{int(self.clock())}",
                           shutdown_warning_alert(p))
            self.telegram.flush()
            print("Stopped; PAPER state persisted. Open positions are NOT protected while offline.")
        finally:
            self.close()
