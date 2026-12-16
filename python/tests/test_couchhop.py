"""Unit tests for couchhop core logic. No real WARP, OpenCode or network needed."""

from __future__ import annotations

import json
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
os.environ["COUCHHOP_OPENCODE_CONFIG"] = str(_TMP / "opencode-config")
os.environ.pop("COUCHHOP_PORT", None)

from couchhop import config, guard, keeper, probe, proxy, resume, service, util, warp  # noqa: E402

SID_A = "ses_d84d87b58ffexkg0cQuMt4xE3p"
SID_B = "ses_d84ffd8ddffes41XTrtI81f6dx"
SID_PROBE = "ses_d811b863bffeMBr1PABpq4NIGc"
IP_OLD = "2a09:bac1:55e0:8::46a:1b"
IP_NEW = "2a09:bac2:1111:1::9"
IP_NEW2 = "2a09:bacc:3333:3::1"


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


class FakeProc:
    def __init__(self, *args, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs
        self._alive = True

    def poll(self):
        return None if self._alive else 0

    def kill(self) -> None:
        self._alive = False


def make_hop(responses: list[str], calls: list | None = None):
    it = iter(responses)

    def hop(*_args):
        if calls is not None:
            calls.append(1)
        return next(it)

    return hop


def create_opencode_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    con = sqlite3.connect(str(path))
    con.executescript(
        """
        CREATE TABLE session_v2 (
            id TEXT PRIMARY KEY, directory TEXT, title TEXT,
            time_updated INTEGER, time_archived INTEGER, model TEXT
        );
        CREATE TABLE session_message (
            id TEXT PRIMARY KEY, session_id TEXT, type TEXT,
            time_created INTEGER, data TEXT, seq INTEGER
        );
        """
    )
    return con


def guard_env(con: sqlite3.Connection | None = None):
    """Context patches shared by guard tests: no real locking/draft DB, instant sleep."""
    stack = [
        mock.patch("couchhop.resume.clear_client_locks", return_value=0),
        mock.patch("couchhop.guard.time.sleep", return_value=None),
    ]
    return stack


class AttackTools(unittest.TestCase):
    def setUp(self) -> None:
        config.OPENCODE_LOG.parent.mkdir(parents=True, exist_ok=True)
        for path in (
            config.GUARD_STATE_FILE, config.PROBE_STATE_FILE, config.PROBE_LOG_FILE,
            config.WARP_LEAK_FILE, config.RESUME_RESULT_FILE, config.EPOCH_FILE,
            config.PAUSE_FILE, config.KICK_FILE, config.RESCUE_FILE,
        ):
            path.unlink(missing_ok=True)
        self.saved_log = config.OPENCODE_LOG
        self.saved_dir = config.OPENCODE_DIR
        self.log_path = _TMP / f"log-{self.id().split('.')[-1]}.log"
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.unlink(missing_ok=True)
        config.OPENCODE_LOG = self.log_path

    def tearDown(self) -> None:
        config.OPENCODE_LOG = self.saved_log
        config.OPENCODE_DIR = self.saved_dir

    def append(self, text: str) -> None:
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(text)

    def patch_stack(self, *patches):
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)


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

    def test_cloudflare_ranges(self) -> None:
        self.assertTrue(warp.is_cloudflare_v6("2a09:bac1:55e0:8::1"))
        self.assertTrue(warp.is_cloudflare_v6("2606:4700:4700::1111"))
        self.assertTrue(warp.is_cloudflare_v6("104.16.1.1"))
        self.assertFalse(warp.is_cloudflare_v6("8.8.8.8"))
        self.assertFalse(warp.is_cloudflare_v6("2001:db8::1"))
        self.assertFalse(warp.is_cloudflare_v6("fe80::1"))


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

    def test_provider_free_limit_alone_is_not_a_wall(self) -> None:
        # Compaction summaries quote past errors; only the plain quota phrases count.
        wall, sessions = guard.scan_text('level=ERROR message="old provider.free-limit was hit"\n')
        self.assertFalse(wall)
        self.assertEqual(sessions, [])


class GuardTests(AttackTools):
    def make_guard(self, clock, hop, *, egress=lambda timeout=6.0: IP_OLD,
                   resume_fn=None, check_ip_verdict=probe.WORKS, last_back=0.0):
        if resume_fn is None:
            resume_fn = lambda sids, port: 0  # noqa: E731
        self.patch_stack(
            mock.patch("couchhop.guard.probe.check_ip",
                       return_value=(check_ip_verdict, "it answered")),
            mock.patch("couchhop.guard.probe.last_back_at", return_value=last_back),
            *guard_env(),
        )
        return guard.Guard(4321, hop=hop, egress=egress, resume_fn=resume_fn, now=clock)

    def test_old_wall_before_start_is_ignored(self) -> None:
        self.append(wall_line(SID_A))
        clock = FakeClock()
        calls: list = []
        g = self.make_guard(clock, make_hop([], calls))
        self.assertEqual(g.state["offset"], self.log_path.stat().st_size)
        self.assertFalse(g.tick())
        self.assertEqual(calls, [])

    def test_rotates_tests_ip_and_resumes(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        hop_calls: list = []
        resume_calls: list[tuple[list[str], int]] = []
        g = self.make_guard(
            clock, make_hop([IP_NEW], hop_calls),
            resume_fn=lambda sids, port: resume_calls.append((sids, port)) or len(sids),
        )
        self.append(wall_line(SID_A))
        self.assertTrue(g.tick())
        self.assertEqual(len(hop_calls), 1)
        self.assertEqual(resume_calls, [([SID_A], 4321)])
        self.assertEqual(g.state["hops"], 1)
        self.assertEqual(g.state["day_hops"], 1)
        self.assertEqual(g.state["good_hops"], 1)
        self.assertEqual(g.state["pending"], {})
        self.assertEqual(g.state["current"], IP_NEW)
        self.assertIn("2a09:bac1:55e0:8::", g.state["burnt_until"])
        self.assertNotIn("burnt", g.state)
        self.assertNotEqual(util.read_epoch(), 0)
        self.assertFalse(g.tick())
        self.assertEqual(len(hop_calls), 1)

    def test_same_prefix_and_burnt_are_skipped(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        hop_calls: list = []
        resume_calls: list = []
        g = self.make_guard(
            clock, make_hop([IP_OLD, "2a09:bac9:9999:9::77", IP_NEW2], hop_calls),
            resume_fn=lambda sids, port: resume_calls.append(sids) or len(sids),
        )
        g.state["burnt_until"] = {"2a09:bac9:9999:9::": clock() + 10_000}
        self.append(wall_line(SID_A))
        self.assertTrue(g.tick())
        self.assertEqual(len(hop_calls), 3)
        self.assertEqual(g.state["current"], IP_NEW2)
        self.assertEqual(resume_calls, [[SID_A]])
        self.assertIn("2a09:bac9:9999:9::", g.state["burnt_until"])
        self.assertIn("2a09:bac1:55e0:8::", g.state["burnt_until"])

    def test_failed_hop_keeps_pending_and_waits_cooldown(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        hop_calls: list = []
        g = self.make_guard(clock, make_hop([""] * 30, hop_calls))
        self.append(wall_line(SID_A))
        self.assertTrue(g.tick())          # 8 tries + one recycle try, all failed
        self.assertEqual(g.state["hops"], 0)
        self.assertEqual(list(g.state["pending"]), [SID_A])
        self.assertEqual(len(hop_calls), guard.MAX_HOP_TRIES + 1)
        clock.advance(10)
        self.assertFalse(g.tick())         # no new wall lines
        self.assertEqual(len(hop_calls), guard.MAX_HOP_TRIES + 1)
        clock.advance(70)
        self.append(wall_line(SID_A))
        self.assertTrue(g.tick())          # cooldown over: try again
        self.assertEqual(len(hop_calls), (guard.MAX_HOP_TRIES + 1) * 2)

    def test_wall_without_session_rotates(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        resume_calls: list = []
        g = self.make_guard(
            clock, make_hop([IP_NEW], []),
            resume_fn=lambda sids, port: resume_calls.append((sids, port)) or 1,
        )
        self.append('level=ERROR message="Free usage limit reached"\n')
        self.assertTrue(g.tick())
        self.assertEqual(g.state["pending"], {})
        self.assertEqual(g.state["hops"], 1)
        self.assertEqual(resume_calls, [([], 4321)])

    def test_straggler_chat_gets_continue_without_new_hop(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        hop_calls: list = []
        resume_calls: list = []
        g = self.make_guard(
            clock, make_hop([IP_NEW, IP_NEW2], hop_calls),
            resume_fn=lambda sids, port: resume_calls.append(sids) or len(sids),
        )
        self.append(wall_line(SID_A))
        self.assertTrue(g.tick())
        self.assertEqual(len(hop_calls), 1)
        self.assertEqual(resume_calls, [[SID_A]])

        clock.advance(5)
        self.append(wall_line(SID_B))
        self.assertFalse(g.tick())
        self.assertEqual(len(hop_calls), 1)
        self.assertEqual(resume_calls, [[SID_A], [SID_B]])
        self.assertEqual(g.state["pending"], {})

        clock.advance(2)
        self.append(wall_line(SID_B))
        self.assertFalse(g.tick())         # hunting gap: only 7s since the hop
        self.assertEqual(len(hop_calls), 1)
        clock.advance(5)
        self.append(wall_line(SID_B))
        self.assertTrue(g.tick())
        self.assertEqual(len(hop_calls), 2)
        self.assertEqual(resume_calls[-1], [SID_B])
        self.assertEqual(g.state["hops"], 2)

    def test_probe_spent_leaves_chat_waiting_then_hunts(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        hop_calls: list = []
        resume_calls: list = []
        self.patch_stack(
            mock.patch("couchhop.guard.probe.check_ip",
                       side_effect=[(probe.SPENT, "its free messages are used up (back around ?)"),
                                    (probe.WORKS, "it answered")]),
            mock.patch("couchhop.guard.probe.last_back_at", return_value=0.0),
            *guard_env(),
        )
        g = guard.Guard(
            4321, hop=make_hop([IP_NEW, IP_NEW2], hop_calls),
            egress=lambda timeout=6.0: IP_OLD,
            resume_fn=lambda sids, port: resume_calls.append(sids) or len(sids),
            now=clock,
        )
        self.append(wall_line(SID_A))
        self.assertTrue(g.tick())
        self.assertEqual(g.state["probe_spent"], g.state["last_ok_hop"])
        self.assertEqual(resume_calls, [])
        self.assertIn(SID_A, g.state["pending"])
        self.assertEqual(g.state["hops"], 1)

        self.assertFalse(g.tick())         # probe wall seen; hunting gap not reached yet
        self.assertEqual(len(hop_calls), 1)
        self.assertEqual(g.state["failed_hops"], 1)
        clock.advance(guard.HUNT_GAP_SECONDS)
        self.assertTrue(g.tick())
        self.assertEqual(len(hop_calls), 2)
        self.assertEqual(resume_calls, [[SID_A]])
        self.assertEqual(g.state["hops"], 2)
        self.assertEqual(g.state["current"], IP_NEW2)

    def test_probe_spent_with_near_back_time_waits_instead_of_hopping(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        hop_calls: list = []
        resume_calls: list = []
        back = clock() + 60
        self.patch_stack(
            mock.patch("couchhop.guard.probe.check_ip",
                       side_effect=[(probe.SPENT, "used up"), (probe.WORKS, "it answered")]),
            mock.patch("couchhop.guard.probe.last_back_at", return_value=back),
            *guard_env(),
        )
        g = guard.Guard(
            4321, hop=make_hop([IP_NEW], hop_calls),
            egress=lambda timeout=6.0: IP_OLD,
            resume_fn=lambda sids, port: resume_calls.append(sids) or len(sids),
            now=clock,
        )
        self.append(wall_line(SID_A))
        self.assertTrue(g.tick())
        self.assertIn("wait_back_until", g.state)
        self.assertEqual(g.state["wait_back_until"], back + guard.BACK_MARGIN_SECONDS)
        self.assertNotIn("probe_spent", g.state)
        self.assertEqual(resume_calls, [])
        self.assertIn(SID_A, g.state["pending"])

        clock.advance(10)
        self.assertFalse(g.tick())         # still waiting for the address to come back
        self.assertEqual(len(hop_calls), 1)
        clock.advance(guard.WAIT_FOR_BACK_SECONDS)
        self.assertFalse(g.tick())         # expiry triggers a fresh test, no new hop
        self.assertEqual(len(hop_calls), 1)
        self.assertEqual(resume_calls, [[SID_A]])
        self.assertNotIn("wait_back_until", g.state)
        self.assertNotIn("wait_back_hop", g.state)

    def test_probe_unknown_resumes_directly_and_is_uncounted_on_rewall(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        resume_calls: list = []
        g = self.make_guard(
            clock, make_hop([IP_NEW], []),
            resume_fn=lambda sids, port: resume_calls.append(sids) or len(sids),
            check_ip_verdict=probe.UNKNOWN,
        )
        self.append(wall_line(SID_A))
        self.assertTrue(g.tick())
        self.assertEqual(resume_calls, [[SID_A]])
        self.assertEqual(g.state["good_hops"], 1)
        self.assertEqual(g.state["good_unverified"], g.state["last_ok_hop"])
        limit = guard.Guard._note_wall(g, g.state, int(clock()) + 1)
        self.assertFalse(limit)
        self.assertEqual(g.state["good_hops"], 0)
        self.assertNotIn("good_unverified", g.state)

    def test_backoff_pauses_then_end_pause_tries_pending(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        hop_calls: list = []
        resume_calls: list = []
        g = self.make_guard(
            clock, make_hop([IP_NEW], hop_calls),
            resume_fn=lambda sids, port: resume_calls.append(sids) or len(sids),
        )
        g.state["last_ok_hop"] = int(clock()) - 10
        g.state["failed_hops"] = guard.FAILED_HOPS_MAX - 1
        g.state["pending"] = {SID_A: clock()}
        self.append(wall_line(SID_A))
        self.assertFalse(g.tick())
        self.assertEqual(g.state["failed_hops"], guard.FAILED_HOPS_MAX)
        self.assertEqual(g.state["backoff_until"], int(clock()) + int(guard.BACKOFF_SECONDS))
        self.assertEqual(len(hop_calls), 0)
        self.assertIn(SID_A, g.state["pending"])

        clock.advance(guard.BACKOFF_SECONDS + 1)
        self.assertTrue(g.tick())
        self.assertEqual(g.state["backoff_until"], 0)
        self.assertEqual(g.state["failed_hops"], 0)
        self.assertEqual(len(hop_calls), 1)
        self.assertEqual(resume_calls, [[SID_A]])
        self.assertEqual(g.state["pending"], {})

    def test_rescue_stuck_session_at_start(self) -> None:
        data_dir = _TMP / f"rescue-{self.id().split('.')[-1]}"
        clock = FakeClock()
        con = create_opencode_db(data_dir / "opencode.db")
        con.execute("INSERT INTO session_v2 VALUES (?, ?, ?, ?, NULL, ?)",
                    (SID_A, str(_TMP), "stuck", 1, None))
        created = int(clock() * 1000) - 5000
        con.execute("INSERT INTO session_message VALUES ('m1', ?, 'idle', ?, ?, 1)",
                    (SID_A, created, '{"error":{"type":"provider.free-limit"}}'))
        con.commit()
        con.close()
        self.append("old line\n")
        hop_calls: list = []
        resume_calls: list = []
        self.patch_stack(
            mock.patch.object(config, "OPENCODE_DIR", data_dir),
            mock.patch("couchhop.guard.probe.check_ip", return_value=(probe.WORKS, "it answered")),
            mock.patch("couchhop.guard.probe.last_back_at", return_value=0.0),
            *guard_env(),
        )
        g = guard.Guard(
            4321, hop=make_hop([IP_NEW], hop_calls),
            egress=lambda timeout=6.0: IP_OLD,
            resume_fn=lambda sids, port: resume_calls.append(sids) or len(sids),
            now=clock,
        )
        self.assertTrue(g._rescue_stuck_at_start(g.state))
        self.assertEqual(len(hop_calls), 1)
        self.assertEqual(resume_calls, [[SID_A]])
        self.assertEqual(g.state["pending"], {})
        self.assertEqual(g.state["last_hop"], int(clock()))

    def test_probe_chat_wall_lines_are_ignored(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        hop_calls: list = []
        g = self.make_guard(
            clock, make_hop([IP_NEW], hop_calls),
            resume_fn=lambda sids, port: len(sids),
        )
        util.write_json(config.PROBE_STATE_FILE, {"recent": [SID_B]})
        self.append(wall_line(SID_B))
        self.assertFalse(g.tick())
        self.assertEqual(len(hop_calls), 0)
        self.append(wall_line(SID_A))
        self.assertTrue(g.tick())
        self.assertEqual(g.state["pending"], {})
        self.assertEqual(g.state["hops"], 1)

    def test_burnt_until_expires_and_free_limit_back_uses_retry_after(self) -> None:
        self.append("old line\n")
        clock = FakeClock()
        g = self.make_guard(clock, make_hop([IP_NEW], []))
        g._blacklist_add(g.state, IP_OLD)
        self.assertTrue(g._is_burnt(g.state, IP_OLD))
        clock.advance(util.next_free_reset(clock()) + 1)
        self.assertFalse(g._is_burnt(g.state, IP_OLD))

        data_dir = _TMP / f"back-{self.id().split('.')[-1]}"
        now = 1_700_000_000.0
        con = create_opencode_db(data_dir / "opencode.db")
        con.execute("INSERT INTO session_message VALUES ('m1', ?, 'idle', ?, ?, 1)",
                    (SID_A, int((now - 10) * 1000),
                     '{"error":{"type":"provider.free-limit","retryAfterMs":120000}}'))
        con.commit()
        con.close()
        old_cache = dict(guard._back_cache)
        try:
            guard._back_cache.update(at=0.0, value=None)
            with mock.patch.object(config, "OPENCODE_DIR", data_dir):
                back = guard.free_limit_back(now)
            self.assertEqual(back, {"at": int(now + 110), "to": 0})
            guard._back_cache.update(at=0.0, value=None)
            with mock.patch.object(config, "OPENCODE_DIR", _TMP / "no-db-here"):
                fallback = guard.free_limit_back(now)
                line = guard.used_up_line(now)
            day = int(now // 86400) * 86400
            if now >= day + 3600:
                day += 86400
            self.assertEqual(fallback, {"at": max(day, int(now)), "to": day + 3600})
            self.assertIn("couchhop keeps trying.", line)
        finally:
            guard._back_cache.clear()
            guard._back_cache.update(old_cache)


class ProbeTests(AttackTools):
    def setUp(self) -> None:
        super().setUp()
        self.saved = (probe.STATE_FILE, probe.PROBE_DIR, probe.LOG_FILE)
        tag = self.id().split(".")[-1]
        probe.STATE_FILE = _TMP / f"probe-state-{tag}.json"
        probe.PROBE_DIR = _TMP / f"probe-dir-{tag}"
        probe.LOG_FILE = _TMP / f"probe-log-{tag}.log"
        for path in (probe.STATE_FILE, probe.LOG_FILE):
            path.unlink(missing_ok=True)

    def tearDown(self) -> None:
        probe.STATE_FILE, probe.PROBE_DIR, probe.LOG_FILE = self.saved
        super().tearDown()

    def test_answer_and_last_seq(self) -> None:
        data_dir = _TMP / f"probe-db-{self.id().split('.')[-1]}"
        con = create_opencode_db(data_dir / "opencode.db")
        con.execute("INSERT INTO session_message VALUES ('m1', ?, 'assistant', 10000, ?, 1)",
                    (SID_A, '{"error":{"type":"provider.free-limit","retryAfterMs":60000}}'))
        con.execute("INSERT INTO session_message VALUES ('m2', ?, 'assistant', 20000, ?, 2)",
                    (SID_A, '{"content":[{"type":"text","text":"ok"}]}'))
        con.execute("INSERT INTO session_message VALUES ('m3', ?, 'assistant', 25000, ?, 3)",
                    (SID_A, '{"error":{"type":"other.error","message":"nope"}}'))
        con.commit()
        con.close()
        with mock.patch.object(config, "OPENCODE_DIR", data_dir):
            self.assertEqual(probe._last_seq(SID_A), 3)
            spent = probe._answer(SID_A, 0, -1)
            self.assertIsNotNone(spent)
            self.assertEqual(spent[0], probe.SPENT)
            self.assertAlmostEqual(spent[1], 70.0)
            self.assertEqual(probe._answer(SID_A, 20000, 1)[0], probe.WORKS)
            other = probe._answer(SID_A, 25000, 2)
            self.assertEqual(other[0], probe.UNKNOWN)
            self.assertEqual(other[2], "other.error")
            self.assertIsNone(probe._answer(SID_A, 99999, -1))

    def test_check_ip_reuses_chat_and_parses_new_chat_id(self) -> None:
        self.patch_stack(mock.patch("couchhop.probe.time.sleep", return_value=None))
        cli = mock.patch("couchhop.resume.find_opencode_cli", return_value="opencode.exe")
        popen = mock.patch("couchhop.probe.subprocess.Popen", side_effect=FakeProc)
        cli.start()
        popen.start()
        self.addCleanup(cli.stop)
        self.addCleanup(popen.stop)

        today = time.strftime("%Y-%m-%d", time.gmtime())
        util.write_json(probe.STATE_FILE, {"sid": SID_A, "model": "opencode/m", "day": today, "count": 3})
        with mock.patch("couchhop.probe._answer", return_value=(probe.WORKS, 0.0, "")):
            verdict, note = probe.check_ip("opencode/m", ip=IP_NEW, wait=5, port=4567)
        self.assertEqual(verdict, probe.WORKS)
        self.assertEqual(note, "it answered")
        state = util.read_json(probe.STATE_FILE, {})
        self.assertEqual(state["count"], 4)
        self.assertNotIn("last_spent", state)
        proc = probe.subprocess.Popen.call_args
        cmd = proc.args[0]
        self.assertEqual(cmd[:4], ["opencode.exe", "run", "--format", "json"])
        self.assertIn("--session", cmd)
        self.assertIn(SID_A, cmd)
        self.assertEqual(cmd[-1], config.PROBE_MESSAGE)
        env = proc.kwargs["env"]
        self.assertEqual(env["HTTPS_PROXY"], "http://127.0.0.1:4567")

        # New chat: the id is parsed from the CLI's JSON output.
        probe.STATE_FILE.unlink(missing_ok=True)

        def make_proc(*args, **kwargs):
            probe.LOG_FILE.write_text('{"type":"session","sessionID":"ses_newchat123"}\n', encoding="utf-8")
            return FakeProc(*args, **kwargs)

        def answer(sid, since_ms, after_seq=-1):
            if sid == "ses_newchat123":
                return probe.WORKS, 0.0, ""
            return None

        with mock.patch("couchhop.probe.subprocess.Popen", side_effect=make_proc), \
                mock.patch("couchhop.probe._answer", side_effect=answer):
            verdict, note = probe.check_ip("opencode/m", ip=IP_NEW, wait=5, port=4567)
        self.assertEqual(verdict, probe.WORKS)
        state = util.read_json(probe.STATE_FILE, {})
        self.assertEqual(state["sid"], "ses_newchat123")
        self.assertEqual(state["count"], 1)
        self.assertIn("ses_newchat123", probe.test_chats())

    def test_spent_and_same_back_time_from_test_chat_itself(self) -> None:
        self.patch_stack(
            mock.patch("couchhop.probe.time.sleep", return_value=None),
            mock.patch("couchhop.resume.find_opencode_cli", return_value="opencode.exe"),
            mock.patch("couchhop.probe.subprocess.Popen", side_effect=FakeProc),
        )
        today = time.strftime("%Y-%m-%d", time.gmtime())
        util.write_json(probe.STATE_FILE, {
            "sid": SID_A, "model": "opencode/m", "day": today, "count": 1,
            "last_spent": {"ip": "ip1", "back_at": 1000.0},
        })
        with mock.patch("couchhop.probe._answer", return_value=(probe.SPENT, 1000.0, "")):
            verdict, note = probe.check_ip("opencode/m", ip="ip2", wait=5, port=4567)
        self.assertEqual(verdict, probe.UNKNOWN)
        self.assertIn("test chat itself is limited", note)
        state = util.read_json(probe.STATE_FILE, {})
        self.assertTrue(state["drop"])
        self.assertNotIn("last_spent", state)
        self.assertEqual(probe.last_back_at(), 0.0)

        # A different IP with a different back time is a genuine spent address.
        util.write_json(probe.STATE_FILE, {
            "sid": SID_A, "model": "opencode/m", "day": today, "count": 2,
            "last_spent": {"ip": "ip1", "back_at": 1000.0},
        })
        with mock.patch("couchhop.probe._answer", return_value=(probe.SPENT, 5000.0, "")):
            verdict, note = probe.check_ip("opencode/m", ip="ip2", wait=5, port=4567)
        self.assertEqual(verdict, probe.SPENT)
        self.assertIn("used up", note)
        self.assertEqual(probe.last_back_at(), 5000.0)
        state = util.read_json(probe.STATE_FILE, {})
        self.assertEqual(state["last_spent"], {"ip": "ip2", "back_at": 5000.0})
        self.assertFalse(state.get("drop", False))

    def test_unknown_when_nothing_arrives(self) -> None:
        self.patch_stack(
            mock.patch("couchhop.probe.time.sleep", return_value=None),
            mock.patch("couchhop.resume.find_opencode_cli", return_value="opencode.exe"),
            mock.patch("couchhop.probe.subprocess.Popen", side_effect=FakeProc),
        )
        today = time.strftime("%Y-%m-%d", time.gmtime())
        util.write_json(probe.STATE_FILE, {"sid": SID_A, "model": "opencode/m", "day": today, "count": 4})
        with mock.patch("couchhop.probe._answer", return_value=None):
            verdict, note = probe.check_ip("opencode/m", ip=IP_NEW, wait=0, port=4567)
        self.assertEqual(verdict, probe.UNKNOWN)
        self.assertEqual(note, "no answer in time")
        self.assertEqual(util.read_json(probe.STATE_FILE, {})["count"], 5)

    def test_missing_model_or_cli_is_unknown(self) -> None:
        self.assertEqual(probe.check_ip("", ip=IP_NEW, wait=0)[0], probe.UNKNOWN)
        with mock.patch("couchhop.resume.find_opencode_cli", return_value=None):
            verdict, note = probe.check_ip("opencode/m", ip=IP_NEW, wait=0)
        self.assertEqual(verdict, probe.UNKNOWN)
        self.assertIn("CLI not found", note)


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

    def test_session_queries_models_archived_stuck_and_continue(self) -> None:
        data_dir = _TMP / f"data-{self.id().split('.')[-1]}"
        con = create_opencode_db(data_dir / "opencode.db")
        con.execute("INSERT INTO session_v2 VALUES (?, ?, ?, ?, NULL, ?)",
                    (SID_A, str(_TMP), "new", 200,
                     json.dumps({"id": "deepseek-v4.1-flash-free", "providerID": "opencode", "variant": "max"})))
        con.execute("INSERT INTO session_v2 VALUES (?, ?, ?, ?, NULL, NULL)",
                    (SID_B, str(_TMP), "old", 100))
        con.execute("INSERT INTO session_v2 VALUES (?, ?, ?, ?, 999, ?)",
                    (SID_PROBE, str(_TMP), "hidden", 300, '{"id":"m","providerID":"opencode","variant":"default"}'))
        now_ms = int(time.time() * 1000)
        con.execute("INSERT INTO session_message VALUES ('m1', ?, 'idle', ?, ?, 5)",
                    (SID_A, now_ms - 5000, '{"error":{"type":"provider.free-limit"}}'))
        con.execute("INSERT INTO session_message VALUES ('m2', ?, 'assistant', ?, ?, 4)",
                    (SID_B, now_ms - 6000,
                     '{"model":{"providerID":"opencode","id":"fallback-model","variant":"default"}}'))
        con.execute("INSERT INTO session_message VALUES ('m3', ?, 'idle', ?, ?, 5)",
                    (SID_PROBE, now_ms - 5000, '{"error":{"type":"provider.free-limit"}}'))
        con.execute("INSERT INTO session_message VALUES ('m4', ?, 'user', 2000, '{}', 6)", (SID_B,))
        con.commit()
        con.close()
        with mock.patch.object(config, "OPENCODE_DIR", data_dir):
            self.assertEqual(resume.opencode_db_path(), data_dir / "opencode.db")
            self.assertEqual(resume.session_directory(SID_A), str(_TMP))
            info = resume.latest_session_info()
            self.assertEqual(info, (SID_A, str(_TMP), "new"))
            self.assertEqual(resume.latest_session(), SID_A)
            self.assertEqual(resume.session_model(SID_A), "opencode/deepseek-v4.1-flash-free#max")
            self.assertEqual(resume.session_model(SID_B), "opencode/fallback-model")
            self.assertEqual(resume.session_model(SID_PROBE), "opencode/m")
            self.assertEqual(resume.archived_chats([SID_A, SID_PROBE]), {SID_PROBE})
            self.assertEqual(resume.stuck_sessions(now=time.time()), [SID_A])
            self.assertIs(resume.continue_arrived(SID_B, 1500), True)
            self.assertIs(resume.continue_arrived(SID_B, 2500), False)
            self.assertIsNone(resume.continue_arrived("ses_missing", 0))

    def test_model_json_formats(self) -> None:
        self.assertEqual(resume._model_from_json("opencode/m"), "opencode/m")
        self.assertEqual(resume._model_from_json({"providerID": "p", "id": "m"}), "p/m")
        self.assertEqual(resume._model_from_json({"providerID": "p", "id": "m", "variant": "default"}), "p/m")
        self.assertEqual(resume._model_from_json({"providerID": "p", "id": "m", "variant": "low"}), "p/m#low")
        self.assertEqual(resume._model_from_json(""), "")

    def test_stale_continue_processes_are_killed(self) -> None:
        now = time.time()
        same = mock.Mock()
        same.info = {"name": "opencode.exe", "cmdline": ["opencode.exe", "run", "--session", SID_A, "continue"],
                     "create_time": now}
        other = mock.Mock()
        other.info = {"name": "opencode.exe", "cmdline": ["opencode.exe", "run", "--session", SID_B, "continue"],
                      "create_time": now}
        old = mock.Mock()
        old.info = {"name": "opencode.exe", "cmdline": ["opencode.exe", "run", "--session", SID_B, "continue"],
                    "create_time": now - resume.CONTINUE_MAX_AGE - 10}
        unrelated = mock.Mock()
        unrelated.info = {"name": "opencode.exe", "cmdline": ["opencode.exe", "run", "--session", SID_A, "hi"],
                          "create_time": now - resume.CONTINUE_MAX_AGE - 10}
        with mock.patch("psutil.process_iter", return_value=[same, other, old, unrelated]):
            resume._stop_stale("C:/x/opencode.exe", SID_A)
        same.kill.assert_called_once()
        other.kill.assert_not_called()
        old.kill.assert_called_once()
        unrelated.kill.assert_not_called()
        self.assertTrue(resume._is_continue_cmd(["opencode.exe", "run", "--session", "x", "continue"]))
        self.assertTrue(resume._is_continue_cmd(["opencode.exe", "run", "openhop: the previous chat is here"]))
        self.assertFalse(resume._is_continue_cmd(["opencode.exe", "run", "--session", "x", "hello"]))

    def test_launch_and_resume_send_continue_through_proxy(self) -> None:
        cli = "C:/fake/opencode.exe"
        self.patch_stack(
            mock.patch("couchhop.resume._stop_stale", return_value=None),
            mock.patch("couchhop.resume.subprocess.Popen", side_effect=FakeProc),
            mock.patch("couchhop.resume.find_opencode_cli", return_value=cli),
            mock.patch("couchhop.resume.clear_client_locks", return_value=0),
        )
        launched = resume._launch_one(SID_A, 4567, cli)
        self.assertIsNotNone(launched)
        proc, since_ms, log_path = launched
        self.assertIsInstance(proc, FakeProc)
        self.assertTrue(log_path.is_file())
        self.assertGreater(since_ms, 0)
        args = resume.subprocess.Popen.call_args
        self.assertEqual(args.args[0], [cli, "run", "--session", SID_A, "continue"])
        env = args.kwargs["env"]
        self.assertEqual(env["HTTPS_PROXY"], "http://127.0.0.1:4567")
        self.assertEqual(env["NO_PROXY"], "127.0.0.1,localhost,::1")
        if config.IS_WINDOWS:
            self.assertEqual(args.kwargs["creationflags"], config.CREATE_NO_WINDOW | 0x00000008)

        class NoThread:
            def __init__(self, *args, **kwargs) -> None:
                self.args = args
                self.kwargs = kwargs

            def start(self) -> None:
                pass

        with mock.patch("couchhop.resume.threading.Thread", NoThread):
            sent = resume.resume_sessions([SID_A, SID_A], port=4567)
        self.assertEqual(sent, 1)


class WarpTests(AttackTools):
    def test_leak_state_roundtrip_and_expiry(self) -> None:
        warp.record_warp_path({"ip": "1.2.3.4", "warp": "off"})
        self.assertTrue(warp.warp_path_leaking(120))
        data = util.read_json(config.WARP_LEAK_FILE, {})
        self.assertTrue(data["leak"])
        warp.record_warp_path({"ip": "1.2.3.4", "warp": "on"})
        self.assertFalse(warp.warp_path_leaking(120))
        util.write_json(config.WARP_LEAK_FILE, {"checked": time.time() - 1000, "warp": "off", "leak": True})
        self.assertFalse(warp.warp_path_leaking(120))
        self.assertEqual(warp._parse_trace("ip=2a09::1\nwarp=plus\ncolo=FRA\n"),
                         {"ip": "2a09::1", "warp": "plus", "colo": "FRA"})

    def test_get_warp_local_v6_from_netsh(self) -> None:
        res = mock.Mock(returncode=0, stdout="  2a09:bac1:55e0:8::1  Preferred\n")
        with mock.patch("couchhop.util.run_hidden", return_value=res) as run:
            self.assertEqual(warp.get_warp_local_v6(), "2a09:bac1:55e0:8::1")
        self.assertIn("CloudflareWARP", run.call_args.args[0])

    def test_hop_once_rotates_and_bumps_epoch(self) -> None:
        ip = "2a09:bac5:4e66:341::53:89"
        with mock.patch("couchhop.warp.run_warp", return_value=(0, "")) as run_warp, \
                mock.patch("couchhop.warp.status", return_value=(True, "Connected")), \
                mock.patch("couchhop.warp.egress_ip", return_value=ip), \
                mock.patch("couchhop.warp.time.sleep", return_value=None), \
                mock.patch("couchhop.warp.util.bump_epoch") as bump:
            self.assertEqual(warp.hop_once(), ip)
        bump.assert_called_once()
        commands = [call.args[0] for call in run_warp.call_args_list]
        self.assertIn(["tunnel", "rotate-keys"], commands)
        self.assertIn(["tunnel", "endpoint", "reset"], commands)
        self.assertIn(["disconnect"], commands)
        self.assertIn(["connect"], commands)

    def test_registration_repair_retries(self) -> None:
        with mock.patch("couchhop.warp.run_warp", side_effect=[(1, ""), (1, ""), (0, "")]) as run_warp, \
                mock.patch("couchhop.warp.time.sleep", return_value=None):
            self.assertTrue(warp._wait_for_registration(3))
        self.assertEqual(run_warp.call_count, 3)
        with mock.patch("couchhop.warp.run_warp", return_value=(1, "")) as run_warp, \
                mock.patch("couchhop.warp.time.sleep", return_value=None):
            self.assertFalse(warp._wait_for_registration(3))
        self.assertEqual(run_warp.call_count, 3)

    def test_trace_records_leaking_path_state(self) -> None:
        result = mock.Mock(returncode=0, stdout="ip=1.2.3.4\nwarp=off\ncolo=FRA\n", stderr="")
        with mock.patch("couchhop.warp.shutil.which", return_value="curl.exe"), \
                mock.patch("couchhop.util.run_hidden", return_value=result):
            info = warp.trace(timeout=2.0)
        self.assertEqual(info["warp"], "off")
        self.assertTrue(warp.warp_path_leaking(120))

    def test_ensure_connected_respects_pause_before_changes(self) -> None:
        with mock.patch("couchhop.warp.status", return_value=(False, "Disconnected")), \
                mock.patch("couchhop.warp.util.is_paused", return_value=True), \
                mock.patch("couchhop.warp.apply_proxy_mode") as apply_mode, \
                mock.patch("couchhop.warp.run_warp") as run_warp:
            self.assertFalse(warp.ensure_connected())
        apply_mode.assert_not_called()
        run_warp.assert_not_called()

    def test_ensure_connected_stops_before_destructive_reset_when_paused(self) -> None:
        with mock.patch("couchhop.warp.status", return_value=(False, "Disconnected")), \
                mock.patch("couchhop.warp.config_ok", return_value=True), \
                mock.patch("couchhop.warp.wait_connected", return_value=False), \
                mock.patch("couchhop.warp.util.is_paused", side_effect=[False, True]), \
                mock.patch("couchhop.warp.run_warp") as run_warp:
            self.assertFalse(warp.ensure_connected())
        commands = [call.args[0] for call in run_warp.call_args_list]
        self.assertEqual(commands, [["connect"]])


class KeeperTests(AttackTools):
    def test_leak_watch_reports_once_repairs_with_gap_and_logs_recovery(self) -> None:
        watch = keeper.LeakWatch()
        logs: list[str] = []
        repairs: list[int] = []
        self.patch_stack(
            mock.patch("couchhop.keeper._log", side_effect=logs.append),
            mock.patch("couchhop.keeper.util.is_paused", return_value=False),
            mock.patch("couchhop.keeper.warp.repair_leak", side_effect=lambda: repairs.append(1) or True),
        )
        leaking = {"warp": "off"}
        watch.observe(leaking, now=100.0)
        self.assertEqual(repairs, [])
        self.assertTrue(watch.reported)
        self.assertEqual(watch.leaks, 1)
        self.assertEqual(sum("leaving with your own IP" in line for line in logs), 1)

        watch.observe(leaking, now=120.0)
        self.assertEqual(len(repairs), 1)
        self.assertEqual(watch.leaks, 0)
        self.assertFalse(watch.reported)
        self.assertTrue(any("leak repaired" in line for line in logs))

        watch.observe(leaking, now=130.0)
        watch.observe(leaking, now=140.0)
        self.assertEqual(len(repairs), 1)
        self.assertEqual(watch.leaks, 2)

        watch.observe(leaking, now=240.0)
        self.assertEqual(len(repairs), 2)

        logs.clear()
        watch.observe({"warp": "on"}, now=250.0)
        self.assertEqual(logs, [])

    def test_leak_watch_logs_recovery_after_failed_repair(self) -> None:
        watch = keeper.LeakWatch()
        logs: list[str] = []
        self.patch_stack(
            mock.patch("couchhop.keeper._log", side_effect=logs.append),
            mock.patch("couchhop.keeper.util.is_paused", return_value=False),
            mock.patch("couchhop.keeper.warp.repair_leak", return_value=False),
        )
        leaking = {"warp": "off"}
        watch.observe(leaking, now=100.0)
        watch.observe(leaking, now=200.0)
        self.assertTrue(any("still leaking" in line for line in logs))
        logs.clear()
        watch.observe({"warp": "plus"}, now=210.0)
        self.assertEqual(logs, ["traffic goes through WARP again"])
        self.assertEqual(watch.leaks, 0)
        self.assertFalse(watch.reported)

    def test_leak_watch_skips_repair_while_paused(self) -> None:
        watch = keeper.LeakWatch()
        logs: list[str] = []
        repair = mock.Mock()
        self.patch_stack(
            mock.patch("couchhop.keeper._log", side_effect=logs.append),
            mock.patch("couchhop.keeper.util.is_paused", return_value=True),
            mock.patch("couchhop.keeper.warp.repair_leak", repair),
        )
        leaking = {"warp": "off"}
        watch.observe(leaking, now=100.0)
        watch.observe(leaking, now=200.0)
        repair.assert_not_called()
        self.assertTrue(watch.reported)
        self.assertEqual(sum("leaving with your own IP" in line for line in logs), 1)


class _FakeProxyServer:
    def __init__(self) -> None:
        self.alive = True
        self.shutdown_calls = 0
        self.close_calls = 0

    def is_alive(self) -> bool:
        return self.alive

    def shutdown(self) -> None:
        self.shutdown_calls += 1
        self.alive = False

    def server_close(self) -> None:
        self.close_calls += 1


class ServiceTests(AttackTools):
    def setUp(self) -> None:
        super().setUp()
        self.saved_port = config.PROXY_PORT
        config.PROXY_PORT = 41987
        config.OPENCODE_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        self.svc_path = config.OPENCODE_CONFIG_DIR / "service.json"
        self.svc_path.unlink(missing_ok=True)
        for path in (config.QUIT_FILE, config.HEARTBEAT_FILE, config.PAUSE_FILE):
            path.unlink(missing_ok=True)

    def tearDown(self) -> None:
        config.PROXY_PORT = self.saved_port
        self.svc_path.unlink(missing_ok=True)
        for path in (config.QUIT_FILE, config.HEARTBEAT_FILE, config.PAUSE_FILE):
            path.unlink(missing_ok=True)
        super().tearDown()

    def _write_service(self, data: dict) -> None:
        self.svc_path.write_text(json.dumps(data), encoding="utf-8")

    def _read_service(self) -> dict:
        return json.loads(self.svc_path.read_text(encoding="utf-8"))

    @staticmethod
    def _dead_local_port() -> int:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    def _patch_restart(self, returncode: int = 0):
        calls: list[tuple[list[str], float, bool]] = []

        def fake_hidden(args, timeout=15.0):
            calls.append((list(args), timeout, config.QUIT_FILE.exists()))
            return mock.Mock(returncode=returncode, stdout="", stderr="")

        self.patch_stack(
            mock.patch("couchhop.resume.find_opencode_cli", return_value=r"C:\fake\opencode.exe"),
            mock.patch("couchhop.util.run_hidden", side_effect=fake_hidden),
        )
        return calls

    def test_proxy_supervisor_retries_bind_and_rebinds_dead_listener(self) -> None:
        server = _FakeProxyServer()
        attempts: list[int] = []

        def bind(port: int):
            attempts.append(port)
            if len(attempts) == 1:
                raise OSError("[WinError 10048] Only one usage of each socket address")
            return server

        clock = {"now": 0.0}
        log_path = config.LOG_FILE
        log_path.parent.mkdir(parents=True, exist_ok=True)
        before = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
        supervisor = service.ProxySupervisor(
            41987, bind=bind, now=lambda: clock["now"], retry_seconds=2.5
        )
        self.assertFalse(supervisor.ensure())
        self.assertEqual(attempts, [41987])
        self.assertIn("10048", supervisor.error)
        clock["now"] = 1.0
        self.assertFalse(supervisor.ensure())
        self.assertEqual(attempts, [41987])
        clock["now"] = 2.5
        self.assertTrue(supervisor.ensure())
        self.assertEqual(attempts, [41987, 41987])
        self.assertEqual(supervisor.error, "")
        self.assertTrue(supervisor.ensure())
        self.assertEqual(len(attempts), 2)
        after = log_path.read_text(encoding="utf-8")
        self.assertEqual(after.count("cannot listen on 127.0.0.1:41987"), before.count("cannot listen on 127.0.0.1:41987") + 1)

        server.alive = False
        replacement = _FakeProxyServer()

        def rebind(port: int):
            attempts.append(port)
            return replacement

        supervisor._bind = rebind
        clock["now"] = 2.6
        self.assertTrue(supervisor.ensure())
        self.assertEqual(len(attempts), 3)
        self.assertGreaterEqual(server.close_calls, 1)
        supervisor.close()
        self.assertGreaterEqual(replacement.shutdown_calls, 1)

    def test_run_retries_bind_and_starts_guard_only_after_bound(self) -> None:
        server = _FakeProxyServer()
        attempts: list[int] = []
        guard_started: list[tuple[int, int]] = []

        def bind(port: int):
            attempts.append(port)
            if len(attempts) < 3:
                raise OSError("address already in use")
            return server

        def fake_guard(stop_event, port: int) -> None:
            guard_started.append((len(attempts), port))
            config.QUIT_FILE.write_text("stop", encoding="utf-8")

        self.patch_stack(
            mock.patch("couchhop.service.proxy.start_proxy", side_effect=bind),
            mock.patch("couchhop.service.guard.guard_loop", side_effect=fake_guard),
            mock.patch("couchhop.service.keeper.keeper_loop", side_effect=lambda stop_event: None),
            mock.patch("couchhop.service.util.acquire_single_instance", return_value=True),
            mock.patch("couchhop.service.util.write_heartbeat"),
            mock.patch("couchhop.service._recover_stale_wire", return_value=True),
            mock.patch("couchhop.service._prepare_shutdown", return_value=True),
            mock.patch("couchhop.service.BIND_RETRY_SECONDS", 0.02),
            mock.patch("couchhop.service.RUN_WAIT_SECONDS", 0.02),
        )
        results: list[int] = []
        thread = threading.Thread(target=lambda: results.append(service.run(41987)), daemon=True)
        thread.start()
        thread.join(5.0)
        self.assertFalse(thread.is_alive(), "service.run did not stop after guard requested quit")
        self.assertEqual(results, [0])
        self.assertEqual(len(attempts), 3)
        self.assertEqual(guard_started, [(3, 41987)])
        self.assertGreaterEqual(server.shutdown_calls, 1)

    def test_stop_unwires_before_writing_quit_and_preserves_fields(self) -> None:
        self._write_service({
            "password": "keep-me",
            "custom": {"nested": True},
            "env": {
                "HTTPS_PROXY": "http://127.0.0.1:41987",
                "HTTP_PROXY": "http://127.0.0.1:41987",
                "https_proxy": "http://127.0.0.1:41987",
                "http_proxy": "http://127.0.0.1:41987",
                "NO_PROXY": "127.0.0.1,localhost,::1",
                "no_proxy": "127.0.0.1,localhost,::1",
                "KEEP_ENV": "1",
            },
        })
        restart_calls = self._patch_restart(0)
        state = {"running": True}

        def fake_running() -> bool:
            if config.QUIT_FILE.exists():
                state["running"] = False
            return state["running"]

        self.patch_stack(mock.patch("couchhop.service.util.is_running", side_effect=fake_running))
        self.assertTrue(service.stop(wait=1.0))
        self.assertEqual(len(restart_calls), 1)
        self.assertFalse(restart_calls[0][2], "OpenCode was restarted after quit was requested")
        cfg = self._read_service()
        self.assertEqual(cfg["password"], "keep-me")
        self.assertEqual(cfg["custom"], {"nested": True})
        self.assertEqual(cfg["env"], {"KEEP_ENV": "1"})
        self.assertFalse(config.QUIT_FILE.exists())

    def test_stop_keeps_service_alive_when_restart_fails(self) -> None:
        self._write_service({
            "password": "keep-me",
            "env": {"HTTPS_PROXY": "http://127.0.0.1:41987", "HTTP_PROXY": "http://127.0.0.1:41987"},
        })
        restart_calls = self._patch_restart(1)
        self.patch_stack(mock.patch("couchhop.service.util.is_running", return_value=True))
        self.assertFalse(service.stop(wait=0.05))
        self.assertEqual(len(restart_calls), 1)
        self.assertFalse(config.QUIT_FILE.exists(), "quit file was written despite restart failure")
        cfg = self._read_service()
        self.assertEqual(cfg, {
            "password": "keep-me",
            "env": {"HTTPS_PROXY": "http://127.0.0.1:41987", "HTTP_PROXY": "http://127.0.0.1:41987"},
        })

    def test_stop_keeps_service_alive_when_unwire_write_fails(self) -> None:
        original = {
            "password": "keep-me",
            "env": {"HTTPS_PROXY": "http://127.0.0.1:41987", "HTTP_PROXY": "http://127.0.0.1:41987"},
        }
        self._write_service(original)
        self.patch_stack(
            mock.patch("couchhop.service.util.is_running", return_value=True),
            mock.patch("couchhop.service.util.write_json", return_value=False),
            mock.patch("couchhop.resume.find_opencode_cli", return_value=None),
        )
        self.assertFalse(service.stop(wait=0.05))
        self.assertFalse(config.QUIT_FILE.exists())
        self.assertEqual(self._read_service(), original)

    def test_stop_when_service_down_clears_stale_dead_local_wire(self) -> None:
        dead = self._dead_local_port()
        self._write_service({
            "password": "keep-me",
            "env": {
                "HTTPS_PROXY": f"http://127.0.0.1:{dead}",
                "HTTP_PROXY": f"http://127.0.0.1:{dead}",
            },
        })
        restart_calls = self._patch_restart(0)
        self.patch_stack(mock.patch("couchhop.service.util.is_running", return_value=False))
        self.assertTrue(service.stop())
        self.assertEqual(len(restart_calls), 1)
        cfg = self._read_service()
        self.assertEqual(cfg["password"], "keep-me")
        self.assertNotIn("env", cfg)

    def test_unwire_restart_failure_rolls_back_exact_file(self) -> None:
        original = (
            '{\n  "password": "keep-me",\n  "custom": [1, 2],\n'
            '  "env": {"HTTPS_PROXY": "http://127.0.0.1:41987", "KEEP": "yes"}\n}\n'
        )
        self.svc_path.write_text(original, encoding="utf-8")
        restart_calls = self._patch_restart(1)
        ok, message = service.unwire()
        self.assertFalse(ok)
        self.assertIn("restart failed", message)
        self.assertEqual(len(restart_calls), 1)
        self.assertEqual(self.svc_path.read_text(encoding="utf-8"), original)

    def test_stale_wire_restart_failure_keeps_file_for_retry(self) -> None:
        dead = self._dead_local_port()
        original = {
            "password": "keep-me",
            "env": {"HTTPS_PROXY": f"http://127.0.0.1:{dead}"},
        }
        self._write_service(original)
        restart_calls = self._patch_restart(1)
        self.assertFalse(service._recover_stale_wire())
        self.assertEqual(self._read_service(), original)
        self.assertFalse(service._recover_stale_wire())
        self.assertEqual(len(restart_calls), 2)
        self.assertEqual(self._read_service(), original)

    def test_stop_timeout_keeps_quit_file_for_service(self) -> None:
        self.patch_stack(
            mock.patch("couchhop.service.util.is_running", return_value=True),
            mock.patch("couchhop.resume.find_opencode_cli", return_value=None),
        )
        self.assertFalse(service.stop(wait=0.01))
        self.assertTrue(config.QUIT_FILE.exists())

    def test_stop_when_service_down_leaves_live_local_wire(self) -> None:
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        live_port = listener.getsockname()[1]
        original = {
            "password": "keep-me",
            "env": {"HTTPS_PROXY": f"http://127.0.0.1:{live_port}"},
        }
        try:
            self._write_service(original)
            self.patch_stack(
                mock.patch("couchhop.service.util.is_running", return_value=False),
                mock.patch("couchhop.resume.find_opencode_cli", return_value=None),
            )
            self.assertTrue(service.stop())
            self.assertEqual(self._read_service(), original)
        finally:
            listener.close()

    def test_stop_when_running_leaves_live_other_proxy_wire(self) -> None:
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        live_port = listener.getsockname()[1]
        original = {
            "password": "keep-me",
            "env": {"HTTPS_PROXY": f"http://127.0.0.1:{live_port}"},
        }
        try:
            self._write_service(original)
            state = {"running": True}

            def fake_running() -> bool:
                if config.QUIT_FILE.exists():
                    state["running"] = False
                return state["running"]

            self.patch_stack(
                mock.patch("couchhop.resume.find_opencode_cli", return_value=None),
                mock.patch("couchhop.service.util.is_running", side_effect=fake_running),
            )
            self.assertTrue(service.stop(wait=1.0))
            self.assertEqual(self._read_service(), original)
        finally:
            listener.close()

    def test_unwire_missing_service_json_does_not_create_file(self) -> None:
        self.patch_stack(mock.patch("couchhop.resume.find_opencode_cli", return_value=None))
        ok, message = service.unwire()
        self.assertTrue(ok)
        self.assertIn("no service.json", message)
        self.assertFalse(self.svc_path.exists())

    def test_startup_recover_stale_wire_clears_dead_localhost(self) -> None:
        dead = self._dead_local_port()
        self._write_service({
            "password": "keep-me",
            "env": {"HTTPS_PROXY": f"http://127.0.0.1:{dead}"},
        })
        restart_calls = self._patch_restart(0)
        self.assertTrue(service._recover_stale_wire())
        self.assertEqual(len(restart_calls), 1)
        cfg = self._read_service()
        self.assertEqual(cfg["password"], "keep-me")
        self.assertNotIn("env", cfg)

        dead2 = self._dead_local_port()
        self._write_service({"env": {"HTTPS_PROXY": f"http://127.0.0.1:{dead2}"}})
        self.assertTrue(service._recover_stale_wire())
        self.assertEqual(len(restart_calls), 2)

    def test_wire_reports_restart_failure_and_preserves_fields(self) -> None:
        self._write_service({"password": "keep-me", "custom": 7})
        restart_calls = self._patch_restart(1)
        ok, message = service.wire(41987)
        self.assertFalse(ok)
        self.assertIn("restart failed", message)
        self.assertEqual(len(restart_calls), 1)
        cfg = self._read_service()
        self.assertEqual(cfg["password"], "keep-me")
        self.assertEqual(cfg["custom"], 7)
        self.assertEqual(cfg["env"]["HTTPS_PROXY"], "http://127.0.0.1:41987")
        self.assertEqual(cfg["env"]["NO_PROXY"], "127.0.0.1,localhost,::1")

    def test_protection_state_reports_port_in_use_error(self) -> None:
        snap = {
            "running": True,
            "proxy_up": False,
            "port": 41987,
            "proxy_error": "[WinError 10048] Only one usage of each socket address",
        }
        self.assertEqual(service.protection_state(snap), ("red", "port 41987 is in use - stop OpenHop"))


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
        for path in (config.PAUSE_FILE, config.EPOCH_FILE, config.WARP_LEAK_FILE):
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

        config.WARP_LEAK_FILE.unlink(missing_ok=True)

    def test_pinned_host_fails_closed_when_warp_path_is_leaking(self) -> None:
        config.PAUSE_FILE.unlink(missing_ok=True)
        warp.record_warp_path({"warp": "off"})
        try:
            with self.assertRaises(proxy.NoRealIpError) as raised:
                proxy._open_upstream("api.opencode.ai", 443)
            self.assertIn("leaking", str(raised.exception))

            client = socket.create_connection(("127.0.0.1", self.port), timeout=3.0)
            try:
                client.sendall(b"CONNECT api.opencode.ai:443 HTTP/1.1\r\nHost: api.opencode.ai:443\r\n\r\n")
                reply = self._read_until(client, b"\r\n\r\n", timeout=5.0)
                self.assertTrue(reply.startswith(b"HTTP/1.1 503"), reply)
                self.assertIn(proxy.NO_REAL_IP_REASON.encode(), reply)
            finally:
                client.close()

            # Non-pinned hosts are not held to the fail-closed path and may still relay.
            upstream = proxy._open_upstream("127.0.0.1", self.echo_port)
            upstream.close()
        finally:
            config.WARP_LEAK_FILE.unlink(missing_ok=True)

    def test_opencode_host_detection(self) -> None:
        self.assertTrue(config.is_pinned_host("api.opencode.ai"))
        self.assertTrue(config.is_pinned_host("[opencode.ai]"))
        self.assertTrue(config.is_pinned_host("sub.opencode.com"))
        self.assertFalse(config.is_pinned_host("example.com"))
        self.assertFalse(config.is_pinned_host("notopencode.ai"))


if __name__ == "__main__":
    unittest.main()
