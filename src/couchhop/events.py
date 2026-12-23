"""Thread-safe in-memory event feed plus a rotating CouchHop log file."""
from __future__ import annotations

import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from .util import format_datetime, redact_text


class EventBus:
    def __init__(self, log_file: Path, max_items: int = 600, max_bytes: int = 2 * 1024 * 1024) -> None:
        self.log_file = Path(log_file)
        self.max_items = max_items
        self.max_bytes = max_bytes
        self._lock = threading.RLock()
        self._events: deque[dict[str, Any]] = deque(maxlen=max_items)
        self._next_id = 1
        self._last_emit = 0.0
        self.log_file.parent.mkdir(parents=True, exist_ok=True)

    def _rotate_if_needed(self) -> None:
        try:
            if self.log_file.exists() and self.log_file.stat().st_size > self.max_bytes:
                old = self.log_file.with_suffix(self.log_file.suffix + ".1")
                try:
                    if old.exists():
                        old.unlink()
                except OSError:
                    pass
                os.replace(self.log_file, old)
        except OSError:
            pass

    def emit(self, level: str, kind: str, message: str, **data: Any) -> dict[str, Any]:
        level = (level or "info").lower()
        if level not in ("info", "ok", "warn", "error", "debug"):
            level = "info"
        msg = redact_text(str(message))
        ts = time.time()
        with self._lock:
            event = {
                "id": self._next_id,
                "ts": ts,
                "level": level,
                "kind": str(kind or "app"),
                "message": msg,
            }
            if data:
                event["data"] = {k: redact_text(v) if isinstance(v, str) else v for k, v in data.items()}
            self._next_id += 1
            self._events.append(event)
            self._last_emit = ts
            try:
                self._rotate_if_needed()
                line = f"{format_datetime(ts)} [{level.upper():5s}] [{event['kind']}] {msg}\n"
                with open(self.log_file, "a", encoding="utf-8", newline="\n") as fh:
                    fh.write(line)
            except OSError:
                pass
            return event

    def recent(self, limit: int = 120, after: int = 0) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._events)
        if after:
            items = [e for e in items if e["id"] > after]
        if limit and len(items) > limit:
            items = items[-limit:]
        return items

    def tail(self, lines: int = 200) -> list[str]:
        lines = max(1, min(int(lines), 2000))
        try:
            with open(self.log_file, "r", encoding="utf-8", errors="replace") as fh:
                content = fh.readlines()
            return [ln.rstrip("\n") for ln in content[-lines:]]
        except OSError:
            return []
