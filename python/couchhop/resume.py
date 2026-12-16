"""Send 'continue' to chats that hit the limit, and clear OpenCode Desktop's client-side locks."""

from __future__ import annotations

import json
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
RESULT_KEEP_SECONDS = 30 * 60
CONTINUE_MAX_AGE = 30 * 60
SESSION_ID_RE = re.compile(r"\bsessionID=(ses_[A-Za-z0-9]+)")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_latest_job: dict[str, float] = {}
_latest_lock = threading.Lock()


def _log(message: str) -> None:
    util.append_log(config.LOG_FILE, f"resume: {message}")


def session_id_in(line: str) -> str:
    """The OpenCode session a log line belongs to ('' if none)."""
    match = SESSION_ID_RE.search(line or "")
    return match.group(1) if match else ""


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
    info = latest_session_info()
    return info[0] if info else ""


def latest_session_info() -> tuple[str, str, str] | None:
    """(session_id, directory, title) of the most recently updated non-archived chat."""
    con = _ro_connect()
    if con is None:
        return None
    try:
        row = con.execute(
            "SELECT id, directory, title FROM session_v2 WHERE time_archived IS NULL "
            "ORDER BY time_updated DESC LIMIT 1"
        ).fetchone()
        if row and row[0]:
            return str(row[0]), str(row[1] or ""), str(row[2] or "")
        return None
    except sqlite3.Error:
        return None
    finally:
        con.close()


def _model_from_json(text_or_obj: object) -> str:
    """provider/model#variant from session_v2.model or an assistant row's model."""
    obj = text_or_obj
    if isinstance(obj, str):
        text = obj.strip()
        if not text:
            return ""
        try:
            obj = json.loads(text)
        except ValueError:
            return text
    if not isinstance(obj, dict):
        return ""
    provider = obj.get("providerID") or obj.get("providerId") or obj.get("provider")
    model_id = obj.get("id") or obj.get("modelID") or obj.get("modelId")
    if not provider or not model_id:
        return ""
    out = f"{provider}/{model_id}"
    variant = obj.get("variant")
    if variant and variant != "default":
        out += f"#{variant}"
    return out


def session_model(session_id: str) -> str:
    """The model of a chat (provider/model#variant) for the hidden IP test.

    First from session_v2.model, then from the newest assistant row that carries a model.
    """
    if not session_id:
        return ""
    con = _ro_connect()
    if con is None:
        return ""
    try:
        row = con.execute("SELECT model FROM session_v2 WHERE id = ?", (session_id,)).fetchone()
        model = _model_from_json(row[0]) if row else ""
        if model:
            return model
        try:
            rows = con.execute(
                "SELECT data FROM session_message WHERE session_id = ? AND type = 'assistant' "
                "ORDER BY seq DESC LIMIT 20",
                (session_id,),
            ).fetchall()
        except sqlite3.Error:
            rows = []
        for (data,) in rows:
            try:
                payload = json.loads(data or "{}")
            except (TypeError, ValueError):
                continue
            if isinstance(payload, dict):
                model = _model_from_json(payload.get("model"))
                if model:
                    return model
        return ""
    except sqlite3.Error:
        return ""
    finally:
        con.close()


def archived_chats(session_ids: list[str]) -> set[str]:
    """Which of session_ids are archived (put away by the user, or --archived test chats)."""
    if not session_ids:
        return set()
    con = _ro_connect()
    if con is None:
        return set()
    try:
        marks = ",".join("?" * len(session_ids))
        rows = con.execute(
            f"SELECT id FROM session_v2 WHERE time_archived IS NOT NULL AND id IN ({marks})",
            list(session_ids),
        ).fetchall()
        return {str(row[0]) for row in rows if row and row[0]}
    except sqlite3.Error:
        return set()
    finally:
        con.close()


def stuck_sessions(max_age: float = 30 * 60, min_age: float = 0.0, now: float | None = None) -> list[str]:
    """Non-archived chats whose newest row is a free-limit idle error within the window."""
    now = time.time() if now is None else now
    con = _ro_connect()
    if con is None:
        return []
    try:
        from_ms = int((now - max_age) * 1000)
        to_ms = int((now - min_age) * 1000)
        rows = con.execute(
            "SELECT m.session_id, m.data FROM session_message m JOIN ("
            "  SELECT session_id, MAX(seq) AS s FROM session_message WHERE session_id IN ("
            "    SELECT DISTINCT session_id FROM session_message WHERE type = 'idle' AND time_created >= ?"
            "  ) GROUP BY session_id"
            ") last ON m.session_id = last.session_id AND m.seq = last.s"
            " WHERE m.type = 'idle' AND m.time_created >= ? AND m.time_created <= ?"
            " AND m.session_id NOT IN (SELECT id FROM session_v2 WHERE time_archived IS NOT NULL)",
            (from_ms, from_ms, to_ms),
        ).fetchall()
        return [str(sid) for sid, data in rows if sid and "provider.free-limit" in str(data or "")]
    except sqlite3.Error:
        return []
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


# --- result bookkeeping ------------------------------------------------------------

def _load_results() -> dict:
    data = util.read_json(config.RESUME_RESULT_FILE, {})
    return data if isinstance(data, dict) else {}


def _save_result(sid: str, ok: bool | None, reason: str = "") -> None:
    now = time.time()
    data = {
        k: v for k, v in _load_results().items()
        if isinstance(v, dict) and now - float(v.get("at", 0) or 0) < RESULT_KEEP_SECONDS
    }
    data[sid] = {"at": now, "ok": ok, "reason": reason}
    util.write_json(config.RESUME_RESULT_FILE, data)


def failed_resumes(max_age: float = 15 * 60) -> dict[str, dict]:
    """Chats whose last 'continue' didn't arrive and that nobody has written to since."""
    now = time.time()
    out: dict[str, dict] = {}
    for sid, value in _load_results().items():
        if not isinstance(value, dict) or value.get("ok") is not False:
            continue
        at = float(value.get("at", 0) or 0)
        if now - at > max_age:
            continue
        if continue_arrived(sid, at * 1000) is True:
            continue
        out[sid] = {"at": at, "reason": str(value.get("reason") or "")}
    return out


# --- launching 'continue' ----------------------------------------------------------

def _run_env(port: int) -> dict[str, str]:
    env = os.environ.copy()
    proxy = f"http://127.0.0.1:{port}"
    for key in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        env[key] = proxy
    for key in ("NO_PROXY", "no_proxy"):
        env[key] = "127.0.0.1,localhost,::1"
    return env


def _is_continue_cmd(cmd: list[str]) -> bool:
    if not cmd:
        return False
    if cmd[-1] == "continue":
        return True
    last = cmd[-1]
    return last.startswith("openhop: the previous chat") or "the work continues in the chat" in last.lower()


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
            if (info.get("name") or "").lower() != exe_name or "run" not in cmd or not _is_continue_cmd(cmd):
                continue
            old = now - float(info.get("create_time") or now) > CONTINUE_MAX_AGE
            if old or (session_id and session_id in cmd):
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
    return " | ".join(lines[-3:])[:300]


def _launch_one(session_id: str, port: int, cli: str) -> tuple[subprocess.Popen, float, Path] | None:
    directory = session_directory(session_id)
    cwd = directory if directory and os.path.isdir(directory) else None
    _stop_stale(cli, session_id)
    try:
        config.CONTINUE_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    log_path = config.CONTINUE_DIR / f"{re.sub(r'[^A-Za-z0-9_]', '', session_id)[:40]}.log"
    try:
        out: object = open(log_path, "wb")
    except OSError:
        out = subprocess.DEVNULL
    try:
        kwargs: dict = {
            "cwd": cwd,
            "env": _run_env(port),
            "stdin": subprocess.DEVNULL,
            "stdout": out,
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
        _log(f"could not start 'continue' for {session_id[:12]}…: {exc}")
        _save_result(session_id, False, str(exc))
        return None
    finally:
        if out is not subprocess.DEVNULL:
            out.close()  # type: ignore[union-attr]


def _failed(sid: str, proc: subprocess.Popen, log_path: Path, retried: bool, port: int,
            timed_out: bool = False) -> None:
    code = proc.poll()
    reason = _tail(log_path) or (
        f"OpenCode didn't take it within {int(VERIFY_SECONDS)} s" if timed_out
        else f"the OpenCode CLI stopped (code {code})"
    )
    if not retried and not timed_out:
        _log(f"continue didn't land in chat {sid[:12]}… ({reason}) — trying once more")
        resume_sessions([sid], port, _retry=True)
        return
    _log(f"continue did NOT arrive in chat {sid[:12]}…: {reason}")
    _save_result(sid, False, reason)


def _verify(jobs: list[tuple[str, subprocess.Popen, float, Path, bool]], port: int) -> None:
    left = {sid: [proc, since_ms, path, retried] for sid, proc, since_ms, path, retried in jobs}
    deadline = time.time() + VERIFY_SECONDS
    while left and time.time() < deadline:
        time.sleep(2.0)
        for sid in list(left):
            proc, since_ms, path, retried = left[sid]
            with _latest_lock:
                if _latest_job.get(sid, since_ms) > since_ms:
                    left.pop(sid)  # a newer 'continue' owns this chat now
                    continue
            got = continue_arrived(sid, since_ms)
            if got is True:
                _log(f"continue arrived in chat {sid[:12]}…")
                _save_result(sid, True)
                left.pop(sid)
            elif got is None:
                _log(f"couldn't check whether 'continue' arrived in chat {sid[:12]}…")
                _save_result(sid, None)
                left.pop(sid)
            elif proc.poll() is not None and time.time() - since_ms / 1000.0 > 6.0:
                time.sleep(2.0)
                if continue_arrived(sid, since_ms) is True:
                    _log(f"continue arrived in chat {sid[:12]}…")
                    _save_result(sid, True)
                    left.pop(sid)
                    continue
                left.pop(sid)
                _failed(sid, proc, path, retried, port)
    for sid, (proc, since_ms, path, retried) in list(left.items()):
        with _latest_lock:
            if _latest_job.get(sid, since_ms) > since_ms:
                continue
        _failed(sid, proc, path, retried, port, timed_out=True)


def resume_sessions(session_ids: list[str], port: int | None = None, _retry: bool = False) -> int:
    """Send 'continue' to each listed chat through OpenCode's background service.

    Returns how many runs were started. Arrival is checked in the background.
    """
    port = config.PROXY_PORT if port is None else port
    targets = dict.fromkeys(sid for sid in session_ids if sid)
    cli = find_opencode_cli()
    if not cli:
        _log("OpenCode CLI not found — cannot send 'continue'")
        for sid in targets:
            _save_result(sid, False, "OpenCode CLI not found")
        return 0
    if not _retry:
        cleared = clear_client_locks()
        if cleared:
            _log(f"cleared {cleared} client-side free-limit lock(s)")
    sent = 0
    jobs: list[tuple[str, subprocess.Popen, float, Path, bool]] = []
    for sid in targets:
        launched = _launch_one(sid, port, cli)
        if launched is None:
            continue
        proc, since_ms, log_path = launched
        with _latest_lock:
            _latest_job[sid] = since_ms
        jobs.append((sid, proc, since_ms, log_path, _retry))
        sent += 1
    if jobs:
        _log(f"sent 'continue' to {sent} chat(s)")
        threading.Thread(target=_verify, args=(jobs, port), name="continue-check", daemon=True).start()
    return sent


def resume_active_session(session_ids: list[str] | None = None, port: int | None = None) -> tuple[bool, str]:
    """Send 'continue' to every listed chat, or resume the latest non-archived chat."""
    port = config.PROXY_PORT if port is None else port
    cleared = clear_client_locks()
    details: list[str] = []
    if cleared:
        details.append(f"cleared {cleared} rate limit entries from database")
    targets = [sid for sid in (session_ids or []) if sid]
    if targets:
        sent = resume_sessions(targets, port)
        details.append(f"started 'continue' for {sent} of {len(set(targets))} chat(s), awaiting confirmation")
        return bool(sent), " · ".join(details)
    cli = find_opencode_cli()
    if not cli:
        details.append("OpenCode CLI not found")
        return False, " · ".join(details)
    sess = latest_session_info()
    if sess:
        sent = resume_sessions([sess[0]], port)
        details.append(f"started 'continue' for {sent} of 1 chat(s), awaiting confirmation")
        return bool(sent), " · ".join(details)
    # No chat in the database: let the CLI continue the most recent chat in its folder.
    try:
        kwargs: dict = {"close_fds": True, "env": _run_env(port), "stdin": subprocess.DEVNULL,
                        "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if config.IS_WINDOWS:
            kwargs["creationflags"] = config.CREATE_NO_WINDOW | 0x00000008
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen([cli, "run", "--continue", "continue"], **kwargs)
        details.append("dispatched generic CLI continue")
        return True, " · ".join(details)
    except Exception as exc:
        details.append(f"CLI resume attempt failed: {exc}")
        return False, " · ".join(details)
