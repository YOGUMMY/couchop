"""Local HTTP/CONNECT proxy on 127.0.0.1. OpenCode traffic goes out through WARP, or not at all."""

from __future__ import annotations

import select
import socket
import socketserver
import threading
import time
import urllib.parse

from . import config, util, warp

IDLE_TIMEOUT = 900.0  # long-thinking models can be quiet for minutes
NO_REAL_IP_REASON = "couchhop: WARP is not carrying OpenCode traffic right now - retry in a moment"
PINNED_RETRY_DEADLINE = 30.0
PINNED_SOCKS_TIMEOUT = 10.0
PINNED_ATTEMPTS = 3

# Bumped by util.bump_epoch() when the exit address changes. OpenCode tunnels opened before the bump
# are closed, so the next request goes out on the new address instead of reusing the old one.
EPOCH = {"v": 0}
_ERR_LOGGED: dict[str, float] = {}
_EPOCH_WATCH_LOCK = threading.Lock()
_EPOCH_WATCH_STARTED = False


def _log(message: str) -> None:
    util.append_log(config.LOG_FILE, f"proxy: {message}")


class NoRealIpError(ConnectionRefusedError):
    """WARP is not carrying traffic; refuse instead of leaking the user's own address."""


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise ConnectionError("SOCKS5 proxy closed the connection")
        data += chunk
    return data


def socks5_connect(host: str, port: int, timeout: float = 10.0) -> socket.socket:
    """Tunnel to host:port through WARP's local SOCKS5 proxy; the hostname is resolved by WARP."""
    sock = socket.create_connection((config.WARP_PROXY_HOST, config.WARP_PROXY_PORT), timeout=timeout)
    try:
        sock.settimeout(timeout)
        sock.sendall(b"\x05\x01\x00")
        if _recv_exact(sock, 2) != b"\x05\x00":
            raise ConnectionError("SOCKS5 greeting refused")
        try:
            addr = b"\x01" + socket.inet_aton(host)
        except OSError:
            try:
                addr = b"\x04" + socket.inet_pton(socket.AF_INET6, host)
            except OSError:
                raw = host.encode("idna")[:255]
                addr = b"\x03" + bytes([len(raw)]) + raw
        sock.sendall(b"\x05\x01\x00" + addr + port.to_bytes(2, "big"))
        reply = _recv_exact(sock, 4)
        if reply[0] != 5 or reply[1] != 0:
            raise ConnectionError(f"SOCKS5 connect failed (code {reply[1]})")
        kind = reply[3]
        if kind == 1:
            _recv_exact(sock, 4 + 2)
        elif kind == 4:
            _recv_exact(sock, 16 + 2)
        elif kind == 3:
            _recv_exact(sock, _recv_exact(sock, 1)[0] + 2)
        else:
            raise ConnectionError("SOCKS5 reply has an unknown address type")
        sock.settimeout(None)
        return sock
    except Exception:
        sock.close()
        raise


def _leak_refusal() -> NoRealIpError:
    return NoRealIpError("WARP proxy is leaking the real address (warp=off); refusing OpenCode traffic")


def _open_upstream(host: str, port: int) -> socket.socket:
    clean = (host or "").strip("[]").lower().split("%", 1)[0]
    if clean in ("127.0.0.1", "localhost", "::1"):
        return socket.create_connection(("127.0.0.1" if clean == "localhost" else clean, port), timeout=8.0)

    if not config.is_pinned_host(clean):
        try:
            return socks5_connect(clean, port, timeout=5.0)
        except OSError:
            sock = socket.create_connection((clean, port), timeout=8.0)
            sock.settimeout(None)
            return sock

    # Pinned (OpenCode) host: fail closed. Never tunnel through a leaking WARP path, and while the
    # guard is hopping WARP hold the request until the new address is up instead of erroring at once.
    deadline = time.monotonic() + PINNED_RETRY_DEADLINE
    last_error: Exception | None = None
    while True:
        if warp.warp_path_leaking():
            raise _leak_refusal()
        for attempt in range(PINNED_ATTEMPTS):
            if warp.warp_path_leaking():
                raise _leak_refusal()
            try:
                return socks5_connect(clean, port, timeout=PINNED_SOCKS_TIMEOUT)
            except OSError as exc:
                last_error = exc
                if attempt + 1 < PINNED_ATTEMPTS:
                    time.sleep(0.8)
        if util.is_paused() and time.monotonic() < deadline:
            time.sleep(0.5)
            continue
        if last_error is None:
            raise _leak_refusal()
        raise NoRealIpError(f"WARP proxy unavailable ({type(last_error).__name__}: {last_error})")


def _relay(client: socket.socket, upstream: socket.socket, watch_epoch: bool) -> None:
    """Copy bytes both ways; tunnels opened before an address change are closed when the epoch bumps."""
    start_epoch = EPOCH["v"]
    for sock in (client, upstream):
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except OSError:
            pass
    sockets = [client, upstream]
    open_sides = 2
    last_active = time.monotonic()
    try:
        while sockets:
            if watch_epoch and EPOCH["v"] != start_epoch:
                return
            try:
                readable, _, exceptional = select.select(sockets, [], sockets, 1.0 if watch_epoch else 5.0)
            except (OSError, ValueError):
                return
            if exceptional:
                return
            if not readable:
                if time.monotonic() - last_active > IDLE_TIMEOUT:
                    return
                continue
            last_active = time.monotonic()
            for src in readable:
                dst = upstream if src is client else client
                try:
                    data = src.recv(65536)
                except OSError:
                    data = b""
                if data:
                    try:
                        dst.sendall(data)
                    except OSError:
                        return
                else:
                    sockets.remove(src)
                    try:
                        dst.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    open_sides -= 1
                    if open_sides <= 0:
                        return
    except OSError:
        return


def _reason(host: str, exc: BaseException) -> str:
    now = time.monotonic()
    if now - _ERR_LOGGED.get(host, 0.0) > 30.0:
        _ERR_LOGGED[host] = now
        _log(f"could not reach {host}: {type(exc).__name__}: {exc}")
    return f"couchhop: cannot reach {host}"


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        try:
            self._handle()
        except (OSError, ValueError):
            pass

    def _fail(self, code: int, reason: str) -> None:
        reason = " ".join(str(reason).split())[:200]
        message = f"HTTP/1.1 {code} {reason}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
        try:
            self.wfile.write(message.encode("ascii", errors="replace"))
            self.wfile.flush()
        except OSError:
            pass

    def _handle(self) -> None:
        raw = self.rfile.readline(65536)
        if not raw:
            return
        parts = raw.decode("latin-1").strip().split()
        if len(parts) < 3:
            self._fail(400, "Bad Request")
            return
        method, target, proto = parts[0].upper(), parts[1], parts[2]

        headers: list[bytes] = []
        content_length = 0
        while True:
            line = self.rfile.readline(65536)
            if not line or line in (b"\r\n", b"\n"):
                break
            low = line.decode("latin-1").lower()
            if low.startswith("proxy-connection:"):
                continue
            if low.startswith("content-length:"):
                try:
                    content_length = max(0, int(low.split(":", 1)[1].strip()))
                except ValueError:
                    content_length = 0
            headers.append(line)

        if method == "CONNECT":
            host, _, port_text = target.rpartition(":")
            if not host:
                host, port = target, 443
            else:
                host = host.strip("[]")
                try:
                    port = int(port_text)
                except ValueError:
                    self._fail(400, "Bad Request")
                    return
            try:
                upstream = _open_upstream(host, port)
            except NoRealIpError as exc:
                _reason(host, exc)
                self._fail(503, NO_REAL_IP_REASON)
                return
            except OSError as exc:
                self._fail(503, _reason(host, exc))
                return
            try:
                self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                self.wfile.flush()
                _relay(self.connection, upstream, watch_epoch=config.is_pinned_host(host))
            finally:
                upstream.close()
            return

        parsed = urllib.parse.urlsplit(target)
        host = parsed.hostname or ""
        if not host:
            self._fail(400, "Bad Request")
            return
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        try:
            upstream = _open_upstream(host, port)
        except NoRealIpError as exc:
            _reason(host, exc)
            self._fail(503, NO_REAL_IP_REASON)
            return
        except OSError as exc:
            self._fail(503, _reason(host, exc))
            return
        try:
            upstream.sendall(f"{method} {path} {proto}\r\n".encode("latin-1"))
            for line in headers:
                upstream.sendall(line)
            upstream.sendall(b"\r\n")
            if content_length:
                body = self.rfile.read(content_length)
                if body:
                    upstream.sendall(body)
            _relay(self.connection, upstream, watch_epoch=config.is_pinned_host(host))
        finally:
            upstream.close()


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = not config.IS_WINDOWS
    request_queue_size = 128

    def server_bind(self) -> None:
        # On Windows SO_REUSEADDR lets a second process bind the same port and steal connections.
        if config.IS_WINDOWS and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        super().server_bind()

    def handle_error(self, request, client_address) -> None:
        pass  # client resets are normal; real failures are logged where they happen

    def is_alive(self) -> bool:
        thread = getattr(self, "_serve_thread", None)
        return bool(thread is not None and thread.is_alive())


def _watch_epoch() -> None:
    while True:
        time.sleep(0.5)
        value = util.read_epoch()
        if value and value != EPOCH["v"]:
            EPOCH["v"] = value


def _ensure_epoch_watcher() -> None:
    global _EPOCH_WATCH_STARTED
    with _EPOCH_WATCH_LOCK:
        if _EPOCH_WATCH_STARTED:
            return
        _EPOCH_WATCH_STARTED = True
    threading.Thread(target=_watch_epoch, name="epoch-watch", daemon=True).start()


def start_proxy(port: int | None = None) -> _Server:
    """Bind the proxy on 127.0.0.1:port, start serving in the background and return the server."""
    port = config.PROXY_PORT if port is None else port
    EPOCH["v"] = util.read_epoch()  # an old bump must not close the first tunnels
    server = _Server(("127.0.0.1", port), _Handler)
    thread = threading.Thread(target=server.serve_forever, name=f"proxy-{port}", daemon=True)
    server._serve_thread = thread  # type: ignore[attr-defined]
    thread.start()
    _ensure_epoch_watcher()
    return server
