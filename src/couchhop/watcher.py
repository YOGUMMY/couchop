"""Watch OpenCode's SQLite database and log for free-limit and connection errors.

The database is opened read-only. The log is tailed from its current end.
Probe chats created by CouchHop (and old openhop probe chats) are ignored.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .opencode import model_to_string
from .util import now_ms

_SESSION_LOG_RE = re.compile(r"sessionID=(ses_[A-Za-z0-9]+)")
_SESSION_JSON_RE = re.compile(r'"sessionID"\s*:\s*"(ses_[A-Za-z0-9]+)"')
_FREE_LIMIT_MARKERS = ("free usage limit", "freeusagelimit", "provider.free-limit", "free-limit")
_REFUSED_MARKERS = ("econnrefused", "err_connection_refused", "winerror 10061")
_LOG_TIMESTAMP_RE = re.compile(r"timestamp=(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)")
_REFUSED_LOOKBACK_SECONDS = 30 * 60.0
_REFUSED_TAIL_BYTES = 512 * 1024


class OpenCodeWatcher:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.paths = app.paths
        self.events = app.events
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_rowid = 0
        self._log_offset = 0
        self._log_partial = b""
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
    def _db_max_rowid(self, con: sqlite3.Connection) -> int:
        row = con.execute("SELECT COALESCE(MAX(rowid), 0) AS m FROM session_message").fetchone()
        return int(row["m"] or 0) if row else 0

    def _scan_recent_errors(self, con: sqlite3.Connection, *, live: bool, source: str) -> None:
        """Forward recent free-limit rows only, newest first.

        ``session_message.seq`` is per-session, so recent chats can have tiny
        sequence numbers even while an old long chat owns the global maximum.
        Filtering in SQL keeps this scan fast on multi-GB databases.
        """
        since = now_ms() - 2 * 60 * 60 * 1000
        rows = con.execute(
            "SELECT rowid AS rid, session_id, seq, time_created, data FROM session_message "
            "WHERE type = 'assistant' AND time_created >= ? "
            "AND (data LIKE '%free-limit%' OR data LIKE '%FreeUsageLimit%' OR data LIKE '%free usage limit%') "
            "ORDER BY time_created DESC, rowid DESC LIMIT 500",
            (since,),
        ).fetchall()
        for r in rows:
            self._handle_assistant_row(r, live=live, source=source)

    def _initialize(self) -> None:
        con = self._connect()
        if con is not None:
            try:
                max_rowid = self._db_max_rowid(con)
                self._scan_recent_errors(con, live=False, source="db-scan")
                self._last_rowid = max_rowid
            except Exception as exc:
                self._warn(f"Initial database scan failed: {exc}")
            finally:
                con.close()

        log = self.paths.opencode_log()
        self._log_partial = b""
        try:
            self._log_offset = log.stat().st_size if log.is_file() else 0
        except OSError:
            self._log_offset = 0
        self._scan_recent_refused(log)

    @staticmethod
    def _parse_log_timestamp(raw: str) -> float:
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
        except (TypeError, ValueError):
            return 0.0

    def _scan_recent_refused(self, log: Path) -> None:
        """Repair connections after recent ECONNREFUSED errors from a prior run."""
        if not log.is_file():
            return
        try:
            with open(log, "rb") as fh:
                fh.seek(0, 2)
                size = fh.tell()
                fh.seek(max(0, size - _REFUSED_TAIL_BYTES))
                data = fh.read()
        except OSError:
            return
        low = data.lower()
        if not any(marker.encode("ascii") in low for marker in _REFUSED_MARKERS):
            return
        cutoff = time.time() - _REFUSED_LOOKBACK_SECONDS
        newest = 0.0
        for raw_line in data.split(b"\n"):
            line = raw_line.decode("utf-8", errors="replace")
            line_low = line.lower()
            if not any(marker in line_low for marker in _REFUSED_MARKERS):
                continue
            m = _LOG_TIMESTAMP_RE.search(line)
            if not m:
                continue
            ts = self._parse_log_timestamp(m.group(1))
            if ts >= cutoff and ts > newest:
                newest = ts
        if newest:
            self._report_refused(source="log-scan")

    def _report_refused(self, *, source: str) -> None:
        fn = getattr(self.app, "on_connection_refused", None)
        if callable(fn):
            try:
                fn(source=source)
            except Exception as exc:
                self._warn(f"Could not schedule connection auto-repair: {exc}")

    # ------------------------------------------------------------------ DB polling
    def _poll_db(self) -> None:
        con = self._connect()
        if con is None:
            return
        try:
            max_rowid = self._db_max_rowid(con)
            if max_rowid < self._last_rowid:
                # The database was recreated or its rowids moved backwards.
                self._scan_recent_errors(con, live=False, source="db-scan")
                self._last_rowid = max_rowid
                return
            rows = con.execute(
                "SELECT rowid AS rid, session_id, seq, type, time_created, data FROM session_message "
                "WHERE rowid > ? ORDER BY rowid ASC LIMIT 250",
                (self._last_rowid,),
            ).fetchall()
            for r in rows:
                try:
                    rid = int(r["rid"] or 0)
                except (TypeError, ValueError, IndexError):
                    rid = 0
                if rid > self._last_rowid:
                    self._last_rowid = rid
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
            self._log_partial = b""
        if size == self._log_offset:
            return
        try:
            with open(log, "rb") as fh:
                fh.seek(self._log_offset)
                chunk = fh.read(min(262144, size - self._log_offset))
            self._log_offset += len(chunk)
        except OSError:
            return
        if not chunk:
            return
        data = self._log_partial + chunk
        parts = data.split(b"\n")
        # Keep the trailing partial line until its newline is written.
        self._log_partial = parts.pop()
        if len(self._log_partial) > 1048576:
            self._log_partial = self._log_partial[-262144:]
        for raw in parts:
            line = raw.rstrip(b"\r").decode("utf-8", errors="replace")
            low = line.lower()
            if any(marker in low for marker in _REFUSED_MARKERS):
                self._report_refused(source="log")
            if not any(marker in low for marker in _FREE_LIMIT_MARKERS):
                continue
            m = _SESSION_LOG_RE.search(line) or _SESSION_JSON_RE.search(line)
            if not m:
                continue
            sid = m.group(1)
            self.app.on_free_limit(sid, None, source="log", live=True, model="", created_ms=0)
