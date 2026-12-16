"""Unit tests for couchhop core logic. No real WARP, OpenCode or network needed."""

from __future__ import annotations

import os
import socket
import socketserver
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

_TMP = Path(tempfile.mkdtemp(prefix="couchhop-test-"))
os.environ["COUCHHOP_HOME"] = str(_TMP / "home")
os.environ["COUCHHOP_OPENCODE_DIR"] = str(_TMP / "opencode")
os.environ["COUCHHOP_OPENCODE_LOG"] = str(_TMP / "opencode" / "log" / "opencode.log")
os.environ.pop("COUCHHOP_PORT", None)

from couchhop import config, guard, proxy, resume, util, warp  # noqa: E402

SID_A = "ses_d84d87b58ffexkg0cQuMt4xE3p"
SID_B = "ses_d84ffd8ddffes41XTrtI81f6dx"


def wall_line(sid: str) -> str:
    return (
        'timestamp=2026-12-16T13:44:38.749Z level=ERROR run=9b83088d '
        'message="Failed to drain Session" cause="AI.Error: Free usage limit reached. '
        'Free models work in OpenCode (https://opencode.ai)" role=server '
        f"sessionID={sid}\n"
    )


class FakeClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class AttackTools(unittest.TestCase):
    def setUp(self) -> None:
        config.OPENCODE_LOG.parent.mkdir(parents=True, exist_ok=True)
        for path in (config.GUARD_STATE_FILE, config.EPOCH_FILE, config.PAUSE_FILE):
            path.unlink(missing_ok=True)
        self.saved_log = config.OPENCODE_LOG
        self.saved_dir = config.OPENCODE_DIR
        self.log_path = _TMP / f"log-{self.id().split('.')[-1]}.log"
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        config.OPENCODE_LOG = self.log_path

    def tearDown(self) -> None:
        config.OPENCODE_LOG = self.saved_log
        config.OPENCODE_DIR = self.saved_dir

    def append(self, text: str) -> None:
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(text)


class PrefixTests(unittest.TestCase):
    def test_ipv6_prefix_is_64(self) -> None:
        self.assertEqual(warp.normalize_prefix("2a09:bac1:55e0:8::46a:1b"), "2a09:bac1:55e0:8::")
        self.assertEqual(
            warp.normalize_prefix("2a09:bac1:55e0:8::46a:2"),
            warp.normalize_prefix("2a09:bac1:55e0:8::46a:1b"),
        )
        self.assertNotEqual(
            warp.normalize_prefix("2a09:bac1:55e0:9::1"),
            warp.normalize_prefix("2a09:bac1:55e0:8::1"),
        )

    def test_ipv4_and_garbage(self) -> None:
        self.assertEqual(warp.normalize_prefix("203.0.113.7"), "203.0.113.7")
        self.assertEqual(warp.normalize_prefix("2001:db8:1:2::5%eth0"), "2001:db8:1:2::")
        self.assertEqual(warp.normalize_prefix(""), "")
        self.assertEqual(warp.normalize_prefix("not-an-ip"), "")


class ScanTests(unittest.TestCase):
    def test_finds_wall_and_sessions(self) -> None:
        wall, sessions = guard.scan_text(wall_line(SID_A) + wall_line(SID_A) + wall_line(SID_B))
        self.assertTrue(wall)
        self.assertEqual(sessions, [SID_A, SID_B])

    def test_plain_log_lines_are_quiet(self) -> None:
        wall, sessions = guard.scan_text('timestamp=2026-12-16T13:44:57.464Z level=INFO message="watcher started"\n')
        self.assertFalse(wall)
        self.assertEqual(sessions, [])

    def test_wall_without_session(self) -> None:
        wall, sessions = guard.scan_text('level=ERROR message="Free usage limit reached"\n')
        self.assertTrue(wall)
        self.assertEqual(sessions, [])


class GuardTests(AttackTools):
    def ok_hop(self, responses: list[str], calls: list[str]):
        it = iter(responses)

        def hop(old_prefix: str) -> str:
            calls.append(old_prefix)
            return next(it)

        return hop

    def test_old_wall_before_start_is_ignored(self) -> None:
        self.append(wall_line(SID_A))
        calls: list[str] = []
        g = guard.Guard(4321, hop=lambda prefix: "x", egress=lambda timeout=6.0: "", resume_fn=lambda s, p: 0, now=FakeClock())
        self.assertEqual(g.state["offset"], self.log_path.stat().st_size)
        self.assertFalse(g.tick())
        self.assertEqual(calls, [])

    def test_rotates_and_resumes(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        hop_calls: list[str] = []
        resume_calls: list[tuple[list[str], int]] = []
        g = guard.Guard(
            4321,
            hop=self.ok_hop(["2a09:bac2:1111:1::9"], hop_calls),
            egress=lambda timeout=6.0: "2a09:bac1:55e0:8::46a:1b",
            resume_fn=lambda sids, port: resume_calls.append((sids, port)) or len(sids),
            now=clock,
        )
        self.append(wall_line(SID_A))
        with mock.patch("couchhop.guard.time.sleep", return_value=None):
            kicked = g.tick()
        self.assertTrue(kicked)
        self.assertEqual(hop_calls, ["2a09:bac1:55e0:8::"])
        self.assertEqual(resume_calls, [([SID_A], 4321)])
        self.assertEqual(g.state["hops"], 1)
        self.assertEqual(g.state["day_hops"], 1)
        self.assertEqual(g.state["pending"], {})
        self.assertEqual(g.state["current"], "2a09:bac2:1111:1::9")
        self.assertIn("2a09:bac1:55e0:8::", g.state["burnt"])
        self.assertNotEqual(util.read_epoch(), 0)
        # a second tick without new walls does nothing
        self.assertFalse(g.tick())
        self.assertEqual(len(hop_calls), 1)

    def test_same_prefix_and_burnt_are_skipped(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        hop_calls: list[str] = []
        resume_calls: list = []
        g = guard.Guard(
            4321,
            hop=self.ok_hop([
                "2a09:bac1:55e0:8::46a:99",   # same /64 as the old address: rejected
                "2a09:bac9:9999:9::77",       # already burnt today: rejected
                "2a09:bacc:3333:3::1",        # fresh: accepted
            ], hop_calls),
            egress=lambda timeout=6.0: "2a09:bac1:55e0:8::46a:1b",
            resume_fn=lambda sids, port: resume_calls.append(sids) or len(sids),
            now=clock,
        )
        g.state["burnt"] = ["2a09:bac9:9999:9::"]
        self.append(wall_line(SID_A))
        with mock.patch("couchhop.guard.time.sleep", return_value=None):
            self.assertTrue(g.tick())
        self.assertEqual(len(hop_calls), 3)
        self.assertEqual(g.state["current"], "2a09:bacc:3333:3::1")
        self.assertEqual(resume_calls, [[SID_A]])
        self.assertIn("2a09:bac9:9999:9::", g.state["burnt"])

    def test_failed_hop_keeps_pending_and_waits_cooldown(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        hop_calls: list[str] = []
        g = guard.Guard(
            4321,
            hop=self.ok_hop(["", ""], hop_calls),
            egress=lambda timeout=6.0: "2a09:bac1:55e0:8::46a:1b",
            resume_fn=lambda sids, port: 0,
            now=clock,
        )
        self.append(wall_line(SID_A))
        self.assertTrue(g.tick())          # one rotation = up to MAX_HOPS attempts, all failed
        self.assertEqual(g.state["hops"], 0)
        self.assertEqual(list(g.state["pending"]), [SID_A])
        self.assertEqual(len(hop_calls), guard.MAX_HOPS)
        clock.advance(10)
        self.assertFalse(g.tick())         # still in cooldown
        self.assertEqual(len(hop_calls), guard.MAX_HOPS)
        clock.advance(70)
        self.assertTrue(g.tick())          # cooldown over: try again
        self.assertEqual(len(hop_calls), guard.MAX_HOPS * 2)

    def test_wall_without_session_resumes_latest(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        g = guard.Guard(
            4321,
            hop=self.ok_hop(["2a09:bac2:1111:1::9"], []),
            egress=lambda timeout=6.0: "2a09:bac1:55e0:8::46a:1b",
            resume_fn=lambda sids, port: 1,
            now=clock,
        )
        self.append('level=ERROR message="Free usage limit reached"\n')
        with mock.patch("couchhop.guard.time.sleep", return_value=None), \
                mock.patch("couchhop.guard.resume.latest_session", return_value=SID_B):
            self.assertTrue(g.tick())
        self.assertEqual(g.state["pending"], {})
        self.assertEqual(g.state["hops"], 1)

    def test_straggler_chat_gets_continue_without_new_hop(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        hop_calls: list[str] = []
        resume_calls: list = []
        g = guard.Guard(
            4321,
            hop=self.ok_hop(["2a09:bac2:1111:1::9", "2a09:bac3:2222:2::9"], hop_calls),
            egress=lambda timeout=6.0: "2a09:bac1:55e0:8::46a:1b",
            resume_fn=lambda sids, port: resume_calls.append(sids) or len(sids),
            now=clock,
        )
        self.append(wall_line(SID_A))
        with mock.patch("couchhop.guard.time.sleep", return_value=None):
            self.assertTrue(g.tick())
        self.assertEqual(len(hop_calls), 1)

        # another tab's wall line arrives 5s later: same old wall, just continue it on the new address
        clock.advance(5)
        self.append(wall_line(SID_B))
        self.assertFalse(g.tick())
        self.assertEqual(len(hop_calls), 1)
        self.assertEqual(resume_calls, [[SID_A], [SID_B]])
        self.assertEqual(g.state["pending"], {})

        # the same chat hits the limit again on the new address: that address is spent, hop again
        clock.advance(2)
        self.append(wall_line(SID_B))
        self.assertFalse(g.tick())         # hunting gap: only 7s since the hop
        self.assertEqual(len(hop_calls), 1)
        clock.advance(6)
        with mock.patch("couchhop.guard.time.sleep", return_value=None):
            self.assertTrue(g.tick())
        self.assertEqual(len(hop_calls), 2)
        self.assertEqual(resume_calls[-1], [SID_B])
        self.assertEqual(g.state["hops"], 2)

    def test_partial_log_line_waits_for_newline(self) -> None:
        self.append("old line\n")
        g = guard.Guard(4321, hop=lambda p: "x", egress=lambda timeout=6.0: "", resume_fn=lambda s, p: 0, now=FakeClock())
        size_before = self.log_path.stat().st_size
        partial = wall_line(SID_A).rstrip("\n")
        self.append(partial)
        wall, sessions = g.scan_log()
        self.assertFalse(wall)
        self.assertEqual(g.state["offset"], size_before)
        self.append("\n")
        wall, sessions = g.scan_log()
        self.assertTrue(wall)
        self.assertEqual(sessions, [SID_A])
        self.assertEqual(g.state["offset"], self.log_path.stat().st_size)


class ResumeDbTests(AttackTools):
    def test_clear_client_locks(self) -> None:
        drafts = _TMP / "drafts.sqlite"
        drafts.unlink(missing_ok=True)
        con = sqlite3.connect(str(drafts))
        con.execute("CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT)")
        con.executemany("INSERT INTO state VALUES (?, ?)", [
            ("free-limit", "1797428684"), ("go-upsell", "1"), ("theme", "dark"), ("free-limit-until", "x"),
        ])
        con.commit()
        con.close()
        with mock.patch.object(resume, "_drafts_paths", return_value=[drafts]):
            cleared = resume.clear_client_locks()
        self.assertEqual(cleared, 3)
        con = sqlite3.connect(str(drafts))
        left = [row[0] for row in con.execute("SELECT key FROM state")]
        con.close()
        self.assertEqual(left, ["theme"])

    def test_session_queries_and_continue_arrived(self) -> None:
        data_dir = _TMP / "data"
        data_dir.mkdir(exist_ok=True)
        db = data_dir / "opencode.db"
        db.unlink(missing_ok=True)
        con = sqlite3.connect(str(db))
        con.executescript(
            """
            CREATE TABLE session_v2 (id TEXT PRIMARY KEY, directory TEXT, title TEXT,
                time_updated INTEGER, time_archived INTEGER);
            CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, type TEXT, time_created INTEGER);
            """
        )
        con.execute("INSERT INTO session_v2 VALUES (?, ?, ?, ?, NULL)", (SID_A, str(_TMP), "old", 100))
        con.execute("INSERT INTO session_v2 VALUES (?, ?, ?, ?, NULL)", (SID_B, str(_TMP), "new", 200))
        con.execute("INSERT INTO session_message VALUES ('m1', ?, 'user', 1000)", (SID_A,))
        con.commit()
        con.close()
        self.saved_dir = config.OPENCODE_DIR
        config.OPENCODE_DIR = data_dir
        try:
            self.assertEqual(resume.opencode_db_path(), db)
            self.assertEqual(resume.session_directory(SID_A), str(_TMP))
            self.assertEqual(resume.latest_session(), SID_B)
            self.assertIs(resume.continue_arrived(SID_A, 900), True)
            self.assertIs(resume.continue_arrived(SID_A, 1100), False)
            self.assertIsNone(resume.continue_arrived("ses_missing", 0))
        finally:
            config.OPENCODE_DIR = self.saved_dir


# --- proxy tests -------------------------------------------------------------------

class _EchoHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        while True:
            try:
                data = self.request.recv(65536)
            except OSError:
                return
            if not data:
                return
            try:
                self.request.sendall(data)
            except OSError:
                return


class _EchoServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def _pipe(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


class _FakeSocksHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        sock = self.request
        try:
            header = sock.recv(2)
            if len(header) < 2:
                return
            sock.recv(header[1])
            sock.sendall(b"\x05\x00")
            req = sock.recv(4)
            if len(req) < 4:
                return
            atyp = req[3]
            if atyp == 1:
                sock.recv(4)
            elif atyp == 4:
                sock.recv(16)
            else:
                length = sock.recv(1)[0]
                sock.recv(length)
            sock.recv(2)
            upstream = socket.create_connection(("127.0.0.1", self.server.echo_port), timeout=3.0)
            sock.sendall(b"\x05\x00\x00\x01" + socket.inet_aton("127.0.0.1") + bytes(2))
        except OSError:
            return
        threading.Thread(target=_pipe, args=(sock, upstream), daemon=True).start()
        _pipe(upstream, sock)
        upstream.close()


class _FakeSocks(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    echo_port = 0


class ProxyTests(unittest.TestCase):
    def setUp(self) -> None:
        config.STATE_DIR.mkdir(parents=True, exist_ok=True)
        for path in (config.PAUSE_FILE, config.EPOCH_FILE):
            path.unlink(missing_ok=True)
        self.echo = _EchoServer(("127.0.0.1", 0), _EchoHandler)
        self.echo_port = self.echo.server_address[1]
        threading.Thread(target=self.echo.serve_forever, daemon=True).start()
        self.socks = _FakeSocks(("127.0.0.1", 0), _FakeSocksHandler)
        self.socks.echo_port = self.echo_port
        threading.Thread(target=self.socks.serve_forever, daemon=True).start()
        self.saved_warp_port = config.WARP_PROXY_PORT
        config.WARP_PROXY_PORT = self.socks.server_address[1]
        self.proxy = proxy.start_proxy(0)
        self.port = self.proxy.server_address[1]

    def tearDown(self) -> None:
        self.proxy.shutdown()
        self.proxy.server_close()
        self.socks.shutdown()
        self.socks.server_close()
        self.echo.shutdown()
        self.echo.server_close()
        config.WARP_PROXY_PORT = self.saved_warp_port

    @staticmethod
    def _read_until(sock: socket.socket, marker: bytes, timeout: float = 4.0) -> bytes:
        sock.settimeout(timeout)
        data = b""
        while marker not in data:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        return data

    def test_connect_tunnels_through_warp_socks(self) -> None:
        client = socket.create_connection(("127.0.0.1", self.port), timeout=3.0)
        try:
            client.sendall(b"CONNECT api.opencode.ai:443 HTTP/1.1\r\nHost: api.opencode.ai:443\r\n\r\n")
            reply = self._read_until(client, b"\r\n\r\n")
            self.assertTrue(reply.startswith(b"HTTP/1.1 200"), reply)
            client.sendall(b"ping-through-tunnel")
            self.assertEqual(client.recv(64), b"ping-through-tunnel")
        finally:
            client.close()

    def test_plain_http_request_is_rewritten(self) -> None:
        client = socket.create_connection(("127.0.0.1", self.port), timeout=3.0)
        try:
            client.sendall(
                b"GET http://api.opencode.ai/hello?x=1 HTTP/1.1\r\n"
                b"Host: api.opencode.ai\r\nProxy-Connection: keep-alive\r\n\r\n"
            )
            echoed = self._read_until(client, b"Host: api.opencode.ai\r\n\r\n", timeout=3.0)
            self.assertIn(b"GET /hello?x=1 HTTP/1.1", echoed)
            self.assertNotIn(b"Proxy-Connection", echoed)
            self.assertIn(b"Host: api.opencode.ai", echoed)
        finally:
            client.close()

    def test_epoch_bump_closes_pinned_tunnels(self) -> None:
        client = socket.create_connection(("127.0.0.1", self.port), timeout=3.0)
        try:
            client.sendall(b"CONNECT api.opencode.ai:443 HTTP/1.1\r\nHost: api.opencode.ai:443\r\n\r\n")
            self.assertTrue(self._read_until(client, b"\r\n\r\n").startswith(b"HTTP/1.1 200"))
            client.sendall(b"still-here")
            self.assertEqual(client.recv(64), b"still-here")
            util.bump_epoch()
            client.settimeout(3.0)
            deadline = time.time() + 3.0
            closed = False
            while time.time() < deadline:
                try:
                    data = client.recv(64)
                except socket.timeout:
                    break
                if data == b"":
                    closed = True
                    break
            self.assertTrue(closed, "pinned tunnel stayed open after the exit address changed")
        finally:
            client.close()

    def test_pinned_host_fails_closed_without_warp(self) -> None:
        config.PAUSE_FILE.unlink(missing_ok=True)
        saved_timeout = socket.getdefaulttimeout()
        dead = socket.socket()
        dead.bind(("127.0.0.1", 0))
        dead_port = dead.getsockname()[1]
        dead.close()
        config.WARP_PROXY_PORT = dead_port
        try:
            with self.assertRaises(proxy.NoRealIpError):
                proxy._open_upstream("api.opencode.ai", 443)
        finally:
            config.WARP_PROXY_PORT = self.socks.server_address[1]
            socket.setdefaulttimeout(saved_timeout)

        # and the client sees a clean 503 instead of a direct connection
        config.WARP_PROXY_PORT = dead_port
        try:
            client = socket.create_connection(("127.0.0.1", self.port), timeout=3.0)
            try:
                client.sendall(b"CONNECT api.opencode.ai:443 HTTP/1.1\r\nHost: api.opencode.ai:443\r\n\r\n")
                reply = self._read_until(client, b"\r\n\r\n", timeout=12.0)
                self.assertTrue(reply.startswith(b"HTTP/1.1 503"), reply)
            finally:
                client.close()
        finally:
            config.WARP_PROXY_PORT = self.socks.server_address[1]

    def test_opencode_host_detection(self) -> None:
        self.assertTrue(config.is_pinned_host("api.opencode.ai"))
        self.assertTrue(config.is_pinned_host("[opencode.ai]"))
        self.assertTrue(config.is_pinned_host("sub.opencode.com"))
        self.assertFalse(config.is_pinned_host("example.com"))
        self.assertFalse(config.is_pinned_host("notopencode.ai"))


if __name__ == "__main__":
    unittest.main()
