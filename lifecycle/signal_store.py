from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from config.settings import SIGNAL_STATE_FILE


class SignalLifecycleStore:
    """Atomic persistent registry for immutable signal identity/timestamps."""

    def __init__(self, path: str | Path = SIGNAL_STATE_FILE, read_only: bool = False):
        self.path = Path(path)
        self.read_only = bool(read_only)
        if not self.read_only:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.state = self._load()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _default(self) -> dict:
        return {"schema_version": 1, "counter": 0, "active_signal": None, "history": [], "consumed_fingerprints": []}

    def _load(self) -> dict:
        if not self.path.exists():
            state = self._default()
            if not self.read_only:
                self._save(state)
            return state
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            base = self._default(); base.update(data if isinstance(data, dict) else {})
            base["history"] = list(base.get("history") or [])
            base["consumed_fingerprints"] = list(base.get("consumed_fingerprints") or [])[-500:]
            return base
        except Exception:
            state = self._default()
            if not self.read_only:
                self._save(state)
            return state

    def _save(self, state: dict | None = None) -> None:
        if self.read_only:
            if state is not None:
                self.state = state
            return
        if state is not None:
            self.state = state
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        temp.write_text(json.dumps(self.state, indent=2, default=str), encoding="utf-8")
        temp.replace(self.path)

    @staticmethod
    def fingerprint(symbol: str, side: str, primary_candle_time, strategy_version: str = "v1") -> str:
        raw = f"{symbol.upper()}|{side.upper()}|{primary_candle_time}|{strategy_version}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]

    def active(self) -> dict | None:
        sig = self.state.get("active_signal")
        return None if not sig else dict(sig)

    def is_consumed(self, fingerprint: str) -> bool:
        return fingerprint in set(self.state.get("consumed_fingerprints") or [])

    def ensure_detected(self, *, symbol: str, side: str, primary_candle_time, confidence: float, reason: str, strategy_version: str = "v1", market_score=None, advanced=None, fundamental=None) -> dict:
        fp = self.fingerprint(symbol, side, primary_candle_time, strategy_version)
        active = self.active()
        if active and active.get("fingerprint") == fp:
            return active
        if active and active.get("status") not in {"CLOSED", "CANCELLED", "INVALIDATED"}:
            return active
        if self.is_consumed(fp):
            return {"blocked": True, "reason": "SIGNAL_ALREADY_TRADED", "fingerprint": fp}

        self.state["counter"] = int(self.state.get("counter", 0) or 0) + 1
        now = self._now()
        signal = {
            "signal_id": f"SIG-{self.state['counter']:06d}",
            "symbol": symbol.upper(), "side": side.upper(), "generated_at": now,
            "primary_candle_time": str(primary_candle_time), "fingerprint": fp,
            "strategy_version": strategy_version, "original_confidence": float(confidence),
            "original_reason": str(reason), "original_market_score": market_score,
            "advanced_snapshot": advanced, "fundamental_snapshot": fundamental,
            "status": "DETECTED", "trade_id": None, "closed_at": None, "close_reason": None,
        }
        self.state["active_signal"] = signal
        self._save()
        return dict(signal)

    def update_status(self, status: str, **fields) -> dict | None:
        active = self.state.get("active_signal")
        if not active:
            return None
        active["status"] = str(status).upper()
        active.update(fields)
        self._save()
        return dict(active)

    def link_trade(self, trade_id: int) -> dict | None:
        return self.update_status("IN_TRADE", trade_id=int(trade_id), entry_linked_at=self._now())

    def close_active(self, reason: str, *, status: str = "CLOSED", trade_id=None, closed_at=None) -> dict | None:
        active = self.state.get("active_signal")
        if not active:
            return None
        active = dict(active)
        active["status"] = status.upper()
        active["closed_at"] = str(closed_at or self._now())
        active["close_reason"] = str(reason)
        if trade_id is not None:
            active["trade_id"] = int(trade_id)
        self.state.setdefault("history", []).append(active)
        fp = active.get("fingerprint")
        if fp and active.get("trade_id") is not None:
            consumed = list(self.state.get("consumed_fingerprints") or [])
            if fp not in consumed:
                consumed.append(fp)
            self.state["consumed_fingerprints"] = consumed[-500:]
        self.state["active_signal"] = None
        self._save()
        return active

    def restore_from_position(self, position: dict) -> dict:
        """Recover lifecycle identity for legacy paper positions."""
        active = self.active()
        if active and active.get("trade_id") == position.get("trade_id"):
            return active
        self.state["counter"] = max(int(self.state.get("counter", 0) or 0), 1)
        signal_id = position.get("signal_id") or f"SIG-LEGACY-{int(position.get('trade_id', 0) or 0):06d}"
        fp = position.get("signal_fingerprint") or self.fingerprint(
            "BTCUSDT", position.get("signal", "HOLD"), position.get("open_time", "legacy"), "legacy"
        )
        signal = {
            "signal_id": signal_id, "symbol": position.get("symbol", "BTCUSDT"), "side": position.get("signal"),
            "generated_at": position.get("signal_generated_at") or position.get("open_time") or self._now(),
            "primary_candle_time": position.get("signal_primary_candle_time") or position.get("open_time"),
            "fingerprint": fp, "strategy_version": "legacy", "original_confidence": position.get("confidence", 0.0),
            "original_reason": position.get("signal_reason") or position.get("entry_reason", "Legacy migrated signal"),
            "status": "IN_TRADE", "trade_id": position.get("trade_id"), "closed_at": None, "close_reason": None,
        }
        self.state["active_signal"] = signal
        self._save()
        return dict(signal)

    def history(self, limit: int = 20) -> list[dict]:
        return [dict(x) for x in self.state.get("history", [])[-max(0, int(limit)):]]
