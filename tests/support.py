"""Shared test helpers: temp environment, OpenCode DB fixtures, fake servers."""
from __future__ import annotations

import base64
import json
import os
import select
import socket
import socketserver
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from couchhop.paths import Paths  # noqa: E402


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def model_json(provider: str = "opencode", model_id: str = "deepseek-v4.1-flash-free", variant: str = "max") -> str:
    return json.dumps({"id": model_id, "providerID": provider, "variant": variant})


def create_opencode_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS session_v2 (
            id TEXT PRIMARY KEY,
            title TEXT,
            directory TEXT,
            model TEXT,
            time_created INTEGER,
            time_updated INTEGER,
            time_archived INTEGER,
            parent_id TEXT,
            fork_session_id TEXT
        );
        CREATE TABLE IF NOT EXISTS session_message (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            seq INTEGER,
            type TEXT,
            time_created INTEGER,
            data TEXT
        );
        """
    )
    con.commit()
    return con


def add_session(
    con: sqlite3.Connection,
    sid: str,
    title: str = "Test session",
    directory: str = "C:/work/project",
    model: str | None = None,
    *,
    time_created: int | None = None,
    time_archived: int | None = None,
    fork_session_id: str = "",
    parent_id: str = "",
) -> None:
    now_ms = int(time.time() * 1000) if time_created is None else int(time_created)
    con.execute(
        "INSERT OR REPLACE INTO session_v2 "
        "(id, title, directory, model, time_created, time_updated, time_archived, parent_id, fork_session_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (sid, title, directory, model if model is not None else model_json(), now_ms, now_ms, time_archived, parent_id, fork_session_id),
    )
    con.commit()


def add_message(
    con: sqlite3.Connection,
    sid: str,
    msg_type: str,
    data: dict[str, Any],
    *,
    time_created: int | None = None,
    seq: int | None = None,
) -> int:
    if seq is None:
        row = con.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM session_message").fetchone()
        seq = int(row["m"] or 0) + 1
    ts = int(time.time() * 1000) if time_created is None else int(time_created)
    con.execute(
        "INSERT INTO session_message (session_id, seq, type, time_created, data) VALUES (?, ?, ?, ?, ?)",
        (sid, int(seq), msg_type, ts, json.dumps(data)),
    )
    con.commit()
    return int(seq)


def free_limit_error(retry_ms: int = 3600000, message: str = "Free usage limit reached") -> dict[str, Any]:
    return {
        "error": {
            "type": "provider.free-limit",
            "message": message,
            "retryAfterMs": retry_ms,
        }
    }


def assistant_ok(text: str = "OK") -> dict[str, Any]:
    return {
        "model": {"id": "deepseek-v4.1-flash-free", "providerID": "opencode", "variant": "max"},
        "content": [{"type": "text", "text": text}],
        "tokens": {"input": 10, "output": 3},
    }


class FakeStartupRegistry:
    """In-memory stand-in for startup.RunRegistry (never touches the real Run key)."""

    def __init__(self, *, supported: bool = True, value: str = "", fail: bool = False) -> None:
        self.supported = bool(supported)
        self.value = str(value or "")
        self.fail = bool(fail)
        self.calls: list[tuple[str, str]] = []

    def read(self) -> tuple[bool, str]:
        self.calls.append(("read", ""))
        if self.fail:
            return False, "Could not read the Windows startup entry."
        return True, self.value

    def write(self, command: str) -> tuple[bool, str]:
        self.calls.append(("write", str(command)))
        if self.fail:
            return False, "Could not update the Windows startup entry."
        self.value = str(command)
        return True, ""

    def delete(self) -> tuple[bool, str]:
        self.calls.append(("delete", ""))
        if self.fail:
            return False, "Could not update the Windows startup entry."
        self.value = ""
        return True, ""


class TempEnvTestCase(unittest.TestCase):
    """Runs each test with isolated CouchHop and OpenCode paths."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="couchhop-test-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.service_json = self.tmp / "opencode-config" / "service.json"
        self.db_path = self.tmp / "opencode" / "opencode.db"
        self.log_path = self.tmp / "opencode" / "log" / "opencode.log"
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        env = {
            "COUCHHOP_HOME": str(self.tmp / "couchhop-home"),
            "COUCHHOP_SERVICE_JSON": str(self.service_json),
            "COUCHHOP_OPENCODE_DB": str(self.db_path),
            "COUCHHOP_OPENCODE_LOG": str(self.log_path),
            "COUCHHOP_SKIP_WARP_INSTALL": "1",
            "COUCHHOP_DISABLE_SERVICE_RESTART": "1",
        }
        patcher = mock.patch.dict(os.environ, env, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.paths = Paths()

    def write_service(self, data: dict[str, Any]) -> None:
        self.service_json.parent.mkdir(parents=True, exist_ok=True)
        self.service_json.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def read_service(self) -> dict[str, Any]:
        return json.loads(self.service_json.read_text(encoding="utf-8"))

    def make_app(self, *, start_proxy: bool = False, startup_registry: Any = None):
        from couchhop.app import CouchHopApp

        registry = startup_registry if startup_registry is not None else FakeStartupRegistry()
        app = CouchHopApp(
            paths=Paths(),
            ui_port=free_port(),
            proxy_port=free_port(),
            startup_registry=registry,
        )
        self.addCleanup(self._stop_app, app)
        if start_proxy:
            app.proxy.start()
        return app

    @staticmethod
    def _stop_app(app: Any) -> None:
        try:
            app.stop()
        except Exception:
            pass


# --------------------------------------------------------------------------- servers
def relay_sockets(a: socket.socket, b: socket.socket, timeout: float = 15.0) -> None:
    open_read = {a, b}
    deadline = time.time() + timeout
    while open_read and time.time() < deadline:
        try:
            readable, _, _ = select.select(list(open_read), [], [], 0.5)
        except OSError:
            break
        for sock in readable:
            try:
                chunk = sock.recv(65536)
            except OSError:
                chunk = b""
            if not chunk:
                open_read.discard(sock)
                other = b if sock is a else a
                try:
                    other.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                continue
            other = b if sock is a else a
            try:
                other.sendall(chunk)
            except OSError:
                return
    for sock in (a, b):
        try:
            sock.close()
        except OSError:
            pass


class _Server:
    def __init__(self, server: socketserver.BaseServer, thread: threading.Thread) -> None:
        self.server = server
        self.thread = thread

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])

    def close(self) -> None:
        try:
            self.server.shutdown()
        except Exception:
            pass
        try:
            self.server.server_close()
        except Exception:
            pass
        self.thread.join(timeout=3.0)


class _ThreadingTCP(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _start_server(server: socketserver.BaseServer) -> _Server:
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    return _Server(server, thread)


class _EchoHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(10.0)
        while True:
            try:
                data = self.request.recv(65536)
            except OSError:
                break
            if not data:
                break
            self.request.sendall(b"echo:" + data)


def start_echo_server() -> _Server:
    return _start_server(_ThreadingTCP(("127.0.0.1", 0), _EchoHandler))


class _OriginHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        body = b"hello-origin"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)


def start_origin_http() -> _Server:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _OriginHandler)
    server.daemon_threads = True
    return _start_server(server)


def _read_head(sock: socket.socket) -> tuple[bytes, bytes]:
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(8192)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > 65536:
            break
    idx = buf.find(b"\r\n\r\n")
    if idx == -1:
        return bytes(buf), b""
    return bytes(buf[:idx]), bytes(buf[idx + 4 :])


class _FakeHTTPProxyHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        owner: FakeHTTPProxy = self.server.owner  # type: ignore[attr-defined]
        self.request.settimeout(10.0)
        head, rest = _read_head(self.request)
        if not head:
            return
        lines = head.split(b"\r\n")
        request_line = lines[0].decode("latin-1")
        method, target, _version = request_line.split(" ", 2)
        headers = {}
        for line in lines[1:]:
            if b":" in line:
                k, v = line.split(b":", 1)
                headers[k.strip().decode("latin-1").lower()] = v.strip().decode("latin-1")
        auth = headers.get("proxy-authorization", "")
        with owner.lock:
            owner.requests.append(
                {
                    "method": method,
                    "target": target,
                    "auth": auth,
                    "headers": headers,
                }
            )
        if owner.require_auth:
            expected = "Basic " + base64.b64encode(
                f"{owner.require_auth[0]}:{owner.require_auth[1]}".encode("utf-8")
            ).decode("ascii")
            if auth != expected:
                self.request.sendall(
                    b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                    b"Proxy-Authenticate: Basic realm=\"test\"\r\n"
                    b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                )
                return
        if method.upper() == "CONNECT":
            host, port_s = target.rsplit(":", 1)
            try:
                upstream = socket.create_connection((host, int(port_s)), timeout=5.0)
            except OSError:
                self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return
            self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if rest:
                upstream.sendall(rest)
            relay_sockets(self.request, upstream)
            return
        # Plain HTTP proxy request: only absolute http:// URLs are supported here.
        from urllib.parse import urlsplit

        parsed = urlsplit(target)
        if parsed.scheme != "http" or not parsed.hostname:
            self.request.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        try:
            upstream = socket.create_connection((parsed.hostname, parsed.port or 80), timeout=5.0)
        except OSError:
            self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            return
        out = [f"{method} {path} HTTP/1.1".encode("latin-1")]
        for line in lines[1:]:
            low = line.split(b":", 1)[0].strip().lower()
            if low in (b"proxy-authorization", b"proxy-connection"):
                continue
            out.append(line)
        out.append(b"Connection: close")
        upstream.sendall(b"\r\n".join(out) + b"\r\n\r\n" + rest)
        relay_sockets(self.request, upstream)


class FakeHTTPProxy:
    def __init__(self, require_auth: tuple[str, str] | None = None) -> None:
        self.require_auth = require_auth
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self._server = _start_server(_ThreadingTCP(("127.0.0.1", 0), _FakeHTTPProxyHandler))
        self._server.server.owner = self  # type: ignore[attr-defined]

    @property
    def port(self) -> int:
        return self._server.port

    def close(self) -> None:
        self._server.close()


class _FakeSOCKS5Handler(socketserver.BaseRequestHandler):
    def _recv(self, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = self.request.recv(n - len(data))
            if not chunk:
                raise ConnectionError("client closed")
            data += chunk
        return data

    def handle(self) -> None:
        owner: FakeSOCKS5 = self.server.owner  # type: ignore[attr-defined]
        self.request.settimeout(10.0)
        try:
            ver, nmethods = self._recv(2)
            methods = self._recv(nmethods)
            if ver != 5:
                return
            want_auth = bool(owner.username or owner.password)
            if want_auth:
                if 0x02 not in methods:
                    self.request.sendall(b"\x05\xff")
                    return
                self.request.sendall(b"\x05\x02")
                _aver, ulen = self._recv(2)
                user = self._recv(ulen).decode("utf-8")
                (plen,) = self._recv(1)
                password = self._recv(plen).decode("utf-8")
                ok = user == owner.username and password == owner.password
                with owner.lock:
                    owner.auth_attempts.append((user, password))
                if not ok:
                    self.request.sendall(b"\x01\x01")
                    return
                self.request.sendall(b"\x01\x00")
            else:
                if 0x00 not in methods:
                    self.request.sendall(b"\x05\xff")
                    return
                self.request.sendall(b"\x05\x00")

            ver, cmd, _rsv, atyp = self._recv(4)
            if ver != 5 or cmd != 1:
                self.request.sendall(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
                return
            if atyp == 1:
                host = socket.inet_ntoa(self._recv(4))
            elif atyp == 3:
                (ln,) = self._recv(1)
                host = self._recv(ln).decode("idna")
            elif atyp == 4:
                host = socket.inet_ntop(socket.AF_INET6, self._recv(16))
            else:
                self.request.sendall(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
                return
            (port,) = __import__("struct").unpack("!H", self._recv(2))
            with owner.lock:
                owner.requests.append((host, port))
            try:
                upstream = socket.create_connection((host, port), timeout=5.0)
            except OSError:
                self.request.sendall(b"\x05\x05\x00\x01\x00\x00\x00\x00\x00\x00")
                return
            self.request.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
            relay_sockets(self.request, upstream)
        except (OSError, ConnectionError):
            return


class FakeSOCKS5:
    def __init__(self, username: str = "", password: str = "") -> None:
        self.username = username
        self.password = password
        self.requests: list[tuple[str, int]] = []
        self.auth_attempts: list[tuple[str, str]] = []
        self.lock = threading.Lock()
        self._server = _start_server(_ThreadingTCP(("127.0.0.1", 0), _FakeSOCKS5Handler))
        self._server.server.owner = self  # type: ignore[attr-defined]

    @property
    def port(self) -> int:
        return self._server.port

    def close(self) -> None:
        self._server.close()
