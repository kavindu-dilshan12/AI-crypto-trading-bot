from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import time

from config.settings import VALIDATION_RUNTIME_FILE


class RuntimeTracker:
    """Persist approximate active bot runtime across restarts.

    Heartbeat gaps are capped so time while the bot is stopped is not counted
    as active validation time.
    """

    def __init__(self, path=VALIDATION_RUNTIME_FILE, max_heartbeat_credit_seconds: float = 120.0, read_only: bool = False):
        self.path = Path(path)
        self.read_only = bool(read_only)
        if not self.read_only:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_credit = float(max_heartbeat_credit_seconds)

    def _load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def heartbeat(self, now_epoch: float | None = None) -> dict:
        now = float(time.time() if now_epoch is None else now_epoch)
        data = self._load()
        first = float(data.get("first_seen_epoch", now) or now)
        last = data.get("last_seen_epoch")
        accumulated = float(data.get("active_seconds", 0.0) or 0.0)
        sessions = int(data.get("session_count", 0) or 0)

        if last is None:
            sessions += 1
        else:
            gap = max(0.0, now - float(last))
            if gap > self.max_credit:
                # A long gap means the bot was stopped/offline. Start a new
                # session and do not credit the offline interval as validation
                # runtime. Normal heartbeats are credited exactly.
                sessions += 1
            else:
                accumulated += gap

        payload = {
            "first_seen_epoch": first,
            "first_seen": datetime.fromtimestamp(first, tz=timezone.utc).isoformat(),
            "last_seen_epoch": now,
            "last_seen": datetime.fromtimestamp(now, tz=timezone.utc).isoformat(),
            "active_seconds": accumulated,
            "active_hours": accumulated / 3600.0,
            "session_count": sessions,
        }
        if self.read_only:
            return payload
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        temp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temp.replace(self.path)
        return payload

    def snapshot(self) -> dict:
        data = self._load()
        active = float(data.get("active_seconds", 0.0) or 0.0)
        data["active_seconds"] = active
        data["active_hours"] = active / 3600.0
        return data
