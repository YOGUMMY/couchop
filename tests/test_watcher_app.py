"""Tests for the OpenCode watcher and CouchHop app state logic."""
from __future__ import annotations

import time
import unittest
from unittest import mock

from couchhop import app as app_mod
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
        self.refused: list[tuple[str, str]] = []

    def on_free_limit(self, sid, retry_after_ms=None, **kwargs) -> None:
        self.calls.append((sid, retry_after_ms, dict(kwargs)))

    def on_connection_refused(self, message: str = "", *, source: str = "log") -> None:
        self.refused.append((str(source), str(message)))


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

    def test_log_poll_waits_for_complete_newline_terminated_lines(self) -> None:
        self.log_path.write_text("old line\n", encoding="utf-8")
        fake = RecordingWatcherApp(self.paths)
        watcher = OpenCodeWatcher(fake)
        watcher._initialize()
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write("ERROR provider.free-limit sessionID=ses_partial01 ")
        watcher._poll_log()
        self.assertEqual(fake.calls, [], "partial trailing line must wait for its newline")
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write("done\r\n")
        watcher._poll_log()
        self.assertEqual([c[0] for c in fake.calls], ["ses_partial01"])
        self.assertEqual(fake.calls[0][2]["source"], "log")
        self.assertTrue(fake.calls[0][2]["live"])

    def test_db_poll_uses_rowid_so_new_chat_with_lower_seq_is_seen(self) -> None:
        con = create_opencode_db(self.db_path)
        self.addCleanup(con.close)
        add_session(con, "ses_oldchat01", "Old long chat", model=model_json())
        add_session(con, "ses_newchat01", "New chat", model=model_json())
        # seq is per-session: the old chat owns the global maximum even though
        # a brand-new chat starts again at tiny sequence numbers.
        add_message(con, "ses_oldchat01", "assistant", assistant_ok("hi"), seq=31098)
        fake = RecordingWatcherApp(self.paths)
        watcher = OpenCodeWatcher(fake)
        watcher._initialize()
        self.assertEqual(fake.calls, [])

        created = int(time.time() * 1000) - 1000
        add_message(con, "ses_newchat01", "assistant", free_limit_error(120000), time_created=created, seq=4)
        watcher._poll_db()
        self.assertEqual([c[0] for c in fake.calls], ["ses_newchat01"])
        sid, retry, kw = fake.calls[0]
        self.assertEqual(retry, 120000)
        self.assertEqual(kw["created_ms"], created)
        self.assertEqual(kw["source"], "db")
        self.assertTrue(kw["live"])

    def test_db_poll_rescans_recent_errors_when_rowids_roll_back(self) -> None:
        con = create_opencode_db(self.db_path)
        add_session(con, "ses_roll00001", "Chat", model=model_json())
        for i in range(5):
            add_message(con, "ses_roll00001", "user", {"text": f"m{i}"}, seq=i + 1)
        fake = RecordingWatcherApp(self.paths)
        watcher = OpenCodeWatcher(fake)
        watcher._initialize()
        self.assertEqual(fake.calls, [])
        con.close()

        # Simulate a recreated/restored database whose rowids are lower than before.
        self.db_path.unlink()
        con2 = create_opencode_db(self.db_path)
        self.addCleanup(con2.close)
        add_session(con2, "ses_roll00002", "Chat", model=model_json())
        add_message(con2, "ses_roll00002", "assistant", free_limit_error(60000), seq=1)
        watcher._poll_db()
        self.assertEqual([c[0] for c in fake.calls], ["ses_roll00002"])
        self.assertEqual(fake.calls[0][2]["source"], "db-scan")
        self.assertFalse(fake.calls[0][2]["live"])

        add_message(con2, "ses_roll00002", "assistant", free_limit_error(30000), seq=2)
        watcher._poll_db()
        self.assertEqual(len(fake.calls), 2)
        self.assertTrue(fake.calls[1][2]["live"])
        self.assertEqual(fake.calls[1][2]["source"], "db")

    def test_log_poll_reports_econnrefused_variants_without_stealing_free_limit(self) -> None:
        self.log_path.write_text("old line\n", encoding="utf-8")
        fake = RecordingWatcherApp(self.paths)
        watcher = OpenCodeWatcher(fake)
        watcher._initialize()
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write("INFO connecting via loopback: connect ECONNREFUSED 127.0.0.1:42828\n")
            fh.write("ERROR FetchError: fetch failed Error: connect ECONNREFUSED ::1:42828\n")
            fh.write("WARN probe failed with WinError 10061 in background\n")
            fh.write("WARN browser reported net::ERR_CONNECTION_REFUSED\n")
            fh.write("INFO harmless log line\n")
            fh.write("ERROR provider.free-limit sessionID=ses_refuse01 retry later\n")
        watcher._poll_log()
        self.assertEqual([src for src, _msg in fake.refused], ["log", "log", "log", "log"])
        self.assertEqual([c[0] for c in fake.calls], ["ses_refuse01"])

    def test_initialize_scans_recent_refused_lines_from_prior_run(self) -> None:
        now = time.time()
        recent = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 60))
        older = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 2 * 3600))
        self.log_path.write_text(
            f"ERROR timestamp={older} connect ECONNREFUSED 127.0.0.1:42828\n"
            f"ERROR timestamp={recent} fetch failed: ECONNREFUSED 127.0.0.1:42828\n"
            f"WARN timestamp={recent} another ECONNREFUSED line\n",
            encoding="utf-8",
        )
        fake = RecordingWatcherApp(self.paths)
        watcher = OpenCodeWatcher(fake)
        watcher._initialize()
        self.assertEqual(fake.refused, [("log-scan", "")])
        self.assertEqual(watcher._log_offset, self.log_path.stat().st_size)
        # Lines present at startup are not re-reported by later polls.
        watcher._poll_log()
        self.assertEqual(len(fake.refused), 1)

    def test_scan_ignores_old_or_untimestamped_refused_lines(self) -> None:
        now = time.time()
        old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 3 * 3600))
        self.log_path.write_text(
            f"ERROR timestamp={old} connect ECONNREFUSED 127.0.0.1:42828\n"
            "ERROR ECONNREFUSED without timestamp\n"
            "INFO unrelated line\n",
            encoding="utf-8",
        )
        fake = RecordingWatcherApp(self.paths)
        watcher = OpenCodeWatcher(fake)
        watcher._initialize()
        self.assertEqual(fake.refused, [])

        # A recent timestamped line is enough on its own.
        recent = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 30))
        self.log_path.write_text(f"ERROR timestamp={recent} connect ECONNREFUSED 127.0.0.1:9\n", encoding="utf-8")
        watcher2 = OpenCodeWatcher(fake)
        watcher2._initialize()
        self.assertEqual(fake.refused, [("log-scan", "")])

    def test_initialize_skips_scan_when_log_missing_and_parse_handles_bad_timestamps(self) -> None:
        self.log_path.unlink(missing_ok=True)
        fake = RecordingWatcherApp(self.paths)
        watcher = OpenCodeWatcher(fake)
        watcher._initialize()
        self.assertEqual(fake.refused, [])
        self.assertEqual(watcher._log_offset, 0)
        self.assertEqual(OpenCodeWatcher._parse_log_timestamp("not-a-date"), 0.0)
        self.assertGreater(OpenCodeWatcher._parse_log_timestamp("2026-12-23T23:04:11.123Z"), 0.0)

    def test_refused_report_error_is_logged_without_breaking_poll(self) -> None:
        class BrokenApp(RecordingWatcherApp):
            def on_connection_refused(self, message: str = "", *, source: str = "log") -> None:
                raise RuntimeError("scheduler down")

        self.log_path.write_text("old line\n", encoding="utf-8")
        fake = BrokenApp(self.paths)
        watcher = OpenCodeWatcher(fake)
        watcher._initialize()
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write("ERROR connect ECONNREFUSED 127.0.0.1:42828\n")
        watcher._poll_log()
        self.assertTrue(any("Could not schedule connection auto-repair" in e["message"] for e in fake.events.recent(20)))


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
            created_ms=int((now - 5) * 1000),
        )
        rec = self.app.state.data["sessions"]["ses_handed001"]
        self.assertEqual(rec["status"], "handed_off")
        self.assertEqual(rec["handoff_to"], "ses_forknew01")
        self.assertEqual(rec["last_seen"], now - 100)
        self.assertEqual(self.app.state.data["burned"], {})

    def test_new_error_for_handed_off_session_reopens_and_clears_probe(self) -> None:
        self._add_chat("ses_handed002")
        now = time.time()
        self.app.state.data["current_ip"] = "203.0.113.9"
        self.app.state.data["last_probe"] = {"ip": "203.0.113.9", "verdict": "works", "at": now - 30}
        self.app.state.data["sessions"]["ses_handed002"] = {
            "id": "ses_handed002",
            "title": "Handed off",
            "status": "handed_off",
            "attempts": 4,
            "handoff_attempts": 2,
            "fork_attempts": 0,
            "is_fork": False,
            "fork_of": "",
            "handoff_to": "ses_new000002",
            "handoff_title": "Handed off · continued",
            "handoff_context": {"message_count": 2},
            "resolved_at": now - 60,
            "stale": True,
            "stale_at": now - 30,
            "resume_free_limits": 2,
            "last_seen": now - 120,
            "next_attempt_at": 0.0,
        }
        self.app.state.save()
        created_ms = int((now - 10) * 1000)  # after resolved_at, so genuinely new
        self.app.on_free_limit(
            "ses_handed002",
            3600000,
            source="db",
            live=True,
            model="opencode/demo#max",
            created_ms=created_ms,
        )
        rec = self.app.state.data["sessions"]["ses_handed002"]
        self.assertEqual(rec["status"], "blocked")
        self.assertEqual(rec["attempts"], 0)
        self.assertEqual(rec["handoff_attempts"], 0)
        self.assertFalse(rec["stale"])
        self.assertEqual(rec["stale_at"], 0.0)
        self.assertEqual(rec["resolved_at"], 0.0)
        self.assertEqual(rec["handoff_to"], "")
        self.assertEqual(rec["handoff_title"], "")
        self.assertEqual(rec["handoff_context"], {})
        self.assertEqual(rec["resume_free_limits"], 0)
        self.assertAlmostEqual(rec["back_at"], (created_ms + 3600000) / 1000.0, delta=0.01)
        self.assertGreaterEqual(rec["next_attempt_at"], now)
        self.assertEqual(self.app.state.data["last_probe"], {})
        self.assertEqual(self.app.state.data["burned"], {})

    def test_log_error_for_handed_off_session_reopens_without_clearing_other_ip_probe(self) -> None:
        self._add_chat("ses_handed003")
        now = time.time()
        self.app.state.data["current_ip"] = "203.0.113.9"
        self.app.state.data["last_probe"] = {"ip": "203.0.113.99", "verdict": "works", "at": now}
        self.app.state.data["sessions"]["ses_handed003"] = {
            "id": "ses_handed003",
            "title": "Handed off",
            "status": "handed_off",
            "attempts": 3,
            "handoff_attempts": 1,
            "resolved_at": now,
            "handoff_to": "ses_new000003",
            "handoff_title": "Handed off · continued",
            "last_seen": now - 5,
            "next_attempt_at": 0.0,
        }
        self.app.state.save()
        self.app.on_free_limit("ses_handed003", 0, source="log", live=True, created_ms=0)
        rec = self.app.state.data["sessions"]["ses_handed003"]
        self.assertEqual(rec["status"], "blocked")
        self.assertEqual(rec["handoff_to"], "")
        self.assertEqual(rec["attempts"], 0)
        self.assertEqual(self.app.state.data["burned"], {})
        self.assertEqual(self.app.state.data["last_probe"]["ip"], "203.0.113.99")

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

    def test_resume_session_free_limit_updates_back_at_and_failure_count(self) -> None:
        self.app.proxy.start()
        sid = "ses_resume0001"
        self._add_chat(sid, "Blocked chat")
        until = time.time() + 7200
        self.app.opencode.resume_session = lambda *a, **kw: {  # type: ignore[method-assign]
            "ok": False,
            "reason": "free-limit",
            "note": "free usage limit reached",
            "session_id": sid,
            "forked": False,
            "retry_after_ms": 7200000,
            "back_at": until,
        }
        res = self.app.resume_session(sid)
        self.assertFalse(res["ok"])
        self.assertAlmostEqual(res["back_at"], until, places=3)
        self.assertEqual(res["retry_after_ms"], 7200000)
        rec = self.app.state.data["sessions"][sid]
        self.assertEqual(rec["status"], "blocked")
        self.assertEqual(rec["last_failure"], "free-limit")
        self.assertEqual(rec["resume_free_limits"], 1)
        self.assertAlmostEqual(rec["back_at"], until, places=3)
        self.assertEqual(rec["retry_after_ms"], 7200000)
        self.assertEqual(rec["attempts"], 1)
        self.assertEqual(self.app.state.data["burned"], {})

        self.app.opencode.resume_session = lambda *a, **kw: {  # type: ignore[method-assign]
            "ok": True,
            "reason": "ok",
            "note": "continue delivered",
            "session_id": sid,
            "forked": False,
        }
        res = self.app.resume_session(sid)
        self.assertTrue(res["ok"])
        rec = self.app.state.data["sessions"][sid]
        self.assertEqual(rec["status"], "resolved")
        self.assertEqual(rec["resume_free_limits"], 0)
        self.assertFalse(rec["stale"])
        self.assertEqual(self.app.state.data["stats"]["resumes"], 1)

    def test_resume_session_free_limit_without_back_at_uses_next_midnight(self) -> None:
        self.app.proxy.start()
        sid = "ses_resume0002"
        self._add_chat(sid, "Blocked chat")
        self.app.opencode.resume_session = lambda *a, **kw: {  # type: ignore[method-assign]
            "ok": False,
            "reason": "free-limit",
            "note": "free usage limit reached",
            "session_id": sid,
            "forked": False,
        }
        before = time.time()
        res = self.app.resume_session(sid)
        self.assertFalse(res["ok"])
        rec = self.app.state.data["sessions"][sid]
        self.assertEqual(rec["resume_free_limits"], 1)
        self.assertGreater(rec["back_at"], before)
        self.assertAlmostEqual(res["back_at"], rec["back_at"], places=3)
        self.assertEqual(res["retry_after_ms"], 0)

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


class ContinuationAppTests(TempEnvTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.con = create_opencode_db(self.db_path)
        self.addCleanup(self.con.close)
        self.app = self.make_app(start_proxy=True)
        self.app.settings.update({"probe_before_resume": True, "auto_hop_idle": True})
        self.app.state.data["current_ip"] = "203.0.113.9"
        self.app.state.data["current_ip_at"] = time.time()
        self.app.state.save()

    def _add_chat(self, sid: str, title: str = "Original", **kwargs) -> None:
        add_session(self.con, sid, title, "C:/work/project", model_json(), **kwargs)

    def _record(self, sid: str, **overrides) -> None:
        now = time.time()
        rec = {
            "id": sid,
            "title": "Original",
            "directory": "C:/work/project",
            "model": "opencode/demo#max",
            "first_seen": now - 100,
            "last_seen": now - 10,
            "attempts": 0,
            "handoff_attempts": 0,
            "fork_attempts": 0,
            "is_fork": False,
            "fork_of": "",
            "status": "blocked",
            "stale": False,
            "stale_at": 0.0,
            "last_failure": "free-limit",
            "note": "Free usage limit reached",
            "retry_after_ms": 3600000,
            "back_at": now + 3600,
            "next_attempt_at": now - 1,
            "resolved_at": 0.0,
            "handoff_to": "",
            "handoff_title": "",
            "handoff_context": {},
            "resume_free_limits": 0,
        }
        rec.update(overrides)
        self.app.state.data.setdefault("sessions", {})[sid] = rec
        self.app.state.save()

    def _handoff_stub(self, outcomes: list[dict]) -> list[tuple]:
        calls: list[tuple] = []
        results = iter(outcomes)

        def handoff_session(sid: str, model: str, port: int, timeout: float = 60.0):
            calls.append((sid, model, port, timeout))
            try:
                result = next(results)
            except StopIteration:
                result = {"ok": False, "reason": "error", "note": "no more stub outcomes"}
            out = {
                "ok": False,
                "reason": "error",
                "handoff": True,
                "session_id": "",
                "old_session_id": sid,
                "title": "",
                "context": {},
                "note": "",
                "elapsed": 1.0,
            }
            out.update(result)
            return out

        self.app.opencode.handoff_session = handoff_session  # type: ignore[method-assign]
        return calls

    def test_continue_session_success_records_handoff_context_and_supersedes_legacy_forks(self) -> None:
        self._add_chat("ses_root000001", "Original")
        self._add_chat("ses_fork000001", "Original (fork #1)", fork_session_id="ses_root000001")
        self._add_chat("ses_fork000002", "Original (fork #2)", fork_session_id="ses_root000001")
        self._record("ses_root000001", title="Original", attempts=2, stale=True, stale_at=time.time() - 5)
        self._record("ses_fork000001", title="Original (fork #1)", is_fork=True, fork_of="ses_root000001", fork_attempts=2, attempts=2)
        self._record("ses_fork000002", title="Original (fork #2)", is_fork=True, fork_of="ses_root000001", fork_attempts=2, attempts=2)
        ctx = {
            "used_compaction": True,
            "compaction_seq": 30648,
            "summary_chars": 8029,
            "summary_truncated": False,
            "message_count": 1,
            "latest_request_chars": 120,
            "latest_request_excerpt": "okay lets try and implement the same thing but with LEAGUES",
            "recent_excerpt": [{"role": "user", "text": "okay lets try and implement the same thing but with LEAGUES"}],
            "prompt_chars": 9676,
        }
        calls = self._handoff_stub(
            [
                {
                    "ok": True,
                    "reason": "ok",
                    "session_id": "ses_new0000001",
                    "title": "Original · continued",
                    "context": ctx,
                    "elapsed": 5.34,
                }
            ]
        )

        res = self.app.continue_session("ses_root000001", manual=True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["handoff"])
        self.assertFalse(res["forked"])
        self.assertEqual(res["session_id"], "ses_new0000001")
        self.assertEqual(res["title"], "Original · continued")
        self.assertEqual(res["old_title"], "Original")
        self.assertEqual(res["old_session_id"], "ses_root000001")
        self.assertEqual(calls, [("ses_root000001", "opencode/demo#max", self.app.proxy.port, 60.0)])

        root = self.app.state.data["sessions"]["ses_root000001"]
        self.assertEqual(root["status"], "handed_off")
        self.assertEqual(root["handoff_to"], "ses_new0000001")
        self.assertEqual(root["handoff_title"], "Original · continued")
        self.assertEqual(root["handoff_context"], ctx)
        self.assertEqual(root["note"], "Continued in a fresh chat")
        self.assertEqual(root["last_failure"], "")
        self.assertFalse(root["stale"])
        self.assertEqual(root["stale_at"], 0.0)
        self.assertEqual(root["next_attempt_at"], 0.0)
        self.assertEqual(root["attempts"], 3)
        self.assertEqual(root["handoff_attempts"], 1)
        self.assertGreater(root["last_handoff_at"], 0)
        self.assertGreater(root["resolved_at"], 0)

        for child_sid in ("ses_fork000001", "ses_fork000002"):
            child = self.app.state.data["sessions"][child_sid]
            self.assertEqual(child["status"], "handed_off")
            self.assertEqual(child["handoff_to"], "ses_new0000001")
            self.assertEqual(child["handoff_title"], "Original · continued")
            self.assertIn("superseded", child["note"].lower())
            self.assertEqual(child["next_attempt_at"], 0.0)
            self.assertFalse(child["stale"])

        stats = self.app.state.data["stats"]
        self.assertEqual(stats["continuations"], 1)
        self.assertEqual(stats["handoff_attempts"], 1)
        self.assertEqual(stats["handoffs_failed"], 0)
        self.assertEqual(stats["forks"], 0)
        self.assertEqual(self.app.state.data["guard"]["consecutive_burned"], 0)
        handoffs = self.app.state.data["handoffs"]
        self.assertEqual(len(handoffs), 1)
        entry = handoffs[0]
        self.assertEqual(entry["old"], "ses_root000001")
        self.assertEqual(entry["new"], "ses_new0000001")
        self.assertEqual(entry["kind"], "continuation")
        self.assertEqual(entry["old_title"], "Original")
        self.assertEqual(entry["title"], "Original · continued")
        self.assertTrue(entry["manual"])
        self.assertAlmostEqual(entry["elapsed"], 5.34)
        self.assertEqual(entry["legacy_forks_superseded"], 2)
        self.assertEqual(entry["context"], ctx)
        events = [e for e in self.app.events.recent(50) if e["kind"] == "handoff"]
        self.assertTrue(any(e["level"] == "ok" and "Original · continued" in e["message"] for e in events))
        self.assertTrue(self.app.guard._wake.is_set())

    def test_continue_session_free_limit_burns_ip_and_counts_failure(self) -> None:
        self._add_chat("ses_root000002", "Blocked")
        self._record("ses_root000002", title="Blocked", stale=True, stale_at=time.time() - 10)
        until = time.time() + 7200
        self._handoff_stub(
            [
                {
                    "ok": False,
                    "reason": "free-limit",
                    "note": "fresh chat hit the free usage limit",
                    "title": "Blocked · continued",
                    "session_id": "",
                    "back_at": until,
                }
            ]
        )

        res = self.app.continue_session("ses_root000002", manual=True)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "free-limit")
        self.assertTrue(res["handoff"])
        self.assertFalse(res["forked"])
        self.assertEqual(res["title"], "Blocked · continued")
        self.assertEqual(res["old_title"], "Blocked")

        rec = self.app.state.data["sessions"]["ses_root000002"]
        self.assertEqual(rec["status"], "blocked")
        self.assertTrue(rec["stale"])
        self.assertGreater(rec["stale_at"], 0)
        self.assertEqual(rec["last_failure"], "free-limit")
        self.assertEqual(rec["note"], "fresh chat hit the free usage limit")
        self.assertGreater(rec["next_attempt_at"], time.time() + 1)
        self.assertLess(rec["next_attempt_at"], time.time() + 10)
        self.assertEqual(rec["handoff_attempts"], 1)
        self.assertEqual(rec["attempts"], 1)
        self.assertGreater(rec["last_handoff_at"], 0)

        stats = self.app.state.data["stats"]
        self.assertEqual(stats["handoffs_failed"], 1)
        self.assertEqual(stats["handoff_attempts"], 1)
        self.assertEqual(stats["continuations"], 0)
        burned = self.app.state.data["burned"]["203.0.113.9"]
        self.assertAlmostEqual(burned["until"], until, places=3)
        self.assertEqual(burned["reason"], "fresh continuation hit the free limit")
        self.assertEqual(burned["session"], "ses_root000002")
        self.assertEqual(self.app.state.data["guard"]["consecutive_burned"], 1)
        events = [e for e in self.app.events.recent(50) if e["kind"] == "handoff"]
        self.assertTrue(any(e["level"] == "warn" and "also hit the free limit" in e["message"] for e in events))

    def test_continue_session_error_schedules_retry_without_burning(self) -> None:
        self._add_chat("ses_root000003", "Blocked")
        self._record("ses_root000003", title="Blocked")
        self._handoff_stub(
            [
                {
                    "ok": False,
                    "reason": "error",
                    "note": "no fresh chat was created in time",
                    "title": "Blocked · continued",
                    "session_id": "",
                }
            ]
        )
        before = time.time()
        res = self.app.continue_session("ses_root000003", manual=True)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "error")
        self.assertEqual(res["title"], "Blocked · continued")
        self.assertEqual(res["old_title"], "Blocked")
        rec = self.app.state.data["sessions"]["ses_root000003"]
        self.assertEqual(rec["status"], "blocked")
        self.assertEqual(rec["last_failure"], "error")
        self.assertIn("no fresh chat", rec["note"])
        self.assertFalse(rec["stale"])
        self.assertGreaterEqual(rec["next_attempt_at"], before + 29)
        self.assertEqual(self.app.state.data["burned"], {})
        self.assertEqual(self.app.state.data["guard"]["consecutive_burned"], 0)
        stats = self.app.state.data["stats"]
        self.assertEqual(stats["handoffs_failed"], 1)
        self.assertEqual(stats["handoff_attempts"], 1)
        self.assertEqual(stats["continuations"], 0)
        events = [e for e in self.app.events.recent(50) if e["kind"] == "handoff"]
        self.assertTrue(any(e["level"] == "warn" and "Fresh continuation of “Blocked” failed" in e["message"] for e in events))

    def test_resume_session_fork_true_delegates_to_fresh_continuation(self) -> None:
        self._add_chat("ses_root000012", "Original")
        self._record("ses_root000012", title="Original")
        calls = self._handoff_stub(
            [
                {
                    "ok": True,
                    "reason": "ok",
                    "session_id": "ses_new0000012",
                    "title": "Original · continued",
                    "context": {},
                    "elapsed": 1.0,
                }
            ]
        )
        res = self.app.resume_session("ses_root000012", fork=True, manual=True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["handoff"])
        self.assertFalse(res["forked"])
        self.assertEqual(len(calls), 1)
        rec = self.app.state.data["sessions"]["ses_root000012"]
        self.assertEqual(rec["status"], "handed_off")
        self.assertEqual(rec["handoff_to"], "ses_new0000012")
        self.assertEqual(self.app.state.data["stats"]["continuations"], 1)
        self.assertEqual(self.app.state.data["stats"]["forks"], 0)

    def test_continue_session_requires_running_proxy_and_known_session(self) -> None:
        self.app.proxy.stop()
        res = self.app.continue_session("ses_root000013")
        self.assertFalse(res["ok"])
        self.assertTrue(res["handoff"])
        self.assertFalse(res["forked"])
        self.assertIn("proxy", res["note"].lower())
        self.app.proxy.start()
        res = self.app.continue_session("ses_missing")
        self.assertFalse(res["ok"])
        self.assertIn("not found", res["note"].lower())

    def test_supersede_legacy_forks_marks_only_blocked_children_of_handed_off_roots(self) -> None:
        now = time.time()
        self._record("ses_root000004", status="handed_off", handoff_to="ses_new0000004", handoff_title="Root · continued", resolved_at=now)
        self._record("ses_child000004a", is_fork=True, fork_of="ses_root000004", status="blocked", stale=True, stale_at=now - 5)
        self._record("ses_child000004b", is_fork=True, fork_of="ses_root000004", status="resuming")
        self._record("ses_child000004c", is_fork=True, fork_of="ses_root000004", status="resolved", note="continue delivered")
        self._record("ses_child000004d", is_fork=True, fork_of="ses_root000004", status="handed_off", handoff_to="ses_other")
        self._record("ses_root000005", status="blocked")
        self._record("ses_child000005a", is_fork=True, fork_of="ses_root000005", status="blocked")

        self.assertEqual(self.app.supersede_legacy_forks(), 2)
        for sid in ("ses_child000004a", "ses_child000004b"):
            rec = self.app.state.data["sessions"][sid]
            self.assertEqual(rec["status"], "handed_off")
            self.assertEqual(rec["handoff_to"], "ses_new0000004")
            self.assertEqual(rec["handoff_title"], "Root · continued")
            self.assertIn("superseded", rec["note"].lower())
            self.assertEqual(rec["next_attempt_at"], 0.0)
            self.assertFalse(rec["stale"])
            self.assertEqual(rec["stale_at"], 0.0)
            self.assertGreater(rec["resolved_at"], 0)
        self.assertEqual(self.app.state.data["sessions"]["ses_child000004c"]["note"], "continue delivered")
        self.assertEqual(self.app.state.data["sessions"]["ses_child000004d"]["handoff_to"], "ses_other")
        self.assertEqual(self.app.state.data["sessions"]["ses_child000005a"]["status"], "blocked")
        self.assertEqual(self.app.supersede_legacy_forks(), 0)

    def test_on_free_limit_does_not_queue_legacy_fork_children_of_handed_off_root(self) -> None:
        self._add_chat("ses_root000006", "Original")
        self._add_chat("ses_child000006", "Original (fork #1)", fork_session_id="ses_root000006")
        self._add_chat("ses_child000007", "Original (fork #2)", fork_session_id="ses_root000006")
        self._record(
            "ses_root000006",
            title="Original",
            status="handed_off",
            handoff_to="ses_new0000006",
            handoff_title="Original · continued",
            resolved_at=time.time(),
        )
        self._record(
            "ses_child000006",
            title="Original (fork #1)",
            is_fork=True,
            fork_of="ses_root000006",
            status="blocked",
            last_seen=123.0,
        )
        created = int(time.time() * 1000)
        self.app.on_free_limit("ses_child000006", 3600000, source="db", live=True, model="opencode/demo#max", created_ms=created)
        rec = self.app.state.data["sessions"]["ses_child000006"]
        self.assertEqual(rec["status"], "handed_off")
        self.assertEqual(rec["handoff_to"], "ses_new0000006")
        self.assertEqual(rec["handoff_title"], "Original · continued")
        self.assertIn("superseded", rec["note"].lower())
        self.assertEqual(rec["next_attempt_at"], 0.0)
        self.assertEqual(rec["last_seen"], 123.0)

        self.app.on_free_limit("ses_child000007", 3600000, source="db", live=True, model="opencode/demo#max", created_ms=created)
        self.assertNotIn("ses_child000007", self.app.state.data["sessions"])

    def test_transient_sessions_are_ignored_pruned_and_forgotten(self) -> None:
        self._add_chat("ses_tmp0000001", "Handoff target")
        self.app.note_transient_session("ses_tmp0000001")
        self.assertTrue(self.app._is_transient_session("ses_tmp0000001"))
        self.assertTrue(self.app.is_ignored_session("ses_tmp0000001"))
        self.app.on_free_limit("ses_tmp0000001", 3600000, source="db", live=True, model="opencode/demo#max", created_ms=int(time.time() * 1000))
        self.assertNotIn("ses_tmp0000001", self.app.state.data["sessions"])
        self.app.forget_transient_session("ses_tmp0000001")
        self.assertFalse(self.app._is_transient_session("ses_tmp0000001"))
        self.assertFalse(self.app.is_ignored_session("ses_tmp0000001"))

        with self.app.state_lock:
            self.app.state.data["transient_sessions"]["ses_tmp0000002"] = time.time() - 7200
            self.app.state.data["transient_sessions"]["ses_tmp0000003"] = time.time() - 7200
            self.app.state.save()
        self.assertFalse(self.app._is_transient_session("ses_tmp0000002"))
        self.assertNotIn("ses_tmp0000002", self.app.state.data["transient_sessions"])
        self.app._prune_state()
        self.assertNotIn("ses_tmp0000003", self.app.state.data["transient_sessions"])
        self.app.forget_transient_session("ses_missing")
        self.app.forget_transient_session("")
        self.app.note_transient_session("")

    def test_handed_off_sessions_survive_restart_and_are_not_redetected(self) -> None:
        now = time.time()
        self._add_chat("ses_oldrestart1", "Old chat")
        self._add_chat("ses_newcontinu1", "Old chat · continued")
        self._record(
            "ses_oldrestart1",
            title="Old chat",
            status="handed_off",
            handoff_to="ses_newcontinu1",
            handoff_title="Old chat · continued",
            resolved_at=now - 60,
            first_seen=now - 1000,
            next_attempt_at=0.0,
        )
        with self.app.state_lock:
            self.app.state.data.setdefault("burned", {})["203.0.113.9"] = {
                "at": now - 10,
                "until": now + 3600,
                "reason": "spent",
                "session": "ses_oldrestart1",
            }
            self.app.state.save()
        add_message(
            self.con,
            "ses_oldrestart1",
            "assistant",
            free_limit_error(3600000),
            time_created=int((now - 120) * 1000),
            seq=1,
        )

        # Simulate an app restart: the new instance must load handed-off
        # sessions and burned IPs from disk instead of treating them as new.
        app2 = self.make_app()
        rec = app2.state.data["sessions"]["ses_oldrestart1"]
        self.assertEqual(rec["status"], "handed_off")
        self.assertEqual(rec["handoff_to"], "ses_newcontinu1")
        self.assertEqual(rec["first_seen"], now - 1000)
        self.assertIn("203.0.113.9", app2.state.data["burned"])

        events: list[dict] = []
        original_emit = app2.events.emit

        def capture(level, kind, message, **kwargs):
            events.append({"level": level, "kind": kind, "message": message})
            return original_emit(level, kind, message, **kwargs)

        app2.events.emit = capture  # type: ignore[method-assign]
        watcher = OpenCodeWatcher(app2)
        watcher._initialize()

        rec = app2.state.data["sessions"]["ses_oldrestart1"]
        self.assertEqual(rec["status"], "handed_off")
        self.assertEqual(rec["handoff_to"], "ses_newcontinu1")
        self.assertEqual(rec["first_seen"], now - 1000)
        self.assertNotIn("ses_newcontinu1", app2.state.data["sessions"])
        self.assertEqual(app2.get_blocked_sessions(), [])
        self.assertFalse([e for e in events if "Found blocked session" in e["message"]])

    def test_get_blocked_sessions_orders_roots_before_forks_and_respects_due(self) -> None:
        now = time.time()
        self._record("ses_root000008", status="blocked", next_attempt_at=now - 5, last_seen=now - 1)
        self._record("ses_fork000008", status="blocked", is_fork=True, fork_of="ses_root000008", next_attempt_at=now - 50, last_seen=now - 2)
        self._record("ses_root000009", status="blocked", next_attempt_at=now - 20, last_seen=now - 3)
        self._record("ses_root000010", status="blocked", next_attempt_at=now + 500, last_seen=now - 4)
        self._record("ses_res000011", status="resolved", next_attempt_at=now - 100)
        ids = [r["id"] for r in self.app.get_blocked_sessions(due_only=True)]
        self.assertEqual(ids, ["ses_root000009", "ses_root000008", "ses_fork000008"])
        ids_all = [r["id"] for r in self.app.get_blocked_sessions()]
        self.assertEqual(ids_all, ["ses_root000009", "ses_root000008", "ses_root000010", "ses_fork000008"])

    def test_open_link_only_opens_allowlisted_targets(self) -> None:
        with mock.patch("couchhop.app._open_external") as open_external:
            for target in ("", "https://evil.example", "repo", "../github"):
                res = self.app.open_link(target)
                self.assertFalse(res["ok"])
                open_external.assert_not_called()
            res = self.app.open_link("github")
            self.assertTrue(res["ok"])
            open_external.assert_called_once_with("https://github.com/YOGUMMY")
            open_external.side_effect = OSError("no browser")
            res = self.app.open_link("github")
            self.assertFalse(res["ok"])
            self.assertIn("Could not open link", res["message"])

    def test_snapshot_exposes_continuation_fields_and_stats_defaults(self) -> None:
        now = time.time()
        self.app.state.data["sessions"] = {"ses_legacy0001": {"id": "ses_legacy0001", "status": "blocked", "last_seen": now}}
        self.app.state.data["stats"] = {"probes": 2}
        self.app.state.save()
        self.app.egress.status = lambda force=False: {"active": "warp", "label": "Cloudflare WARP", "lanes": {}, "warp": {}, "tor": {}, "custom": {}}
        self.app.opencode.info = lambda force=False: {}
        self.app.opencode.wiring_status = lambda: {"wired_to_couchhop": True, "foreign_proxy": False, "exists": True, "backups": {"count": 0}}
        self.app.proxy.stats = lambda: {"running": True, "port": self.app.proxy.port, "total": 0, "errors": 0}
        snap = self.app.snapshot()
        s = snap["sessions"][0]
        self.assertEqual(s["handoff_attempts"], 0)
        self.assertFalse(s["stale"])
        self.assertEqual(s["stale_at"], 0.0)
        self.assertEqual(s["handoff_to"], "")
        self.assertEqual(s["handoff_title"], "")
        self.assertEqual(s["handoff_context"], {})
        self.assertEqual(s["resume_free_limits"], 0)
        for key in ("continuations", "handoff_attempts", "handoffs_failed", "forks"):
            self.assertEqual(snap["stats"][key], 0)
        self.assertEqual(snap["stats"]["probes"], 2)


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


class ConnectionRepairTests(TempEnvTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = self.make_app(start_proxy=True)
        self.wakes: list[bool] = []
        self.app.guard.wake = lambda: self.wakes.append(True)  # type: ignore[method-assign]

    def _set_protected(self, on: bool) -> None:
        self.app.state.data["protection"] = bool(on)
        self.app.state.save()

    def _wire_mocks(self, *, wiring=None, unwire=None, wire=None, lane=None, ip=None) -> dict[str, mock.Mock]:
        mocks = {
            "status": mock.Mock(
                return_value=wiring
                if wiring is not None
                else {"wired_to_couchhop": False, "stale_couchhop": False, "loopback_proxy": False}
            ),
            "unwire": mock.Mock(return_value=unwire if unwire is not None else {"ok": True, "restarted": True}),
            "wire": mock.Mock(return_value=wire if wire is not None else {"ok": True, "restarted": True}),
            "lane": mock.Mock(return_value=lane if lane is not None else (True, "Connected · WarpProxy on :40000")),
            "check_ip": mock.Mock(
                return_value=ip
                if ip is not None
                else {
                    "ok": True,
                    "ip": "203.0.113.7",
                    "warp": "on",
                    "loc": "NO",
                    "colo": "OSL",
                    "source": "cloudflare-trace",
                }
            ),
        }
        self.app.opencode.wiring_status = mocks["status"]  # type: ignore[method-assign]
        self.app.opencode.unwire_direct = mocks["unwire"]  # type: ignore[method-assign]
        self.app.opencode.wire_to_couchhop = mocks["wire"]  # type: ignore[method-assign]
        self.app.egress.ensure_lane_ready = mocks["lane"]  # type: ignore[method-assign]
        self.app.egress.check_ip = mocks["check_ip"]  # type: ignore[method-assign]
        return mocks

    def test_off_with_stale_loopback_restores_direct_and_records_repair(self) -> None:
        self._set_protected(False)
        mocks = self._wire_mocks(
            wiring={"wired_to_couchhop": False, "stale_couchhop": True, "loopback_proxy": True, "wired_port": 42828}
        )
        res = self.app.auto_fix_connection_refused(trigger="log")
        self.assertTrue(res["ok"])
        self.assertIn("restored OpenCode to direct", res["message"])
        mocks["unwire"].assert_called_once_with()
        mocks["wire"].assert_not_called()
        mocks["lane"].assert_not_called()
        self.assertEqual(self.app.state.data["stats"]["connection_repairs"], 1)
        self.assertEqual(self.app.state.data["stats"]["connection_repairs_ok"], 1)
        last = self.app.state.data["last_connection_repair"]
        self.assertTrue(last["ok"])
        self.assertEqual(last["trigger"], "log")
        self.assertIn("restored OpenCode to direct", last["message"])
        self.assertTrue(
            any(e["kind"] == "fix" and "restored OpenCode to direct" in e["message"] for e in self.app.events.recent(50))
        )

    def test_off_wired_to_couchhop_unwires_and_warns_when_service_did_not_restart(self) -> None:
        self._set_protected(False)
        mocks = self._wire_mocks(
            wiring={"wired_to_couchhop": True, "stale_couchhop": False, "loopback_proxy": True},
            unwire={"ok": True, "restarted": False, "restart_detail": "OpenCode service restart is disabled."},
        )
        res = self.app.auto_fix_connection_refused()
        self.assertTrue(res["ok"])
        self.assertEqual(res["warnings"], ["OpenCode service restart is disabled."])
        self.assertIn("Notes:", res["message"])
        mocks["unwire"].assert_called_once_with()
        self.assertTrue(any(e["level"] == "warn" for e in self.app.events.recent(50)))

    def test_off_and_clean_does_nothing(self) -> None:
        self._set_protected(False)
        mocks = self._wire_mocks()
        res = self.app.auto_fix_connection_refused()
        self.assertTrue(res["ok"])
        self.assertIn("nothing to repair", res["message"])
        mocks["unwire"].assert_not_called()
        self.assertTrue(self.app.state.data["last_connection_repair"]["ok"])

    def test_off_unwire_failure_is_recorded(self) -> None:
        self._set_protected(False)
        self._wire_mocks(
            wiring={"wired_to_couchhop": True},
            unwire={"ok": False, "message": "service.json is corrupt"},
        )
        res = self.app.auto_fix_connection_refused()
        self.assertFalse(res["ok"])
        self.assertEqual(res["message"], "service.json is corrupt")
        stats = self.app.state.data["stats"]
        self.assertEqual(stats["connection_repairs"], 1)
        self.assertEqual(stats["connection_repairs_ok"], 0)
        self.assertFalse(self.app.state.data["last_connection_repair"]["ok"])
        self.assertTrue(
            any(e["level"] == "warn" and "could not restore opencode" in e["message"].lower() for e in self.app.events.recent(50))
        )

    def test_protected_success_readies_lane_rewires_refreshes_and_resets_guard(self) -> None:
        self._set_protected(True)
        self.app.state.data["guard"] = {
            "backoff_until": 999.0,
            "consecutive_burned": 4,
            "state": "backoff",
            "next_action_at": 555.0,
        }
        self.app.state.save()
        mocks = self._wire_mocks(wiring={"wired_to_couchhop": False, "stale_couchhop": False})
        res = self.app.auto_fix_connection_refused(trigger="ECONNREFUSED")
        self.assertTrue(res["ok"])
        self.assertEqual(res["warnings"], [])
        self.assertEqual(res["ip"], "203.0.113.7")
        self.assertIn("rewired OpenCode to CouchHop", res["message"])
        self.assertIn("verified the egress IP", res["message"])
        mocks["lane"].assert_called_once_with("warp")
        mocks["wire"].assert_called_once_with(self.app.proxy.port)
        mocks["unwire"].assert_not_called()
        guard = self.app.state.data["guard"]
        self.assertEqual(guard["backoff_until"], 0.0)
        self.assertEqual(guard["consecutive_burned"], 0)
        self.assertEqual(guard["state"], "watching")
        self.assertEqual(guard["next_action_at"], 0.0)
        self.assertEqual(self.wakes, [True])
        self.assertEqual(self.app.state.data["current_ip"], "203.0.113.7")
        self.assertEqual(self.app.state.data["stats"]["connection_repairs_ok"], 1)

    def test_protected_lane_failure_aborts_before_rewiring(self) -> None:
        self._set_protected(True)
        mocks = self._wire_mocks(lane=(False, "WARP did not connect"))
        res = self.app.auto_fix_connection_refused()
        self.assertFalse(res["ok"])
        self.assertIn("Egress lane is not ready: WARP did not connect", res["message"])
        mocks["wire"].assert_not_called()
        mocks["check_ip"].assert_not_called()
        self.assertEqual(self.wakes, [])
        stats = self.app.state.data["stats"]
        self.assertEqual(stats["connection_repairs"], 1)
        self.assertEqual(stats["connection_repairs_ok"], 0)

    def test_protected_rewire_failure_is_recorded(self) -> None:
        self._set_protected(True)
        self._wire_mocks(wire={"ok": False, "message": "service restart failed"})
        res = self.app.auto_fix_connection_refused()
        self.assertFalse(res["ok"])
        self.assertEqual(res["message"], "service restart failed")
        self.assertEqual(self.wakes, [])
        self.assertEqual(self.app.state.data["stats"]["connection_repairs_ok"], 0)
        self.assertFalse(self.app.state.data["last_connection_repair"]["ok"])

    def test_protected_reports_restart_and_ip_warnings_but_still_records_success(self) -> None:
        self._set_protected(True)
        self._wire_mocks(
            wire={"ok": True, "restarted": False, "restart_detail": "OpenCode service restart is disabled."},
            ip={"ok": False, "ip": "", "error": "timeout"},
        )
        res = self.app.auto_fix_connection_refused()
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["warnings"]), 2)
        self.assertIn("OpenCode service restart is disabled.", res["warnings"][0])
        self.assertIn("IP check failed: timeout", res["warnings"][1])
        self.assertIn("Notes:", res["message"])
        self.assertEqual(self.app.state.data["stats"]["connection_repairs_ok"], 1)
        self.assertEqual(self.wakes, [True])
        self.assertTrue(any(e["level"] == "warn" and e["kind"] == "fix" for e in self.app.events.recent(50)))

    def test_restarts_proxy_when_not_running(self) -> None:
        app = self.make_app(start_proxy=False)
        self.assertFalse(app.proxy.running)
        self.assertFalse(app.state.data.get("protection"))
        started: list[bool] = []
        app.proxy.start = lambda: started.append(True)  # type: ignore[method-assign]
        app.opencode.wiring_status = lambda: {  # type: ignore[method-assign]
            "wired_to_couchhop": False,
            "stale_couchhop": False,
            "loopback_proxy": False,
        }
        res = app.auto_fix_connection_refused()
        self.assertTrue(res["ok"])
        self.assertEqual(res["message"], "Auto-fix: restarted the local proxy")
        self.assertEqual(started, [True])
        self.assertEqual(app.state.data["stats"]["connection_repairs_ok"], 1)

    def test_proxy_start_failure_is_recorded(self) -> None:
        app = self.make_app(start_proxy=False)

        def boom() -> None:
            raise OSError("port in use")

        app.proxy.start = boom  # type: ignore[method-assign]
        app.opencode.wiring_status = lambda: {  # type: ignore[method-assign]
            "wired_to_couchhop": False,
            "stale_couchhop": False,
            "loopback_proxy": False,
        }
        res = app.auto_fix_connection_refused()
        self.assertFalse(res["ok"])
        self.assertIn("Could not start the local proxy", res["message"])
        self.assertIn("port in use", res["message"])
        stats = app.state.data["stats"]
        self.assertEqual(stats["connection_repairs"], 1)
        self.assertEqual(stats["connection_repairs_ok"], 0)
        self.assertTrue(any(e["level"] == "error" and e["kind"] == "fix" for e in app.events.recent(20)))

    def test_on_connection_refused_schedules_background_repair(self) -> None:
        calls: list[str] = []

        def fake_fix(trigger: str = "ECONNREFUSED"):
            calls.append(trigger)
            return {"ok": True, "message": "fixed"}

        self.app.auto_fix_connection_refused = fake_fix  # type: ignore[method-assign]
        with mock.patch.object(app_mod, "CONNECTION_REPAIR_SETTLE_SECONDS", 0.0), mock.patch.object(
            app_mod, "CONNECTION_REPAIR_COOLDOWN", 0.0
        ):
            self.app.on_connection_refused("connect ECONNREFUSED", source="log")
            self.assertTrue(_wait_until(lambda: len(calls) == 1))
            self.assertTrue(
                _wait_until(
                    lambda: self.app._conn_repair_thread is None or not self.app._conn_repair_thread.is_alive()
                )
            )
            self.app.on_connection_refused("connect ECONNREFUSED", source="log-scan")
            self.assertTrue(_wait_until(lambda: len(calls) == 2))
            self.assertTrue(
                _wait_until(
                    lambda: self.app._conn_repair_thread is None or not self.app._conn_repair_thread.is_alive()
                )
            )
        self.assertEqual(calls, ["log", "log-scan"])
        self.assertEqual(self.app.state.data["stats"]["connection_refused"], 2)
        self.assertTrue(any("ECONNREFUSED" in e["message"] for e in self.app.events.recent(50)))

    def test_connection_repair_worker_waits_out_cooldown(self) -> None:
        self.app.state.data["last_connection_repair"] = {
            "at": time.time(),
            "ok": True,
            "message": "recent",
            "trigger": "log",
        }
        self.app.state.save()
        auto = mock.Mock(return_value={"ok": True, "message": "fixed"})
        self.app.auto_fix_connection_refused = auto  # type: ignore[method-assign]
        waits: list[float | None] = []

        def fake_wait(timeout=None):
            waits.append(timeout)
            return len(waits) >= 4

        self.app.wait_for_shutdown = fake_wait  # type: ignore[method-assign]
        with mock.patch.object(app_mod, "CONNECTION_REPAIR_SETTLE_SECONDS", 0.0), mock.patch.object(
            app_mod, "CONNECTION_REPAIR_COOLDOWN", 30.0
        ):
            self.app.on_connection_refused("refused", source="log")
            self.assertTrue(_wait_until(lambda: len(waits) >= 4))
            self.assertTrue(
                _wait_until(
                    lambda: self.app._conn_repair_thread is None or not self.app._conn_repair_thread.is_alive()
                )
            )
        auto.assert_not_called()
        delay = waits[3] or 0.0
        self.assertGreaterEqual(delay, 25.0)
        self.assertLessEqual(delay, 30.0)

    def test_snapshot_exposes_connection_repair_defaults(self) -> None:
        self.app.egress.status = lambda force=False: {  # type: ignore[method-assign]
            "active": "warp",
            "label": "Cloudflare WARP",
            "lanes": {},
            "warp": {},
            "tor": {},
            "custom": {},
        }
        self.app.opencode.info = lambda force=False: {}  # type: ignore[method-assign]
        self.app.opencode.wiring_status = lambda: {  # type: ignore[method-assign]
            "wired_to_couchhop": True,
            "foreign_proxy": False,
            "exists": True,
            "backups": {"count": 0},
        }
        self.app.proxy.stats = lambda: {  # type: ignore[method-assign]
            "running": True,
            "port": self.app.proxy.port,
            "total": 0,
            "errors": 0,
        }
        self.app.state.data["stats"] = {}
        self.app.state.data["last_connection_repair"] = {
            "at": 1234.0,
            "ok": True,
            "message": "Auto-fix: rewired OpenCode to CouchHop",
            "trigger": "log",
        }
        snap = self.app.snapshot()
        for key in ("connection_refused", "connection_repairs", "connection_repairs_ok"):
            self.assertEqual(snap["stats"][key], 0)
        self.assertEqual(snap["last_connection_repair"]["trigger"], "log")
        self.assertTrue(snap["last_connection_repair"]["ok"])


if __name__ == "__main__":
    unittest.main()
