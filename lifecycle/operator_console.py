"""Supervised pilot's local terminal command reader (paper-only).

The daemon reader never touches financial state; the main monitor thread owns
all trading and journaling actions. No network endpoint or trigger file exists.
"""
from __future__ import annotations

import os
from queue import Empty, Queue
import sys
import threading


class PilotOperatorConsole:
    def __init__(self, input_stream=None, *, enabled: bool | None = None):
        self._stream = input_stream if input_stream is not None else sys.stdin
        if enabled is not None:
            self.enabled = bool(enabled)
        else:
            env_val = os.getenv("BOT_OPERATOR_CONSOLE", "").strip().lower()
            if env_val in {"1", "true", "yes", "on"}:
                self.enabled = True
            elif env_val in {"0", "false", "no", "off"}:
                self.enabled = False
            else:
                self.enabled = bool(self._stream.isatty())
        self._commands: Queue[str] = Queue(maxsize=8)
        if self.enabled:
            thread = threading.Thread(target=self._reader, name="pilot-operator-console", daemon=True)
            thread.start()

    def _reader(self) -> None:
        while True:
            try:
                line = self._stream.readline()
            except (OSError, ValueError):
                return
            if not line:
                return
            if len(line) > 120:
                continue
            try:
                self._commands.put_nowait(line.strip())
            except Exception:
                # A full queue must not block the monitoring thread.
                continue

    def poll(self) -> str | None:
        try:
            return self._commands.get_nowait()
        except Empty:
            return None
