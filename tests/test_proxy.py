"""Tests for the local HTTP proxy and its HTTP/SOCKS5/direct upstreams."""
from __future__ import annotations

import base64
import socket
import unittest

from couchhop.proxy import LocalProxy
from tests.support import FakeHTTPProxy, FakeSOCKS5, free_port, start_echo_server, start_origin_http


def recv_until(sock: socket.socket, marker: bytes, limit: int = 65536) -> bytes:
    buf = bytearray()
    while marker not in buf and len(buf) < limit:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def recv_all(sock: socket.socket, limit: int = 262144) -> bytes:
    buf = bytearray()
    while len(buf) < limit:
        try:
            chunk = sock.recv(8192)
        except socket.timeout:
            break
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


class ProxyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.echo = start_echo_server()
        self.addCleanup(self.echo.close)
        self.origin = start_origin_http()
        self.addCleanup(self.origin.close)
        self.proxy: LocalProxy | None = None

    def _start_proxy(self, upstream_fn) -> LocalProxy:
        proxy = LocalProxy("127.0.0.1", free_port(), upstream_fn)
        proxy.start()
        self.addCleanup(proxy.stop)
        self.proxy = proxy
        return proxy

    def _connect_tunnel(self, proxy: LocalProxy, host: str, port: int) -> socket.socket:
        client = socket.create_connection(("127.0.0.1", proxy.port), timeout=5.0)
        client.settimeout(5.0)
        client.sendall(
            f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\nProxy-Connection: keep-alive\r\n\r\n".encode("ascii")
        )
        head = recv_until(client, b"\r\n\r\n")
        self.assertIn(b"200 Connection Established", head)
        return client

    def test_direct_connect_tunnel_echoes_bytes(self) -> None:
        proxy = self._start_proxy(lambda: {"kind": "direct", "label": "Direct"})
        client = self._connect_tunnel(proxy, "127.0.0.1", self.echo.port)
        try:
            client.sendall(b"ping")
            data = client.recv(1024)
        finally:
            client.close()
        self.assertEqual(data, b"echo:ping")
        stats = proxy.stats()
        self.assertTrue(stats["running"])
        self.assertGreaterEqual(stats["total"], 1)
        self.assertGreaterEqual(stats["bytes_up"], 4)
        self.assertGreaterEqual(stats["bytes_down"], 9)

    def test_direct_plain_http_request(self) -> None:
        proxy = self._start_proxy(lambda: {"kind": "direct"})
        client = socket.create_connection(("127.0.0.1", proxy.port), timeout=5.0)
        client.settimeout(5.0)
        try:
            client.sendall(
                f"GET http://127.0.0.1:{self.origin.port}/hello HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.origin.port}\r\nProxy-Connection: close\r\n\r\n".encode("ascii")
            )
            response = recv_all(client)
        finally:
            client.close()
        self.assertIn(b"HTTP/1.1 200 OK", response)
        self.assertTrue(response.endswith(b"hello-origin"))

    def test_http_upstream_with_basic_auth_connect_and_plain(self) -> None:
        upstream = FakeHTTPProxy(require_auth=("alice", "s3cret"))
        self.addCleanup(upstream.close)

        def provider():
            return {
                "kind": "http",
                "host": "127.0.0.1",
                "port": upstream.port,
                "username": "alice",
                "password": "s3cret",
                "label": "Custom",
            }

        proxy = self._start_proxy(provider)
        client = self._connect_tunnel(proxy, "127.0.0.1", self.echo.port)
        try:
            client.sendall(b"tunnel")
            self.assertEqual(client.recv(1024), b"echo:tunnel")
        finally:
            client.close()

        client = socket.create_connection(("127.0.0.1", proxy.port), timeout=5.0)
        client.settimeout(5.0)
        try:
            client.sendall(
                f"GET http://127.0.0.1:{self.origin.port}/x HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.origin.port}\r\n\r\n".encode("ascii")
            )
            response = recv_all(client)
        finally:
            client.close()
        self.assertIn(b"hello-origin", response)

        self.assertGreaterEqual(len(upstream.requests), 2)
        expected = "Basic " + base64.b64encode(b"alice:s3cret").decode("ascii")
        self.assertEqual(upstream.requests[0]["method"], "CONNECT")
        self.assertEqual(upstream.requests[0]["target"], f"127.0.0.1:{self.echo.port}")
        self.assertEqual(upstream.requests[0]["auth"], expected)
        self.assertEqual(upstream.requests[1]["method"], "GET")
        self.assertEqual(upstream.requests[1]["auth"], expected)
        self.assertTrue(upstream.requests[1]["target"].startswith(f"http://127.0.0.1:{self.origin.port}/"))

    def test_http_upstream_rejects_bad_credentials(self) -> None:
        upstream = FakeHTTPProxy(require_auth=("alice", "right"))
        self.addCleanup(upstream.close)
        proxy = self._start_proxy(
            lambda: {
                "kind": "http",
                "host": "127.0.0.1",
                "port": upstream.port,
                "username": "alice",
                "password": "wrong",
            }
        )
        client = socket.create_connection(("127.0.0.1", proxy.port), timeout=5.0)
        client.settimeout(5.0)
        try:
            client.sendall(f"CONNECT 127.0.0.1:{self.echo.port} HTTP/1.1\r\nHost: x\r\n\r\n".encode("ascii"))
            response = recv_all(client)
        finally:
            client.close()
        self.assertIn(b"502 Bad Gateway", response)
        self.assertGreaterEqual(proxy.stats()["errors"], 1)

    def test_socks5_upstream_with_auth(self) -> None:
        socks = FakeSOCKS5(username="user", password="pa:ss")
        self.addCleanup(socks.close)
        proxy = self._start_proxy(
            lambda: {
                "kind": "socks5",
                "host": "127.0.0.1",
                "port": socks.port,
                "username": "user",
                "password": "pa:ss",
            }
        )
        client = self._connect_tunnel(proxy, "localhost", self.echo.port)
        try:
            client.sendall(b"socks")
            self.assertEqual(client.recv(1024), b"echo:socks")
        finally:
            client.close()
        self.assertEqual(socks.auth_attempts, [("user", "pa:ss")])
        self.assertEqual(socks.requests, [("localhost", self.echo.port)])

    def test_socks5_upstream_rejects_bad_auth(self) -> None:
        socks = FakeSOCKS5(username="user", password="right")
        self.addCleanup(socks.close)
        proxy = self._start_proxy(
            lambda: {
                "kind": "socks5",
                "host": "127.0.0.1",
                "port": socks.port,
                "username": "user",
                "password": "wrong",
            }
        )
        client = socket.create_connection(("127.0.0.1", proxy.port), timeout=5.0)
        client.settimeout(5.0)
        try:
            client.sendall(f"CONNECT 127.0.0.1:{self.echo.port} HTTP/1.1\r\nHost: x\r\n\r\n".encode("ascii"))
            response = recv_all(client)
        finally:
            client.close()
        self.assertIn(b"502 Bad Gateway", response)
        self.assertIn(b"authentication failed", response.lower())

    def test_upstream_is_resolved_per_connection(self) -> None:
        lane = {"up": {"kind": "direct"}}
        proxy = self._start_proxy(lambda: lane["up"])
        client = self._connect_tunnel(proxy, "127.0.0.1", self.echo.port)
        try:
            client.sendall(b"one")
            self.assertEqual(client.recv(1024), b"echo:one")
        finally:
            client.close()

        lane["up"] = {"kind": "error", "message": "WARP is down"}
        client = socket.create_connection(("127.0.0.1", proxy.port), timeout=5.0)
        client.settimeout(5.0)
        try:
            client.sendall(f"CONNECT 127.0.0.1:{self.echo.port} HTTP/1.1\r\nHost: x\r\n\r\n".encode("ascii"))
            response = recv_all(client)
        finally:
            client.close()
        self.assertIn(b"502 Bad Gateway", response)
        self.assertIn(b"WARP is down", response)
        # A fresh request works again after the lane recovers.
        lane["up"] = {"kind": "direct"}
        client = self._connect_tunnel(proxy, "127.0.0.1", self.echo.port)
        try:
            client.sendall(b"two")
            self.assertEqual(client.recv(1024), b"echo:two")
        finally:
            client.close()

    def test_malformed_request_and_unsupported_scheme(self) -> None:
        proxy = self._start_proxy(lambda: {"kind": "direct"})
        client = socket.create_connection(("127.0.0.1", proxy.port), timeout=5.0)
        client.settimeout(5.0)
        try:
            client.sendall(b"NOT-HTTP\r\n\r\n")
            self.assertIn(b"400 Bad Request", recv_all(client))
        finally:
            client.close()

        client = socket.create_connection(("127.0.0.1", proxy.port), timeout=5.0)
        client.settimeout(5.0)
        try:
            client.sendall(b"GET ftp://example.com/file HTTP/1.1\r\nHost: example.com\r\n\r\n")
            self.assertIn("Unsupported URL scheme", recv_all(client).decode("latin-1"))
        finally:
            client.close()

    def test_proxy_stop_is_idempotent(self) -> None:
        proxy = LocalProxy("127.0.0.1", free_port(), lambda: {"kind": "direct"})
        proxy.start()
        proxy.start()  # already running: no-op
        self.assertTrue(proxy.running)
        proxy.stop()
        self.assertFalse(proxy.running)
        proxy.stop()


if __name__ == "__main__":
    unittest.main()
