"""OpenCode integration: service.json wiring, CLI runs, probes, resume, and fresh-chat handoff."""
from __future__ import annotations

import gzip
import base64
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.parse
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
DEFAULT_CONTEXT_LIMIT = 200_000
_USAGE_TTL = 1.0
_LIMIT_TTL = 300.0
_USAGE_CHAT_LIMIT = 8
CONTINUED_SUFFIX = " · continued"
_CONTINUATION_SUMMARY_MAX = 9000
_CONTINUATION_MESSAGE_MAX = 600
_CONTINUATION_REQUEST_MAX = 2000
_CONTINUATION_MESSAGES_MAX = 10
_CONTINUATION_PROMPT_MAX = 20000
_SESSION_RE = re.compile(r"ses_[A-Za-z0-9]+")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_FORK_SUFFIX_RE = re.compile(r"\s*\(fork #\d+\)\s*$", re.IGNORECASE)
_CONTINUED_SUFFIX_RE = re.compile(r"\s*(?:[·—–-]\s*)?continued\s*$", re.IGNORECASE)


def continuation_title(title: str, max_len: int = 90) -> str:
    """Derive a clean title for a fresh continuation chat."""
    base = str(title or "").strip()
    previous = None
    while base and base != previous:
        previous = base
        base = _FORK_SUFFIX_RE.sub("", base).strip()
        base = _CONTINUED_SUFFIX_RE.sub("", base).strip()
    base = re.sub(r"\s+", " ", base).strip()
    if not base:
        base = "OpenCode chat"
    budget = max(12, int(max_len) - len(CONTINUED_SUFFIX))
    if len(base) > budget:
        base = base[: max(1, budget - 1)].rstrip() + "…"
    return f"{base}{CONTINUED_SUFFIX}"


def _clean_chat_text(value: Any) -> str:
    text = strip_ansi(str(value or ""))
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def _message_text(data: dict[str, Any]) -> str:
    """Extract visible assistant/user text from an OpenCode message payload."""
    content = data.get("content")
    chunks: list[str] = []
    if isinstance(content, str):
        chunks.append(content)
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, str):
                chunks.append(item)
            elif isinstance(item, dict):
                if item.get("type") in (None, "", "text", "output_text"):
                    text = item.get("text")
                    if isinstance(text, str) and text.strip():
                        chunks.append(text)
    if not chunks and isinstance(data.get("text"), str):
        chunks.append(data["text"])
    return _clean_chat_text("\n".join(chunks))


def _one_line_excerpt(text: str, limit: int = 220) -> str:
    cleaned = " ".join(_clean_chat_text(text).split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + "…"


def _is_continue_prompt(text: str) -> bool:
    return _clean_chat_text(text).strip().lower() in ("continue", "continue.", "continue...", "continue…")


def _trim_block(text: str, limit: int, marker: str = "\n… [truncated]") -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[: max(1, int(limit) - len(marker))].rstrip() + marker


def build_continuation_prompt(context: dict[str, Any]) -> str:
    """Build a compact context handoff prompt for a brand-new OpenCode chat."""
    title = str(context.get("title") or "OpenCode chat").strip() or "OpenCode chat"
    directory = str(context.get("directory") or "").strip() or "(unknown)"
    summary = str(context.get("summary") or "").strip()
    messages = context.get("messages") or []
    latest_request = str(context.get("latest_request") or "").strip()
    lines: list[str] = []
    for msg in messages:
        role = str(msg.get("role") or "user")
        label = "User" if role == "user" else "Assistant"
        text = " ".join(str(msg.get("text") or "").split())
        if text:
            lines.append(f"- {label}: {text}")
    messages_block = "\n".join(lines) if lines else "(none)"
    prompt = (
        "You are continuing an earlier OpenCode chat in a brand-new session because the old chat "
        "is no longer accepted by the free-tier gateway. Use the context below as your working memory. "
        "Do not claim to have done any new work yet.\n\n"
        "## Project\n"
        f"Title: {title}\n"
        f"Directory: {directory}\n\n"
        "## Compacted context from the previous chat\n"
        f"{summary or '(no compaction summary available)'}\n\n"
        "## Recent messages from the previous chat\n"
        f"{messages_block}\n\n"
        "## Latest unanswered user request\n"
        f"{latest_request or '(none)'}\n\n"
        "## Your task right now\n"
        "Reply in at most 6 short lines: (1) confirm the context is received, "
        "(2) name the project and its directory, (3) restate the latest unanswered user request in one sentence, "
        "and (4) say you are ready to continue. Do not use tools and do not start the task yet."
    )
    if len(prompt) > _CONTINUATION_PROMPT_MAX:
        # Keep the instructions at the end intact; trim the oldest context in the middle.
        budget = _CONTINUATION_PROMPT_MAX - 220
        summary = _trim_block(summary, min(len(summary), max(1200, budget // 2)))
        messages_block = _trim_block(messages_block, max(400, budget - len(summary) - len(latest_request) - 900))
        latest_request = _trim_block(latest_request, min(len(latest_request), 1200))
        prompt = (
            "You are continuing an earlier OpenCode chat in a brand-new session because the old chat "
            "is no longer accepted by the free-tier gateway. Use the context below as your working memory. "
            "Do not claim to have done any new work yet.\n\n"
            "## Project\n"
            f"Title: {title}\n"
            f"Directory: {directory}\n\n"
            "## Compacted context from the previous chat\n"
            f"{summary or '(no compaction summary available)'}\n\n"
            "## Recent messages from the previous chat\n"
            f"{messages_block or '(none)'}\n\n"
            "## Latest unanswered user request\n"
            f"{latest_request or '(none)'}\n\n"
            "## Your task right now\n"
            "Reply in at most 6 short lines: (1) confirm the context is received, "
            "(2) name the project and its directory, (3) restate the latest unanswered user request in one sentence, "
            "and (4) say you are ready to continue. Do not use tools and do not start the task yet."
        )
    return prompt


def _public_context(context: dict[str, Any]) -> dict[str, Any]:
    return {
        "used_compaction": bool(context.get("used_compaction")),
        "compaction_seq": int(context.get("compaction_seq") or 0),
        "summary_chars": int(context.get("summary_chars") or 0),
        "summary_truncated": bool(context.get("summary_truncated")),
        "message_count": int(context.get("message_count") or 0),
        "latest_request_chars": int(context.get("latest_request_chars") or 0),
        "latest_request_excerpt": str(context.get("latest_request_excerpt") or ""),
        "recent_excerpt": list(context.get("recent_excerpt") or []),
        "prompt_chars": int(context.get("prompt_chars") or 0),
    }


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


def _token_sum(tok: Any) -> int:
    if not isinstance(tok, dict):
        return 0
    cache = tok.get("cache") if isinstance(tok.get("cache"), dict) else {}
    total = 0
    for key in ("input", "output", "reasoning"):
        try:
            total += int(tok.get(key) or 0)
        except (TypeError, ValueError):
            pass
    for key in ("read", "write"):
        try:
            total += int(cache.get(key) or 0)
        except (TypeError, ValueError):
            pass
    return total


def _model_parts(raw: Any) -> tuple[str, str]:
    obj = raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return "", ""
        if text.startswith("{"):
            try:
                obj = json.loads(text)
            except Exception:
                return "", text
        else:
            return "", text
    if isinstance(obj, dict):
        provider = str(obj.get("providerID") or obj.get("provider") or "")
        model_id = str(obj.get("id") or obj.get("modelID") or obj.get("model") or "")
        return provider, model_id
    return "", ""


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
        self._limit_cache: tuple[float, dict[str, int]] | None = None
        self._usage_cache: tuple[float, int, int, dict[str, Any]] | None = None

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
            "loopback_proxy": False,
            "wired_port": 0,
            "stale_couchhop": False,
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
            try:
                parsed = urllib.parse.urlsplit(first if "://" in first else f"http://{first}")
                host = (parsed.hostname or "").lower()
                port_num = int(parsed.port or 0)
            except ValueError:
                host, port_num = "", 0
            loopback = host in ("127.0.0.1", "localhost", "::1")
            out["loopback_proxy"] = loopback
            out["wired_port"] = port_num if loopback else 0
            out["stale_couchhop"] = bool(loopback and not out["wired_to_couchhop"])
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
        if os.environ.get("COUCHHOP_DISABLE_SERVICE_RESTART", "").strip().lower() in ("1", "true", "yes", "on"):
            return False, "OpenCode service restart is disabled."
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

    # ------------------------------------------------------------------ usage
    def _model_limits(self, con: sqlite3.Connection) -> dict[str, int]:
        now = time.time()
        if self._limit_cache and now - self._limit_cache[0] < _LIMIT_TTL:
            return self._limit_cache[1]
        limits: dict[str, int] = {}
        try:
            rows = con.execute(
                "SELECT key, value FROM kv WHERE key LIKE 'models-dev:%:catalog'"
            ).fetchall()
        except Exception:
            rows = []
        for row in rows:
            try:
                envelope = json.loads(row["value"] or "{}")
                base = envelope.get("base") if isinstance(envelope, dict) else ""
                raw = gzip.decompress(base64.b64decode(base or ""))
                catalog = json.loads(raw.decode("utf-8"))
            except Exception:
                continue
            if not isinstance(catalog, list):
                continue
            for provider in catalog:
                if not isinstance(provider, dict):
                    continue
                info = provider.get("info") if isinstance(provider.get("info"), dict) else {}
                pid = str(info.get("id") or provider.get("id") or "")
                for model in provider.get("models") or []:
                    if not isinstance(model, dict):
                        continue
                    limit = (model.get("limit") or {}).get("context") if isinstance(model.get("limit"), dict) else None
                    try:
                        limit_int = int(limit or 0)
                    except (TypeError, ValueError):
                        limit_int = 0
                    if limit_int <= 0:
                        continue
                    mid = str(model.get("id") or model.get("modelID") or "")
                    if not mid:
                        continue
                    if pid:
                        limits[f"{pid}/{mid}"] = limit_int
                    limits[mid] = max(limits.get(mid, 0), limit_int)
        self._limit_cache = (now, limits)
        return limits

    @staticmethod
    def _usage_empty(available: bool = False) -> dict[str, Any]:
        return {
            "available": available,
            "active": None,
            "chats": [],
            "context_pct": None,
            "context_tokens": 0,
            "context_limit": DEFAULT_CONTEXT_LIMIT,
            "total_tokens": 0,
            "total_cost": 0.0,
            "chat_count": 0,
            "updated_at": time.time(),
        }

    def usage_summary(self, force: bool = False) -> dict[str, Any]:
        """Read real OpenCode chat context usage and cumulative token/cost totals."""
        db = self.paths.opencode_db()
        if not db.is_file():
            return self._usage_empty()
        try:
            stat = db.stat()
        except OSError:
            return self._usage_empty()
        now = time.time()
        if (
            not force
            and self._usage_cache
            and self._usage_cache[1] == stat.st_mtime_ns
            and self._usage_cache[2] == stat.st_size
            and now - self._usage_cache[0] < _USAGE_TTL
        ):
            return self._usage_cache[3]
        con = self._connect_db()
        if con is None:
            return self._usage_empty()
        token_cols = ("tokens_input", "tokens_output", "tokens_reasoning", "tokens_cache_read", "tokens_cache_write")
        try:
            cols = {str(row[1]) for row in con.execute("PRAGMA table_info(session_v2)").fetchall()}
            has_token_cols = all(name in cols for name in token_cols)
            selects = [
                "id", "title", "directory", "model", "time_created", "time_updated",
                "time_archived", "parent_id",
                "cost" if "cost" in cols else "0.0 AS cost",
            ]
            for name in token_cols:
                selects.append(f"{name}" if name in cols else f"0 AS {name}")
            for name in ("time_busy", "time_idle"):
                selects.append(name if name in cols else f"0 AS {name}")
            rows = con.execute(
                f"SELECT {', '.join(selects)} FROM session_v2 ORDER BY time_updated DESC"
            ).fetchall()
            limits = self._model_limits(con)
            total_tokens = 0
            total_cost = 0.0
            chat_count = 0
            chats: list[dict[str, Any]] = []
            for row in rows:
                if row["parent_id"]:
                    continue
                provider, model_id = _model_parts(row["model"])
                title = str(row["title"] or "")
                is_probe = title == PROBE_TITLE or model_id == "demo"
                row_total = sum(int(row[name] or 0) for name in token_cols)
                try:
                    row_cost = float(row["cost"] or 0.0)
                except (TypeError, ValueError):
                    row_cost = 0.0
                if not is_probe:
                    total_tokens += row_total
                    total_cost += row_cost
                    if row_total > 0:
                        chat_count += 1
                if row["time_archived"] or is_probe or len(chats) >= _USAGE_CHAT_LIMIT:
                    continue
                sid = str(row["id"] or "")
                if not sid:
                    continue
                try:
                    messages = con.execute(
                        "SELECT data FROM session_message WHERE session_id = ? AND type = 'assistant' "
                        "ORDER BY seq DESC LIMIT 80",
                        (sid,),
                    ).fetchall()
                except Exception:
                    continue
                context_tokens = None
                message_model: Any = None
                for msg in messages:
                    try:
                        payload = json.loads(msg["data"] or "{}")
                    except Exception:
                        continue
                    if not isinstance(payload, dict):
                        continue
                    tokens = _token_sum(payload.get("tokens"))
                    if tokens <= 0:
                        continue
                    context_tokens = tokens
                    message_model = payload.get("model")
                    break
                if context_tokens is None:
                    continue
                if not model_id and message_model:
                    provider, model_id = _model_parts(message_model)
                    if model_id == "demo":
                        continue
                key = f"{provider}/{model_id}" if provider and model_id else model_id
                limit = int(limits.get(key) or limits.get(model_id) or DEFAULT_CONTEXT_LIMIT)
                if limit <= 0:
                    limit = DEFAULT_CONTEXT_LIMIT
                pct = round((context_tokens / limit) * 100.0, 2)
                chats.append(
                    {
                        "id": sid,
                        "title": title or "Untitled chat",
                        "model": model_to_string(row["model"]) or (f"{provider}/{model_id}" if provider and model_id else model_id),
                        "provider": provider,
                        "model_id": model_id,
                        "percent": pct,
                        "tokens": context_tokens,
                        "limit": limit,
                        "total_tokens": row_total,
                        "cost": round(row_cost, 6),
                        "updated": int(row["time_updated"] or 0),
                        "active": int(row["time_busy"] or 0) > int(row["time_idle"] or 0),
                    }
                )
            if not has_token_cols:
                total_tokens = sum(int(chat["tokens"]) for chat in chats)
                chat_count = len(chats)
            active = chats[0] if chats else None
            summary = {
                "available": True,
                "active": active,
                "chats": chats,
                "context_pct": active["percent"] if active else None,
                "context_tokens": active["tokens"] if active else 0,
                "context_limit": active["limit"] if active else DEFAULT_CONTEXT_LIMIT,
                "total_tokens": total_tokens,
                "total_cost": round(total_cost, 6),
                "chat_count": chat_count,
                "updated_at": now,
            }
        except Exception as exc:
            summary = self._usage_empty()
            summary["error"] = str(exc)
        finally:
            con.close()
        self._usage_cache = (now, stat.st_mtime_ns, stat.st_size, summary)
        return summary

    def build_continuation_context(self, sid: str) -> dict[str, Any] | None:
        """Read compact handoff context from OpenCode's database (read-only)."""
        if not sid:
            return None
        info = self.session_info(sid)
        if not info:
            return None
        con = self._connect_db()
        if con is None:
            return None
        try:
            comp_rows = con.execute(
                "SELECT seq, data FROM session_message WHERE session_id = ? AND type = 'compaction' "
                "ORDER BY seq DESC LIMIT 24",
                (sid,),
            ).fetchall()
            comp_seq = 0
            summary = ""
            for row in comp_rows:
                try:
                    cdata = json.loads(row["data"] or "{}")
                except Exception:
                    continue
                status = str(cdata.get("status") or "").strip().lower()
                candidate = _clean_chat_text(cdata.get("summary") or "")
                if candidate and status not in ("failed", "error", "cancelled", "canceled"):
                    comp_seq = int(row["seq"] or 0)
                    summary = candidate
                    break
            if comp_seq:
                raw_rows = con.execute(
                    "SELECT seq, type, data FROM session_message WHERE session_id = ? AND seq > ? "
                    "AND type IN ('user', 'assistant') ORDER BY seq DESC LIMIT 160",
                    (sid, comp_seq),
                ).fetchall()
            else:
                raw_rows = con.execute(
                    "SELECT seq, type, data FROM session_message WHERE session_id = ? "
                    "AND type IN ('user', 'assistant') ORDER BY seq DESC LIMIT 160",
                    (sid,),
                ).fetchall()
            rows = list(reversed(raw_rows))
            turns: list[dict[str, str]] = []
            latest_request = ""
            for row in rows:
                try:
                    data = json.loads(row["data"] or "{}")
                except Exception:
                    continue
                kind = str(row["type"] or "")
                if kind == "user":
                    text = _clean_chat_text(data.get("text") or "")
                    if not text or _is_continue_prompt(text):
                        continue
                    turns.append({"role": "user", "text": text})
                    latest_request = text
                elif kind == "assistant":
                    if data.get("error"):
                        continue
                    text = _message_text(data)
                    if text:
                        turns.append({"role": "assistant", "text": text})
            if not latest_request:
                # The latest request may sit just outside the recent-message window.
                user_rows = con.execute(
                    "SELECT data FROM session_message WHERE session_id = ? AND type = 'user' "
                    "ORDER BY seq DESC LIMIT 80",
                    (sid,),
                ).fetchall()
                for row in user_rows:
                    try:
                        data = json.loads(row["data"] or "{}")
                    except Exception:
                        continue
                    text = _clean_chat_text(data.get("text") or "")
                    if text and not _is_continue_prompt(text):
                        latest_request = text
                        break
        except Exception:
            return None
        finally:
            con.close()

        summary_original = summary
        summary_work = _trim_block(summary, _CONTINUATION_SUMMARY_MAX)
        selected = turns[-_CONTINUATION_MESSAGES_MAX :]
        messages: list[dict[str, str]] = []
        for turn in selected:
            messages.append(
                {
                    "role": turn["role"],
                    "text": _trim_block(turn["text"], _CONTINUATION_MESSAGE_MAX, "…"),
                }
            )
        latest_original = latest_request
        latest_work = _trim_block(latest_original, _CONTINUATION_REQUEST_MAX, "…")
        context: dict[str, Any] = {
            "session_id": sid,
            "title": str(info.get("title") or "").strip() or "OpenCode chat",
            "directory": str(info.get("directory") or "").strip(),
            "model": str(info.get("model") or "").strip(),
            "used_compaction": bool(comp_seq),
            "compaction_seq": comp_seq,
            "summary": summary_work,
            "summary_chars": len(summary_original),
            "summary_truncated": len(summary_original) > len(summary_work),
            "messages": messages,
            "message_count": len(messages),
            "latest_request": latest_work,
            "latest_request_chars": len(latest_original),
            "latest_request_excerpt": _one_line_excerpt(latest_original, 220),
            "recent_excerpt": [
                {"role": t["role"], "text": _one_line_excerpt(t["text"], 180)}
                for t in turns[-3:]
            ],
        }
        context["prompt"] = build_continuation_prompt(context)
        context["prompt_chars"] = len(context["prompt"])
        return context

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

    def _handoff_session_id(self, title: str, since_ms: int, exclude_sid: str = "") -> str:
        con = self._connect_db()
        if con is None:
            return ""
        try:
            row = con.execute(
                "SELECT id FROM session_v2 WHERE title = ? AND time_created >= ? AND id <> ? "
                "AND COALESCE(fork_session_id, '') = '' ORDER BY time_created DESC LIMIT 1",
                (title, int(since_ms), exclude_sid),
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

    def _resume_free_limit_result(
        self,
        target: str,
        sid: str,
        assistant: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        info = assistant or {}
        retry_ms = 0
        try:
            retry_ms = int(info.get("retry_after_ms") or 0)
        except (TypeError, ValueError):
            retry_ms = 0
        created_ms = 0
        try:
            created_ms = int(info.get("created_ms") or 0)
        except (TypeError, ValueError):
            created_ms = 0
        if retry_ms > 0:
            back_at = ((created_ms if created_ms > 0 else now_ms()) + retry_ms) / 1000.0
        else:
            back_at = next_utc_midnight()
        return {
            "ok": False,
            "reason": "free-limit",
            "note": "free usage limit reached",
            "session_id": target,
            "forked": target != sid,
            "retry_after_ms": retry_ms,
            "back_at": back_at,
        }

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
                        result = self._resume_free_limit_result(target, sid, assistant)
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
                        result = self._resume_free_limit_result(target, sid, assistant)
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
            # A delivered continue may still be generating or running a tool
            # turn inside the CLI. Leave that CLI alive so the response can
            # finish; only kill failed or unconfirmed runs.
            delivered = bool(result and result.get("ok"))
            if not delivered and proc.poll() is None:
                self._kill_proc(proc)

        elapsed = round(time.time() - started, 2)
        tail = self._output_tail(out_path)
        if result is None:
            low = tail.lower()
            if "free usage limit" in low or "free-limit" in low or "freeusagelimit" in low:
                result = self._resume_free_limit_result(target, sid)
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

    def handoff_session(
        self,
        sid: str,
        model: str,
        proxy_port: int,
        *,
        timeout: float = 90.0,
    ) -> dict[str, Any]:
        """Create a brand-new top-level chat seeded with compact context from sid.

        Never forks. The fresh chat is asked only to confirm the handoff and
        restate the pending request, so it does not start work or use tools.
        """
        base: dict[str, Any] = {
            "ok": False,
            "reason": "error",
            "handoff": True,
            "session_id": "",
            "old_session_id": sid,
            "title": "",
            "context": {},
            "note": "",
        }
        cli = self.cli_path()
        if not cli:
            return {**base, "note": "OpenCode CLI not found"}
        context = self.build_continuation_context(sid)
        if not context:
            return {**base, "note": "Could not read session context from OpenCode's database"}
        public_context = _public_context(context)
        public_context["prompt_chars"] = int(context.get("prompt_chars") or 0)
        title = continuation_title(str(context.get("title") or sid))
        prompt = str(context.get("prompt") or build_continuation_prompt(context))
        base["title"] = title
        base["context"] = public_context
        info_dir = str(context.get("directory") or "").strip()
        cwd = Path(info_dir) if info_dir else self.paths.home
        if not cwd.is_dir():
            cwd = self.paths.home
        handoff_dir = self.paths.resume_dir()
        handoff_dir.mkdir(parents=True, exist_ok=True)
        out_path = handoff_dir / f"handoff-{sid}-{int(time.time() * 1000)}.log"
        args = [str(cli), "run", "--format", "json", "--title", title]
        if model:
            args += ["--model", model]
        args.append(prompt)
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
            return {**base, "note": f"could not start OpenCode: {exc}"}
        finally:
            if out_fh:
                out_fh.close()

        target = ""
        assistant: dict[str, Any] | None = None
        result: dict[str, Any] | None = None
        keep_alive = False

        def find_target() -> str:
            try:
                text = out_path.read_bytes()[-65536:].decode("utf-8", errors="replace")
            except OSError:
                text = ""
            for found in _SESSION_RE.findall(text):
                if found and found != sid:
                    return found
            return self._handoff_session_id(title, start_ms, sid)

        try:
            deadline = started + max(20.0, float(timeout))
            while time.time() < deadline:
                time.sleep(0.5)
                if not target:
                    target = find_target()
                    if target:
                        self.app.note_transient_session(target)
                if target:
                    assistant = self._assistant_result(target, start_ms)
                    if assistant:
                        keep_alive = assistant.get("verdict") == "works"
                        break
                if proc.poll() is not None:
                    time.sleep(0.8)
                    if not target:
                        target = find_target()
                        if target:
                            self.app.note_transient_session(target)
                    if target:
                        assistant = self._assistant_result(target, start_ms)
                        keep_alive = bool(assistant and assistant.get("verdict") == "works")
                    break
        finally:
            # The handoff chat may still be finishing its confirmation text;
            # let a working CLI exit on its own instead of truncating it.
            if not keep_alive and proc.poll() is None:
                self._kill_proc(proc)

        elapsed = round(time.time() - started, 2)
        tail = self._output_tail(out_path)
        if assistant:
            verdict = str(assistant.get("verdict") or "")
            if verdict == "works":
                result = {
                    "ok": True,
                    "reason": "ok",
                    "note": "fresh chat acknowledged the handoff",
                    "session_id": target,
                }
            elif verdict == "spent":
                created = int(assistant.get("created_ms") or 0) or now_ms()
                retry_ms = int(assistant.get("retry_after_ms") or 0)
                back_at = (created + retry_ms) / 1000.0 if retry_ms > 0 else next_utc_midnight()
                result = {
                    "ok": False,
                    "reason": "free-limit",
                    "note": "fresh chat hit the free usage limit",
                    "session_id": target,
                    "back_at": back_at,
                    "retry_after_ms": retry_ms,
                }
            else:
                result = {
                    "ok": False,
                    "reason": "error",
                    "note": str(assistant.get("note") or "fresh chat reported a model error")[:200],
                    "session_id": target,
                }
        if result is None:
            low = tail.lower()
            if "free usage limit" in low or "free-limit" in low or "freeusagelimit" in low:
                result = {
                    "ok": False,
                    "reason": "free-limit",
                    "note": "fresh chat hit the free usage limit",
                    "session_id": target,
                    "back_at": next_utc_midnight(),
                    "retry_after_ms": 0,
                }
            elif target:
                result = {
                    "ok": False,
                    "reason": "error",
                    "note": ("fresh chat did not confirm the handoff in time" if not tail else tail[:200]),
                    "session_id": target,
                }
            else:
                result = {
                    "ok": False,
                    "reason": "error",
                    "note": ("no fresh chat was created in time" if not tail else tail[:200]),
                    "session_id": "",
                }

        if result.get("ok"):
            if target:
                self.app.forget_transient_session(target)
        elif target:
            # Failed handoffs must never become new blocked-session entries.
            self.cleanup_probe(target)
        result.update(
            {
                "handoff": True,
                "title": title,
                "old_session_id": sid,
                "context": public_context,
                "elapsed": elapsed,
                "output_tail": tail,
            }
        )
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

    def open_chat(self, session_id: str) -> dict[str, Any]:
        sid = str(session_id or "").strip()
        if not sid:
            return {"ok": False, "message": "A chat id is required."}
        url = "opencode://session?id=" + urllib.parse.quote(sid, safe="")
        desktop = self.desktop_path()
        if desktop:
            env = self.proxy_env(self.app.proxy.port)
            try:
                kwargs: dict[str, Any] = {"env": env, "close_fds": True}
                if sys.platform == "win32":
                    kwargs["creationflags"] = DETACHED_PROCESS
                subprocess.Popen([str(desktop), url], **kwargs)
                return {"ok": True, "message": "Opened the active chat in OpenCode."}
            except Exception:
                pass
        try:
            if sys.platform == "win32" and hasattr(os, "startfile"):
                os.startfile(url)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", url], close_fds=True)
            else:
                subprocess.Popen(["xdg-open", url], close_fds=True)
            return {"ok": True, "message": "Opened the active chat in OpenCode."}
        except Exception as exc:
            return {"ok": False, "message": f"Could not open the chat in OpenCode: {exc}"}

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
