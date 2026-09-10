from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

from config.settings import (
    BREAK_EVEN_ENABLED,
    BREAK_EVEN_OFFSET_R,
    BREAK_EVEN_TRIGGER_R,
    PARTIAL_CLOSE_FRACTION,
    PARTIAL_TP_ENABLED,
    PARTIAL_TP_R,
    TRAILING_DISTANCE_R,
    TRAILING_STOP_ENABLED,
    TRAILING_TRIGGER_R,
)


class PaperTradingEngine:
    """Persistent paper-trading account with active trade management.

    This class never places a real Binance order. It maintains one virtual
    position, credits realized P&L, tracks equity, and persists state atomically.
    Older state files from the previous project version are migrated on load.
    """

    BALANCE_TOLERANCE = 0.05

    def __init__(self, initial_balance: float = 10000.0, state_file=None):
        self.initial_balance = float(initial_balance)
        self.balance = float(initial_balance)
        self.open_position = None
        self.trade_history: list[dict] = []
        self.trade_counter = 0
        self.equity_peak = float(initial_balance)
        self.max_equity_drawdown = 0.0
        self.state_file = Path(state_file) if state_file else None

        if self.state_file:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self._load_state()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _state_dict(self) -> dict:
        return {
            "schema_version": 3,
            "initial_balance": self.initial_balance,
            "balance": self.balance,
            "open_position": self.open_position,
            "trade_history": self.trade_history,
            "trade_counter": self.trade_counter,
            "equity_peak": self.equity_peak,
            "max_equity_drawdown": self.max_equity_drawdown,
        }

    def _save_state(self) -> None:
        if not self.state_file:
            return
        temp = self.state_file.with_suffix(self.state_file.suffix + ".tmp")
        temp.write_text(json.dumps(self._state_dict(), indent=2), encoding="utf-8")
        temp.replace(self.state_file)

    def _migrate_position(self, position: dict | None) -> dict | None:
        if not position:
            return None
        p = dict(position)
        entry = float(p.get("entry_price", 0.0) or 0.0)
        stop = float(p.get("stop_loss", 0.0) or 0.0)
        tp = float(p.get("take_profit", 0.0) or 0.0)
        size = float(p.get("position_size", p.get("remaining_position_size", 0.0)) or 0.0)
        original_size = float(p.get("original_position_size", size) or size)
        remaining = float(p.get("remaining_position_size", size) or size)
        risk_distance = float(p.get("initial_risk_distance", abs(entry - stop)) or abs(entry - stop))
        current = float(p.get("current_price", entry) or entry)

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
        return p

    def _load_state(self) -> None:
        if not self.state_file or not self.state_file.exists():
            self._save_state()
            return
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            self.initial_balance = float(data.get("initial_balance", self.initial_balance))
            self.balance = float(data.get("balance", self.initial_balance))
            self.open_position = self._migrate_position(data.get("open_position"))
            self.trade_history = list(data.get("trade_history", []))
            self.trade_counter = int(data.get("trade_counter", len(self.trade_history)))
            current_equity = self.balance
            if self.open_position is not None:
                current_equity += float(self.open_position.get("unrealized_pnl", 0.0) or 0.0)
            self.equity_peak = float(data.get("equity_peak", max(self.initial_balance, self.balance, current_equity)))
            self.max_equity_drawdown = float(data.get("max_equity_drawdown", 0.0) or 0.0)
            self._rebuild_closed_trade_drawdown()
            self._update_equity_drawdown()
            self._save_state()  # persist any migration immediately
        except Exception as exc:
            raise RuntimeError(f"Unable to load paper state: {exc}") from exc

    @staticmethod
    def _pnl_for(signal, entry: float, exit_price: float, size: float) -> float:
        side = str(signal or "").upper()
        if side == "BUY":
            return float((exit_price - entry) * size)
        if side == "SELL":
            return float((entry - exit_price) * size)
        return 0.0

    def _rebuild_closed_trade_drawdown(self) -> None:
        """Recover drawdown information from legacy closed-trade history."""
        peak = float(self.initial_balance)
        curve = float(self.initial_balance)
        max_dd = float(self.max_equity_drawdown)
        for trade in self.trade_history:
            if "balance_after" in trade:
                curve = float(trade["balance_after"])
            else:
                curve += float(trade.get("realized_pnl", 0.0) or 0.0)
            peak = max(peak, curve)
            if peak > 0:
                max_dd = max(max_dd, (peak - curve) / peak * 100.0)
        self.equity_peak = max(float(self.equity_peak), peak)
        self.max_equity_drawdown = max_dd

    def _update_equity_drawdown(self, current_price=None) -> None:
        """Track live equity high-water mark and drawdown across open trades."""
        equity = float(self.get_equity(current_price))
        self.equity_peak = max(float(self.equity_peak), equity)
        if self.equity_peak > 0:
            drawdown = max(0.0, (self.equity_peak - equity) / self.equity_peak * 100.0)
            self.max_equity_drawdown = max(float(self.max_equity_drawdown), drawdown)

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
            return float(self.open_position.get("unrealized_pnl", 0.0) or 0.0)
        p = self.open_position
        return self._pnl_for(
            p["signal"], float(p["entry_price"]), float(current_price), float(p["remaining_position_size"])
        )

    def get_equity(self, current_price=None) -> float:
        return float(self.balance + self.get_unrealized_pnl(current_price))

    def get_account_snapshot(self, current_price=None) -> dict:
        unrealized = self.get_unrealized_pnl(current_price)
        equity = self.balance + unrealized
        realized = self.balance - self.initial_balance
        roi = ((equity - self.initial_balance) / self.initial_balance * 100.0) if self.initial_balance else 0.0
        realized_roi = ((self.balance - self.initial_balance) / self.initial_balance * 100.0) if self.initial_balance else 0.0
        return {
            "initial_balance": float(self.initial_balance),
            "balance": float(self.balance),
            "equity": float(equity),
            "realized_pnl": float(realized),
            "unrealized_pnl": float(unrealized),
            "roi": float(roi),
            "realized_roi": float(realized_roi),
        }

    def open_trade(
        self,
        signal,
        entry_price,
        stop_loss,
        take_profit,
        position_size,
        confidence=0.0,
        risk_reward=0.0,
        timeframe="1h",
        **management_overrides,
    ) -> dict:
        side = str(signal).upper().strip()
        if side not in ("BUY", "SELL"):
            return {"success": False, "reason": "Only BUY or SELL can open a trade.", "position": None}
        if self.has_open_position():
            return {"success": False, "reason": "A paper position is already open.", "position": self.get_open_position()}

        try:
            entry = float(entry_price)
            stop = float(stop_loss)
            tp = float(take_profit)
            size = float(position_size)
            confidence = float(confidence)
            rr = float(risk_reward)
        except (TypeError, ValueError):
            return {"success": False, "reason": "Invalid trade values.", "position": None}

        if min(entry, stop, tp, size) <= 0:
            return {"success": False, "reason": "Entry, SL, TP and position size must be greater than zero.", "position": None}
        if side == "BUY" and not (stop < entry < tp):
            return {"success": False, "reason": "Invalid BUY levels. Expected SL < Entry < TP.", "position": None}
        if side == "SELL" and not (tp < entry < stop):
            return {"success": False, "reason": "Invalid SELL levels. Expected TP < Entry < SL.", "position": None}

        requested_size = size
        if entry * size > self.balance:
            size = self.balance / entry
        notional = entry * size
        if notional > self.balance + self.BALANCE_TOLERANCE:
            return {
                "success": False,
                "reason": f"Insufficient paper balance. Required: {notional:.2f}, Available: {self.balance:.2f}",
                "position": None,
            }

        risk_distance = abs(entry - stop)
        if risk_distance <= 0:
            return {"success": False, "reason": "Initial risk distance must be greater than zero.", "position": None}

        partial_fraction = float(management_overrides.get("partial_close_fraction", PARTIAL_CLOSE_FRACTION))
        if not (0.0 < partial_fraction < 1.0):
            return {"success": False, "reason": "Partial close fraction must be between 0 and 1.", "position": None}

        self.trade_counter += 1
        position = {
            "trade_id": self.trade_counter,
            "signal": side,
            "timeframe": timeframe,
            "entry_price": entry,
            "stop_loss": stop,
            "take_profit": tp,
            "initial_stop_loss": stop,
            "initial_take_profit": tp,
            "initial_risk_distance": risk_distance,
            "original_position_size": size,
            "remaining_position_size": size,
            "position_size": size,
            "position_value": notional,
            "requested_position_size": requested_size,
            "confidence": confidence,
            "risk_reward": rr,
            "open_time": self._now(),
            "current_price": entry,
            "highest_price": entry,
            "lowest_price": entry,
            "unrealized_pnl": 0.0,
            "realized_pnl": 0.0,
            "partial_realized_pnl": 0.0,
            "partial_taken": False,
            "break_even_activated": False,
            "trailing_activated": False,
            "management_events": [],
            "entry_reason": str(management_overrides.get("entry_reason", "")),
            "partial_tp_enabled": bool(management_overrides.get("partial_tp_enabled", PARTIAL_TP_ENABLED)),
            "partial_tp_r": float(management_overrides.get("partial_tp_r", PARTIAL_TP_R)),
            "partial_close_fraction": partial_fraction,
            "break_even_enabled": bool(management_overrides.get("break_even_enabled", BREAK_EVEN_ENABLED)),
            "break_even_trigger_r": float(management_overrides.get("break_even_trigger_r", BREAK_EVEN_TRIGGER_R)),
            "break_even_offset_r": float(management_overrides.get("break_even_offset_r", BREAK_EVEN_OFFSET_R)),
            "trailing_stop_enabled": bool(management_overrides.get("trailing_stop_enabled", TRAILING_STOP_ENABLED)),
            "trailing_trigger_r": float(management_overrides.get("trailing_trigger_r", TRAILING_TRIGGER_R)),
            "trailing_distance_r": float(management_overrides.get("trailing_distance_r", TRAILING_DISTANCE_R)),
            "status": "OPEN",
        }
        self.open_position = position
        self._update_equity_drawdown(entry)
        self._save_state()
        adjusted = size < requested_size
        return {
            "success": True,
            "reason": "Paper trade opened successfully with balance-adjusted position size." if adjusted else "Paper trade opened successfully.",
            "position": position.copy(),
            "events": [{
                "type": "OPEN",
                "trade_id": self.trade_counter,
                "price": entry,
                "quantity": size,
                "pnl": 0.0,
                "reason": str(management_overrides.get("entry_reason", "Paper entry opened after strategy and safety confirmation.")),
            }],
        }

    def calculate_pnl(self, current_price) -> float:
        if not self.has_open_position():
            return 0.0
        p = self.open_position
        return self._pnl_for(p["signal"], float(p["entry_price"]), float(current_price), float(p["remaining_position_size"]))

    def _favorable_r(self, current_price: float) -> float:
        p = self.open_position
        risk = float(p["initial_risk_distance"])
        if risk <= 0:
            return 0.0
        entry = float(p["entry_price"])
        move = current_price - entry if p["signal"] == "BUY" else entry - current_price
        return move / risk

    def _append_management_event(self, event: dict) -> None:
        event = dict(event)
        event.setdefault("time", self._now())
        self.open_position.setdefault("management_events", []).append(event)

    def update_price(self, current_price) -> dict:
        if not self.has_open_position():
            return {"status": "NO_POSITION", "reason": "No open paper position.", "pnl": 0.0, "events": []}
        try:
            price = float(current_price)
        except (TypeError, ValueError):
            return {"status": "ERROR", "reason": "Invalid current price.", "pnl": 0.0, "events": []}
        if price <= 0:
            return {"status": "ERROR", "reason": "Current price must be greater than zero.", "pnl": 0.0, "events": []}

        p = self.open_position
        p["current_price"] = price
        p["highest_price"] = max(float(p.get("highest_price", price)), price)
        p["lowest_price"] = min(float(p.get("lowest_price", price)), price)
        p["unrealized_pnl"] = self.calculate_pnl(price)
        self._update_equity_drawdown(price)
        events: list[dict] = []

        # Stop is checked before profit-side management. This is conservative
        # when a polling gap moves through the stop level.
        stop = float(p["stop_loss"])
        if (p["signal"] == "BUY" and price <= stop) or (p["signal"] == "SELL" and price >= stop):
            return self.close_trade(price, reason="STOP_LOSS", events=events)

        progress_r = self._favorable_r(price)
        entry = float(p["entry_price"])
        risk = float(p["initial_risk_distance"])

        # 1) Partial take profit.
        if bool(p.get("partial_tp_enabled")) and not bool(p.get("partial_taken")) and progress_r >= float(p.get("partial_tp_r", 1.0)):
            target_r = float(p.get("partial_tp_r", 1.0))
            partial_price = entry + risk * target_r if p["signal"] == "BUY" else entry - risk * target_r
            qty = min(
                float(p["remaining_position_size"]),
                float(p["original_position_size"]) * float(p.get("partial_close_fraction", 0.5)),
            )
            if qty > 0:
                leg_pnl = self._pnl_for(p["signal"], entry, partial_price, qty)
                self.balance += leg_pnl
                p["realized_pnl"] = float(p.get("realized_pnl", 0.0)) + leg_pnl
                p["partial_realized_pnl"] = float(p.get("partial_realized_pnl", 0.0)) + leg_pnl
                p["remaining_position_size"] = max(0.0, float(p["remaining_position_size"]) - qty)
                p["position_size"] = p["remaining_position_size"]
                p["partial_taken"] = True
                event = {
                    "type": "PARTIAL_TP", "trade_id": p["trade_id"], "price": partial_price,
                    "quantity": qty, "pnl": leg_pnl, "balance": self.balance,
                    "reason": f"Reached {target_r:.2f}R partial-profit trigger.",
                }
                self._append_management_event(event)
                events.append(event)

        # 2) Break-even stop.
        if bool(p.get("break_even_enabled")) and not bool(p.get("break_even_activated")) and progress_r >= float(p.get("break_even_trigger_r", 1.0)):
            offset = risk * float(p.get("break_even_offset_r", 0.0))
            new_stop = entry + offset if p["signal"] == "BUY" else entry - offset
            old_stop = float(p["stop_loss"])
            improved = new_stop > old_stop if p["signal"] == "BUY" else new_stop < old_stop
            if improved:
                p["stop_loss"] = new_stop
            p["break_even_activated"] = True
            event = {
                "type": "BREAK_EVEN", "trade_id": p["trade_id"], "price": float(p["stop_loss"]),
                "quantity": float(p["remaining_position_size"]), "pnl": 0.0,
                "reason": f"Reached {float(p.get('break_even_trigger_r', 1.0)):.2f}R; stop moved to break-even/profit offset.",
            }
            self._append_management_event(event)
            events.append(event)

        # 3) Trailing stop based on best price reached since entry.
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
                event = {
                    "type": "TRAILING_STOP", "trade_id": p["trade_id"], "price": candidate,
                    "quantity": float(p["remaining_position_size"]), "pnl": 0.0,
                    "reason": "Trailing stop advanced in the profit-protecting direction.",
                }
                self._append_management_event(event)
                events.append(event)

        # Final take-profit is checked after the partial/BE actions so a jump
        # through both levels correctly records both exits.
        tp = float(p["take_profit"])
        if (p["signal"] == "BUY" and price >= tp) or (p["signal"] == "SELL" and price <= tp):
            return self.close_trade(tp, reason="TAKE_PROFIT", events=events)

        p["unrealized_pnl"] = self.calculate_pnl(price)
        self._update_equity_drawdown(price)
        self._save_state()
        return {
            "status": "OPEN",
            "reason": events[-1]["type"] if events else "Position still open.",
            "current_price": price,
            "pnl": round(float(p["unrealized_pnl"]), 8),
            "position": p.copy(),
            "events": events,
        }

    def close_trade(self, exit_price, reason="MANUAL", events=None) -> dict:
        if not self.has_open_position():
            return {"status": "NO_POSITION", "reason": "No open paper position.", "pnl": 0.0, "events": []}
        price = float(exit_price)
        p = self.open_position
        entry = float(p["entry_price"])
        remaining = float(p.get("remaining_position_size", p.get("position_size", 0.0)))
        final_leg_pnl = self._pnl_for(p["signal"], entry, price, remaining)
        self.balance += final_leg_pnl
        total_pnl = float(p.get("realized_pnl", 0.0)) + final_leg_pnl

        closed = p.copy()
        closed.update({
            "exit_price": price,
            "final_leg_pnl": final_leg_pnl,
            "realized_pnl": total_pnl,
            "remaining_position_size": 0.0,
            "position_size": float(p.get("original_position_size", remaining)),
            "unrealized_pnl": 0.0,
            "close_time": self._now(),
            "close_reason": reason,
            "status": "CLOSED",
            "balance_after": float(self.balance),
        })
        close_event = {"type": "CLOSE", "trade_id": p["trade_id"], "price": price, "quantity": remaining, "pnl": final_leg_pnl, "total_trade_pnl": total_pnl, "reason": reason, "balance": self.balance}
        closed.setdefault("management_events", []).append({**close_event, "time": self._now()})

        all_events = list(events or []) + [close_event]
        self.trade_history.append(closed)
        self.open_position = None
        self._update_equity_drawdown()
        self._save_state()
        return {
            "status": "CLOSED",
            "reason": reason,
            "trade": closed.copy(),
            "pnl": round(total_pnl, 8),
            "final_leg_pnl": round(final_leg_pnl, 8),
            "balance": round(float(self.balance), 8),
            "events": all_events,
        }

    def get_trade_history(self) -> list[dict]:
        return [trade.copy() for trade in self.trade_history]

    def get_recent_trades(self, limit: int = 5) -> list[dict]:
        return [trade.copy() for trade in self.trade_history[-max(0, int(limit)):]]

    def get_statistics(self) -> dict:
        trades = self.trade_history
        total = len(trades)
        pnls = [float(t.get("realized_pnl", 0.0) or 0.0) for t in trades]
        wins = sum(1 for p in pnls if p > 0)
        losses = sum(1 for p in pnls if p < 0)
        breakevens = total - wins - losses
        win_rate = wins / total * 100.0 if total else 0.0
        gross_profit = sum(p for p in pnls if p > 0)
        gross_loss = abs(sum(p for p in pnls if p < 0))
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else (float("inf") if gross_profit > 0 else 0.0)
        expectancy = sum(pnls) / total if total else 0.0
        avg_win = gross_profit / wins if wins else 0.0
        avg_loss = -gross_loss / losses if losses else 0.0

        peak = self.initial_balance
        curve = self.initial_balance
        max_dd = 0.0
        for trade in trades:
            if "balance_after" in trade:
                curve = float(trade["balance_after"])
            else:
                curve += float(trade.get("realized_pnl", 0.0) or 0.0)
            peak = max(peak, curve)
            if peak > 0:
                max_dd = max(max_dd, (peak - curve) / peak * 100.0)

        max_dd = max(max_dd, float(self.max_equity_drawdown))
        account = self.get_account_snapshot()
        return {
            "initial_balance": round(self.initial_balance, 8),
            "current_balance": round(self.balance, 8),
            "equity": round(account["equity"], 8),
            "realized_pnl": round(account["realized_pnl"], 8),
            "unrealized_pnl": round(account["unrealized_pnl"], 8),
            "roi": round(account["roi"], 4),
            "realized_roi": round(account["realized_roi"], 4),
            "total_trades": total,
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
        self.balance = float(self.initial_balance)
        self.open_position = None
        self.trade_history = []
        self.trade_counter = 0
        self.equity_peak = float(self.initial_balance)
        self.max_equity_drawdown = 0.0
        self._save_state()
