"""A small local HTTP proxy that forwards through the active egress lane.

Supports:
  * CONNECT tunnels (HTTPS)
  * plain HTTP proxy requests
  * upstream HTTP(S) proxies with optional Basic auth
  * upstream SOCKS5 proxies with optional username/password auth
  * direct connections

Only binds to 127.0.0.1. The upstream is resolved per connection, so switching
lanes in the UI takes effect immediately without restarting OpenCode.
"""
from __future__ import annotations

import base64
import ipaddress
import select
import socket
import socketserver
import struct
import threading
import time
import urllib.parse
from typing import Any, Callable


class ProxyError(Exception):
    pass


class _ThreadingServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 128


class _ProxyHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        owner: LocalProxy = self.server.owner  # type: ignore[attr-defined]
        owner._handle_client(self.request)


class LocalProxy:
    def __init__(
        self,
        host: str,
        port: int,
        upstream_provider: Callable[[], dict[str, Any]],
        events: Any = None,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.upstream_provider = upstream_provider
        self.events = events
        self._server: _ThreadingServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._stats: dict[str, Any] = {
            "active": 0,
            "total": 0,
            "errors": 0,
            "bytes_up": 0,
            "bytes_down": 0,
            "last_error": "",
            "last_at": 0.0,
            "started_at": 0.0,
        }
        self._last_error_emit = 0.0
        self._last_error_msg = ""

    # ------------------------------------------------------------------ lifecycle
    @property
    def running(self) -> bool:
        return self._server is not None

    def start(self) -> None:
        with self._lock:
            if self._server is not None:
                return
            server = _ThreadingServer((self.host, self.port), _ProxyHandler)
            server.owner = self  # type: ignore[attr-defined]
            self.port = int(server.server_address[1])
            self._server = server
            self._stats["started_at"] = time.time()
            self._thread = threading.Thread(target=server.serve_forever, name="couchhop-proxy", daemon=True)
            self._thread.start()
        if self.events:
            self.events.emit("ok", "proxy", f"Local proxy listening on {self.host}:{self.port}")

    def stop(self) -> None:
        with self._lock:
            server = self._server
            self._server = None
            thread = self._thread
            self._thread = None
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            out = dict(self._stats)
        out["running"] = self.running
        out["port"] = self.port
        out["host"] = self.host
        return out

    # ------------------------------------------------------------------ stats
    def _inc(self, key: str, amount: int = 1) -> None:
        with self._lock:
            self._stats[key] = int(self._stats.get(key, 0)) + amount

    def _record_error(self, message: str) -> None:
        now = time.time()
        msg = str(message)[:300]
        with self._lock:
            self._stats["errors"] = int(self._stats.get("errors", 0)) + 1
            self._stats["last_error"] = msg
            self._stats["last_at"] = now
        if self.events and (msg != self._last_error_msg or now - self._last_error_emit > 5.0):
            self._last_error_msg = msg
            self._last_error_emit = now
            self.events.emit("warn", "proxy", f"Proxy error: {msg}")

    # ------------------------------------------------------------------ client handling
    def _handle_client(self, client: socket.socket) -> None:
        upstream: socket.socket | None = None
        self._inc("total")
        self._inc("active")
        try:
            client.settimeout(25.0)
            try:
                head, rest = self._read_http_head(client)
            except ProxyError as exc:
                self._send_error(client, 400, str(exc))
                self._record_error(str(exc))
                return
            if not head:
                return
            lines = head.split(b"\r\n")
            try:
                request_line = lines[0].decode("latin-1")
                method, target, version = request_line.split(" ", 2)
            except Exception:
                self._send_error(client, 400, "Malformed request line")
                self._record_error("malformed request line")
                return
            header_lines = [ln for ln in lines[1:] if ln]
            if method.upper() == "CONNECT":
                upstream = self._handle_connect(client, target)
            else:
                upstream = self._handle_http(client, method, target, version, header_lines, rest)
        except ProxyError as exc:
            self._send_error(client, 502, str(exc))
            self._record_error(str(exc))
        except OSError as exc:
            self._record_error(f"socket error: {exc}")
            try:
                self._send_error(client, 502, f"Proxy connection failed: {exc}")
            except OSError:
                pass
        except Exception as exc:  # never let a handler thread die silently
            self._record_error(f"unexpected proxy error: {type(exc).__name__}: {exc}")
            try:
                self._send_error(client, 500, "Internal proxy error")
            except OSError:
                pass
        finally:
            if upstream is not None:
                try:
                    upstream.close()
                except OSError:
                    pass
            self._inc("active", -1)

    def _upstream(self) -> dict[str, Any]:
        try:
            up = self.upstream_provider()
        except Exception as exc:
            raise ProxyError(f"Could not resolve egress lane: {exc}") from exc
        if not isinstance(up, dict):
            raise ProxyError("Egress lane returned no upstream")
        if up.get("kind") == "error":
            raise ProxyError(str(up.get("message") or "Egress lane is not available"))
        return up

    # ------------------------------------------------------------------ CONNECT
    def _handle_connect(self, client: socket.socket, target: str) -> socket.socket:
        try:
            host, port = self._parse_target(target, 443)
        except ValueError as exc:
            raise ProxyError(f"Invalid CONNECT target: {target}") from exc
        up = self._upstream()
        upstream = self._open_tunnel(up, host, port)
        try:
            client.sendall(b"HTTP/1.1 200 Connection Established\r\nProxy-Agent: CouchHop\r\n\r\n")
        except OSError:
            upstream.close()
            raise
        self._pipe(client, upstream)
        return upstream

    # ------------------------------------------------------------------ plain HTTP
    def _handle_http(
        self,
        client: socket.socket,
        method: str,
        target: str,
        version: str,
        header_lines: list[bytes],
        rest: bytes,
    ) -> socket.socket:
        headers = self._header_map(header_lines)
        if target.startswith("/"):
            host_header = headers.get("host", "")
            if not host_header:
                raise ProxyError("HTTP proxy request has no Host header")
            target = f"http://{host_header}{target}"
        parsed = urllib.parse.urlsplit(target)
        scheme = (parsed.scheme or "http").lower()
        if scheme not in ("http", "https"):
            raise ProxyError(f"Unsupported URL scheme: {scheme}")
        if not parsed.hostname:
            raise ProxyError("HTTP proxy request has no host")
        if scheme == "https":
            raise ProxyError("Use CONNECT for HTTPS requests")
        host = parsed.hostname
        try:
            port = parsed.port or 80
        except ValueError as exc:
            raise ProxyError("Invalid port in request URL") from exc

        up = self._upstream()
        kind = up.get("kind")
        if kind == "http":
            upstream = self._connect_tcp(str(up["host"]), int(up["port"]))
            try:
                lines = [f"{method} {target} {version}".encode("latin-1")]
                for ln in header_lines:
                    low = ln.split(b":", 1)[0].strip().lower()
                    if low in (b"proxy-authorization", b"proxy-connection"):
                        continue
                    lines.append(ln)
                auth = self._basic_auth(up)
                if auth:
                    lines.append(b"Proxy-Authorization: Basic " + auth)
                lines.append(b"Proxy-Connection: keep-alive")
                lines.append(b"Connection: close")
                upstream.sendall(b"\r\n".join(lines) + b"\r\n\r\n" + rest)
            except OSError:
                upstream.close()
                raise
            self._pipe(client, upstream)
            return upstream

        if kind not in ("direct", "socks5"):
            raise ProxyError(f"Unsupported upstream kind: {kind}")
        upstream = self._open_tunnel(up, host, port)
        try:
            origin = parsed.path or "/"
            if parsed.query:
                origin += "?" + parsed.query
            lines = [f"{method} {origin} {version}".encode("latin-1")]
            for ln in header_lines:
                low = ln.split(b":", 1)[0].strip().lower()
                if low in (b"proxy-authorization", b"proxy-connection", b"connection"):
                    continue
                lines.append(ln)
            lines.append(b"Connection: close")
            upstream.sendall(b"\r\n".join(lines) + b"\r\n\r\n" + rest)
        except OSError:
            upstream.close()
            raise
        self._pipe(client, upstream)
        return upstream

    # ------------------------------------------------------------------ upstream connect
    def _open_tunnel(self, up: dict[str, Any], host: str, port: int) -> socket.socket:
        kind = up.get("kind")
        if kind == "direct":
            return self._connect_tcp(host, port)
        if kind == "http":
            sock = self._connect_tcp(str(up["host"]), int(up["port"]))
            try:
                authority = self._authority(host, port)
                lines = [
                    f"CONNECT {authority} HTTP/1.1".encode("latin-1"),
                    f"Host: {authority}".encode("latin-1"),
                    b"Proxy-Connection: keep-alive",
                ]
                auth = self._basic_auth(up)
                if auth:
                    lines.append(b"Proxy-Authorization: Basic " + auth)
                sock.sendall(b"\r\n".join(lines) + b"\r\n\r\n")
                head, _rest = self._read_http_head(sock)
                if not head:
                    raise ProxyError("Upstream HTTP proxy closed the connection")
                status_line = head.split(b"\r\n", 1)[0].decode("latin-1", "replace")
                parts = status_line.split(" ", 2)
                code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
                if code != 200:
                    raise ProxyError(f"Upstream HTTP proxy refused CONNECT ({status_line[:120]})")
                return sock
            except Exception:
                sock.close()
                raise
        if kind == "socks5":
            sock = self._connect_tcp(str(up["host"]), int(up["port"]))
            try:
                self._socks5_connect(sock, host, port, str(up.get("username") or ""), str(up.get("password") or ""))
                return sock
            except Exception:
                sock.close()
                raise
        raise ProxyError(f"Unsupported upstream kind: {kind}")

    def _connect_tcp(self, host: str, port: int, timeout: float = 15.0) -> socket.socket:
        try:
            sock = socket.create_connection((host, int(port)), timeout=timeout)
            sock.settimeout(30.0)
            return sock
        except OSError as exc:
            raise ProxyError(f"Could not connect to {host}:{port}: {exc}") from exc

    @staticmethod
    def _basic_auth(up: dict[str, Any]) -> bytes:
        user = str(up.get("username") or "")
        password = str(up.get("password") or "")
        if not user and not password:
            return b""
        return base64.b64encode(f"{user}:{password}".encode("utf-8"))

    # ------------------------------------------------------------------ SOCKS5 client
    def _socks5_connect(self, sock: socket.socket, host: str, port: int, username: str, password: str) -> None:
        methods = [0x00, 0x02] if (username or password) else [0x00]
        sock.sendall(b"\x05" + bytes([len(methods)]) + bytes(methods))
        ver, method = self._recv_exact(sock, 2)
        if ver != 5:
            raise ProxyError("Upstream SOCKS5 proxy sent an invalid greeting")
        if method == 0xFF:
            raise ProxyError("Upstream SOCKS5 proxy rejected authentication methods")
        if method == 0x02:
            u = username.encode("utf-8")
            p = password.encode("utf-8")
            if len(u) > 255 or len(p) > 255:
                raise ProxyError("SOCKS5 credentials are too long")
            sock.sendall(b"\x01" + bytes([len(u)]) + u + bytes([len(p)]) + p)
            _aver, status = self._recv_exact(sock, 2)
            if status != 0:
                raise ProxyError("Upstream SOCKS5 proxy authentication failed")
        elif method != 0x00:
            raise ProxyError(f"Upstream SOCKS5 proxy chose unsupported auth method {method}")

        try:
            ip = ipaddress.ip_address(host)
            if ip.version == 4:
                addr = b"\x01" + ip.packed
            else:
                addr = b"\x04" + ip.packed
        except ValueError:
            raw = host.encode("idna")
            if len(raw) > 255:
                raise ProxyError("Hostname is too long for SOCKS5")
            addr = b"\x03" + bytes([len(raw)]) + raw
        sock.sendall(b"\x05\x01\x00" + addr + struct.pack("!H", int(port)))
        ver, rep, _rsv, atyp = self._recv_exact(sock, 4)
        if ver != 5:
            raise ProxyError("Upstream SOCKS5 proxy sent an invalid reply")
        if rep != 0:
            reasons = {
                1: "general failure",
                2: "connection not allowed",
                3: "network unreachable",
                4: "host unreachable",
                5: "connection refused",
                6: "TTL expired",
                7: "command not supported",
                8: "address type not supported",
            }
            raise ProxyError(f"Upstream SOCKS5 proxy could not connect: {reasons.get(rep, f'code {rep}')}")
        if atyp == 1:
            self._recv_exact(sock, 4)
        elif atyp == 4:
            self._recv_exact(sock, 16)
        elif atyp == 3:
            (ln,) = self._recv_exact(sock, 1)
            self._recv_exact(sock, ln)
        else:
            raise ProxyError("Upstream SOCKS5 proxy sent an unknown address type")
        self._recv_exact(sock, 2)

    @staticmethod
    def _recv_exact(sock: socket.socket, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ProxyError("Upstream proxy closed the connection during handshake")
            buf += chunk
        return buf

    # ------------------------------------------------------------------ pipe
    def _pipe(self, a: socket.socket, b: socket.socket) -> None:
        open_read = {a, b}
        last = time.time()
        while open_read:
            try:
                readable, _, _ = select.select(list(open_read), [], [], 30.0)
            except (OSError, ValueError):
                break
            if not readable:
                if time.time() - last > 120.0:
                    break
                continue
            for s in readable:
                try:
                    data = s.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    open_read.discard(s)
                    other = b if s is a else a
                    try:
                        other.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    continue
                other = b if s is a else a
                try:
                    other.sendall(data)
                except OSError:
                    return
                last = time.time()
                if s is a:
                    self._inc("bytes_up", len(data))
                else:
                    self._inc("bytes_down", len(data))

    # ------------------------------------------------------------------ parsing helpers
    @staticmethod
    def _read_http_head(sock: socket.socket) -> tuple[bytes, bytes]:
        buf = bytearray()
        while True:
            chunk = sock.recv(8192)
            if not chunk:
                if not buf:
                    return b"", b""
                raise ProxyError("Connection closed before HTTP headers were complete")
            buf.extend(chunk)
            idx = buf.find(b"\r\n\r\n")
            if idx != -1:
                return bytes(buf[:idx]), bytes(buf[idx + 4 :])
            if len(buf) > 65536:
                raise ProxyError("HTTP headers are too large")

    @staticmethod
    def _header_map(header_lines: list[bytes]) -> dict[str, str]:
        out: dict[str, str] = {}
        for ln in header_lines:
            if b":" in ln:
                k, v = ln.split(b":", 1)
                out[k.strip().decode("latin-1").lower()] = v.strip().decode("latin-1")
        return out

    @staticmethod
    def _parse_target(target: str, default_port: int) -> tuple[str, int]:
        target = target.strip()
        if target.startswith("["):
            end = target.find("]")
            if end == -1:
                raise ValueError("invalid IPv6 target")
            host = target[1:end]
            rest = target[end + 1 :]
            if rest.startswith(":"):
                return host, int(rest[1:])
            return host, default_port
        if target.count(":") == 1:
            host, port_s = target.rsplit(":", 1)
            return host, int(port_s)
        return target, default_port

    @staticmethod
    def _authority(host: str, port: int) -> str:
        if ":" in host and not host.startswith("["):
            return f"[{host}]:{port}"
        return f"{host}:{port}"

    @staticmethod
    def _send_error(client: socket.socket, status: int, message: str) -> None:
        reasons = {400: "Bad Request", 500: "Internal Server Error", 502: "Bad Gateway"}
        reason = reasons.get(status, "Error")
        body = f"CouchHop proxy: {message}\n".encode("utf-8", "replace")
        try:
            client.sendall(
                f"HTTP/1.1 {status} {reason}\r\n"
                "Content-Type: text/plain; charset=utf-8\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n"
                "Proxy-Agent: CouchHop\r\n\r\n".encode("latin-1")
                + body
            )
        except OSError:
            pass
