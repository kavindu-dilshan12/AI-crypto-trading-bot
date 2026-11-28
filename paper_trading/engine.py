from __future__ import annotations

from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import copy
import json
import math
from pathlib import Path
import sqlite3

from config.settings import (
    ABSOLUTE_MAX_SLIPPAGE_BPS,
    ABSOLUTE_MAX_SPREAD_BPS,
    ALLOW_SYNTHETIC_SELL,
    BREAK_EVEN_ENABLED,
    BREAK_EVEN_OFFSET_R,
    BREAK_EVEN_TRIGGER_R,
    FEE_RATE,
    JOURNAL_DB_FILE,
    MAX_FEE_RATE,
    MAX_SLIPPAGE_BPS,
    MAX_SPREAD_BPS,
    PAPER_STATE_FILE,
    PARTIAL_CLOSE_FRACTION,
    PARTIAL_TP_ENABLED,
    PARTIAL_TP_R,
    SLIPPAGE_BPS,
    SLIPPAGE_ENABLED,
    SPREAD_BPS,
    SPREAD_ENABLED,
    TRADES_CSV_FILE,
    TRADING_COSTS_ENABLED,
    TRAILING_DISTANCE_R,
    TRAILING_STOP_ENABLED,
    TRAILING_TRIGGER_R,
)


class PaperTradingEngine:
    """Persistent one-position paper account with restart-safe trade management.

    The JSON file is the authoritative account state. Every state transition is
    written atomically through a temp-file replace. Journal/database mirrors are
    deliberately secondary so a logging failure can never corrupt account state.
    """

    SCHEMA_VERSION = 5
    DEFAULT_ALLOW_SYNTHETIC_SELL = ALLOW_SYNTHETIC_SELL

    def __init__(
        self,
        initial_balance: float = 10000.0,
        state_file=None,
        trading_costs_enabled: bool | None = None,
        fee_rate: float | None = None,
        spread_enabled: bool | None = None,
        spread_bps: float | None = None,
        slippage_enabled: bool | None = None,
        slippage_bps: float | None = None,
        *,
        journal_db: str | Path | None = None,
        trades_csv: str | Path | None = None,
        allow_synthetic_sell: bool | None = None,
        read_only: bool = False,
    ):
        self.read_only = bool(read_only)
        self.initial_balance = float(initial_balance)
        self.balance = float(initial_balance)
        self.open_position = None
        self.trade_history: list[dict] = []
        self.trade_counter = 0
        self.equity_peak = float(initial_balance)
        self.max_equity_drawdown = 0.0
        self.state_file = Path(state_file) if state_file else None
        self.journal_db = Path(journal_db) if journal_db else None
        self.trades_csv = Path(trades_csv) if trades_csv else None
        self._tx_stack: list[dict] = []
        self.allow_synthetic_sell = (
            self.DEFAULT_ALLOW_SYNTHETIC_SELL
            if allow_synthetic_sell is None
            else bool(allow_synthetic_sell)
        )

        # Fix 3B-S1: Trading costs and commission configuration
        self._passed_tc_enabled = trading_costs_enabled
        self._passed_fee_rate = fee_rate
        tc_enabled = TRADING_COSTS_ENABLED if trading_costs_enabled is None else bool(trading_costs_enabled)
        f_rate = FEE_RATE if fee_rate is None else fee_rate

        try:
            f_rate_val = float(f_rate)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Fee rate must be a finite non-negative number. Got: {f_rate}") from exc

        if not math.isfinite(f_rate_val) or f_rate_val < 0.0:
            raise ValueError(f"Fee rate must be a finite non-negative number. Got: {f_rate_val}")
        if f_rate_val > MAX_FEE_RATE:
            raise ValueError(f"Fee rate exceeds maximum safety bound of {MAX_FEE_RATE * 100}%. Got: {f_rate_val}")

        self.trading_costs_enabled = tc_enabled
        self.fee_rate = f_rate_val

        # Fix 3B-S2A: Synthetic spread configuration
        self._passed_spread_enabled = spread_enabled
        self._passed_spread_bps = spread_bps

        if spread_enabled is not None and not isinstance(spread_enabled, (bool, int)):
            raise ValueError(f"spread_enabled must be a boolean. Got: {type(spread_enabled).__name__} ({spread_enabled})")

        s_enabled = SPREAD_ENABLED if spread_enabled is None else bool(spread_enabled)
        s_bps = SPREAD_BPS if spread_bps is None else spread_bps

        try:
            s_bps_val = float(s_bps)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Spread bps must be a finite non-negative number. Got: {s_bps}") from exc

        if not math.isfinite(s_bps_val) or s_bps_val < 0.0:
            raise ValueError(f"Spread bps must be a finite non-negative number. Got: {s_bps_val}")
        if s_bps_val > ABSOLUTE_MAX_SPREAD_BPS:
            raise ValueError(f"Spread bps exceeds maximum safety bound of {ABSOLUTE_MAX_SPREAD_BPS} bps (absolute ceiling: {ABSOLUTE_MAX_SPREAD_BPS}). Got: {s_bps_val}")
        if s_bps_val > MAX_SPREAD_BPS:
            raise ValueError(f"Spread bps exceeds maximum safety bound of {MAX_SPREAD_BPS} bps. Got: {s_bps_val}")

        self.spread_enabled = s_enabled
        self.spread_bps = s_bps_val

        # Fix 3B-S2B: Execution slippage configuration
        self._passed_slippage_enabled = slippage_enabled
        self._passed_slippage_bps = slippage_bps

        if slippage_enabled is not None and not isinstance(slippage_enabled, (bool, int)):
            raise ValueError(f"slippage_enabled must be a boolean. Got: {type(slippage_enabled).__name__} ({slippage_enabled})")

        slip_enabled = SLIPPAGE_ENABLED if slippage_enabled is None else bool(slippage_enabled)
        slip_bps = SLIPPAGE_BPS if slippage_bps is None else slippage_bps

        try:
            slip_bps_val = float(slip_bps)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Slippage bps must be a finite non-negative number. Got: {slip_bps}") from exc

        if not math.isfinite(slip_bps_val) or slip_bps_val < 0.0:
            raise ValueError(f"Slippage bps must be a finite non-negative number. Got: {slip_bps_val}")
        if slip_bps_val > ABSOLUTE_MAX_SLIPPAGE_BPS:
            raise ValueError(f"Slippage bps exceeds maximum safety bound of {ABSOLUTE_MAX_SLIPPAGE_BPS} bps (absolute ceiling: {ABSOLUTE_MAX_SLIPPAGE_BPS}). Got: {slip_bps_val}")
        if slip_bps_val > MAX_SLIPPAGE_BPS:
            raise ValueError(f"Slippage bps exceeds maximum safety bound of {MAX_SLIPPAGE_BPS} bps. Got: {slip_bps_val}")

        self.slippage_enabled = slip_enabled
        self.slippage_bps = slip_bps_val

        if self.state_file:
            if not self.read_only:
                self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self._load_state()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _iso(value=None) -> str:
        if value is None:
            return PaperTradingEngine._now()
        if isinstance(value, datetime):
            dt = value
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                v = float(value)
                if not math.isfinite(v):
                    return PaperTradingEngine._now()
                unit = "ms" if v > 1e11 else "s"
                import pandas as pd
                dt = pd.Timestamp(v, unit=unit, tz="UTC").to_pydatetime()
            except Exception:
                return PaperTradingEngine._now()
        else:
            try:
                import pandas as pd
                ts = pd.Timestamp(value)
                if pd.isna(ts):
                    return PaperTradingEngine._now()
                dt = ts.to_pydatetime()
            except Exception:
                return str(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()

    @staticmethod
    def _canonical_timestamp_ms(value) -> int | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            if isinstance(value, (int, float)):
                v = float(value)
                if not math.isfinite(v) or v < 0:
                    return None
                if v > 1e11:
                    return int(v)
                return int(v * 1000)
            import pandas as pd
            ts = pd.Timestamp(value)
            if pd.isna(ts):
                return None
            if ts.tzinfo is None:
                ts = ts.tz_localize("UTC")
            else:
                ts = ts.tz_convert("UTC")
            return int(ts.timestamp() * 1000)
        except Exception:
            return None

    @staticmethod
    def _ms_to_iso(ms: int) -> str:
        import pandas as pd
        return pd.Timestamp(int(ms), unit="ms", tz="UTC").isoformat()

    def _state_dict(self) -> dict:
        return {
            "schema_version": self.SCHEMA_VERSION,
            "initial_balance": self.initial_balance,
            "balance": self.balance,
            "open_position": self.open_position,
            "trade_history": self.trade_history,
            "trade_counter": self.trade_counter,
            "equity_peak": self.equity_peak,
            "max_equity_drawdown": self.max_equity_drawdown,
            "trading_costs_enabled": self.trading_costs_enabled,
            "fee_rate": self.fee_rate,
            "spread_enabled": self.spread_enabled,
            "spread_bps": self.spread_bps,
            "slippage_enabled": self.slippage_enabled,
            "slippage_bps": self.slippage_bps,
        }

    def _capture_snapshot(self) -> dict:
        return {
            "initial_balance": float(self.initial_balance),
            "balance": float(self.balance),
            "open_position": copy.deepcopy(self.open_position),
            "trade_history": [t.copy() for t in self.trade_history],
            "trade_counter": int(self.trade_counter),
            "equity_peak": float(self.equity_peak),
            "max_equity_drawdown": float(self.max_equity_drawdown),
            "trading_costs_enabled": bool(self.trading_costs_enabled),
            "fee_rate": float(self.fee_rate),
            "spread_enabled": bool(self.spread_enabled),
            "spread_bps": float(self.spread_bps),
            "slippage_enabled": bool(self.slippage_enabled),
            "slippage_bps": float(self.slippage_bps),
        }

    def _restore_snapshot(self, snapshot: dict) -> None:
        self.initial_balance = float(snapshot["initial_balance"])
        self.balance = float(snapshot["balance"])
        self.open_position = copy.deepcopy(snapshot["open_position"])
        self.trade_history = [t.copy() for t in snapshot["trade_history"]]
        self.trade_counter = int(snapshot["trade_counter"])
        self.equity_peak = float(snapshot["equity_peak"])
        self.max_equity_drawdown = float(snapshot["max_equity_drawdown"])
        self.trading_costs_enabled = bool(snapshot["trading_costs_enabled"])
        self.fee_rate = float(snapshot["fee_rate"])
        self.spread_enabled = bool(snapshot.get("spread_enabled", False))
        self.spread_bps = float(snapshot.get("spread_bps", 0.0))
        self.slippage_enabled = bool(snapshot.get("slippage_enabled", False))
        self.slippage_bps = float(snapshot.get("slippage_bps", 0.0))

    @contextmanager
    def _atomic_transition(self):
        """Transactional persistence boundary for state-mutating paper engine operations.

        Guarantees that if disk write or atomic replacement fails before completion,
        live in-memory engine state is restored to the exact pre-operation snapshot,
        preventing uncommitted state drift, phantom positions, and leaked fee debits.
        If atomic replacement succeeds, disk is authoritative and memory is never rolled
        back to an older snapshot.
        """
        if not self.state_file:
            yield
            return

        tx = {"committed": False, "snapshot": self._capture_snapshot()}
        self._tx_stack.append(tx)
        try:
            yield
        except Exception:
            if not tx["committed"]:
                # Pre-commit failure: atomic replace did not succeed.
                # Roll back memory to exact pre-operation snapshot.
                self._restore_snapshot(tx["snapshot"])
            else:
                # Post-commit failure: atomic replace already succeeded on disk.
                # Never roll back memory to older pre-commit snapshot.
                # Ensure memory reflects authoritative canonical disk state.
                if self.state_file and self.state_file.exists():
                    try:
                        self._load_state()
                    except Exception:
                        pass
            raise
        finally:
            if self._tx_stack and self._tx_stack[-1] is tx:
                self._tx_stack.pop()

    def _save_state(self) -> None:
        if not self.state_file or getattr(self, "read_only", False):
            return
        temp = self.state_file.with_suffix(self.state_file.suffix + ".tmp")
        try:
            payload = json.dumps(self._state_dict(), indent=2, default=str, allow_nan=False)
            temp.write_text(payload, encoding="utf-8")
            temp.replace(self.state_file)
        except (ValueError, Exception) as exc:
            if temp.exists():
                try:
                    temp.unlink()
                except Exception:
                    pass
            raise ValueError(f"Failed to persist paper state (non-finite or invalid JSON): {exc}") from exc

        for tx in self._tx_stack:
            tx["committed"] = True

    @staticmethod
    def _pnl_for(signal, entry: float, exit_price: float, size: float) -> float:
        try:
            entry = float(entry)
            exit_price = float(exit_price)
            size = float(size)
        except (TypeError, ValueError, OverflowError):
            return 0.0
        if not (math.isfinite(entry) and math.isfinite(exit_price) and math.isfinite(size)):
            return 0.0
        side = str(signal or "").upper()
        if side == "BUY":
            val = (exit_price - entry) * size
            return float(val) if math.isfinite(val) else 0.0
        if side == "SELL":
            val = (entry - exit_price) * size
            return float(val) if math.isfinite(val) else 0.0
        return 0.0

    @staticmethod
    def _calculate_execution_price(
        reference_price: float,
        signal: str,
        is_entry: bool,
        spread_enabled: bool = False,
        spread_bps: float = 0.0,
        slippage_enabled: bool = False,
        slippage_bps: float = 0.0,
    ) -> float:
        """Calculate synthetic executed fill price with directionally adverse half-spread and slippage.

        Let half_spread = (spread_bps / 20000.0) if spread_enabled else 0.0
        Let slip_frac = (slippage_bps / 10000.0) if slippage_enabled else 0.0
        Let adverse_fraction = half_spread + slip_frac

        For BUY:
            entry_fill = round(ref * (1 + adverse_fraction), 8)   (pay ask + slip)
            exit_fill  = round(ref * (1 - adverse_fraction), 8)   (sell at bid - slip)
        For SELL:
            entry_fill = round(ref * (1 - adverse_fraction), 8)   (sell at bid - slip)
            exit_fill  = round(ref * (1 + adverse_fraction), 8)   (buy to cover at ask + slip)
        """
        try:
            ref = float(reference_price)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Reference price must be numeric: {reference_price}") from exc

        if not math.isfinite(ref) or ref <= 0.0:
            raise ValueError(f"Reference price must be a positive finite number. Got: {ref}")

        side = str(signal or "").strip().upper()
        if side not in ("BUY", "SELL"):
            raise ValueError(f"Invalid signal side for execution price calculation: {side}")

        half_spread = 0.0
        if spread_enabled:
            try:
                bps = float(spread_bps)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"Spread bps must be numeric: {spread_bps}") from exc

            if not math.isfinite(bps) or bps < 0.0:
                raise ValueError(f"Spread bps must be a finite non-negative number. Got: {bps}")
            half_spread = bps / 20000.0

        slip_frac = 0.0
        if slippage_enabled:
            try:
                sbps = float(slippage_bps)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"Slippage bps must be numeric: {slippage_bps}") from exc

            if not math.isfinite(sbps) or sbps < 0.0:
                raise ValueError(f"Slippage bps must be a finite non-negative number. Got: {sbps}")
            slip_frac = sbps / 10000.0

        adverse_fraction = half_spread + slip_frac

        if adverse_fraction == 0.0:
            fill = round(ref, 8)
            if fill <= 0.0:
                raise ValueError(f"Execution fill price rounded to zero or negative: {fill} (from reference {ref})")
            return fill

        if side == "BUY":
            raw_fill = ref * (1.0 + adverse_fraction) if is_entry else ref * (1.0 - adverse_fraction)
        else:
            raw_fill = ref * (1.0 - adverse_fraction) if is_entry else ref * (1.0 + adverse_fraction)

        fill = round(raw_fill, 8)
        if not math.isfinite(fill) or fill <= 0.0:
            raise ValueError(f"Calculated execution fill price is invalid or rounded to non-positive: {fill} (from reference {ref})")

        if side == "BUY":
            if is_entry and fill < ref:
                raise ValueError(f"BUY entry fill price {fill} is less than reference {ref}")
            if not is_entry and fill > ref:
                raise ValueError(f"BUY exit fill price {fill} is greater than reference {ref}")
        else:
            if is_entry and fill > ref:
                raise ValueError(f"SELL entry fill price {fill} is greater than reference {ref}")
            if not is_entry and fill < ref:
                raise ValueError(f"SELL exit fill price {fill} is less than reference {ref}")

        return fill

    def _migrate_position(self, position: dict | None) -> dict | None:
        if not position:
            return None
        p = dict(position)
        try:
            entry = float(p.get("entry_price", 0.0) or 0.0)
            stop = float(p.get("stop_loss", 0.0) or 0.0)
            tp = float(p.get("take_profit", 0.0) or 0.0)
            size = float(p.get("position_size", p.get("remaining_position_size", 0.0)) or 0.0)
            original_size = float(p.get("original_position_size", size) or size)
            remaining = float(p.get("remaining_position_size", size) or size)
            risk_distance = float(p.get("initial_risk_distance", abs(entry - stop)) or abs(entry - stop))
            current = float(p.get("current_price", entry) or entry)
        except (TypeError, ValueError, OverflowError):
            return None
        if not all(math.isfinite(v) and v > 0 for v in (entry, stop, tp, size, original_size, remaining, risk_distance, current)):
            return None

        p.setdefault("initial_stop_loss", stop)
        p.setdefault("initial_take_profit", tp)
        p.setdefault("initial_risk_distance", risk_distance)
        p.setdefault("original_position_size", original_size)
        p["remaining_position_size"] = remaining
        p["position_size"] = remaining
        p.setdefault("position_value", entry * remaining)
        p.setdefault("requested_position_size", original_size)
        p.setdefault("current_price", current)
        p.setdefault("highest_price", max(entry, current))
        p.setdefault("lowest_price", min(entry, current))
        p.setdefault("unrealized_pnl", self._pnl_for(p.get("signal"), entry, current, remaining))
        p.setdefault("realized_pnl", 0.0)
        p.setdefault("partial_realized_pnl", 0.0)
        p.setdefault("partial_taken", False)
        p.setdefault("break_even_activated", False)
        p.setdefault("trailing_activated", False)
        p.setdefault("management_events", [])
        p.setdefault("entry_reason", "")
        p.setdefault("status", "OPEN")
        p.setdefault("partial_tp_enabled", PARTIAL_TP_ENABLED)
        p.setdefault("partial_tp_r", PARTIAL_TP_R)
        p.setdefault("partial_close_fraction", PARTIAL_CLOSE_FRACTION)
        p.setdefault("break_even_enabled", BREAK_EVEN_ENABLED)
        p.setdefault("break_even_trigger_r", BREAK_EVEN_TRIGGER_R)
        p.setdefault("break_even_offset_r", BREAK_EVEN_OFFSET_R)
        p.setdefault("trailing_stop_enabled", TRAILING_STOP_ENABLED)
        p.setdefault("trailing_trigger_r", TRAILING_TRIGGER_R)
        p.setdefault("trailing_distance_r", TRAILING_DISTANCE_R)
        p.setdefault("signal_id", None)
        p.setdefault("signal_generated_at", p.get("open_time"))
        p.setdefault("signal_fingerprint", None)
        p.setdefault("signal_reason", p.get("entry_reason", ""))
        p.setdefault("fundamental_snapshot", None)
        # Legacy files do not know when the last market event was inspected.
        # Starting from open_time is correct for untouched legacy trades; for a
        # managed trade, the latest persisted event is a safer lower bound.
        if not p.get("last_market_check_time"):
            event_times = [e.get("time") for e in p.get("management_events", []) if e.get("time")]
            p["last_market_check_time"] = max(event_times) if event_times else p.get("open_time")
        p.setdefault("last_market_check_price", current)
        p.setdefault("last_processed_candle_time", None)
        p.setdefault("reconciliation_count", 0)
        p.setdefault("reconciliation_notes", [])
        p.setdefault("coverage_fidelity", "LEGACY_UNKNOWN")
        p.setdefault("coverage_status", "LEGACY_UNKNOWN")
        p.setdefault("has_unverified_gap", False)
        p.setdefault("unverified_intervals", [])
        p.setdefault("trading_costs_enabled", False)
        p.setdefault("commission_rate", 0.0)
        p.setdefault("commission_policy", "LEGACY_ZERO_COST")
        p.setdefault("commission_version", 1)
        p.setdefault("entry_fee", 0.0)
        p.setdefault("allocated_entry_fee", 0.0)
        p.setdefault("unallocated_entry_fee", 0.0)
        p.setdefault("exit_fee", 0.0)
        p.setdefault("total_fees", 0.0)
        p.setdefault("gross_realized_pnl", float(p.get("realized_pnl", 0.0) or 0.0))
        p.setdefault("net_realized_pnl", float(p.get("realized_pnl", 0.0) or 0.0))
        p.setdefault("spread_enabled", False)
        p.setdefault("spread_bps", 0.0)
        p.setdefault("slippage_enabled", False)
        p.setdefault("slippage_bps", 0.0)
        p.setdefault("entry_reference_price", float(p.get("entry_price", 0.0) or 0.0))
        p.setdefault("execution_model_version", 1)
        return p

    @staticmethod
    def _inspect_historical_evidence(db_path: Path | None, csv_path: Path | None) -> list[str]:
        """Inspect configured journal paths for prior financial activity.

        Returns a list of human-readable evidence strings if prior trading
        activity exists. Fails closed (raises RuntimeError) if an existing
        journal is corrupt, unreadable, or cannot be verified empty.
        """
        evidence: list[str] = []

        if db_path and db_path.exists():
            if db_path.stat().st_size == 0:
                raise RuntimeError(
                    f"Cannot verify historical state continuity: journal database '{db_path}' "
                    "is a 0-byte file (corrupted or uninitialized)."
                )
            try:
                uri = f"{db_path.resolve().as_uri()}?mode=ro"
                with sqlite3.connect(uri, uri=True) as con:
                    tables = {
                        row[0]
                        for row in con.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        ).fetchall()
                    }
                    if "trades" in tables:
                        count_trades = con.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
                        if count_trades > 0:
                            evidence.append(
                                f"SQLite 'trades' table in '{db_path}' contains {count_trades} trade summary records"
                            )
                    if "trade_events" in tables:
                        count_events = con.execute(
                            "SELECT COUNT(*) FROM trade_events WHERE event_type IS NOT NULL AND TRIM(event_type) != ''"
                        ).fetchone()[0]
                        if count_events > 0:
                            evidence.append(
                                f"SQLite 'trade_events' table in '{db_path}' contains {count_events} financial execution events"
                            )
            except Exception as exc:
                raise RuntimeError(
                    f"Cannot verify historical state continuity: journal database '{db_path}' "
                    f"is corrupted or unreadable: {exc}"
                ) from exc

        if csv_path and csv_path.exists():
            if csv_path.stat().st_size > 0:
                try:
                    with csv_path.open("r", encoding="utf-8", newline="") as f:
                        reader = csv.DictReader(f)
                        data_rows = 0
                        financial_events = 0
                        for row in reader:
                            if not isinstance(row, dict):
                                continue
                            data_rows += 1
                            ev_type = str(row.get("event_type") or "").strip().upper()
                            if ev_type in ("OPEN", "PARTIAL_TP", "CLOSE", "TRADE"):
                                financial_events += 1
                        if financial_events > 0:
                            evidence.append(
                                f"CSV mirror '{csv_path}' contains {financial_events} financial execution events ({data_rows} total rows)"
                            )
                        elif data_rows > 0:
                            evidence.append(
                                f"CSV mirror '{csv_path}' contains {data_rows} data rows"
                            )
                except Exception as exc:
                    raise RuntimeError(
                        f"Cannot verify historical state continuity: CSV mirror '{csv_path}' "
                        f"is corrupted or unreadable: {exc}"
                    ) from exc

        return evidence

    def _load_state(self) -> None:
        if not self.state_file or not self.state_file.exists():
            if self.state_file:
                # Resolve journal candidates belonging to the same account
                db_to_check = self.journal_db
                csv_to_check = self.trades_csv

                if db_to_check is None:
                    try:
                        is_prod_state = self.state_file.resolve() == PAPER_STATE_FILE.resolve()
                    except Exception:
                        is_prod_state = False
                    if is_prod_state:
                        db_to_check = JOURNAL_DB_FILE
                        csv_to_check = TRADES_CSV_FILE if csv_to_check is None else csv_to_check
                    else:
                        for name in ("trading_journal.db", "journal.db"):
                            cand = self.state_file.parent / name
                            if cand.exists():
                                db_to_check = cand
                                break
                        if csv_to_check is None:
                            cand = self.state_file.parent / "trades.csv"
                            if cand.exists():
                                csv_to_check = cand

                evidence = self._inspect_historical_evidence(db_to_check, csv_to_check)
                if evidence:
                    err_lines = "\n".join(f"  - {e}" for e in evidence)
                    raise RuntimeError(
                        f"CANONICAL STATE CONTINUITY ERROR: Canonical paper-state file '{self.state_file}' "
                        f"is missing, but prior paper-trading evidence exists in journal mirrors:\n"
                        f"{err_lines}\n"
                        "Refusing to initialize a fresh account to prevent loss of financial continuity or unbacked exposure. "
                        "Manual recovery or restoration of canonical state is required."
                    )

            if not getattr(self, "read_only", False):
                self._save_state()
            return

        try:
            raw_text = self.state_file.read_text(encoding="utf-8")
            data = json.loads(raw_text)
            if not isinstance(data, dict):
                raise RuntimeError(
                    f"CANONICAL STATE CORRUPTION ERROR: State file '{self.state_file}' root must be a JSON object, got {type(data).__name__}."
                )

            # DEF-04: Strict balance validation (reject NaN, Infinity, strings, nulls, missing)
            if "balance" not in data:
                raise RuntimeError(
                    f"CANONICAL STATE CORRUPTION ERROR: State file '{self.state_file}' is missing required 'balance' field."
                )
            raw_bal = data["balance"]
            if raw_bal is None:
                raise RuntimeError(
                    f"CANONICAL STATE CORRUPTION ERROR: State file '{self.state_file}' has null 'balance'."
                )
            if isinstance(raw_bal, (bool, list, dict, str)):
                raise RuntimeError(
                    f"CANONICAL STATE CORRUPTION ERROR: State file '{self.state_file}' has non-numeric 'balance' ({type(raw_bal).__name__}: {raw_bal!r})."
                )
            try:
                bal = float(raw_bal)
            except (TypeError, ValueError, OverflowError) as exc:
                raise RuntimeError(
                    f"CANONICAL STATE CORRUPTION ERROR: State file '{self.state_file}' has unparseable 'balance' ({raw_bal!r}): {exc}"
                ) from exc
            if not math.isfinite(bal):
                raise RuntimeError(
                    f"CANONICAL STATE CORRUPTION ERROR: State file '{self.state_file}' has non-finite 'balance' ({bal})."
                )
            self.balance = bal

            if "initial_balance" in data:
                raw_init = data["initial_balance"]
                if raw_init is None or isinstance(raw_init, (bool, list, dict, str)):
                    raise RuntimeError(
                        f"CANONICAL STATE CORRUPTION ERROR: State file '{self.state_file}' has non-numeric 'initial_balance' ({type(raw_init).__name__}: {raw_init!r})."
                    )
                try:
                    init_bal = float(raw_init)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise RuntimeError(
                        f"CANONICAL STATE CORRUPTION ERROR: State file '{self.state_file}' has unparseable 'initial_balance' ({raw_init!r}): {exc}"
                    ) from exc
                if not math.isfinite(init_bal) or init_bal <= 0.0:
                    raise RuntimeError(
                        f"CANONICAL STATE CORRUPTION ERROR: State file '{self.state_file}' has non-positive or non-finite 'initial_balance' ({init_bal})."
                    )
                self.initial_balance = init_bal

            if self._passed_tc_enabled is None and "trading_costs_enabled" in data:
                self.trading_costs_enabled = bool(data["trading_costs_enabled"])
            if self._passed_fee_rate is None and "fee_rate" in data:
                try:
                    fr = float(data["fee_rate"])
                    if math.isfinite(fr) and 0.0 <= fr <= MAX_FEE_RATE:
                        self.fee_rate = fr
                except (TypeError, ValueError):
                    pass
            if self._passed_spread_enabled is None and "spread_enabled" in data:
                self.spread_enabled = bool(data["spread_enabled"])
            if self._passed_spread_bps is None and "spread_bps" in data:
                try:
                    sb = float(data["spread_bps"])
                    if math.isfinite(sb) and 0.0 <= sb <= min(MAX_SPREAD_BPS, ABSOLUTE_MAX_SPREAD_BPS):
                        self.spread_bps = sb
                except (TypeError, ValueError):
                    pass
            if self._passed_slippage_enabled is None and "slippage_enabled" in data:
                self.slippage_enabled = bool(data["slippage_enabled"])
            if self._passed_slippage_bps is None and "slippage_bps" in data:
                try:
                    slb = float(data["slippage_bps"])
                    if math.isfinite(slb) and 0.0 <= slb <= min(MAX_SLIPPAGE_BPS, ABSOLUTE_MAX_SLIPPAGE_BPS):
                        self.slippage_bps = slb
                except (TypeError, ValueError):
                    pass
            self.open_position = self._migrate_position(data.get("open_position"))
            self.trade_history = list(data.get("trade_history", []))
            for trade in self.trade_history:
                if isinstance(trade, dict):
                    trade.setdefault("coverage_fidelity", "LEGACY_UNKNOWN")
                    trade.setdefault("coverage_status", "LEGACY_UNKNOWN")
                    trade.setdefault("has_unverified_gap", False)
                    trade.setdefault("unverified_intervals", [])
                    trade.setdefault("trading_costs_enabled", False)
                    trade.setdefault("commission_rate", 0.0)
                    trade.setdefault("commission_policy", "LEGACY_ZERO_COST")
                    trade.setdefault("entry_fee", 0.0)
                    trade.setdefault("exit_fee", 0.0)
                    trade.setdefault("total_fees", 0.0)
                    trade.setdefault("gross_realized_pnl", float(trade.get("realized_pnl", 0.0) or 0.0))
                    trade.setdefault("net_realized_pnl", float(trade.get("realized_pnl", 0.0) or 0.0))
                    trade.setdefault("spread_enabled", False)
                    trade.setdefault("spread_bps", 0.0)
                    trade.setdefault("slippage_enabled", False)
                    trade.setdefault("slippage_bps", 0.0)
                    trade.setdefault("entry_reference_price", float(trade.get("entry_price", 0.0) or 0.0))
                    trade.setdefault("exit_reference_price", float(trade.get("exit_price", 0.0) or 0.0))
                    trade.setdefault("execution_model_version", 1)
            self.trade_counter = int(data.get("trade_counter", len(self.trade_history)))
            current_equity = self.balance
            if self.open_position is not None:
                pnl = float(self.open_position.get("unrealized_pnl", 0.0) or 0.0)
                current_equity += pnl if math.isfinite(pnl) else 0.0
            eq_peak = float(data.get("equity_peak", max(self.initial_balance, self.balance, current_equity)))
            self.equity_peak = eq_peak if math.isfinite(eq_peak) else max(self.initial_balance, self.balance, current_equity)
            m_dd = float(data.get("max_equity_drawdown", 0.0) or 0.0)
            self.max_equity_drawdown = m_dd if math.isfinite(m_dd) else 0.0
            self._rebuild_closed_trade_drawdown()
            self._update_equity_drawdown()
            self._save_state()
        except Exception as exc:
            if isinstance(exc, RuntimeError) and ("CANONICAL STATE" in str(exc) or "Cannot verify historical" in str(exc)):
                raise
            raise RuntimeError(f"Unable to load paper state: {exc}") from exc

    def _rebuild_closed_trade_drawdown(self) -> None:
        peak = float(self.initial_balance) if math.isfinite(float(self.initial_balance)) else 10000.0
        curve = peak
        max_dd = float(self.max_equity_drawdown) if math.isfinite(float(self.max_equity_drawdown)) else 0.0
        for trade in self.trade_history:
            try:
                if "balance_after" in trade:
                    val = float(trade["balance_after"])
                else:
                    val = curve + float(trade.get("realized_pnl", 0.0) or 0.0)
                curve = val if math.isfinite(val) else curve
            except (TypeError, ValueError, OverflowError):
                pass
            peak = max(peak, curve)
            if peak > 0:
                dd = (peak - curve) / peak * 100.0
                if math.isfinite(dd):
                    max_dd = max(max_dd, dd)
        self.equity_peak = max(float(self.equity_peak) if math.isfinite(float(self.equity_peak)) else peak, peak)
        self.max_equity_drawdown = max_dd

    def _update_equity_drawdown(self, current_price=None) -> None:
        equity = float(self.get_equity(current_price))
        if not math.isfinite(equity):
            return
        if not math.isfinite(self.equity_peak):
            self.equity_peak = equity
        self.equity_peak = max(float(self.equity_peak), equity)
        if self.equity_peak > 0:
            dd = max(0.0, (self.equity_peak - equity) / self.equity_peak * 100.0)
            if math.isfinite(dd):
                self.max_equity_drawdown = max(float(self.max_equity_drawdown), dd)

    def get_balance(self) -> float:
        return float(self.balance)

    def has_open_position(self) -> bool:
        return self.open_position is not None

    def get_open_position(self) -> dict | None:
        return None if self.open_position is None else self.open_position.copy()

    def get_unrealized_pnl(self, current_price=None) -> float:
        if not self.has_open_position():
            return 0.0
        if current_price is None:
            val = float(self.open_position.get("unrealized_pnl", 0.0) or 0.0)
            return val if math.isfinite(val) else 0.0
        return self.calculate_pnl(current_price)

    def get_equity(self, current_price=None) -> float:
        balance = float(self.balance) if math.isfinite(float(self.balance)) else 0.0
        unrealized = self.get_unrealized_pnl(current_price)
        est_exit_fee = 0.0
        if self.has_open_position():
            p = self.open_position
            if p.get("trading_costs_enabled"):
                rem = float(p.get("remaining_position_size", 0.0) or 0.0)
                cp_ref = float(current_price if current_price is not None else p.get("current_price", p.get("entry_reference_price", p.get("entry_price", 0.0))) or 0.0)
                rate = float(p.get("commission_rate", 0.0) or 0.0)
                if math.isfinite(rem) and rem > 0 and math.isfinite(cp_ref) and cp_ref > 0 and math.isfinite(rate) and rate >= 0:
                    s_enabled = bool(p.get("spread_enabled", False))
                    s_bps = float(p.get("spread_bps", 0.0))
                    slip_enabled = bool(p.get("slippage_enabled", False))
                    slip_bps = float(p.get("slippage_bps", 0.0))
                    val_exit_fill = self._calculate_execution_price(
                        reference_price=cp_ref,
                        signal=p["signal"],
                        is_entry=False,
                        spread_enabled=s_enabled,
                        spread_bps=s_bps,
                        slippage_enabled=slip_enabled,
                        slippage_bps=slip_bps,
                    )
                    est_exit_fee = round(rem * val_exit_fill * rate, 8)
        equity = balance + unrealized - est_exit_fee
        return float(equity) if math.isfinite(equity) else balance

    def get_account_snapshot(self, current_price=None) -> dict:
        unrealized = self.get_unrealized_pnl(current_price)
        balance = float(self.balance) if math.isfinite(float(self.balance)) else 0.0
        init_bal = float(self.initial_balance) if math.isfinite(float(self.initial_balance)) else 10000.0
        equity = float(self.get_equity(current_price))
        realized = balance - init_bal
        roi = ((equity - init_bal) / init_bal * 100.0) if init_bal else 0.0
        realized_roi = (realized / init_bal * 100.0) if init_bal else 0.0
        return {
            "initial_balance": float(init_bal),
            "balance": float(balance),
            "equity": float(equity) if math.isfinite(equity) else float(balance),
            "realized_pnl": float(realized) if math.isfinite(realized) else 0.0,
            "unrealized_pnl": float(unrealized) if math.isfinite(unrealized) else 0.0,
            "roi": float(roi) if math.isfinite(roi) else 0.0,
            "realized_roi": float(realized_roi) if math.isfinite(realized_roi) else 0.0,
        }

    def open_trade(self, signal, entry_price, stop_loss, take_profit, position_size, confidence=0.0, risk_reward=0.0, timeframe="1h", **management_overrides) -> dict:
        # Persist the instrument with the position so a restarted multi-coin
        # monitor cannot accidentally apply BTC prices to an altcoin trade.
        import re
        position_symbol = str(management_overrides.get("symbol", "BTCUSDT")).strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{2,16}USDT", position_symbol):
            return {"success": False, "reason": "Invalid paper position symbol.", "position": None}
        with self._atomic_transition():
            try:
                curr_balance = float(self.balance)
            except (TypeError, ValueError, OverflowError):
                return {"success": False, "reason": "Account balance is invalid.", "position": None}
            if not math.isfinite(curr_balance) or curr_balance <= 0:
                return {"success": False, "reason": f"Account balance must be positive and finite. Available: {curr_balance}", "position": None}

            side = str(signal).upper().strip()
            if side not in ("BUY", "SELL"):
                return {"success": False, "reason": "Only BUY or SELL can open a trade.", "position": None}
            if side == "SELL" and not self.allow_synthetic_sell:
                return {
                    "success": False,
                    "reason": "Synthetic SELL entries are disabled by policy (Spot Long + Cash only).",
                    "position": None,
                }
            if self.has_open_position():
                return {"success": False, "reason": "A paper position is already open.", "position": self.get_open_position()}
            try:
                entry = float(entry_price)
                stop = float(stop_loss)
                tp = float(take_profit)
                size = float(position_size)
                conf = float(confidence)
                rr = float(risk_reward)
            except (TypeError, ValueError, OverflowError):
                return {"success": False, "reason": "Invalid trade values.", "position": None}

            if not all(math.isfinite(v) for v in (entry, stop, tp, size, conf, rr)):
                return {"success": False, "reason": "Entry, SL, TP, size, confidence, and risk/reward must be finite numbers.", "position": None}

            if entry <= 0 or stop <= 0 or tp <= 0 or size <= 0:
                return {"success": False, "reason": "Entry, SL, TP and position size must be greater than zero.", "position": None}

            if conf < 0:
                return {"success": False, "reason": "Confidence must be non-negative.", "position": None}
            if rr < 0:
                return {"success": False, "reason": "Risk/reward must be non-negative.", "position": None}

            if side == "BUY" and not (stop < entry < tp):
                return {"success": False, "reason": "Invalid BUY levels. Expected SL < Entry < TP.", "position": None}
            if side == "SELL" and not (tp < entry < stop):
                return {"success": False, "reason": "Invalid SELL levels. Expected TP < Entry < SL.", "position": None}

            risk_distance = abs(entry - stop)
            if not math.isfinite(risk_distance) or risk_distance <= 0:
                return {"success": False, "reason": "Initial risk distance must be greater than zero.", "position": None}

            try:
                entry_fill = self._calculate_execution_price(
                    reference_price=entry,
                    signal=side,
                    is_entry=True,
                    spread_enabled=self.spread_enabled,
                    spread_bps=self.spread_bps,
                    slippage_enabled=self.slippage_enabled,
                    slippage_bps=self.slippage_bps,
                )
            except ValueError as exc:
                return {"success": False, "reason": f"Execution price calculation failed: {exc}", "position": None}

            requested_size = size
            effective_fee_rate = float(self.fee_rate) if self.trading_costs_enabled else 0.0
            executed_notional = entry_fill * size
            entry_fee = round(executed_notional * effective_fee_rate, 8) if self.trading_costs_enabled else 0.0

            total_required = executed_notional + entry_fee

            if not math.isfinite(size) or size <= 0:
                return {"success": False, "reason": "Calculated position size must be greater than zero.", "position": None}

            if not math.isfinite(executed_notional) or executed_notional <= 0:
                return {"success": False, "reason": "Calculated position notional must be greater than zero.", "position": None}

            if not math.isfinite(entry_fee) or entry_fee < 0:
                return {"success": False, "reason": "Calculated entry fee must be non-negative.", "position": None}

            if not math.isfinite(total_required) or total_required <= 0:
                return {"success": False, "reason": "Calculated total required must be greater than zero.", "position": None}

            required_8dp = round(total_required, 8)
            available_8dp = round(curr_balance, 8)

            if required_8dp > available_8dp:
                return {
                    "success": False,
                    "reason": f"Insufficient paper balance to cover position notional and entry fee. Required: {total_required:.2f}, Available: {curr_balance:.2f}",
                    "position": None,
                }

            overrides = dict(management_overrides.get("management_overrides", {})) if "management_overrides" in management_overrides else dict(management_overrides)
            try:
                partial_fraction = float(overrides.get("partial_close_fraction", PARTIAL_CLOSE_FRACTION))
            except (TypeError, ValueError, OverflowError):
                return {"success": False, "reason": "Invalid partial close fraction.", "position": None}
            if not math.isfinite(partial_fraction) or not (0.0 < partial_fraction < 1.0):
                return {"success": False, "reason": "Partial close fraction must be between 0 and 1.", "position": None}

            try:
                p_tp_r = float(overrides.get("partial_tp_r", PARTIAL_TP_R))
                be_trig_r = float(overrides.get("break_even_trigger_r", BREAK_EVEN_TRIGGER_R))
                be_off_r = float(overrides.get("break_even_offset_r", BREAK_EVEN_OFFSET_R))
                tr_trig_r = float(overrides.get("trailing_trigger_r", TRAILING_TRIGGER_R))
                tr_dist_r = float(overrides.get("trailing_distance_r", TRAILING_DISTANCE_R))
                if not all(math.isfinite(v) for v in (p_tp_r, be_trig_r, be_off_r, tr_trig_r, tr_dist_r)):
                    return {"success": False, "reason": "Management parameters must be finite numbers.", "position": None}
            except (TypeError, ValueError, OverflowError):
                return {"success": False, "reason": "Invalid management parameters.", "position": None}

            self.trade_counter += 1
            opened_at = str(overrides.get("open_time") or self._now())
            last_check = str(overrides.get("last_market_check_time") or opened_at)
            position = {
                "trade_id": self.trade_counter, "signal": side, "symbol": position_symbol, "timeframe": timeframe,
                "entry_reference_price": entry, "entry_price": entry_fill,
                "stop_loss": stop, "take_profit": tp,
                "initial_stop_loss": stop, "initial_take_profit": tp, "initial_risk_distance": risk_distance,
                "original_position_size": size, "remaining_position_size": size, "position_size": size,
                "position_value": executed_notional, "requested_position_size": requested_size,
                "confidence": conf, "risk_reward": rr, "open_time": opened_at,
                "current_price": entry, "highest_price": entry, "lowest_price": entry,
                "unrealized_pnl": 0.0, "realized_pnl": 0.0, "partial_realized_pnl": 0.0,
                "gross_realized_pnl": 0.0, "net_realized_pnl": 0.0,
                "trading_costs_enabled": bool(self.trading_costs_enabled),
                "commission_rate": effective_fee_rate,
                "commission_policy": "FIXED_PERCENTAGE" if self.trading_costs_enabled else "ZERO_COST",
                "commission_version": 1,
                "spread_enabled": bool(self.spread_enabled),
                "spread_bps": float(self.spread_bps),
                "slippage_enabled": bool(self.slippage_enabled),
                "slippage_bps": float(self.slippage_bps),
                "execution_model_version": 3,
                "entry_fee": entry_fee,
                "allocated_entry_fee": 0.0,
                "unallocated_entry_fee": entry_fee,
                "exit_fee": 0.0,
                "total_fees": entry_fee,
                "partial_taken": False, "break_even_activated": False, "trailing_activated": False,
                "management_events": [], "entry_reason": str(overrides.get("entry_reason", "")),
                "partial_tp_enabled": bool(overrides.get("partial_tp_enabled", PARTIAL_TP_ENABLED)),
                "partial_tp_r": p_tp_r,
                "partial_close_fraction": partial_fraction,
                "break_even_enabled": bool(overrides.get("break_even_enabled", BREAK_EVEN_ENABLED)),
                "break_even_trigger_r": be_trig_r,
                "break_even_offset_r": be_off_r,
                "trailing_stop_enabled": bool(overrides.get("trailing_stop_enabled", TRAILING_STOP_ENABLED)),
                "trailing_trigger_r": tr_trig_r,
                "trailing_distance_r": tr_dist_r,
                "signal_id": overrides.get("signal_id"),
                "signal_generated_at": overrides.get("signal_generated_at") or opened_at,
                "signal_fingerprint": overrides.get("signal_fingerprint"),
                "signal_reason": overrides.get("signal_reason") or str(overrides.get("entry_reason", "")),
                "fundamental_snapshot": overrides.get("fundamental_snapshot"),
                "last_market_check_time": last_check, "last_market_check_price": entry,
                "last_processed_candle_time": None,
                "reconciliation_count": 0, "reconciliation_notes": [], "status": "OPEN",
                "coverage_fidelity": "DISCRETE_SAMPLED",
                "coverage_status": "POLL_SAMPLED",
                "has_unverified_gap": False,
                "unverified_intervals": [],
            }
            if self.trading_costs_enabled:
                self.balance = round(self.balance - entry_fee, 8)
            self.open_position = position
            self._update_equity_drawdown(entry)
            self._save_state()
            adjusted = size < requested_size
            event = {
                "type": "OPEN",
                "trade_id": self.trade_counter,
                "signal": side,
                "symbol": position_symbol,
                "price": entry_fill,
                "entry_price": entry_fill,
                "entry_reference_price": entry,
                "quantity": size,
                "pnl": 0.0,
                "reason": str(management_overrides.get("entry_reason", "Paper entry opened after strategy and safety confirmation.")),
                "time": opened_at,
                "signal_id": position.get("signal_id"),
                "entry_fee": entry_fee,
                "total_fees": entry_fee,
                "balance": self.balance,
                "spread_enabled": bool(self.spread_enabled),
                "spread_bps": float(self.spread_bps),
                "slippage_enabled": bool(self.slippage_enabled),
                "slippage_bps": float(self.slippage_bps),
            }
            return {"success": True, "reason": "Paper trade opened successfully with balance-adjusted position size." if adjusted else "Paper trade opened successfully.", "position": position.copy(), "events": [event]}

    def calculate_pnl(self, current_price) -> float:
        if not self.has_open_position():
            return 0.0
        try:
            price = float(current_price)
        except (TypeError, ValueError, OverflowError):
            return 0.0
        if not math.isfinite(price) or price <= 0:
            return 0.0
        p = self.open_position
        s_enabled = bool(p.get("spread_enabled", False))
        s_bps = float(p.get("spread_bps", 0.0))
        slip_enabled = bool(p.get("slippage_enabled", False))
        slip_bps = float(p.get("slippage_bps", 0.0))
        val_price = self._calculate_execution_price(
            reference_price=price,
            signal=p["signal"],
            is_entry=False,
            spread_enabled=s_enabled,
            spread_bps=s_bps,
            slippage_enabled=slip_enabled,
            slippage_bps=slip_bps,
        )
        return self._pnl_for(p["signal"], float(p["entry_price"]), val_price, float(p["remaining_position_size"]))

    def _favorable_r(self, current_price: float) -> float:
        p = self.open_position
        if not p:
            return 0.0
        try:
            risk = float(p["initial_risk_distance"])
            entry_ref = float(p.get("entry_reference_price", p["entry_price"]))
            cp = float(current_price)
        except (TypeError, ValueError, OverflowError):
            return 0.0
        if not (math.isfinite(risk) and math.isfinite(entry_ref) and math.isfinite(cp)) or risk <= 0:
            return 0.0
        move = cp - entry_ref if p["signal"] == "BUY" else entry_ref - cp
        r_val = move / risk
        return float(r_val) if math.isfinite(r_val) else 0.0

    def _append_management_event(self, event: dict) -> None:
        event = dict(event)
        event.setdefault("time", self._now())
        event.setdefault("signal_id", self.open_position.get("signal_id") if self.open_position else None)
        self.open_position.setdefault("management_events", []).append(event)

    def _apply_profit_management(self, favorable_price: float, *, event_time=None) -> list[dict]:
        """Apply partial/BE/trailing using the most favorable price reached."""
        if not self.has_open_position():
            return []
        try:
            fav_price = float(favorable_price)
        except (TypeError, ValueError, OverflowError):
            return []
        if not math.isfinite(fav_price) or fav_price <= 0:
            return []
        p = self.open_position
        progress_r = self._favorable_r(fav_price)
        entry_ref = float(p.get("entry_reference_price", p["entry_price"]))
        entry_fill = float(p["entry_price"])
        risk = float(p["initial_risk_distance"])
        events: list[dict] = []
        stamp = self._iso(event_time)

        if bool(p.get("partial_tp_enabled")) and not bool(p.get("partial_taken")) and progress_r >= float(p.get("partial_tp_r", 1.0)):
            target_r = float(p.get("partial_tp_r", 1.0))
            partial_ref = entry_ref + risk * target_r if p["signal"] == "BUY" else entry_ref - risk * target_r
            s_enabled = bool(p.get("spread_enabled", False))
            s_bps = float(p.get("spread_bps", 0.0))
            slip_enabled = bool(p.get("slippage_enabled", False))
            slip_bps = float(p.get("slippage_bps", 0.0))
            partial_fill = self._calculate_execution_price(
                reference_price=partial_ref,
                signal=p["signal"],
                is_entry=False,
                spread_enabled=s_enabled,
                spread_bps=s_bps,
                slippage_enabled=slip_enabled,
                slippage_bps=slip_bps,
            )
            qty = min(float(p["remaining_position_size"]), float(p["original_position_size"]) * float(p.get("partial_close_fraction", 0.5)))
            if qty > 0:
                leg_gross_pnl = self._pnl_for(p["signal"], entry_fill, partial_fill, qty)
                if p.get("trading_costs_enabled"):
                    fee_rate = float(p.get("commission_rate", 0.0))
                    exit_fee_leg = round(qty * partial_fill * fee_rate, 8)
                    orig_size = float(p.get("original_position_size", qty) or qty)
                    alloc_fraction = qty / orig_size if orig_size > 0 else 0.0
                    allocated_entry_fee_leg = round(float(p.get("entry_fee", 0.0)) * alloc_fraction, 8)
                    unallocated = float(p.get("unallocated_entry_fee", p.get("entry_fee", 0.0)))
                    allocated_entry_fee_leg = min(allocated_entry_fee_leg, unallocated)
                    p["unallocated_entry_fee"] = max(0.0, round(unallocated - allocated_entry_fee_leg, 8))
                else:
                    exit_fee_leg = 0.0
                    allocated_entry_fee_leg = 0.0

                self.balance = round(self.balance + leg_gross_pnl - exit_fee_leg, 8)
                leg_net_pnl = round(leg_gross_pnl - allocated_entry_fee_leg - exit_fee_leg, 8)

                p["exit_fee"] = round(float(p.get("exit_fee", 0.0)) + exit_fee_leg, 8)
                p["total_fees"] = round(float(p.get("total_fees", 0.0)) + exit_fee_leg, 8)
                p["allocated_entry_fee"] = round(float(p.get("allocated_entry_fee", 0.0)) + allocated_entry_fee_leg, 8)
                p["gross_realized_pnl"] = round(float(p.get("gross_realized_pnl", 0.0)) + leg_gross_pnl, 8)
                p["net_realized_pnl"] = round(float(p.get("net_realized_pnl", 0.0)) + leg_net_pnl, 8)
                p["realized_pnl"] = p["net_realized_pnl"] if p.get("trading_costs_enabled") else (float(p.get("realized_pnl", 0.0)) + leg_gross_pnl)
                p["partial_realized_pnl"] = p["net_realized_pnl"] if p.get("trading_costs_enabled") else (float(p.get("partial_realized_pnl", 0.0)) + leg_gross_pnl)
                p["remaining_position_size"] = max(0.0, float(p["remaining_position_size"]) - qty)
                p["position_size"] = p["remaining_position_size"]
                p["partial_taken"] = True
                event = {
                    "type": "PARTIAL_TP",
                    "trade_id": p["trade_id"],
                    "signal": p["signal"],
                    "signal_id": p.get("signal_id"),
                    "price": partial_fill,
                    "entry_price": entry_fill,
                    "entry_reference_price": entry_ref,
                    "exit_price": partial_fill,
                    "exit_reference_price": partial_ref,
                    "reference_price": partial_ref,
                    "quantity": qty,
                    "pnl": leg_net_pnl if p.get("trading_costs_enabled") else leg_gross_pnl,
                    "gross_pnl": leg_gross_pnl,
                    "net_pnl": leg_net_pnl,
                    "entry_fee": allocated_entry_fee_leg,
                    "entry_fee_allocated": allocated_entry_fee_leg,
                    "exit_fee": exit_fee_leg,
                    "total_fees": round(allocated_entry_fee_leg + exit_fee_leg, 8),
                    "balance": self.balance,
                    "time": stamp,
                    "reason": f"Reached {target_r:.2f}R partial-profit trigger.",
                    "spread_enabled": s_enabled,
                    "spread_bps": s_bps,
                    "slippage_enabled": slip_enabled,
                    "slippage_bps": slip_bps,
                }
                self._append_management_event(event); events.append(event)

        if bool(p.get("break_even_enabled")) and not bool(p.get("break_even_activated")) and progress_r >= float(p.get("break_even_trigger_r", 1.0)):
            offset = risk * float(p.get("break_even_offset_r", 0.0))
            # Recover remaining leg entry commission and modeled adverse exit costs.
            qty = float(p["remaining_position_size"])
            fee = float(p.get("commission_rate", 0)) if p.get("trading_costs_enabled") else 0.0
            adverse = (float(p.get("spread_bps", 0))/20000 if p.get("spread_enabled") else 0) + (float(p.get("slippage_bps", 0))/10000 if p.get("slippage_enabled") else 0)
            allocated = float(p.get("unallocated_entry_fee", 0))/qty if qty > 0 else 0
            if p["signal"] == "BUY":
                new_stop = max(entry_ref, (entry_fill + allocated)/((1-fee)*(1-adverse))) + offset
            else:
                new_stop = min(entry_ref, (entry_fill - allocated)/((1+fee)*(1+adverse))) - offset
            if not (0 < new_stop < fav_price if p["signal"] == "BUY" else new_stop > fav_price):
                return events
            old_stop = float(p["stop_loss"])
            improved = new_stop > old_stop if p["signal"] == "BUY" else new_stop < old_stop
            if improved:
                p["stop_loss"] = new_stop
            p["break_even_activated"] = True
            event = {"type": "BREAK_EVEN", "trade_id": p["trade_id"], "signal": p["signal"], "price": float(p["stop_loss"]),
                     "quantity": float(p["remaining_position_size"]), "pnl": 0.0, "time": stamp,
                     "reason": f"Reached {float(p.get('break_even_trigger_r', 1.0)):.2f}R; stop moved to break-even/profit offset."}
            self._append_management_event(event); events.append(event)

        if bool(p.get("trailing_stop_enabled")) and progress_r >= float(p.get("trailing_trigger_r", 1.5)):
            distance = risk * float(p.get("trailing_distance_r", 0.75))
            old_stop = float(p["stop_loss"])
            if p["signal"] == "BUY":
                candidate = float(p["highest_price"]) - distance
                improved = candidate > old_stop
            else:
                candidate = float(p["lowest_price"]) + distance
                improved = candidate < old_stop
            if improved:
                p["stop_loss"] = candidate
                p["trailing_activated"] = True
                event = {"type": "TRAILING_STOP", "trade_id": p["trade_id"], "signal": p["signal"], "price": candidate,
                         "quantity": float(p["remaining_position_size"]), "pnl": 0.0, "time": stamp,
                         "reason": "Trailing stop advanced in the profit-protecting direction."}
                self._append_management_event(event); events.append(event)
        return events

    def mark_market_checked(self, when=None, price=None) -> None:
        if not self.has_open_position():
            return
        with self._atomic_transition():
            self.open_position["last_market_check_time"] = self._iso(when)
            if price is not None:
                try:
                    p = float(price)
                    if math.isfinite(p) and p > 0:
                        self.open_position["last_market_check_price"] = p
                except (TypeError, ValueError, OverflowError):
                    pass
            self._save_state()

    def update_price(self, current_price, *, event_time=None) -> dict:
        with self._atomic_transition():
            if not self.has_open_position():
                return {"status": "NO_POSITION", "reason": "No open paper position.", "pnl": 0.0, "events": []}
            try:
                price = float(current_price)
            except (TypeError, ValueError, OverflowError):
                return {"status": "ERROR", "reason": "Invalid current price.", "pnl": 0.0, "events": []}
            if not math.isfinite(price) or price <= 0:
                return {"status": "ERROR", "reason": "Current price must be a positive finite number.", "pnl": 0.0, "events": []}

            p = self.open_position
            stamp = self._iso(event_time)
            p["current_price"] = price
            p["highest_price"] = max(float(p.get("highest_price", price)), price)
            p["lowest_price"] = min(float(p.get("lowest_price", price)), price)
            p["unrealized_pnl"] = self.calculate_pnl(price)
            p["last_market_check_time"] = stamp
            p["last_market_check_price"] = price
            self._update_equity_drawdown(price)
            events: list[dict] = []

            stop = float(p["stop_loss"])
            if (p["signal"] == "BUY" and price <= stop) or (p["signal"] == "SELL" and price >= stop):
                fill_price = min(stop, price) if p["signal"] == "BUY" else max(stop, price)
                return self.close_trade(fill_price, reason="STOP_LOSS", events=events, close_time=stamp)

            events.extend(self._apply_profit_management(price, event_time=stamp))
            tp = float(p["take_profit"])
            if (p["signal"] == "BUY" and price >= tp) or (p["signal"] == "SELL" and price <= tp):
                return self.close_trade(tp, reason="TAKE_PROFIT", events=events, close_time=stamp)

            p["unrealized_pnl"] = self.calculate_pnl(price)
            self._update_equity_drawdown(price)
            if not getattr(self, "read_only", False):
                self._save_state()
            return {"status": "OPEN", "reason": events[-1]["type"] if events else "Position still open.", "current_price": price,
                    "pnl": round(float(p["unrealized_pnl"]), 8), "position": p.copy(), "events": events}

    def process_candle(self, candle: dict, *, conservative: bool = True) -> dict:
        """Replay one completed OHLC candle for offline/network-gap reconciliation.

        If a candle touches both the currently-active stop and a profit-side
        trigger, OHLC cannot prove which came first. In conservative mode the
        stop wins. Newly tightened BE/trailing stops only become active on the
        next candle, eliminating intrabar lookahead and false stop-outs on
        continuation bars. Replayed duplicate or older candles are skipped
        idempotently.
        """
        with self._atomic_transition():
            if not self.has_open_position():
                return {"status": "NO_POSITION", "events": []}
            if not isinstance(candle, dict):
                return {"status": "ERROR", "reason": "Invalid candle format, expected dictionary.", "events": []}
            try:
                o, h, l, c = (float(candle[k]) for k in ("Open", "High", "Low", "Close"))
            except (KeyError, TypeError, ValueError, OverflowError):
                return {"status": "ERROR", "reason": "Candle missing or invalid OHLC numeric values.", "events": []}

            if not all(math.isfinite(v) and v > 0 for v in (o, h, l, c)):
                return {"status": "ERROR", "reason": "Candle OHLC values must be positive finite numbers.", "events": []}

            if h < l or h < max(o, c) or l > min(o, c):
                return {"status": "ERROR", "reason": "Invalid candle geometry: High must be >= Low, Open, and Close.", "events": []}

            p = self.open_position

            # Timestamp Extraction and Fail-Closed Validation Policy:
            # 1. If "Close Time" is explicitly in candle: must be valid. If invalid -> return ERROR.
            # 2. If "Close Time" absent and "Open Time" explicitly in candle: must be valid. If invalid -> return ERROR.
            # 3. If both absent: legacy synthetic candle compatibility. candle_ms = None, stamp = self._now().
            candle_ms = None
            if "Close Time" in candle:
                raw_close = candle["Close Time"]
                candle_ms = self._canonical_timestamp_ms(raw_close)
                if candle_ms is None:
                    return {"status": "ERROR", "reason": f"Invalid candle Close Time timestamp: {repr(raw_close)}", "events": []}
                stamp = self._ms_to_iso(candle_ms)
            elif "Open Time" in candle:
                raw_open = candle["Open Time"]
                candle_ms = self._canonical_timestamp_ms(raw_open)
                if candle_ms is None:
                    return {"status": "ERROR", "reason": f"Invalid candle Open Time timestamp: {repr(raw_open)}", "events": []}
                stamp = self._ms_to_iso(candle_ms)
            else:
                stamp = self._now()

            # REPLAY & CHRONOLOGY GUARD:
            # If the candle has a valid canonical timestamp, guard against duplicate replay or older out-of-order candles.
            if candle_ms is not None:
                last_ms = self._canonical_timestamp_ms(p.get("last_processed_candle_time"))
                if last_ms is not None:
                    if candle_ms == last_ms:
                        return {
                            "status": "OPEN",
                            "reason": "DUPLICATE_CANDLE_SKIPPED",
                            "current_price": float(p.get("current_price", c)),
                            "pnl": float(p.get("unrealized_pnl", 0.0)),
                            "position": p.copy(),
                            "events": [],
                        }
                    elif candle_ms < last_ms:
                        return {
                            "status": "OPEN",
                            "reason": "OUT_OF_ORDER_CANDLE_SKIPPED",
                            "current_price": float(p.get("current_price", c)),
                            "pnl": float(p.get("unrealized_pnl", 0.0)),
                            "position": p.copy(),
                            "events": [],
                        }
            side = p["signal"]
            stop = float(p["stop_loss"])
            tp = float(p["take_profit"])
            entry_ref = float(p.get("entry_reference_price", p["entry_price"]))
            risk = float(p["initial_risk_distance"])
            partial_r = float(p.get("partial_tp_r", 1.0))
            partial_level = entry_ref + risk * partial_r if side == "BUY" else entry_ref - risk * partial_r
            stop_hit = l <= stop if side == "BUY" else h >= stop
            tp_hit = h >= tp if side == "BUY" else l <= tp
            partial_hit = (not p.get("partial_taken")) and (h >= partial_level if side == "BUY" else l <= partial_level)
            favorable = h if side == "BUY" else l
            any_profit_trigger = tp_hit or partial_hit or self._favorable_r(favorable) >= float(p.get("trailing_trigger_r", 1.5))

            p["highest_price"] = max(float(p.get("highest_price", o)), h)
            p["lowest_price"] = min(float(p.get("lowest_price", o)), l)

            open_gapped = o <= stop if side == "BUY" else o >= stop
            stop_fill = o if open_gapped else stop

            if stop_hit and conservative and any_profit_trigger:
                note = "OHLC touched stop and profit-side level in same candle; conservative stop-first resolution."
                p.setdefault("reconciliation_notes", []).append({"time": stamp, "note": note})
                p["last_market_check_time"] = stamp
                p["last_market_check_price"] = stop_fill
                if candle_ms is not None:
                    p["last_processed_candle_time"] = stamp
                return self.close_trade(stop_fill, reason="RECONCILED_STOP_AMBIGUOUS", close_time=stamp,
                                        events=[{"type": "RECONCILIATION_AMBIGUITY", "trade_id": p["trade_id"], "price": stop_fill,
                                                 "quantity": p["remaining_position_size"], "pnl": 0.0, "reason": note, "time": stamp}])
            if stop_hit:
                p["last_market_check_time"] = stamp
                p["last_market_check_price"] = stop_fill
                if candle_ms is not None:
                    p["last_processed_candle_time"] = stamp
                return self.close_trade(stop_fill, reason="RECONCILED_STOP_LOSS", close_time=stamp)

            events = self._apply_profit_management(favorable, event_time=stamp)
            if not self.has_open_position():
                return {"status": "CLOSED", "events": events}
            p = self.open_position

            if tp_hit:
                if candle_ms is not None:
                    p["last_processed_candle_time"] = stamp
                return self.close_trade(tp, reason="RECONCILED_TAKE_PROFIT", events=events, close_time=stamp)

            p["current_price"] = c
            p["unrealized_pnl"] = self.calculate_pnl(c)
            p["last_market_check_time"] = stamp
            p["last_market_check_price"] = c
            if candle_ms is not None:
                p["last_processed_candle_time"] = stamp
            p["reconciliation_count"] = int(p.get("reconciliation_count", 0) or 0) + 1
            self._update_equity_drawdown(c)
            if not getattr(self, "read_only", False):
                self._save_state()
            return {"status": "OPEN", "reason": "RECONCILED_CANDLE", "current_price": c, "pnl": p["unrealized_pnl"], "position": p.copy(), "events": events}

    def reconcile_candles(self, candles) -> dict:
        events: list[dict] = []
        processed = 0
        if candles is None:
            return {"status": "NO_DATA", "processed": 0, "events": []}
        iterator = candles.to_dict("records") if hasattr(candles, "to_dict") else list(candles)
        last_result = {"status": "OPEN" if self.has_open_position() else "NO_POSITION"}
        for candle in iterator:
            if not self.has_open_position():
                break
            result = self.process_candle(candle, conservative=True)
            processed += 1
            events.extend(result.get("events", []))
            last_result = result
            if result.get("status") == "CLOSED":
                break
        return {**last_result, "processed": processed, "events": events}

    def close_trade(self, exit_price, reason="MANUAL", events=None, close_time=None, *, is_reference_price: bool = True) -> dict:
        with self._atomic_transition():
            if not self.has_open_position():
                return {"status": "NO_POSITION", "reason": "No open paper position.", "pnl": 0.0, "events": []}
            try:
                price = float(exit_price)
            except (TypeError, ValueError, OverflowError):
                return {"status": "ERROR", "reason": "Invalid exit price.", "pnl": 0.0, "events": []}
            if not math.isfinite(price) or price <= 0:
                return {"status": "ERROR", "reason": "Exit price must be a positive finite number.", "pnl": 0.0, "events": []}

            p = self.open_position
            entry_fill = float(p["entry_price"])
            remaining = float(p.get("remaining_position_size", p.get("position_size", 0.0)))
            s_enabled = bool(p.get("spread_enabled", False))
            s_bps = float(p.get("spread_bps", 0.0))
            slip_enabled = bool(p.get("slippage_enabled", False))
            slip_bps = float(p.get("slippage_bps", 0.0))

            if is_reference_price:
                exit_ref = price
                try:
                    exit_fill = self._calculate_execution_price(
                        reference_price=exit_ref,
                        signal=p["signal"],
                        is_entry=False,
                        spread_enabled=s_enabled,
                        spread_bps=s_bps,
                        slippage_enabled=slip_enabled,
                        slippage_bps=slip_bps,
                    )
                except ValueError as exc:
                    return {"status": "ERROR", "reason": f"Exit price calculation failed: {exc}", "pnl": 0.0, "events": []}
            else:
                exit_fill = price
                exit_ref = float(p.get("current_price", price))

            final_leg_gross_pnl = self._pnl_for(p["signal"], entry_fill, exit_fill, remaining)
            balance_before_final = float(self.balance)

            if p.get("trading_costs_enabled"):
                fee_rate = float(p.get("commission_rate", 0.0))
                exit_fee_final = round(remaining * exit_fill * fee_rate, 8)
                alloc_entry_fee_final = float(p.get("unallocated_entry_fee", 0.0))
                p["unallocated_entry_fee"] = 0.0
            else:
                exit_fee_final = 0.0
                alloc_entry_fee_final = 0.0

            self.balance = round(self.balance + final_leg_gross_pnl - exit_fee_final, 8)
            final_leg_net_pnl = round(final_leg_gross_pnl - alloc_entry_fee_final - exit_fee_final, 8)

            total_gross_pnl = round(float(p.get("gross_realized_pnl", 0.0)) + final_leg_gross_pnl, 8)
            total_exit_fee = round(float(p.get("exit_fee", 0.0)) + exit_fee_final, 8)
            total_entry_fee = round(float(p.get("entry_fee", 0.0)), 8)
            total_fees = round(total_entry_fee + total_exit_fee, 8)
            total_net_pnl = round(float(p.get("net_realized_pnl", 0.0)) + final_leg_net_pnl, 8)

            total_pnl = total_net_pnl if p.get("trading_costs_enabled") else (float(p.get("realized_pnl", 0.0)) + final_leg_gross_pnl)
            stamp = self._iso(close_time)

            closed = p.copy()
            closed.update({
                "exit_reference_price": exit_ref,
                "exit_price": exit_fill,
                "final_leg_pnl": final_leg_net_pnl if p.get("trading_costs_enabled") else final_leg_gross_pnl,
                "final_leg_gross_pnl": final_leg_gross_pnl,
                "final_leg_net_pnl": final_leg_net_pnl,
                "realized_pnl": total_pnl,
                "gross_realized_pnl": total_gross_pnl,
                "net_realized_pnl": total_net_pnl,
                "entry_fee": total_entry_fee,
                "exit_fee": total_exit_fee,
                "total_fees": total_fees,
                "allocated_entry_fee": total_entry_fee,
                "unallocated_entry_fee": 0.0,
                "remaining_position_size": 0.0,
                "position_size": float(p.get("original_position_size", remaining)),
                "unrealized_pnl": 0.0,
                "close_time": stamp,
                "close_reason": reason,
                "status": "CLOSED",
                "balance_before_final_leg": balance_before_final,
                "balance_after": float(self.balance),
            })
            closed.setdefault("coverage_fidelity", p.get("coverage_fidelity", "DISCRETE_SAMPLED"))
            closed.setdefault("coverage_status", p.get("coverage_status", "POLL_SAMPLED"))
            closed.setdefault("has_unverified_gap", p.get("has_unverified_gap", False))
            closed.setdefault("unverified_intervals", list(p.get("unverified_intervals", [])))
            try:
                opened = datetime.fromisoformat(str(closed.get("open_time")).replace("Z", "+00:00"))
                ended = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                closed["duration_seconds"] = max(0.0, (ended - opened).total_seconds())
            except Exception:
                closed["duration_seconds"] = None
            close_event = {
                "type": "CLOSE",
                "trade_id": p["trade_id"],
                "symbol": p.get("symbol", "BTCUSDT"),
                "signal": p["signal"],
                "signal_id": p.get("signal_id"),
                "price": exit_fill,
                "entry_price": entry_fill,
                "entry_reference_price": float(p.get("entry_reference_price", entry_fill)),
                "exit_price": exit_fill,
                "exit_reference_price": exit_ref,
                "quantity": remaining,
                "pnl": final_leg_net_pnl if p.get("trading_costs_enabled") else final_leg_gross_pnl,
                "gross_pnl": final_leg_gross_pnl,
                "net_pnl": final_leg_net_pnl,
                "total_trade_pnl": total_pnl,
                "entry_fee": total_entry_fee,
                "exit_fee": exit_fee_final,
                "total_fees": total_fees,
                "reason": reason,
                "balance": self.balance,
                "time": stamp,
                "spread_enabled": s_enabled,
                "spread_bps": s_bps,
                "slippage_enabled": slip_enabled,
                "slippage_bps": slip_bps,
            }
            closed.setdefault("management_events", []).append(dict(close_event))
            all_events = list(events or []) + [close_event]
            self.trade_history.append(closed)
            self.open_position = None
            self._update_equity_drawdown()
            if not getattr(self, "read_only", False):
                self._save_state()
            return {
                "status": "CLOSED", "reason": reason, "trade": closed.copy(), "pnl": round(total_pnl, 8),
                "gross_pnl": round(total_gross_pnl, 8), "net_pnl": round(total_net_pnl, 8), "total_fees": round(total_fees, 8),
                "final_leg_pnl": round(final_leg_net_pnl if p.get("trading_costs_enabled") else final_leg_gross_pnl, 8),
                "balance": round(float(self.balance), 8), "events": all_events,
            }

    def get_trade_history(self) -> list[dict]:
        return [trade.copy() for trade in self.trade_history]

    def get_recent_trades(self, limit: int = 5) -> list[dict]:
        return [trade.copy() for trade in self.trade_history[-max(0, int(limit)):]]

    def get_trade(self, trade_id: int) -> dict | None:
        if self.open_position and int(self.open_position.get("trade_id", -1)) == int(trade_id):
            return self.open_position.copy()
        for trade in self.trade_history:
            if int(trade.get("trade_id", -1)) == int(trade_id):
                return trade.copy()
        return None

    def record_unverified_gap(self, start, end, reason: str = "OFFLINE_GAP") -> bool:
        """Record an unobserved market interval on the open position durably and monotonically."""
        if not self.has_open_position():
            return False
        with self._atomic_transition():
            p = self.open_position
            try:
                start_iso = self._iso(start)
                end_iso = self._iso(end)
            except Exception:
                return False
            intervals = p.setdefault("unverified_intervals", [])
            str_reason = str(reason or "OFFLINE_GAP")
            for item in intervals:
                if item.get("start") == start_iso and item.get("end") == end_iso and item.get("reason") == str_reason:
                    return False
            if str_reason.startswith("API_FAILURE"):
                str_reason = "API_FAILURE"
                if intervals and intervals[-1].get("reason") == str_reason and intervals[-1]["start"] <= end_iso and start_iso <= intervals[-1]["end"]:
                    intervals[-1]["start"] = min(start_iso, intervals[-1]["start"])
                    intervals[-1]["end"] = max(end_iso, intervals[-1]["end"])
                    intervals[-1]["count"] = intervals[-1].get("count", 1) + 1
                else:
                    intervals.append({"start": start_iso, "end": end_iso, "reason": str_reason})
            else:
                intervals.append({"start": start_iso, "end": end_iso, "reason": str_reason})
            p["has_unverified_gap"] = True
            p["coverage_status"] = "TAINTED_UNVERIFIED_GAP"
            if not getattr(self, "read_only", False):
                self._save_state()
            return True

    def set_coverage_fidelity(self, fidelity: str) -> None:
        """Update position coverage fidelity without clearing earlier unverified uncertainty."""
        if not self.has_open_position():
            return
        with self._atomic_transition():
            p = self.open_position
            fid = str(fidelity)
            p["coverage_fidelity"] = fid
            if not p.get("has_unverified_gap", False):
                if fid == "BAR_EXTREMA_APPROXIMATE":
                    p["coverage_status"] = "OHLC_APPROXIMATE"
                elif fid == "DISCRETE_SAMPLED":
                    p["coverage_status"] = "POLL_SAMPLED"
                else:
                    p["coverage_status"] = fid
            self._save_state()

    def clone_shadow(self) -> 'PaperTradingEngine':
        """Create an isolated in-memory clone of the engine without attached state file for safe staging."""
        shadow = PaperTradingEngine(
            initial_balance=self.initial_balance,
            state_file=None,
            trading_costs_enabled=self.trading_costs_enabled,
            fee_rate=self.fee_rate,
            spread_enabled=self.spread_enabled,
            spread_bps=self.spread_bps,
            slippage_enabled=self.slippage_enabled,
            slippage_bps=self.slippage_bps,
        )
        shadow.balance = float(self.balance)
        shadow.trade_counter = int(self.trade_counter)
        shadow.equity_peak = float(self.equity_peak)
        shadow.max_equity_drawdown = float(self.max_equity_drawdown)
        shadow.trade_history = [t.copy() for t in self.trade_history]
        shadow.open_position = copy.deepcopy(self.open_position) if self.open_position else None
        return shadow

    def commit_shadow(self, shadow: 'PaperTradingEngine') -> bool:
        """Atomically commit a validated shadow engine state to disk and update live memory.

        The atomic file replacement on disk MUST succeed before in-memory live engine attributes
        are mutated. If the disk write or replace fails, live engine memory remains untouched.
        """
        if not isinstance(shadow, PaperTradingEngine):
            raise TypeError("Shadow state must be an instance of PaperTradingEngine.")

        # 1. Validate shadow state invariants
        if not (math.isfinite(shadow.balance) and shadow.balance >= 0):
            raise ValueError(f"Shadow balance is non-finite or negative: {shadow.balance}")
        if not (math.isfinite(shadow.initial_balance) and shadow.initial_balance > 0):
            raise ValueError(f"Shadow initial_balance is invalid: {shadow.initial_balance}")
        if not (math.isfinite(shadow.equity_peak) and shadow.equity_peak > 0):
            raise ValueError(f"Shadow equity_peak is invalid: {shadow.equity_peak}")
        if not (math.isfinite(shadow.max_equity_drawdown) and shadow.max_equity_drawdown >= 0):
            raise ValueError(f"Shadow max_equity_drawdown is invalid: {shadow.max_equity_drawdown}")
        if not isinstance(shadow.trade_counter, int) or shadow.trade_counter < 0:
            raise ValueError(f"Shadow trade_counter must be a non-negative integer: {shadow.trade_counter}")
        if not isinstance(shadow.trade_history, list):
            raise ValueError("Shadow trade_history must be a list.")
        if shadow.trade_counter < len(shadow.trade_history):
            raise ValueError(f"Shadow trade_counter ({shadow.trade_counter}) is less than trade_history length ({len(shadow.trade_history)})")
        if not isinstance(shadow.trading_costs_enabled, bool):
            raise ValueError(f"Shadow trading_costs_enabled must be a boolean: {shadow.trading_costs_enabled}")
        if not (math.isfinite(shadow.fee_rate) and 0.0 <= shadow.fee_rate <= MAX_FEE_RATE):
            raise ValueError(f"Shadow fee_rate is invalid: {shadow.fee_rate}")
        if not isinstance(shadow.spread_enabled, bool):
            raise ValueError(f"Shadow spread_enabled must be a boolean: {shadow.spread_enabled}")
        if not (math.isfinite(shadow.spread_bps) and 0.0 <= shadow.spread_bps <= MAX_SPREAD_BPS):
            raise ValueError(f"Shadow spread_bps is invalid: {shadow.spread_bps}")
        if not isinstance(shadow.slippage_enabled, bool):
            raise ValueError(f"Shadow slippage_enabled must be a boolean: {shadow.slippage_enabled}")
        if not (math.isfinite(shadow.slippage_bps) and 0.0 <= shadow.slippage_bps <= min(MAX_SLIPPAGE_BPS, ABSOLUTE_MAX_SLIPPAGE_BPS)):
            raise ValueError(f"Shadow slippage_bps is invalid: {shadow.slippage_bps}")

        pos = shadow.open_position
        if pos is not None:
            if not isinstance(pos, dict):
                raise ValueError("Shadow open_position must be a dictionary or None.")
            for k in ("entry_price", "stop_loss", "take_profit", "remaining_position_size", "current_price"):
                v = float(pos.get(k, 0.0) or 0.0)
                if not (math.isfinite(v) and v > 0):
                    raise ValueError(f"Shadow open_position field {k} is non-finite or <= 0: {v}")
            side = str(pos.get("signal", "")).upper()
            if side not in ("BUY", "SELL"):
                raise ValueError(f"Invalid position signal side: {side}")
            entry_ref = float(pos.get("entry_reference_price", pos["entry_price"]))
            stop = float(pos["stop_loss"])
            tp = float(pos["take_profit"])
            if side == "BUY" and tp <= entry_ref:
                raise ValueError(f"BUY take_profit ({tp}) must be > entry_reference_price ({entry_ref})")
            if side == "SELL" and tp >= entry_ref:
                raise ValueError(f"SELL take_profit ({tp}) must be < entry_reference_price ({entry_ref})")

        # 2. Serialize complete canonical state from shadow
        state_dict = {
            "schema_version": self.SCHEMA_VERSION,
            "initial_balance": shadow.initial_balance,
            "balance": shadow.balance,
            "open_position": copy.deepcopy(shadow.open_position),
            "trade_history": [t.copy() for t in shadow.trade_history],
            "trade_counter": shadow.trade_counter,
            "equity_peak": shadow.equity_peak,
            "max_equity_drawdown": shadow.max_equity_drawdown,
            "trading_costs_enabled": shadow.trading_costs_enabled,
            "fee_rate": shadow.fee_rate,
            "spread_enabled": shadow.spread_enabled,
            "spread_bps": shadow.spread_bps,
            "slippage_enabled": shadow.slippage_enabled,
            "slippage_bps": shadow.slippage_bps,
        }

        # 3. Write and atomically replace state_file ON DISK FIRST
        if self.state_file:
            temp = self.state_file.with_suffix(self.state_file.suffix + ".tmp")
            try:
                payload = json.dumps(state_dict, indent=2, default=str, allow_nan=False)
                temp.write_text(payload, encoding="utf-8")
                temp.replace(self.state_file)
            except Exception as exc:
                if temp.exists():
                    try:
                        temp.unlink()
                    except Exception:
                        pass
                raise RuntimeError(f"Shadow commit failed during atomic disk replacement: {exc}") from exc

        # 4. ONLY AFTER disk replace succeeds, update in-memory live engine attributes
        try:
            self.initial_balance = shadow.initial_balance
            self.balance = shadow.balance
            self.open_position = copy.deepcopy(shadow.open_position)
            self.trade_history = [t.copy() for t in shadow.trade_history]
            self.trade_counter = shadow.trade_counter
            self.equity_peak = shadow.equity_peak
            self.max_equity_drawdown = shadow.max_equity_drawdown
            self.trading_costs_enabled = shadow.trading_costs_enabled
            self.fee_rate = shadow.fee_rate
            self.spread_enabled = shadow.spread_enabled
            self.spread_bps = shadow.spread_bps
            self.slippage_enabled = shadow.slippage_enabled
            self.slippage_bps = shadow.slippage_bps
            for tx in self._tx_stack:
                tx["committed"] = True
        except Exception as exc:
            if self.state_file and self.state_file.exists():
                try:
                    self._load_state()
                except Exception:
                    pass
            raise RuntimeError(f"Shadow commit memory synchronization failed after disk commit: {exc}") from exc

        return True

    def get_statistics(self) -> dict:
        trades = self.trade_history
        total = len(trades)
        pnls = []
        gross_pnls = []
        total_fees_sum = 0.0
        for t in trades:
            try:
                net_p = float(t.get("net_realized_pnl", t.get("realized_pnl", 0.0)) or 0.0)
                gross_p = float(t.get("gross_realized_pnl", t.get("realized_pnl", 0.0)) or 0.0)
                fees = float(t.get("total_fees", 0.0) or 0.0)
                pnls.append(net_p if math.isfinite(net_p) else 0.0)
                gross_pnls.append(gross_p if math.isfinite(gross_p) else 0.0)
                total_fees_sum += fees if math.isfinite(fees) else 0.0
            except (TypeError, ValueError, OverflowError):
                pnls.append(0.0)
                gross_pnls.append(0.0)
        wins = sum(1 for p in pnls if p > 0); losses = sum(1 for p in pnls if p < 0)
        breakevens = total - wins - losses
        win_rate = wins / total * 100.0 if total else 0.0
        gross_profit = sum(p for p in pnls if p > 0); gross_loss = abs(sum(p for p in pnls if p < 0))
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else (float("inf") if gross_profit > 0 else 0.0)
        expectancy = sum(pnls) / total if total else 0.0
        avg_win = gross_profit / wins if wins else 0.0; avg_loss = -gross_loss / losses if losses else 0.0
        peak = self.initial_balance if math.isfinite(self.initial_balance) else 10000.0
        curve = peak; max_dd = 0.0
        for trade in trades:
            try:
                if "balance_after" in trade:
                    val = float(trade["balance_after"])
                else:
                    val = curve + float(trade.get("net_realized_pnl", trade.get("realized_pnl", 0.0)) or 0.0)
                curve = val if math.isfinite(val) else curve
            except (TypeError, ValueError, OverflowError):
                pass
            peak = max(peak, curve)
            if peak > 0:
                dd = (peak - curve) / peak * 100.0
                if math.isfinite(dd):
                    max_dd = max(max_dd, dd)
        max_dd = max(max_dd, float(self.max_equity_drawdown) if math.isfinite(float(self.max_equity_drawdown)) else 0.0)
        account = self.get_account_snapshot()
        clean_gap_cnt = 0
        tainted_or_unknown_cnt = 0
        sampled_cnt = 0
        ohlc_cnt = 0
        legacy_cnt = 0

        for t in trades:
            cov_status = t.get("coverage_status")
            fidelity = t.get("coverage_fidelity")
            has_gap = bool(t.get("has_unverified_gap", False))

            is_tainted_or_unknown = (
                has_gap
                or cov_status in ("TAINTED_UNVERIFIED_GAP", "UNVERIFIED_GAP", "LEGACY_UNKNOWN")
                or fidelity == "LEGACY_UNKNOWN"
                or cov_status is None
                or cov_status not in ("POLL_SAMPLED", "OHLC_APPROXIMATE")
            )

            if is_tainted_or_unknown:
                tainted_or_unknown_cnt += 1
                if cov_status == "LEGACY_UNKNOWN" or fidelity == "LEGACY_UNKNOWN" or cov_status is None:
                    legacy_cnt += 1
            else:
                clean_gap_cnt += 1
                if cov_status == "POLL_SAMPLED" or fidelity == "DISCRETE_SAMPLED":
                    sampled_cnt += 1
                elif cov_status == "OHLC_APPROXIMATE" or fidelity == "BAR_EXTREMA_APPROXIMATE":
                    ohlc_cnt += 1

        return {
            "initial_balance": round(self.initial_balance, 8),
            "current_balance": round(self.balance, 8),
            "equity": round(account["equity"], 8),
            "realized_pnl": round(account["realized_pnl"], 8),
            "unrealized_pnl": round(account["unrealized_pnl"], 8),
            "total_gross_pnl": round(sum(gross_pnls), 8),
            "total_net_pnl": round(sum(pnls), 8),
            "total_fees": round(total_fees_sum, 8),
            "roi": round(account["roi"], 4),
            "realized_roi": round(account["realized_roi"], 4),
            "total_trades": total,
            "trades_without_recorded_exceptional_gap": clean_gap_cnt,
            "tainted_or_unknown_coverage_trades": tainted_or_unknown_cnt,
            "sampled_execution_trades": sampled_cnt,
            "ohlc_approximate_execution_trades": ohlc_cnt,
            "legacy_unknown_trades": legacy_cnt,
            "wins": wins,
            "losses": losses,
            "breakevens": breakevens,
            "win_rate": round(win_rate, 2),
            "profit_factor": profit_factor,
            "expectancy": round(expectancy, 8),
            "average_win": round(avg_win, 8),
            "average_loss": round(avg_loss, 8),
            "max_drawdown": round(max_dd, 4),
            "open_position": self.has_open_position(),
        }

    def reset(self) -> None:
        with self._atomic_transition():
            self.balance = float(self.initial_balance); self.open_position = None; self.trade_history = []; self.trade_counter = 0
            self.equity_peak = float(self.initial_balance); self.max_equity_drawdown = 0.0; self._save_state()
