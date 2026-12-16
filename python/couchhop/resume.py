"""Send 'continue' to chats that hit the limit, and clear OpenCode Desktop's client-side locks."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

from . import config, util

VERIFY_SECONDS = 45.0
CONTINUE_MAX_AGE = 30 * 60
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _log(message: str) -> None:
    util.append_log(config.LOG_FILE, f"resume: {message}")


def find_opencode_cli() -> str | None:
    """Locate the real OpenCode CLI binary (not the Electron GUI and not a wrapper shim)."""
    env = os.environ.get("COUCHHOP_OPENCODE_CLI", "").strip()
    if env and Path(env).is_file():
        return env
    for candidate in config.OPENCODE_CLI_CANDIDATES:
        if candidate.is_file():
            return str(candidate)
    try:
        import psutil

        for proc in psutil.process_iter(["name", "exe"]):
            try:
                info = proc.info
                name = (info.get("name") or "").lower()
                exe = info.get("exe") or ""
                if not exe or not Path(exe).is_file():
                    continue
                if name not in ("opencode-cli.exe", "opencode.exe", "opencode-cli", "opencode"):
                    continue
                low = exe.lower().replace("/", "\\")
                if "\\ai.opencode.desktop\\" in low and "\\resources\\" not in low:
                    continue  # the Desktop window, not the CLI
                return exe
            except Exception:
                continue
    except Exception:
        pass
    for name in ("opencode.exe", "opencode"):
        found = shutil.which(name)
        if found and Path(found).suffix.lower() not in (".cmd", ".bat"):
            return found
    return None


# --- client-side locks / database helpers ------------------------------------------

def _drafts_paths() -> list[Path]:
    return [
        config.ROAMING_APP_DATA / "ai.opencode.desktop" / "drafts.sqlite",
        Path.home() / ".config" / "ai.opencode.desktop" / "drafts.sqlite",
        config.OPENCODE_DIR / "drafts.sqlite",
    ]


def clear_client_locks() -> int:
    """Delete free-limit / upsell rows from drafts.sqlite. Chats and history are never touched."""
    deleted = 0
    for path in _drafts_paths():
        if not path.is_file():
            continue
        try:
            con = sqlite3.connect(str(path), timeout=3.0)
            try:
                cur = con.execute(
                    "DELETE FROM state WHERE key IN ('free-limit', 'go-upsell') "
                    "OR key LIKE '%free%limit%' OR key LIKE '%quota%exceeded%' OR key LIKE '%upsell%'"
                )
                deleted += max(0, cur.rowcount)
                con.commit()
            finally:
                con.close()
        except sqlite3.Error:
            continue
    return deleted


def opencode_db_path() -> Path:
    """OpenCode's chat database: the most recently written opencode*.db in its data folder."""
    default = config.OPENCODE_DIR / "opencode.db"
    best, best_mtime = default, -1.0
    try:
        for db in config.OPENCODE_DIR.glob("opencode*.db"):
            if not db.is_file():
                continue
            mtime = db.stat().st_mtime
            wal = db.with_name(db.name + "-wal")
            if wal.is_file():
                mtime = max(mtime, wal.stat().st_mtime)
            if mtime > best_mtime:
                best, best_mtime = db, mtime
    except OSError:
        pass
    return best


def _ro_connect() -> sqlite3.Connection | None:
    db = opencode_db_path()
    if not db.is_file():
        return None
    try:
        return sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=3.0)
    except sqlite3.Error:
        return None


def session_directory(session_id: str) -> str:
    con = _ro_connect()
    if con is None:
        return ""
    try:
        row = con.execute("SELECT directory FROM session_v2 WHERE id = ?", (session_id,)).fetchone()
        return str(row[0] or "") if row else ""
    except sqlite3.Error:
        return ""
    finally:
        con.close()


def latest_session() -> str:
    con = _ro_connect()
    if con is None:
        return ""
    try:
        row = con.execute(
            "SELECT id FROM session_v2 WHERE time_archived IS NULL ORDER BY time_updated DESC LIMIT 1"
        ).fetchone()
        return str(row[0]) if row and row[0] else ""
    except sqlite3.Error:
        return ""
    finally:
        con.close()


def continue_arrived(session_id: str, since_ms: float) -> bool | None:
    """True when the chat has a new user message after since_ms, False if not, None when unknown."""
    con = _ro_connect()
    if con is None:
        return None
    try:
        if not con.execute("SELECT 1 FROM session_v2 WHERE id = ?", (session_id,)).fetchone():
            return None
        row = con.execute(
            "SELECT 1 FROM session_message WHERE session_id = ? AND type = 'user' AND time_created >= ? LIMIT 1",
            (session_id, int(since_ms)),
        ).fetchone()
        return bool(row)
    except sqlite3.Error:
        return None
    finally:
        con.close()


# --- launching 'continue' ----------------------------------------------------------

def _run_env(port: int) -> dict[str, str]:
    env = os.environ.copy()
    proxy = f"http://127.0.0.1:{port}"
    for key in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        env[key] = proxy
    for key in ("NO_PROXY", "no_proxy"):
        env[key] = "127.0.0.1,localhost,::1"
    return env


def _stop_stale(cli: str, session_id: str) -> None:
    """End earlier 'continue' runs for this chat, or any older than 30 minutes: they would pile up."""
    try:
        import psutil
    except Exception:
        return
    exe_name = Path(cli).name.lower()
    now = time.time()
    for proc in psutil.process_iter(["name", "cmdline", "create_time"]):
        try:
            info = proc.info
            cmd = info.get("cmdline") or []
            if (info.get("name") or "").lower() != exe_name or not cmd:
                continue
            if "run" not in cmd or cmd[-1] != "continue":
                continue
            old = now - float(info.get("create_time") or now) > CONTINUE_MAX_AGE
            if old or session_id in cmd:
                proc.kill()
        except Exception:
            continue


def _tail(path: Path) -> str:
    try:
        text = path.read_bytes()[-4000:].decode("utf-8", errors="replace")
    except OSError:
        return ""
    lines = [_ANSI_RE.sub("", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    return " | ".join(lines[-2:])[:300]


def _launch_one(session_id: str, port: int, cli: str) -> tuple[subprocess.Popen, float, Path] | None:
    directory = session_directory(session_id)
    cwd = directory if directory and os.path.isdir(directory) else None
    _stop_stale(cli, session_id)
    try:
        config.CONTINUE_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    log_path = config.CONTINUE_DIR / f"{re.sub(r'[^A-Za-z0-9_]', '', session_id)[:48]}.log"
    try:
        out: object = open(log_path, "wb")
    except OSError:
        out = None
    try:
        kwargs: dict = {
            "cwd": cwd,
            "env": _run_env(port),
            "stdin": subprocess.DEVNULL,
            "stdout": out if out is not None else subprocess.DEVNULL,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
        }
        if config.IS_WINDOWS:
            kwargs["creationflags"] = config.CREATE_NO_WINDOW | 0x00000008  # DETACHED_PROCESS
        else:
            kwargs["start_new_session"] = True
        since_ms = time.time() * 1000.0 - 1500.0
        proc = subprocess.Popen([cli, "run", "--session", session_id, "continue"], **kwargs)
        return proc, since_ms, log_path
    except OSError as exc:
        _log(f"could not start 'continue' for {session_id[:14]}…: {exc}")
        return None
    finally:
        if out is not None:
            out.close()  # type: ignore[union-attr]


def _verify(jobs: list[tuple[str, subprocess.Popen, float, Path]], port: int, cli: str) -> None:
    pending = {sid: [proc, since_ms, path, False] for sid, proc, since_ms, path in jobs}
    deadline = time.time() + VERIFY_SECONDS
    while pending and time.time() < deadline:
        time.sleep(2.0)
        for sid in list(pending):
            proc, since_ms, path, retried = pending[sid]
            got = continue_arrived(sid, since_ms)
            if got is True:
                _log(f"continue arrived in chat {sid[:14]}…")
                pending.pop(sid)
                continue
            if got is None:
                _log(f"continue sent to chat {sid[:14]}… (arrival can't be verified)")
                pending.pop(sid)
                continue
            if proc.poll() is not None and time.time() - since_ms / 1000.0 > 6.0:
                time.sleep(1.5)
                if continue_arrived(sid, since_ms) is True:
                    continue
                if not retried:
                    again = _launch_one(sid, port, cli)
                    if again is not None:
                        pending[sid] = [again[0], again[1], again[2], True]
                        _log(f"continue didn't land in chat {sid[:14]}… — retrying once")
                        continue
                _log(f"continue did NOT arrive in chat {sid[:14]}…: {_tail(path) or 'no confirmation'}")
                pending.pop(sid)
    for sid in pending:
        _log(f"continue still unconfirmed for chat {sid[:14]}… after {int(VERIFY_SECONDS)}s")


def resume_sessions(session_ids: list[str], port: int) -> int:
    """Send 'continue' to each listed chat through OpenCode's background service.

    Returns how many were started. Arrival is checked in the background and logged.
    """
    cli = find_opencode_cli()
    if not cli:
        _log("OpenCode CLI not found — cannot send 'continue'")
        return 0
    cleared = clear_client_locks()
    if cleared:
        _log(f"cleared {cleared} client-side free-limit lock(s)")
    jobs: list[tuple[str, subprocess.Popen, float, Path]] = []
    for sid in dict.fromkeys(s for s in session_ids if s):
        launched = _launch_one(sid, port, cli)
        if launched is not None:
            jobs.append((sid, *launched))
    if jobs:
        _log(f"sent 'continue' to {len(jobs)} chat(s)")
        threading.Thread(target=_verify, args=(jobs, port, cli), name="continue-check", daemon=True).start()
    return len(jobs)
