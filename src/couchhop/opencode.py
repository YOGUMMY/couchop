"""OpenCode integration: service.json wiring, CLI runs, probes, resume, and fork handoff."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .util import (
    CREATE_NEW_CONSOLE,
    CREATE_NO_WINDOW,
    DETACHED_PROCESS,
    atomic_write_json,
    format_clock,
    next_utc_midnight,
    now_ms,
    proxy_url_for_port,
    read_json,
    redact_text,
    redact_url,
    run_cmd,
    strip_ansi,
    tail_text,
)

PROXY_KEYS = ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy")
NO_PROXY_KEYS = ("NO_PROXY", "no_proxy")
ALL_PROXY_KEYS = ("ALL_PROXY", "all_proxy")
SERVICE_ENV_KEYS = PROXY_KEYS + NO_PROXY_KEYS
PROBE_TITLE = "CouchHop probe"
PROBE_MESSAGE = "Reply with exactly: OK"
_SESSION_RE = re.compile(r"ses_[A-Za-z0-9]+")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def model_to_string(obj: Any) -> str:
    if isinstance(obj, str):
        raw = obj.strip()
        if not raw:
            return ""
        if raw.startswith("{"):
            try:
                return model_to_string(json.loads(raw))
            except Exception:
                return raw
        return raw
    if isinstance(obj, dict):
        provider = obj.get("providerID") or obj.get("provider") or ""
        model_id = obj.get("id") or obj.get("modelID") or obj.get("model") or ""
        variant = obj.get("variant") or ""
        if provider and model_id:
            base = f"{provider}/{model_id}"
        else:
            base = str(model_id or provider or "")
        if base and variant:
            return f"{base}#{variant}"
        return base
    return ""


class OpenCodeClient:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.paths = app.paths
        self.settings = app.settings
        self.events = app.events
        self._info_cache: tuple[float, dict[str, Any]] | None = None
        self._service_cache: tuple[float, str] | None = None
        self._version_cache: tuple[float, str] | None = None
        self._log_model_cache: tuple[float, str] | None = None

    # ------------------------------------------------------------------ discovery
    def cli_path(self) -> Path | None:
        return self.paths.opencode_cli()

    def desktop_path(self) -> Path | None:
        return self.paths.opencode_desktop()

    def cli_version(self, force: bool = False) -> str:
        now = time.time()
        if not force and self._version_cache and now - self._version_cache[0] < 60:
            return self._version_cache[1]
        cli = self.cli_path()
        version = ""
        if cli:
            rc, out, err = run_cmd([str(cli), "--version"], timeout=6.0)
            text = (out or err).strip()
            if text:
                version = text.splitlines()[0].strip()[:80]
        self._version_cache = (now, version)
        return version

    def service_status(self, force: bool = False) -> str:
        now = time.time()
        if not force and self._service_cache and now - self._service_cache[0] < 5:
            return self._service_cache[1]
        cli = self.cli_path()
        text = ""
        if cli:
            rc, out, err = run_cmd([str(cli), "service", "status"], timeout=6.0)
            text = (out or err).strip().splitlines()[0][:200] if (out or err).strip() else ""
            if rc != 0 and not text:
                text = "unavailable"
        else:
            text = "OpenCode CLI not found"
        self._service_cache = (now, text)
        return text

    def info(self, force: bool = False) -> dict[str, Any]:
        now = time.time()
        if not force and self._info_cache and now - self._info_cache[0] < 5:
            return self._info_cache[1]
        cli = self.cli_path()
        desktop = self.desktop_path()
        db = self.paths.opencode_db()
        log = self.paths.opencode_log()
        out = {
            "cli": {"found": bool(cli), "path": str(cli) if cli else "", "version": self.cli_version(force=force)},
            "desktop": {"found": bool(desktop), "path": str(desktop) if desktop else ""},
            "db": {
                "found": db.is_file(),
                "path": str(db),
                "size": db.stat().st_size if db.is_file() else 0,
            },
            "log": {
                "found": log.is_file(),
                "path": str(log),
                "size": log.stat().st_size if log.is_file() else 0,
            },
            "service": {"status": self.service_status(force=force)},
        }
        self._info_cache = (now, out)
        return out

    # ------------------------------------------------------------------ service.json
    def _read_service_cfg(self) -> tuple[dict[str, Any] | None, str]:
        path = self.paths.service_json()
        if not path.is_file():
            return {}, ""
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                return None, "service.json is not a JSON object"
            return data, ""
        except Exception as exc:
            return None, f"could not read service.json: {exc}"

    def wiring_status(self) -> dict[str, Any]:
        path = self.paths.service_json()
        proxy_port = int(self.settings.get("proxy_port", 42828))
        out: dict[str, Any] = {
            "exists": path.is_file(),
            "path": str(path),
            "wired_to_couchhop": False,
            "foreign_proxy": False,
            "proxy_url": "",
            "env_keys": [],
            "error": "",
            "backups": self._backup_summary(),
        }
        if not path.is_file():
            return out
        cfg, err = self._read_service_cfg()
        if cfg is None:
            out["error"] = err
            return out
        env = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
        proxy_values = {k: str(env.get(k) or "") for k in PROXY_KEYS if env.get(k)}
        out["env_keys"] = sorted(k for k in SERVICE_ENV_KEYS if env.get(k))
        if proxy_values:
            first = next(iter(proxy_values.values()))
            out["proxy_url"] = redact_url(first)
            couch_markers = (f"127.0.0.1:{proxy_port}", f"localhost:{proxy_port}")
            out["wired_to_couchhop"] = any(marker in v for v in proxy_values.values() for marker in couch_markers)
            out["foreign_proxy"] = not out["wired_to_couchhop"]
        return out

    def _backup_summary(self) -> dict[str, Any]:
        d = self.paths.backups_dir()
        files: list[Path] = []
        try:
            if d.is_dir():
                files = sorted(d.glob("service-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            files = []
        return {
            "count": len(files),
            "latest": files[0].name if files else "",
            "latest_at": files[0].stat().st_mtime if files else 0.0,
        }

    def _backup_service_json(self) -> Path | None:
        path = self.paths.service_json()
        if not path.is_file():
            return None
        try:
            raw = path.read_bytes()
            d = self.paths.backups_dir()
            d.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            target = d / f"service-{stamp}-{int(time.time() * 1000) % 1000:03d}.json"
            with open(target, "wb") as fh:
                fh.write(raw)
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
            # Keep the 12 newest backups.
            files = sorted(d.glob("service-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in files[12:]:
                try:
                    old.unlink()
                except OSError:
                    pass
            return target
        except OSError as exc:
            self.events.emit("warn", "opencode", f"Could not back up service.json: {exc}")
            return None

    def _write_service_cfg(self, cfg: dict[str, Any]) -> None:
        atomic_write_json(self.paths.service_json(), cfg, mode=0o600)

    def restart_service(self) -> tuple[bool, str]:
        cli = self.cli_path()
        if not cli:
            return False, "OpenCode CLI not found"
        rc, out, err = run_cmd([str(cli), "service", "restart"], timeout=18.0)
        if rc != 0:
            rc2, out2, err2 = run_cmd([str(cli), "service", "start"], timeout=12.0)
            if rc2 == 0:
                self._service_cache = None
                return True, "OpenCode service started"
            detail = (err or out or err2 or out2 or "service restart failed").strip().splitlines()[-1][:200]
            return False, detail
        self._service_cache = None
        return True, "OpenCode service restarted"

    def wire_to_couchhop(self, proxy_port: int) -> dict[str, Any]:
        cfg, err = self._read_service_cfg()
        if cfg is None:
            return {"ok": False, "message": err or "Could not read OpenCode service.json"}
        backup = self._backup_service_json()
        env = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
        proxy_url = proxy_url_for_port(proxy_port)
        for key in PROXY_KEYS:
            env[key] = proxy_url
        for key in NO_PROXY_KEYS:
            env[key] = "127.0.0.1,localhost,::1"
        cfg["env"] = env
        try:
            self._write_service_cfg(cfg)
        except Exception as exc:
            return {"ok": False, "message": f"Could not update OpenCode service.json: {exc}"}
        restarted, detail = self.restart_service()
        msg = f"OpenCode is wired to CouchHop ({proxy_url})."
        if not restarted:
            msg += f" Saved, but the service restart failed ({detail}); restart OpenCode manually."
        return {
            "ok": True,
            "message": msg,
            "backup": bool(backup),
            "restarted": restarted,
            "restart_detail": detail,
            "proxy_url": proxy_url,
        }

    def unwire_direct(self) -> dict[str, Any]:
        cfg, err = self._read_service_cfg()
        if cfg is None:
            return {"ok": False, "message": err or "Could not read OpenCode service.json"}
        backup = self._backup_service_json()
        env = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
        for key in SERVICE_ENV_KEYS:
            env.pop(key, None)
        if env:
            cfg["env"] = env
        else:
            cfg.pop("env", None)
        try:
            self._write_service_cfg(cfg)
        except Exception as exc:
            return {"ok": False, "message": f"Could not update OpenCode service.json: {exc}"}
        restarted, detail = self.restart_service()
        msg = "OpenCode is back on its normal connection (direct)."
        if not restarted:
            msg += f" Saved, but the service restart failed ({detail}); restart OpenCode manually."
        return {"ok": True, "message": msg, "backup": bool(backup), "restarted": restarted, "restart_detail": detail}

    def restore_backup(self) -> dict[str, Any]:
        d = self.paths.backups_dir()
        files: list[Path] = []
        try:
            if d.is_dir():
                files = sorted(d.glob("service-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            files = []
        if not files:
            return {"ok": False, "message": "No service.json backup exists yet."}
        latest = files[0]
        try:
            raw = latest.read_bytes()
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("backup is not a JSON object")
        except Exception as exc:
            return {"ok": False, "message": f"Latest backup is unreadable: {exc}"}
        # Back up the current file before restoring, so the restore itself is reversible.
        self._backup_service_json()
        try:
            self._write_service_cfg(data)
        except Exception as exc:
            return {"ok": False, "message": f"Could not restore service.json: {exc}"}
        restarted, detail = self.restart_service()
        msg = f"Restored OpenCode service.json from {latest.name}."
        if not restarted:
            msg += f" Saved, but the service restart failed ({detail}); restart OpenCode manually."
        return {"ok": True, "message": msg, "backup": latest.name, "restarted": restarted, "restart_detail": detail}

    # ------------------------------------------------------------------ environment
    def proxy_env(self, proxy_port: int) -> dict[str, str]:
        env = os.environ.copy()
        proxy_url = proxy_url_for_port(proxy_port)
        for key in PROXY_KEYS:
            env[key] = proxy_url
        for key in NO_PROXY_KEYS:
            env[key] = "127.0.0.1,localhost,::1"
        for key in ALL_PROXY_KEYS:
            env.pop(key, None)
        return env

    # ------------------------------------------------------------------ DB helpers
    def _connect_db(self) -> sqlite3.Connection | None:
        db = self.paths.opencode_db()
        if not db.is_file():
            return None
        try:
            con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=3.0)
            con.row_factory = sqlite3.Row
            return con
        except Exception:
            return None

    def session_info(self, sid: str) -> dict[str, Any] | None:
        if not sid:
            return None
        con = self._connect_db()
        if con is None:
            return None
        try:
            row = con.execute(
                "SELECT id, title, directory, model, time_created, time_updated, time_archived, "
                "parent_id, fork_session_id FROM session_v2 WHERE id = ?",
                (sid,),
            ).fetchone()
            if not row:
                return None
            return {
                "id": row["id"],
                "title": row["title"] or "",
                "directory": row["directory"] or "",
                "model": model_to_string(row["model"]),
                "time_created": row["time_created"] or 0,
                "time_updated": row["time_updated"] or 0,
                "time_archived": row["time_archived"],
                "parent_id": row["parent_id"] or "",
                "fork_session_id": row["fork_session_id"] or "",
            }
        except Exception:
            return None
        finally:
            con.close()

    def model_for_session(self, sid: str) -> str:
        info = self.session_info(sid)
        if info and info.get("model"):
            return str(info["model"])
        con = self._connect_db()
        if con is None:
            return ""
        try:
            row = con.execute(
                "SELECT data FROM session_message WHERE session_id = ? AND type = 'assistant' "
                "ORDER BY seq DESC LIMIT 1",
                (sid,),
            ).fetchone()
            if row:
                data = json.loads(row["data"] or "{}")
                return model_to_string(data.get("model"))
        except Exception:
            pass
        finally:
            con.close()
        return ""

    def detect_model_from_log(self) -> str:
        now = time.time()
        if self._log_model_cache and now - self._log_model_cache[0] < 2.0:
            return self._log_model_cache[1]
        log = self.paths.opencode_log()
        text = tail_text(log, 131072)
        model = ""
        for line in reversed(text.splitlines()):
            if "--model" not in line:
                continue
            m = re.search(r'args="((?:\\.|[^"\\])*)"', line)
            if m:
                try:
                    args_json = json.loads('"' + m.group(1) + '"')
                    args = json.loads(args_json)
                    if isinstance(args, list) and "--model" in args:
                        idx = args.index("--model")
                        if idx + 1 < len(args):
                            model = str(args[idx + 1]).strip()
                            if model:
                                break
                except Exception:
                    pass
            m2 = re.search(r"--model\\?\",\s*\\?\"([^\"\\]+)", line)
            if m2:
                model = m2.group(1).strip()
                if model:
                    break
        self._log_model_cache = (now, model)
        return model

    # ------------------------------------------------------------------ CLI runs
    def _kill_proc(self, proc: subprocess.Popen[Any]) -> None:
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
        except Exception:
            pass

    def _output_tail(self, path: Path, max_chars: int = 500) -> str:
        try:
            raw = path.read_bytes()[-6000:]
            text = raw.decode("utf-8", errors="replace")
        except OSError:
            return ""
        lines = [strip_ansi(ln).strip() for ln in text.splitlines()]
        lines = [ln for ln in lines if ln]
        return redact_text(" | ".join(lines[-3:]))[:max_chars]

    def _assistant_result(self, sid: str, since_ms: int) -> dict[str, Any] | None:
        con = self._connect_db()
        if con is None:
            return None
        try:
            rows = con.execute(
                "SELECT time_created, data FROM session_message WHERE session_id = ? AND type = 'assistant' "
                "AND time_created >= ? ORDER BY seq ASC",
                (sid, int(since_ms)),
            ).fetchall()
        except Exception:
            rows = []
        finally:
            con.close()
        for row in rows:
            try:
                data = json.loads(row["data"] or "{}")
            except Exception:
                continue
            err = data.get("error") or {}
            if err:
                err_type = str(err.get("type") or "")
                if err_type == "provider.free-limit" or "free-limit" in err_type or "FreeUsageLimit" in json.dumps(err):
                    retry_ms = 0
                    try:
                        retry_ms = int(float(err.get("retryAfterMs") or err.get("retry_after_ms") or 0))
                    except (TypeError, ValueError):
                        retry_ms = 0
                    return {
                        "verdict": "spent",
                        "retry_after_ms": retry_ms,
                        "created_ms": int(row["time_created"] or 0),
                        "note": "free usage limit reached",
                    }
                return {
                    "verdict": "unknown",
                    "note": str(err.get("message") or err_type or "model error")[:180],
                }
            content = data.get("content")
            tokens = data.get("tokens") or {}
            try:
                out_tokens = int(tokens.get("output") or 0)
            except (TypeError, ValueError):
                out_tokens = 0
            if content or out_tokens > 0:
                return {"verdict": "works", "note": "assistant answered", "created_ms": int(row["time_created"] or 0)}
        return None

    def _newest_probe_session(self, since_ms: int) -> str:
        con = self._connect_db()
        if con is None:
            return ""
        try:
            row = con.execute(
                "SELECT id FROM session_v2 WHERE title = ? AND time_created >= ? ORDER BY time_created DESC LIMIT 1",
                (PROBE_TITLE, int(since_ms)),
            ).fetchone()
            return str(row["id"]) if row else ""
        except Exception:
            return ""
        finally:
            con.close()

    def _user_message_arrived(self, sid: str, since_ms: int) -> bool:
        con = self._connect_db()
        if con is None:
            return False
        try:
            row = con.execute(
                "SELECT 1 FROM session_message WHERE session_id = ? AND type = 'user' AND time_created >= ? LIMIT 1",
                (sid, int(since_ms)),
            ).fetchone()
            return bool(row)
        except Exception:
            return False
        finally:
            con.close()

    def _fork_session_id(self, old_sid: str, since_ms: int) -> str:
        con = self._connect_db()
        if con is None:
            return ""
        try:
            row = con.execute(
                "SELECT id FROM session_v2 WHERE fork_session_id = ? AND time_created >= ? "
                "ORDER BY time_created DESC LIMIT 1",
                (old_sid, int(since_ms)),
            ).fetchone()
            return str(row["id"]) if row else ""
        except Exception:
            return ""
        finally:
            con.close()

    def probe_quota(self, model: str, proxy_port: int, timeout: float = 45.0, cleanup: bool = True) -> dict[str, Any]:
        """Test the current egress with a brand-new archived probe chat."""
        cli = self.cli_path()
        if not cli:
            return {"verdict": "unknown", "note": "OpenCode CLI not found", "session_id": "", "model": model}
        probe_dir = self.paths.probe_dir()
        probe_dir.mkdir(parents=True, exist_ok=True)
        out_path = probe_dir / "last_probe.log"
        args = [str(cli), "run", "--format", "json", "--archived", "--title", PROBE_TITLE]
        if model:
            args += ["--model", model]
        args.append(PROBE_MESSAGE)
        env = self.proxy_env(proxy_port)
        start_ms = now_ms() - 500
        started = time.time()
        try:
            out_fh = open(out_path, "wb")
        except OSError:
            out_fh = None
        kwargs: dict[str, Any] = {
            "cwd": str(probe_dir),
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": out_fh if out_fh is not None else subprocess.DEVNULL,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = CREATE_NO_WINDOW
        try:
            proc = subprocess.Popen(args, **kwargs)
        except Exception as exc:
            if out_fh:
                out_fh.close()
            return {"verdict": "unknown", "note": f"could not start OpenCode: {exc}", "session_id": "", "model": model}
        finally:
            if out_fh:
                out_fh.close()

        sid = ""
        result: dict[str, Any] | None = None
        exited_at = 0.0
        try:
            deadline = started + max(10.0, float(timeout))
            while time.time() < deadline:
                time.sleep(0.5)
                if not sid:
                    try:
                        text = out_path.read_bytes()[-32768:].decode("utf-8", errors="replace")
                    except OSError:
                        text = ""
                    m = _SESSION_RE.search(text)
                    if m:
                        sid = m.group(0)
                    else:
                        sid = self._newest_probe_session(start_ms)
                if sid:
                    result = self._assistant_result(sid, start_ms)
                    if result:
                        break
                if proc.poll() is not None:
                    exited_at = exited_at or time.time()
                    if time.time() - exited_at > 2.5:
                        break
        finally:
            self._kill_proc(proc)

        elapsed = round(time.time() - started, 2)
        tail = self._output_tail(out_path)
        if result is None:
            if "free usage limit" in tail.lower() or "free-limit" in tail.lower() or "freeusagelimit" in tail.lower():
                result = {"verdict": "spent", "retry_after_ms": 0, "created_ms": now_ms(), "note": "free usage limit reached"}
            else:
                result = {
                    "verdict": "unknown",
                    "note": ("no answer in time" if proc.poll() is None or not tail else tail[:180]),
                }

        verdict = result.get("verdict", "unknown")
        retry_ms = int(result.get("retry_after_ms") or 0)
        back_at = 0.0
        if verdict == "spent":
            if retry_ms > 0:
                back_at = (float(result.get("created_ms") or now_ms()) + retry_ms) / 1000.0
            else:
                back_at = next_utc_midnight()
        out = {
            "verdict": verdict,
            "session_id": sid,
            "model": model,
            "retry_after_ms": retry_ms,
            "back_at": back_at,
            "note": str(result.get("note") or ""),
            "elapsed": elapsed,
            "output_tail": tail,
        }
        if sid:
            self.app.note_probe_session(sid)
            if cleanup and verdict in ("works", "spent", "unknown"):
                self.cleanup_probe(sid)
        return out

    def cleanup_probe(self, sid: str) -> None:
        cli = self.cli_path()
        if not cli or not sid:
            return
        try:
            run_cmd([str(cli), "session", "delete", sid], timeout=8.0)
        except Exception:
            pass

    def resume_session(
        self,
        sid: str,
        model: str,
        proxy_port: int,
        *,
        fork: bool = False,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        """Send 'continue' to a session (optionally forked) and verify it arrived."""
        cli = self.cli_path()
        if not cli:
            return {"ok": False, "reason": "error", "note": "OpenCode CLI not found", "session_id": sid, "forked": False}
        info = self.session_info(sid)
        cwd = Path(info["directory"]) if info and info.get("directory") else self.paths.home
        if not cwd.is_dir():
            cwd = self.paths.home
        resume_dir = self.paths.resume_dir()
        resume_dir.mkdir(parents=True, exist_ok=True)
        out_path = resume_dir / f"{sid}-{int(time.time() * 1000)}.log"
        args = [str(cli), "run", "--format", "json", "--session", sid]
        if fork:
            args.append("--fork")
        if model:
            args += ["--model", model]
        args.append("continue")
        env = self.proxy_env(proxy_port)
        start_ms = now_ms() - 500
        started = time.time()
        try:
            out_fh = open(out_path, "wb")
        except OSError:
            out_fh = None
        kwargs: dict[str, Any] = {
            "cwd": str(cwd),
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": out_fh if out_fh is not None else subprocess.DEVNULL,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = CREATE_NO_WINDOW
        try:
            proc = subprocess.Popen(args, **kwargs)
        except Exception as exc:
            if out_fh:
                out_fh.close()
            return {"ok": False, "reason": "error", "note": f"could not start OpenCode: {exc}", "session_id": sid, "forked": False}
        finally:
            if out_fh:
                out_fh.close()

        target = sid
        user_seen_at = 0.0
        result: dict[str, Any] | None = None
        try:
            deadline = started + max(15.0, float(timeout))
            while time.time() < deadline:
                time.sleep(0.5)
                if fork and target == sid:
                    try:
                        text = out_path.read_bytes()[-32768:].decode("utf-8", errors="replace")
                    except OSError:
                        text = ""
                    for found in _SESSION_RE.findall(text):
                        if found != sid:
                            target = found
                            break
                    if target == sid:
                        target = self._fork_session_id(sid, start_ms) or sid
                arrived = self._user_message_arrived(target, start_ms)
                if arrived and not user_seen_at:
                    user_seen_at = time.time()
                assistant = self._assistant_result(target, start_ms)
                if assistant:
                    if assistant.get("verdict") == "spent":
                        result = {
                            "ok": False,
                            "reason": "free-limit",
                            "note": "free usage limit reached",
                            "session_id": target,
                            "forked": target != sid,
                        }
                        break
                    if arrived:
                        note = ""
                        if assistant.get("verdict") == "unknown":
                            note = f"message delivered; model reported: {assistant.get('note')}"
                        result = {
                            "ok": True,
                            "reason": "ok",
                            "note": note or "continue delivered",
                            "session_id": target,
                            "forked": target != sid,
                        }
                        break
                if arrived and user_seen_at and time.time() - user_seen_at >= 2.5:
                    result = {
                        "ok": True,
                        "reason": "ok",
                        "note": "continue delivered",
                        "session_id": target,
                        "forked": target != sid,
                    }
                    break
                if proc.poll() is not None:
                    # Give the database a moment to store the final message.
                    time.sleep(0.8)
                    arrived = self._user_message_arrived(target, start_ms)
                    assistant = self._assistant_result(target, start_ms)
                    if assistant and assistant.get("verdict") == "spent":
                        result = {
                            "ok": False,
                            "reason": "free-limit",
                            "note": "free usage limit reached",
                            "session_id": target,
                            "forked": target != sid,
                        }
                    elif arrived:
                        result = {
                            "ok": True,
                            "reason": "ok",
                            "note": "continue delivered",
                            "session_id": target,
                            "forked": target != sid,
                        }
                    break
        finally:
            self._kill_proc(proc)

        elapsed = round(time.time() - started, 2)
        tail = self._output_tail(out_path)
        if result is None:
            low = tail.lower()
            if "free usage limit" in low or "free-limit" in low or "freeusagelimit" in low:
                result = {"ok": False, "reason": "free-limit", "note": "free usage limit reached", "session_id": target, "forked": target != sid}
            elif self._user_message_arrived(target, start_ms):
                result = {"ok": True, "reason": "ok", "note": "continue delivered", "session_id": target, "forked": target != sid}
            else:
                result = {
                    "ok": False,
                    "reason": "error",
                    "note": ("no confirmation in time" if not tail else tail[:200]),
                    "session_id": target,
                    "forked": target != sid,
                }
        result["elapsed"] = elapsed
        result["output_tail"] = tail
        return result

    # ------------------------------------------------------------------ launching
    def launch_desktop(self, proxy_port: int) -> dict[str, Any]:
        desktop = self.desktop_path()
        if not desktop:
            return {"ok": False, "message": "OpenCode Desktop was not found."}
        env = self.proxy_env(proxy_port)
        try:
            kwargs: dict[str, Any] = {"env": env, "close_fds": True}
            if sys.platform == "win32":
                kwargs["creationflags"] = DETACHED_PROCESS
            subprocess.Popen([str(desktop)], **kwargs)
            return {"ok": True, "message": "OpenCode Desktop is opening through CouchHop."}
        except Exception as exc:
            if sys.platform == "win32" and hasattr(os, "startfile"):
                try:
                    os.startfile(str(desktop))  # type: ignore[attr-defined]
                    return {"ok": True, "message": "OpenCode Desktop is opening."}
                except Exception:
                    pass
            return {"ok": False, "message": f"Could not launch OpenCode Desktop: {exc}"}

    def launch_cli(self, proxy_port: int) -> dict[str, Any]:
        cli = self.cli_path()
        if not cli:
            return {"ok": False, "message": "OpenCode CLI was not found."}
        env = self.proxy_env(proxy_port)
        try:
            kwargs: dict[str, Any] = {"env": env, "cwd": str(self.paths.home), "close_fds": True}
            if sys.platform == "win32":
                kwargs["creationflags"] = CREATE_NEW_CONSOLE
            subprocess.Popen([str(cli)], **kwargs)
            return {"ok": True, "message": "OpenCode CLI is opening in a new terminal through CouchHop."}
        except Exception as exc:
            return {"ok": False, "message": f"Could not launch OpenCode CLI: {exc}"}
