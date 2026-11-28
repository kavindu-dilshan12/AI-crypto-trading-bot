from __future__ import annotations

import json
from pathlib import Path


class RuntimeState:
    """Small atomic JSON store for pending-entry/stability state."""

    def __init__(self, path: str | Path, read_only: bool = False):
        self.path = Path(path)
        self.read_only = bool(read_only)
        if not self.read_only:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            # Corrupt runtime state must never prevent paper-position recovery.
            return {}

    def save(self, **values) -> None:
        if self.read_only:
            return
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        temp.write_text(json.dumps(values, indent=2, default=str), encoding="utf-8")
        temp.replace(self.path)

    def clear(self) -> None:
        self.save(pending=None, stable_signal=None, stable_count=0)
