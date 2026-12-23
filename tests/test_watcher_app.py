"""Tests for the OpenCode watcher and CouchHop app state logic."""
from __future__ import annotations

import time
import unittest

from couchhop.events import EventBus
from couchhop.watcher import OpenCodeWatcher
from tests.support import (
    TempEnvTestCase,
    add_message,
    add_session,
    assistant_ok,
    create_opencode_db,
    free_limit_error,
    model_json,
)


class RecordingWatcherApp:
    def __init__(self, paths) -> None:
        self.paths = paths
        self.events = EventBus(paths.log_file())
        self.calls: list[tuple[str, int | None, dict]] = []

    def on_free_limit(self, sid, retry_after_ms=None, **kwargs) -> None:
        self.calls.append((sid, retry_after_ms, dict(kwargs)))


class WatcherTests(TempEnvTestCase):
    def test_db_poll_forwards_retry_and_created_ms(self) -> None:
        con = create_opencode_db(self.db_path)
        self.addCleanup(con.close)
        add_session(con, "ses_watch001", "Watched chat", model=model_json())
        created = int(time.time() * 1000) - 5000
        error = free_limit_error(1800000)
        error["model"] = {"id": "deepseek-v4.1-flash-free", "providerID": "opencode", "variant": "max"}
        add_message(con, "ses_watch001", "assistant", error, time_created=created, seq=10)

        fake = RecordingWatcherApp(self.paths)
        watcher = OpenCodeWatcher(fake)
        watcher._initialize()
        self.assertEqual(len(fake.calls), 1)
        sid, retry, kw = fake.calls[0]
        self.assertEqual(sid, "ses_watch001")
        self.assertEqual(retry, 1800000)
        self.assertEqual(kw["created_ms"], created)
        self.assertEqual(kw["source"], "db-scan")
        self.assertFalse(kw["live"])
        self.assertEqual(kw["model"], "opencode/deepseek-v4.1-flash-free#max")

        add_message(con, "ses_watch001", "assistant", free_limit_error(90000), time_created=created + 1000, seq=11)
        watcher._poll_db()
        self.assertEqual(len(fake.calls), 2)
        sid, retry, kw = fake.calls[1]
        self.assertEqual(retry, 90000)
        self.assertEqual(kw["created_ms"], created + 1000)
        self.assertTrue(kw["live"])
        self.assertEqual(kw["source"], "db")

        # Non-free-limit errors and normal assistant answers are ignored.
        add_message(con, "ses_watch001", "assistant", assistant_ok("hi"), seq=12)
        add_message(con, "ses_watch001", "assistant", {"error": {"type": "provider.auth", "message": "no"}}, seq=13)
        watcher._poll_db()
        self.assertEqual(len(fake.calls), 2)

    def test_log_poll_forwards_zero_created_ms_and_ignores_other_lines(self) -> None:
        self.log_path.write_text("old line\n", encoding="utf-8")
        fake = RecordingWatcherApp(self.paths)
        watcher = OpenCodeWatcher(fake)
        watcher._initialize()
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write("INFO harmless log line sessionID=ses_ignore001\n")
            fh.write("ERROR provider.free-limit sessionID=ses_log00001 retry later\n")
            fh.write('WARN {"sessionID":"ses_log00002","message":"FreeUsageLimit"}\n')
        watcher._poll_log()
        self.assertEqual([c[0] for c in fake.calls], ["ses_log00001", "ses_log00002"])
        for _sid, retry, kw in fake.calls:
            self.assertIsNone(retry)
            self.assertEqual(kw["created_ms"], 0)
            self.assertEqual(kw["source"], "log")
            self.assertTrue(kw["live"])


class AppFreeLimitTests(TempEnvTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.con = create_opencode_db(self.db_path)
        self.addCleanup(self.con.close)
        self.app = self.make_app()
        self.app.settings.update({"probe_before_resume": True, "auto_hop_idle": True})
        self.app.state.data["current_ip"] = "203.0.113.9"
        self.app.state.save()

    def _add_chat(self, sid: str, title: str = "Real chat", *, directory: str = "C:/work/project", **kwargs) -> None:
        add_session(self.con, sid, title, directory, model_json(), **kwargs)

    def test_live_scan_finds_session_but_does_not_burn_current_ip(self) -> None:
        self._add_chat("ses_live0001")
        watcher = OpenCodeWatcher(self.app)
        watcher._initialize()
        self.app.state.data["current_ip"] = "203.0.113.9"
        created = int(time.time() * 1000) - 500
        retry_ms = 3600000
        add_message(self.con, "ses_live0001", "assistant", free_limit_error(retry_ms), time_created=created, seq=1)
        watcher._poll_db()

        rec = self.app.state.data["sessions"]["ses_live0001"]
        self.assertEqual(rec["status"], "blocked")
        self.assertEqual(rec["retry_after_ms"], retry_ms)
        self.assertAlmostEqual(rec["back_at"], (created + retry_ms) / 1000.0, delta=0.01)
        self.assertEqual(self.app.state.data["burned"], {}, "watcher/live errors must not burn the IP directly")
        self.assertEqual(self.app.state.data["guard"]["consecutive_burned"], 0)

        # A retry-less log line for the same error must not overwrite precise back_at.
        back_before = rec["back_at"]
        seen_before = rec["last_seen"]
        open_count_before = sum(1 for e in self.app.events.recent(100) if e["kind"] == "opencode")
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write("ERROR FreeUsageLimit sessionID=ses_live0001\n")
        watcher._poll_log()
        rec = self.app.state.data["sessions"]["ses_live0001"]
        self.assertEqual(rec["back_at"], back_before)
        self.assertEqual(rec["last_seen"], seen_before)
        open_count_after = sum(1 for e in self.app.events.recent(100) if e["kind"] == "opencode")
        self.assertEqual(open_count_after, open_count_before)
        self.assertEqual(self.app.state.data["burned"], {})

    def test_probe_archived_and_legacy_openhop_sessions_are_ignored(self) -> None:
        self._add_chat("ses_probe0001", "CouchHop probe", time_archived=123)
        self._add_chat("ses_archive01", "Normal chat", time_archived=456)
        self._add_chat("ses_legacy001", "openhop · IP test")
        self._add_chat("ses_legacy002", "IP test")
        self._add_chat("ses_dirprobe1", "x", directory="C:/fixtures/AppData/Local/CouchHop/probe")
        self._add_chat("ses_opentest1", "x", directory="C:/fixtures/AppData/Local/openhop/ip-test")
        self._add_chat("ses_noted0001", "looks normal")
        self.app.note_probe_session("ses_noted0001")
        now_ms = int(time.time() * 1000)
        seq = 0
        for sid in ("ses_probe0001", "ses_archive01", "ses_legacy001", "ses_legacy002", "ses_dirprobe1", "ses_opentest1", "ses_noted0001"):
            seq += 1
            add_message(self.con, sid, "assistant", free_limit_error(1000), time_created=now_ms, seq=seq)
        watcher = OpenCodeWatcher(self.app)
        watcher._initialize()
        self.assertEqual(self.app.state.data["sessions"], {})

    def test_handed_off_session_errors_are_ignored(self) -> None:
        self._add_chat("ses_handed001")
        now = time.time()
        self.app.state.data["sessions"]["ses_handed001"] = {
            "id": "ses_handed001",
            "title": "Handed off",
            "status": "handed_off",
            "attempts": 3,
            "fork_attempts": 1,
            "handoff_to": "ses_forknew01",
            "resolved_at": now,
            "last_seen": now - 100,
            "next_attempt_at": 0.0,
        }
        self.app.state.save()
        self.app.on_free_limit(
            "ses_handed001",
            3600000,
            source="db",
            live=True,
            model="opencode/demo#max",
            created_ms=int((now + 5000) * 1000),
        )
        rec = self.app.state.data["sessions"]["ses_handed001"]
        self.assertEqual(rec["status"], "handed_off")
        self.assertEqual(rec["handoff_to"], "ses_forknew01")
        self.assertEqual(rec["last_seen"], now - 100)
        self.assertEqual(self.app.state.data["burned"], {})

    def test_stale_error_for_resolved_session_is_ignored_but_new_error_reopens(self) -> None:
        self._add_chat("ses_resolved1")
        now = time.time()
        self.app.state.data["sessions"]["ses_resolved1"] = {
            "id": "ses_resolved1",
            "title": "Resolved",
            "status": "resolved",
            "attempts": 2,
            "fork_attempts": 0,
            "handoff_to": "",
            "resolved_at": now,
            "last_seen": now - 30,
            "next_attempt_at": 0.0,
            "note": "continue delivered",
        }
        self.app.state.save()

        # DB row created before resolved_at: stale, ignore completely.
        self.app.on_free_limit(
            "ses_resolved1",
            3600000,
            source="db-scan",
            live=False,
            created_ms=int((now - 1.0) * 1000),
        )
        rec = self.app.state.data["sessions"]["ses_resolved1"]
        self.assertEqual(rec["status"], "resolved")
        self.assertEqual(rec["resolved_at"], now)
        self.assertEqual(rec["attempts"], 2)
        self.assertEqual(rec["last_seen"], now - 30)

        # A genuinely newer error (after resolved_at) reopens the session.
        self.app.on_free_limit(
            "ses_resolved1",
            3600000,
            source="db",
            live=False,
            created_ms=int((now + 2.0) * 1000),
        )
        rec = self.app.state.data["sessions"]["ses_resolved1"]
        self.assertEqual(rec["status"], "blocked")
        self.assertEqual(rec["attempts"], 0)
        self.assertEqual(rec["fork_attempts"], 0)
        self.assertEqual(rec["resolved_at"], 0.0)
        self.assertGreater(rec["last_seen"], now)

    def test_forked_child_with_free_limit_is_marked_non_forkable(self) -> None:
        self._add_chat("ses_parent0001", "Original")
        self._add_chat("ses_child0001", "Original (fork #1)", fork_session_id="ses_parent0001")
        self.app.on_free_limit(
            "ses_child0001",
            3600000,
            source="db",
            live=True,
            model="opencode/demo#max",
            created_ms=int(time.time() * 1000),
        )
        rec = self.app.state.data["sessions"]["ses_child0001"]
        self.assertTrue(rec["is_fork"])
        self.assertEqual(rec["fork_of"], "ses_parent0001")
        self.assertEqual(rec["fork_attempts"], 2)

        # A later error on the resolved fork reopens it without re-enabling forks.
        with self.app.state_lock:
            rec["status"] = "resolved"
            rec["attempts"] = 2
            rec["resolved_at"] = time.time()
            self.app.state.save()
        self.app.on_free_limit(
            "ses_child0001",
            3600000,
            source="db",
            live=True,
            model="opencode/demo#max",
            created_ms=int((time.time() + 2) * 1000),
        )
        rec = self.app.state.data["sessions"]["ses_child0001"]
        self.assertEqual(rec["status"], "blocked")
        self.assertEqual(rec["attempts"], 0)
        self.assertEqual(rec["fork_attempts"], 2)
        self.assertTrue(rec["is_fork"])

    def test_log_error_for_resolved_session_reopens(self) -> None:
        self._add_chat("ses_resolved2")
        now = time.time()
        self.app.state.data["sessions"]["ses_resolved2"] = {
            "id": "ses_resolved2",
            "title": "Resolved",
            "status": "resolved",
            "attempts": 1,
            "fork_attempts": 0,
            "resolved_at": now,
            "last_seen": now - 10,
            "next_attempt_at": 0.0,
        }
        self.app.state.save()
        self.app.on_free_limit("ses_resolved2", 0, source="log", live=True, created_ms=0)
        self.assertEqual(self.app.state.data["sessions"]["ses_resolved2"]["status"], "blocked")

    def test_duplicate_db_and_log_errors_keep_precise_back_at_and_emit_once(self) -> None:
        self._add_chat("ses_dup000001")
        retry = 5400000
        self.app.on_free_limit("ses_dup000001", retry, source="db", live=True, created_ms=int(time.time() * 1000))
        rec = self.app.state.data["sessions"]["ses_dup000001"]
        back_at = rec["back_at"]
        seen = rec["last_seen"]
        events_before = len(self.app.events.recent(100))
        self.app.on_free_limit("ses_dup000001", None, source="log", live=True, created_ms=0)
        rec = self.app.state.data["sessions"]["ses_dup000001"]
        self.assertEqual(rec["back_at"], back_at)
        self.assertEqual(rec["last_seen"], seen)
        self.assertEqual(len(self.app.events.recent(100)), events_before)
        self.assertEqual(self.app.state.data["burned"], {})

    def test_archived_session_is_not_tracked(self) -> None:
        self._add_chat("ses_arch00001", "Old", time_archived=999)
        self.app.on_free_limit("ses_arch00001", 1000, source="db", live=True)
        self.assertEqual(self.app.state.data["sessions"], {})

    def test_dismiss_clear_and_burn_helpers(self) -> None:
        now = time.time()
        self.app.state.data["sessions"] = {
            "a": {"id": "a", "status": "blocked"},
            "b": {"id": "b", "status": "resolved"},
            "c": {"id": "c", "status": "handed_off"},
        }
        self.app.state.save()
        res = self.app.clear_finished()
        self.assertEqual(res["count"], 2)
        self.assertEqual(list(self.app.state.data["sessions"].keys()), ["a"])
        self.assertTrue(self.app.dismiss_session("a")["ok"])
        self.assertFalse(self.app.dismiss_session("a")["ok"])

        self.app.burn_ip("198.51.100.7", now + 100, "test")
        self.assertTrue(self.app.is_burned("198.51.100.7"))
        self.assertEqual(self.app.burned_entry("198.51.100.7")["reason"], "test")
        self.app.burn_ip("198.51.100.7", now + 50, "older")
        self.assertEqual(self.app.burned_entry("198.51.100.7")["reason"], "test")
        self.app.burn_ip("198.51.100.7", now + 500, "newer")
        self.assertEqual(self.app.burned_entry("198.51.100.7")["reason"], "newer")
        self.app.state.data["burned"]["198.51.100.8"] = {"at": now - 100, "until": now - 1, "reason": "expired"}
        self.assertFalse(self.app.is_burned("198.51.100.8"))
        self.assertIsNone(self.app.burned_entry(""))
        self.assertIsNone(self.app.burned_entry("198.51.100.99"))

    def test_snapshot_counts_sorting_and_warp_leak(self) -> None:
        now = time.time()
        self.app.state.data.update(
            current_ip="203.0.113.5",
            current_ip_at=now,
            current_ip_info={"warp": "off", "loc": "NO", "colo": "OSL"},
            sessions={
                "resolved": {"id": "resolved", "status": "resolved", "last_seen": now - 10},
                "blocked_old": {"id": "blocked_old", "status": "blocked", "last_seen": now - 100},
                "blocked_new": {"id": "blocked_new", "status": "blocked", "last_seen": now - 5},
                "handed": {"id": "handed", "status": "handed_off", "last_seen": now - 20, "handoff_to": "new"},
            },
            burned={"203.0.113.9": {"at": now, "until": now + 100, "reason": "probe"}},
            stats={"probes": 2, "resumes": 1},
        )
        self.app.state.save()
        self.app.egress.status = lambda force=False: {"active": "warp", "label": "Cloudflare WARP", "lanes": {}, "warp": {}, "tor": {}, "custom": {}}
        self.app.opencode.info = lambda force=False: {"cli": {"found": True}}
        self.app.opencode.wiring_status = lambda: {"wired_to_couchhop": True, "foreign_proxy": False, "exists": True, "backups": {"count": 0}}
        self.app.proxy.stats = lambda: {"running": True, "port": self.app.proxy.port, "total": 0, "errors": 0}
        snap = self.app.snapshot()
        self.assertIn("busy", snap)
        self.assertEqual([s["id"] for s in snap["sessions"]], ["blocked_new", "blocked_old", "handed", "resolved"])
        self.assertEqual(snap["stats"]["blocked_count"], 2)
        self.assertEqual(snap["stats"]["resolved_count"], 1)
        self.assertEqual(snap["stats"]["handed_off_count"], 1)
        self.assertEqual(snap["stats"]["active_sessions"], 4)
        self.assertTrue(snap["egress"]["warp_leak"])
        self.assertEqual(snap["egress"]["ip"], "203.0.113.5")
        self.assertEqual(snap["egress"]["burned_count"], 1)
        self.assertIsNone(snap["egress"]["current_burned"])
        self.assertIn("guard", snap)

    def test_snapshot_flags_burned_current_ip(self) -> None:
        now = time.time()
        self.app.state.data.update(
            current_ip="203.0.113.6",
            current_ip_at=now,
            current_ip_info={"warp": "on"},
            burned={"203.0.113.6": {"at": now, "until": now + 60, "reason": "probe", "session": "s"}},
        )
        self.app.state.save()
        self.app.egress.status = lambda force=False: {"active": "warp", "label": "Cloudflare WARP", "lanes": {}, "warp": {}, "tor": {}, "custom": {}}
        self.app.opencode.info = lambda force=False: {}
        self.app.opencode.wiring_status = lambda: {"wired_to_couchhop": False, "foreign_proxy": False, "exists": False, "backups": {"count": 0}}
        self.app.proxy.stats = lambda: {"running": False, "port": self.app.proxy.port, "total": 0, "errors": 0}
        snap = self.app.snapshot()
        self.assertFalse(snap["egress"]["warp_leak"])
        self.assertEqual(snap["egress"]["current_burned"]["reason"], "probe")
        self.assertEqual(snap["egress"]["burned_count"], 1)


if __name__ == "__main__":
    unittest.main()
