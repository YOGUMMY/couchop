"""Watch OpenCode's SQLite database and log for free-limit errors.

The database is opened read-only. The log is tailed from its current end.
Probe chats created by CouchHop (and old openhop probe chats) are ignored.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from typing import Any

from .opencode import model_to_string
from .util import now_ms

_SESSION_LOG_RE = re.compile(r"sessionID=(ses_[A-Za-z0-9]+)")
_SESSION_JSON_RE = re.compile(r'"sessionID"\s*:\s*"(ses_[A-Za-z0-9]+)"')
_FREE_LIMIT_MARKERS = ("free usage limit", "freeusagelimit", "provider.free-limit", "free-limit")


class OpenCodeWatcher:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.paths = app.paths
        self.events = app.events
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_seq = 0
        self._log_offset = 0
        self._last_error_emit = 0.0
        self._last_error_msg = ""

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="couchhop-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)

    # ------------------------------------------------------------------ loop
    def _run(self) -> None:
        try:
            self._initialize()
        except Exception as exc:
            self._warn(f"Watcher initialization failed: {exc}")
        while not self._stop.is_set():
            try:
                self._poll_db()
                self._poll_log()
            except Exception as exc:
                self._warn(f"Watcher error: {exc}")
            self._stop.wait(2.0)

    def _warn(self, msg: str) -> None:
        now = time.time()
        if msg != self._last_error_msg or now - self._last_error_emit > 15.0:
            self._last_error_msg = msg
            self._last_error_emit = now
            self.events.emit("warn", "watcher", msg)

    def _connect(self) -> sqlite3.Connection | None:
        db = self.paths.opencode_db()
        if not db.is_file():
            return None
        try:
            con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=3.0)
            con.row_factory = sqlite3.Row
            return con
        except Exception:
            return None

    # ------------------------------------------------------------------ initialization
    def _initialize(self) -> None:
        con = self._connect()
        if con is not None:
            try:
                row = con.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM session_message").fetchone()
                max_seq = int(row["m"] or 0) if row else 0
                since = now_ms() - 2 * 60 * 60 * 1000
                rows = con.execute(
                    "SELECT session_id, seq, time_created, data FROM session_message "
                    "WHERE type = 'assistant' AND time_created >= ? ORDER BY seq ASC LIMIT 2000",
                    (since,),
                ).fetchall()
                for r in rows:
                    self._handle_assistant_row(r, live=False, source="db-scan")
                self._last_seq = max_seq
            except Exception as exc:
                self._warn(f"Initial database scan failed: {exc}")
            finally:
                con.close()

        log = self.paths.opencode_log()
        try:
            self._log_offset = log.stat().st_size if log.is_file() else 0
        except OSError:
            self._log_offset = 0

    # ------------------------------------------------------------------ DB polling
    def _poll_db(self) -> None:
        con = self._connect()
        if con is None:
            return
        try:
            rows = con.execute(
                "SELECT session_id, seq, type, time_created, data FROM session_message "
                "WHERE seq > ? ORDER BY seq ASC LIMIT 250",
                (self._last_seq,),
            ).fetchall()
            for r in rows:
                try:
                    self._last_seq = max(self._last_seq, int(r["seq"] or 0))
                except (TypeError, ValueError):
                    pass
                if r["type"] == "assistant":
                    self._handle_assistant_row(r, live=True, source="db")
        finally:
            con.close()

    def _handle_assistant_row(self, row: sqlite3.Row, *, live: bool, source: str) -> None:
        try:
            data = json.loads(row["data"] or "{}")
        except Exception:
            return
        err = data.get("error") or {}
        if not err:
            return
        err_type = str(err.get("type") or "")
        blob = json.dumps(err, ensure_ascii=False)
        if err_type != "provider.free-limit" and "free-limit" not in err_type and "FreeUsageLimit" not in blob:
            return
        retry_ms = 0
        try:
            retry_ms = int(float(err.get("retryAfterMs") or err.get("retry_after_ms") or 0))
        except (TypeError, ValueError):
            retry_ms = 0
        model = model_to_string(data.get("model"))
        sid = str(row["session_id"] or "")
        try:
            created_ms = int(row["time_created"] or 0)
        except (TypeError, ValueError):
            created_ms = 0
        if sid:
            self.app.on_free_limit(
                sid,
                retry_ms,
                source=source,
                live=live,
                model=model,
                created_ms=created_ms,
            )

    # ------------------------------------------------------------------ log polling
    def _poll_log(self) -> None:
        log = self.paths.opencode_log()
        if not log.is_file():
            return
        try:
            size = log.stat().st_size
        except OSError:
            return
        if size < self._log_offset:
            self._log_offset = 0
        if size == self._log_offset:
            return
        try:
            with open(log, "rb") as fh:
                fh.seek(self._log_offset)
                chunk = fh.read(min(262144, size - self._log_offset))
            self._log_offset += len(chunk)
        except OSError:
            return
        text = chunk.decode("utf-8", errors="replace")
        for line in text.splitlines():
            low = line.lower()
            if not any(marker in low for marker in _FREE_LIMIT_MARKERS):
                continue
            m = _SESSION_LOG_RE.search(line) or _SESSION_JSON_RE.search(line)
            if not m:
                continue
            sid = m.group(1)
            self.app.on_free_limit(sid, None, source="log", live=True, model="", created_ms=0)
