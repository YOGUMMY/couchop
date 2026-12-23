"""Small shared helpers: JSON, subprocesses, redaction, proxy URLs, time."""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable

from . import __version__

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
CREATE_NEW_CONSOLE = 0x00000010 if sys.platform == "win32" else 0
DETACHED_PROCESS = 0x00000008 if sys.platform == "win32" else 0

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_URL_CRED_RE = re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)(?P<cred>[^/@\s]+)@")
_SECRET_LINE_RE = re.compile(
    r"(?i)(password|passwd|secret|token|api[_-]?key|authorization)\s*[:=]\s*(\"[^\"]*\"|'[^']*'|\S+)"
)


def now() -> float:
    return time.time()


def now_ms() -> int:
    return int(time.time() * 1000)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def atomic_write_json(path: Path, data: Any, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    text = json.dumps(data, indent=2, ensure_ascii=False)
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.write("\n")
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        if mode is not None:
            try:
                os.chmod(tmp, mode)
            except OSError:
                pass
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def redact_url(url: Any) -> str:
    """Hide credentials embedded in a URL."""
    s = str(url or "")
    return _URL_CRED_RE.sub(lambda m: f"{m.group('scheme')}***@", s)


def redact_text(text: Any) -> str:
    """Best-effort redaction for log lines and error messages."""
    s = redact_url(text)
    s = _SECRET_LINE_RE.sub(lambda m: f"{m.group(1)}=<redacted>", s)
    return s


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def run_cmd(
    args: Iterable[str],
    *,
    timeout: float = 15.0,
    env: dict[str, str] | None = None,
    cwd: str | os.PathLike[str] | None = None,
    creationflags: int | None = None,
    input_text: str | None = None,
) -> tuple[int, str, str]:
    """Run a command without showing a console window on Windows."""
    cmd = [str(a) for a in args]
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
        "env": env,
        "cwd": str(cwd) if cwd else None,
        "stdin": subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW if creationflags is None else creationflags
    try:
        proc = subprocess.run(cmd, **kwargs)
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
        err = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
        return 124, out, (err + f"\nTimed out after {timeout:g}s").strip()
    except FileNotFoundError as exc:
        return 127, "", str(exc)
    except OSError as exc:
        return 126, "", str(exc)


def run_warp(warp_bin: str | os.PathLike[str] | None, args: Iterable[str], timeout: float = 12.0) -> tuple[int, str, str]:
    """Invoke warp-cli, retrying with --accept-tos if it asks for terms acceptance."""
    if not warp_bin:
        return 127, "", "warp-cli not found"
    rc, out, err = run_cmd([str(warp_bin), *args], timeout=timeout)
    combined = f"{out}\n{err}".lower()
    if rc != 0 and ("terms" in combined or "accept-tos" in combined or "consent" in combined):
        rc, out2, err2 = run_cmd([str(warp_bin), "--accept-tos", *args], timeout=timeout)
        return rc, out2, err2
    return rc, out, err


def port_open(host: str, port: int, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def parse_host_port(target: str, default_port: int = 80) -> tuple[str, int]:
    """Parse 'host:port', '[::1]:443', or 'host'."""
    target = (target or "").strip()
    if target.startswith("["):
        end = target.find("]")
        if end == -1:
            raise ValueError("invalid IPv6 host")
        host = target[1:end]
        rest = target[end + 1 :]
        if rest.startswith(":"):
            return host, int(rest[1:])
        return host, default_port
    if target.count(":") == 1:
        host, port_s = target.rsplit(":", 1)
        return host, int(port_s)
    return target, default_port


def parse_proxy_url(url: str) -> dict[str, Any]:
    """Parse http(s):// or socks5(h):// proxy URLs. Raises ValueError when invalid."""
    raw = (url or "").strip()
    if not raw:
        raise ValueError("proxy URL is empty")
    if "://" not in raw:
        raw = "http://" + raw
    parsed = urllib.parse.urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme in ("socks5h",):
        scheme = "socks5"
    if scheme not in ("http", "https", "socks5"):
        raise ValueError("use an http://, https://, or socks5:// proxy URL")
    if not parsed.hostname:
        raise ValueError("proxy URL has no host")
    try:
        port = parsed.port or (1080 if scheme == "socks5" else 8080)
    except ValueError as exc:
        raise ValueError("proxy URL has an invalid port") from exc
    if not (1 <= port <= 65535):
        raise ValueError("proxy port is out of range")
    return {
        "scheme": scheme,
        "host": parsed.hostname,
        "port": port,
        "username": urllib.parse.unquote(parsed.username or ""),
        "password": urllib.parse.unquote(parsed.password or ""),
        "url": raw,
    }


def proxy_url_for_port(port: int) -> str:
    return f"http://127.0.0.1:{int(port)}"


def next_utc_midnight(ts: float | None = None) -> float:
    """Next 00:05 UTC, used as a conservative fallback when retryAfterMs is absent."""
    t = time.time() if ts is None else float(ts)
    day = 86400
    return (int(t // day) + 1) * day + 300


def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {sec:02d}s" if sec else f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes:02d}m"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours:02d}h"


def format_clock(ts: float | None) -> str:
    if not ts:
        return "—"
    try:
        return time.strftime("%H:%M", time.localtime(float(ts)))
    except (OverflowError, OSError, ValueError):
        return "—"


def format_datetime(ts: float | None) -> str:
    if not ts:
        return "—"
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))
    except (OverflowError, OSError, ValueError):
        return "—"


def tail_text(path: Path, max_bytes: int = 65536) -> str:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            return fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def http_get_via_proxy(proxy_url: str, url: str, timeout: float = 12.0) -> tuple[int, str]:
    """GET a URL through an explicit HTTP proxy (ignores environment proxies)."""
    handler = urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
    opener = urllib.request.build_opener(handler)
    req = urllib.request.Request(url, headers={"User-Agent": f"CouchHop/{__version__}", "Accept": "*/*"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read(262144).decode("utf-8", errors="replace")
            return int(resp.status), body
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read(8192).decode("utf-8", errors="replace")
        except Exception:
            pass
        return int(exc.code), body
    except Exception as exc:
        raise RuntimeError(str(exc)) from exc


def clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))
