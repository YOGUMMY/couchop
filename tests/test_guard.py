"""Tests for the recovery guard and egress hop/probe state transitions."""
from __future__ import annotations

import time
import unittest
from types import SimpleNamespace
from unittest import mock

from tests.support import TempEnvTestCase, add_session, create_opencode_db, model_json


class GuardTests(TempEnvTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = self.make_app(start_proxy=True)
        self.app.settings.update(
            {
                "lane": "warp",
                "probe_before_resume": True,
                "auto_resume": True,
                "auto_hop_idle": True,
                "max_hops_without_success": 3,
            }
        )
        self.guard = self.app.guard
        self.ip = {"value": "203.0.113.10"}
        self.probes: list[str] = []
        self.hops: list[str] = []
        self.resumes: list[tuple[str, bool]] = []
        self.continuations: list[str] = []
        self.egress_lane_available = True

        self.app.egress.lane_status = lambda lane: {  # type: ignore[method-assign]
            "id": lane,
            "available": self.egress_lane_available,
            "detail": "fake lane" if self.egress_lane_available else "lane down",
        }
        self.app.refresh_ip = lambda force=False: {"ok": True, "ip": self.ip["value"], "warp": "on"}  # type: ignore[method-assign]
        self._write_state(protection=True)
        self.ip = {"value": "203.0.113.10"}

    def _write_state(self, *, protection: bool | None = None) -> None:
        st = self.app.state.data
        if protection is not None:
            st["protection"] = protection
        st["current_ip"] = self.ip["value"]
        st["current_ip_at"] = time.time()
        st["current_lane"] = self.app.settings.get("lane")
        st.setdefault("guard", {}).update(
            {"state": "watching", "backoff_until": 0.0, "consecutive_burned": 0, "next_action_at": 0.0, "last_note": ""}
        )
        st.setdefault("burned", {})
        st.setdefault("last_probe", {})
        st.setdefault("stats", {})
        self.app.state.save()

    def _session(self, sid: str = "ses_blocked01", **overrides) -> None:
        now = time.time()
        rec = {
            "id": sid,
            "title": "Blocked chat",
            "directory": "C:/work",
            "model": "opencode/demo#max",
            "status": "blocked",
            "attempts": 0,
            "fork_attempts": 0,
            "last_failure": "free-limit",
            "note": "Free usage limit reached",
            "retry_after_ms": 3600000,
            "back_at": now + 3600,
            "next_attempt_at": now - 1,
            "last_seen": now - 2,
            "resolved_at": 0.0,
            "handoff_to": "",
            "resume_free_limits": 0,
        }
        rec.update(overrides)
        self.app.state.data.setdefault("sessions", {})[sid] = rec
        self.app.state.save()

    def _probe_stub(self, verdict: str, back_at: float | None = None):
        def run_probe(model: str = "", reason: str = "guard"):
            self.probes.append(model)
            current = str(self.app.state.data.get("current_ip") or "")
            now = time.time()
            if verdict == "spent":
                until = back_at or now + 1800
                self.app.burn_ip(current, until, "fresh probe hit the free limit")
                result = {"ok": False, "verdict": "spent", "back_at": until, "note": "free usage limit", "ip": current}
            elif verdict == "works":
                result = {"ok": True, "verdict": "works", "note": "answered", "ip": current, "elapsed": 1.0}
            else:
                result = {"ok": False, "verdict": "unknown", "note": "timeout", "ip": current}
            with self.app.state_lock:
                self.app.state.data["last_probe"] = {"ip": current, "verdict": verdict, "at": now, "note": result["note"]}
                self.app.state.save()
            return result

        self.app.run_probe = run_probe  # type: ignore[method-assign]

    def _hop_stub(self, ok: bool = True, message: str = "hopped"):
        def hop_now(reason: str = "manual", manual: bool = True):
            self.hops.append(reason)
            if ok:
                self.ip["value"] = f"203.0.113.{20 + len(self.hops)}"
                with self.app.state_lock:
                    st = self.app.state.data
                    st["current_ip"] = self.ip["value"]
                    st["last_probe"] = {}
                    st["guard"]["backoff_until"] = 0.0
                    self.app.state.save()
            return {"ok": ok, "message": message}

        self.app.hop_now = hop_now  # type: ignore[method-assign]

    def _resume_stub(self, outcomes: list[dict]):
        calls = iter(outcomes)

        def resume_session(sid: str, fork: bool = False, manual: bool = False):
            self.resumes.append((sid, fork))
            try:
                return next(calls)
            except StopIteration:
                return {"ok": False, "reason": "error", "note": "no more stub outcomes", "session_id": sid, "forked": fork}

        self.app.resume_session = resume_session  # type: ignore[method-assign]

    def _continue_stub(self, outcomes: list[dict]):
        calls = iter(outcomes)

        def continue_session(sid: str, manual: bool = False):
            self.continuations.append(sid)
            try:
                result = next(calls)
            except StopIteration:
                result = {"ok": False, "reason": "error", "note": "no more stub outcomes"}
            out = {
                "handoff": True,
                "forked": False,
                "title": "Blocked chat · continued",
                "old_title": "Blocked chat",
                "old_session_id": sid,
                "session_id": sid,
                "context": {},
                "elapsed": 1.0,
            }
            out.update(result)
            return out

        self.app.continue_session = continue_session  # type: ignore[method-assign]

    def _handoff_stub(self, outcomes: list[dict]):
        """Stub at the OpenCode layer so app.continue_session logic runs for real."""
        calls = iter(outcomes)

        def handoff_session(sid: str, model: str, port: int, timeout: float = 60):
            self.continuations.append(sid)
            try:
                result = next(calls)
            except StopIteration:
                result = {"ok": False, "reason": "error", "note": "no more stub outcomes"}
            out = {
                "handoff": True,
                "title": "Blocked chat · continued",
                "old_session_id": sid,
                "context": {},
                "elapsed": 1.0,
            }
            out.update(result)
            return out

        self.app.opencode.handoff_session = handoff_session  # type: ignore[method-assign]

    # ------------------------------------------------------------------ tests
    def test_paused_and_auto_resume_off_states(self) -> None:
        self._session()
        self._write_state(protection=False)
        self.guard._tick_locked()
        self.assertEqual(self.app.state.data["guard"]["state"], "off")

        self._write_state(protection=True)
        self.app.settings.update({"auto_resume": False})
        self.guard._tick_locked()
        self.assertEqual(self.app.state.data["guard"]["state"], "watching")
        self.assertIn("Auto-resume is off", self.app.state.data["guard"]["last_note"])
        self.assertEqual(self.probes, [])
        self.assertEqual(self.resumes, [])

    def test_no_blocked_sessions_watching(self) -> None:
        self.guard._tick_locked()
        self.assertEqual(self.app.state.data["guard"]["state"], "watching")
        self.assertIn("No blocked sessions", self.app.state.data["guard"]["last_note"])

    def test_backoff_prevents_actions_until_due(self) -> None:
        self._session()
        self._write_state()
        self.app.state.data["guard"]["backoff_until"] = time.time() + 30
        self.app.state.data["guard"]["last_note"] = "Cooling down"
        self.guard._tick_locked()
        self.assertEqual(self.app.state.data["guard"]["state"], "backoff")
        self.assertEqual(self.probes, [])
        self.assertEqual(self.resumes, [])

    def test_three_spent_probes_trigger_cooldown_even_when_hops_succeed(self) -> None:
        self._session()
        self._write_state()
        self._probe_stub("spent")
        self._hop_stub(True)

        for expected in (1, 2):
            self.guard._tick_locked()
            guard = self.app.state.data["guard"]
            self.assertEqual(guard["consecutive_burned"], expected)
            self.assertEqual(guard["state"], "hopping")
            self.assertEqual(len(self.hops), expected)
            self.assertFalse(self.app.state.data["guard"]["backoff_until"])
            self.assertAlmostEqual(guard["backoff_until"], 0.0, places=6)

        self.guard._tick_locked()
        guard = self.app.state.data["guard"]
        self.assertEqual(len(self.hops), 2, "third consecutive spent IP must cool down instead of hopping")
        self.assertEqual(guard["consecutive_burned"], 0)
        self.assertEqual(guard["state"], "backoff")
        self.assertGreater(guard["backoff_until"], time.time() + 50)
        self.assertIn("pausing hops", guard["last_note"].lower())
        self.assertEqual(len(self.probes), 3)

    def test_successful_probe_then_resume_resets_counter(self) -> None:
        self._session()
        self._write_state()
        self.app.state.data["guard"]["consecutive_burned"] = 2
        self.app.state.data["guard"]["backoff_until"] = 0.0
        self._probe_stub("works")
        self._resume_stub([{"ok": True, "reason": "ok", "session_id": "ses_blocked01", "forked": False, "note": "continue delivered"}])

        self.guard._tick_locked()
        self.assertEqual(self.probes, ["opencode/demo#max"])
        self.assertEqual(self.resumes, [("ses_blocked01", False)])
        self.assertEqual(self.app.state.data["guard"]["consecutive_burned"], 0)
        self.assertEqual(self.app.state.data["guard"]["state"], "watching")
        self.assertEqual(self.app.state.data["guard"]["last_note"], "Session resumed")

    def test_working_probe_then_resume_free_limit_burns_ip_and_retries_same_chat(self) -> None:
        until = time.time() + 7200
        self._session(back_at=until, retry_after_ms=7200000)
        self._write_state()
        old_ip = self.ip["value"]
        self.app.state.data["last_probe"] = {"ip": old_ip, "verdict": "works", "at": time.time()}
        self.app.state.save()
        self._resume_stub(
            [
                {
                    "ok": False,
                    "reason": "free-limit",
                    "session_id": "ses_blocked01",
                    "forked": False,
                    "note": "limit",
                    "back_at": until,
                    "retry_after_ms": 7200000,
                }
            ]
        )
        self._continue_stub([{"ok": True, "session_id": "ses_fresh00001", "title": "Blocked chat · continued"}])
        self._hop_stub(True)

        self.guard._tick_locked()
        self.assertEqual(self.probes, [], "fresh working probe for this IP is reused")
        self.assertEqual(self.resumes, [("ses_blocked01", False)])
        self.assertEqual(self.continuations, [], "first resume free-limit must retry the same chat on a fresh egress")
        rec = self.app.state.data["sessions"]["ses_blocked01"]
        self.assertFalse(rec["stale"])
        self.assertEqual(rec["resume_free_limits"], 1)
        self.assertEqual(rec["status"], "blocked")
        self.assertEqual(self.app.state.data["guard"]["consecutive_burned"], 1)
        self.assertEqual(self.hops, ["chat hit the free limit after a working probe"])
        self.assertNotEqual(self.ip["value"], old_ip)
        burned = self.app.state.data["burned"][old_ip]
        self.assertAlmostEqual(burned["until"], until, places=3)
        self.assertEqual(burned["reason"], "chat hit the free limit after a working probe")
        self.assertEqual(self.app.state.data["guard"]["state"], "hopping")
        self.assertEqual(self.app.state.data["last_probe"], {})

    def test_second_resume_free_limit_marks_stale_and_hands_off(self) -> None:
        self._session(resume_free_limits=1)
        self._write_state()
        self.app.state.data["last_probe"] = {"ip": self.ip["value"], "verdict": "works", "at": time.time()}
        self.app.state.save()
        self._resume_stub([{"ok": False, "reason": "free-limit", "session_id": "ses_blocked01", "forked": False, "note": "limit"}])
        self._continue_stub([{"ok": True, "session_id": "ses_fresh00001", "title": "Blocked chat · continued"}])

        self.guard._tick_locked()
        self.assertEqual(self.probes, [])
        self.assertEqual(self.resumes, [("ses_blocked01", False)])
        self.assertEqual(self.continuations, ["ses_blocked01"])
        rec = self.app.state.data["sessions"]["ses_blocked01"]
        self.assertEqual(rec["resume_free_limits"], 2)
        self.assertTrue(rec["stale"])
        self.assertEqual(self.hops, [])
        self.assertEqual(self.app.state.data["burned"], {})
        self.assertEqual(self.app.state.data["guard"]["state"], "watching")
        self.assertEqual(self.app.state.data["guard"]["last_note"], "Session continued in a fresh chat")

    def test_resume_free_limit_retries_same_chat_and_resumes_on_fresh_egress(self) -> None:
        until = time.time() + 7200
        self._session(back_at=until, retry_after_ms=7200000)
        self._write_state()
        old_ip = self.ip["value"]
        self.app.state.data["last_probe"] = {"ip": old_ip, "verdict": "works", "at": time.time()}
        self.app.state.save()
        self._resume_stub(
            [
                {
                    "ok": False,
                    "reason": "free-limit",
                    "session_id": "ses_blocked01",
                    "forked": False,
                    "note": "limit",
                    "back_at": until,
                },
                {"ok": True, "reason": "ok", "session_id": "ses_blocked01", "forked": False, "note": "continue delivered"},
            ]
        )
        self._probe_stub("works")
        self._hop_stub(True)
        self._continue_stub([])

        self.guard._tick_locked()
        self.assertEqual(self.hops, ["chat hit the free limit after a working probe"])
        self.assertNotEqual(self.ip["value"], old_ip)
        self.assertEqual(self.app.state.data["sessions"]["ses_blocked01"]["status"], "blocked")
        self.assertFalse(self.app.state.data["sessions"]["ses_blocked01"]["stale"])

        self.guard._tick_locked()
        self.assertEqual(self.probes, ["opencode/demo#max"])
        self.assertEqual(self.resumes, [("ses_blocked01", False), ("ses_blocked01", False)])
        self.assertEqual(self.continuations, [], "the old chat must be resumed in place after the hop")
        self.assertEqual(self.app.state.data["guard"]["state"], "watching")
        self.assertEqual(self.app.state.data["guard"]["last_note"], "Session resumed")
        self.assertEqual(self.app.state.data["guard"]["consecutive_burned"], 0)

    def test_stale_probe_is_refreshed_before_resume(self) -> None:
        self._session()
        self._write_state()
        self.app.state.data["last_probe"] = {"ip": self.ip["value"], "verdict": "works", "at": time.time() - 300}
        self.app.state.save()
        self._probe_stub("works")
        self._resume_stub(
            [{"ok": True, "reason": "ok", "session_id": "ses_blocked01", "forked": False, "note": "continue delivered"}]
        )

        self.guard._tick_locked()
        self.assertEqual(self.probes, ["opencode/demo#max"], "a cached probe older than the TTL must be re-run")
        self.assertEqual(self.resumes, [("ses_blocked01", False)])
        self.assertEqual(self.app.state.data["guard"]["state"], "watching")
        self.assertEqual(self.app.state.data["guard"]["last_note"], "Session resumed")

    def test_stale_probe_spent_hops_without_resuming(self) -> None:
        self._session()
        self._write_state()
        old_ip = self.ip["value"]
        self.app.state.data["last_probe"] = {"ip": old_ip, "verdict": "works", "at": time.time() - 300}
        self.app.state.save()
        self._probe_stub("spent", back_at=time.time() + 1800)
        self._hop_stub(True)
        self._resume_stub(
            [{"ok": True, "reason": "ok", "session_id": "ses_blocked01", "forked": False, "note": "continue delivered"}]
        )

        self.guard._tick_locked()
        self.assertEqual(self.probes, ["opencode/demo#max"])
        self.assertEqual(self.resumes, [], "the old chat is not resumed on an egress that just probed spent")
        self.assertEqual(self.app.state.data["guard"]["consecutive_burned"], 1)
        self.assertEqual(self.hops, ["fresh probe hit the free limit"])
        self.assertEqual(self.app.state.data["guard"]["state"], "hopping")
        self.assertNotEqual(self.ip["value"], old_ip)

    def test_stale_session_skips_resume_and_continues_directly(self) -> None:
        self._session(stale=True, stale_at=time.time() - 60, attempts=2)
        self._write_state()
        self.app.state.data["last_probe"] = {"ip": self.ip["value"], "verdict": "works", "at": time.time()}
        self._continue_stub([{"ok": True, "session_id": "ses_fresh00002", "title": "Blocked chat · continued"}])

        self.guard._tick_locked()
        self.assertEqual(self.resumes, [], "a session already proven stale must not retry the old chat")
        self.assertEqual(self.continuations, ["ses_blocked01"])
        self.assertEqual(self.app.state.data["guard"]["state"], "watching")
        self.assertEqual(self.app.state.data["guard"]["last_note"], "Session continued in a fresh chat")

    def test_legacy_fork_child_is_superseded_when_root_handed_off(self) -> None:
        now = time.time()
        self._session(
            sid="ses_root00001",
            status="handed_off",
            handoff_to="ses_new000001",
            handoff_title="Original · continued",
            resolved_at=now,
            next_attempt_at=0.0,
            last_seen=now - 60,
        )
        self._session(
            sid="ses_forkchild1",
            is_fork=True,
            fork_of="ses_root00001",
            attempts=2,
            last_failure="free-limit",
            fork_attempts=2,
        )
        self._write_state()

        self.guard._tick_locked()
        child = self.app.state.data["sessions"]["ses_forkchild1"]
        self.assertEqual(child["status"], "handed_off")
        self.assertEqual(child["handoff_to"], "ses_new000001")
        self.assertEqual(child["handoff_title"], "Original · continued")
        self.assertIn("superseded", child["note"].lower())
        self.assertEqual(child["next_attempt_at"], 0.0)
        self.assertEqual(self.resumes, [])
        self.assertEqual(self.continuations, [])
        self.assertEqual(self.app.state.data["guard"]["state"], "watching")
        self.assertIn("No blocked sessions", self.app.state.data["guard"]["last_note"])

    def test_original_chat_is_picked_before_legacy_fork_children(self) -> None:
        now = time.time()
        self._session(sid="ses_root00001", last_seen=now - 20, next_attempt_at=now - 1)
        self._session(
            sid="ses_forkchild1",
            is_fork=True,
            fork_of="ses_root00001",
            attempts=0,
            fork_attempts=2,
            last_seen=now - 10,
            next_attempt_at=now - 50,
        )
        self._write_state()
        self.app.state.data["last_probe"] = {"ip": self.ip["value"], "verdict": "works", "at": now}
        self._resume_stub([
            {"ok": True, "reason": "ok", "session_id": "ses_root00001", "forked": False, "note": "continue delivered"}
        ])

        self.guard._tick_locked()
        self.assertEqual(self.resumes, [("ses_root00001", False)])
        self.assertEqual(self.app.state.data["sessions"]["ses_forkchild1"]["status"], "blocked")

    def test_pick_session_promotes_blocked_root_over_legacy_fork_child(self) -> None:
        now = time.time()
        self._session(sid="ses_root00001", next_attempt_at=now + 120)
        child = {
            "id": "ses_forkchild1",
            "title": "Original (fork #1)",
            "status": "blocked",
            "is_fork": True,
            "fork_of": "ses_root00001",
            "next_attempt_at": now - 1,
        }
        picked = self.guard._pick_session([child])
        self.assertIsNotNone(picked)
        self.assertEqual(picked["id"], "ses_root00001")
        self.assertLessEqual(self.app.state.data["sessions"]["ses_root00001"]["next_attempt_at"], time.time())

    def test_orphan_fork_child_continues_fresh_instead_of_forking(self) -> None:
        self._session(
            sid="ses_forkchild2",
            is_fork=True,
            fork_of="ses_missingroot",
            attempts=2,
            last_failure="free-limit",
            fork_attempts=0,
            stale=True,
            stale_at=time.time() - 5,
        )
        self._write_state()
        self.app.state.data["last_probe"] = {"ip": self.ip["value"], "verdict": "works", "at": time.time()}
        self._continue_stub([{"ok": True, "session_id": "ses_fresh00003", "title": "Original (fork #1) · continued"}])

        self.guard._tick_locked()
        self.assertEqual(self.resumes, [])
        self.assertEqual(self.continuations, ["ses_forkchild2"])
        self.assertEqual(self.app.state.data["guard"]["state"], "watching")

    def test_continuation_error_schedules_retry_without_burning(self) -> None:
        now = time.time()
        self._session(stale=True, stale_at=now - 10, attempts=2)
        self._write_state()
        self.app.state.data["last_probe"] = {"ip": self.ip["value"], "verdict": "works", "at": now}
        self._handoff_stub([{"ok": False, "reason": "error", "note": "CLI crashed"}])
        self._hop_stub(True)

        self.guard._tick_locked()
        self.assertEqual(self.resumes, [])
        self.assertEqual(self.continuations, ["ses_blocked01"])
        rec = self.app.state.data["sessions"]["ses_blocked01"]
        self.assertEqual(rec["status"], "blocked")
        self.assertEqual(rec["last_failure"], "error")
        self.assertIn("CLI crashed", rec["note"])
        self.assertGreater(rec["next_attempt_at"], now + 20)
        self.assertEqual(self.app.state.data["burned"], {})
        self.assertEqual(self.hops, [])
        self.assertEqual(self.app.state.data["stats"]["handoffs_failed"], 1)
        self.assertEqual(self.app.state.data["stats"]["handoff_attempts"], 1)
        self.assertEqual(self.app.state.data["stats"]["continuations"], 0)
        self.assertEqual(self.app.state.data["guard"]["state"], "watching")
        self.assertEqual(self.app.state.data["guard"]["last_note"], "Fresh continuation failed; will retry")

    def test_guard_backfills_fork_lineage_for_legacy_session_records(self) -> None:
        con = create_opencode_db(self.db_path)
        self.addCleanup(con.close)
        add_session(con, "ses_legacyroot1", "Original", model=model_json())
        add_session(con, "ses_legacychild", "Original (fork #1)", model=model_json(), fork_session_id="ses_legacyroot1")
        self._session(
            sid="ses_legacychild",
            title="Original (fork #1)",
            model="opencode/demo#max",
            attempts=1,
            fork_attempts=0,
        )
        self._write_state()
        self.app.state.data["last_probe"] = {"ip": self.ip["value"], "verdict": "works", "at": time.time()}
        self._resume_stub([
            {"ok": True, "reason": "ok", "session_id": "ses_legacychild", "forked": False, "note": "continue delivered"}
        ])

        self.guard._tick_locked()
        rec = self.app.state.data["sessions"]["ses_legacychild"]
        self.assertTrue(rec["is_fork"])
        self.assertEqual(rec["fork_of"], "ses_legacyroot1")
        self.assertEqual(rec["fork_attempts"], 2)
        self.assertEqual(self.resumes, [("ses_legacychild", False)])

    def test_resume_free_limit_without_probe_burns_ip_and_retries_same_chat(self) -> None:
        self.app.settings.update({"probe_before_resume": False})
        until = time.time() + 7200
        self._session(back_at=until, retry_after_ms=7200000)
        self._write_state()
        old_ip = self.ip["value"]
        self._resume_stub(
            [
                {
                    "ok": False,
                    "reason": "free-limit",
                    "session_id": "ses_blocked01",
                    "forked": False,
                    "note": "limit",
                    "back_at": until,
                }
            ]
        )
        self._continue_stub([{"ok": True, "session_id": "ses_fresh00004", "title": "Blocked chat · continued"}])
        self._hop_stub(True)

        self.guard._tick_locked()
        self.assertEqual(self.resumes, [("ses_blocked01", False)])
        self.assertEqual(self.continuations, [])
        burned = self.app.state.data["burned"][old_ip]
        self.assertAlmostEqual(burned["until"], until, places=3)
        self.assertEqual(burned["reason"], "chat hit the free limit on this egress")
        self.assertEqual(self.app.state.data["guard"]["consecutive_burned"], 1)
        self.assertEqual(self.hops, ["chat hit the free limit on this egress"])
        rec = self.app.state.data["sessions"]["ses_blocked01"]
        self.assertFalse(rec["stale"])
        self.assertEqual(rec["resume_free_limits"], 1)
        self.assertEqual(rec["status"], "blocked")
        self.assertEqual(self.app.state.data["guard"]["state"], "hopping")

    def test_fresh_continuation_free_limit_burns_ip_and_hops(self) -> None:
        self._session(resume_free_limits=1)
        self._write_state()
        until = time.time() + 7200
        old_ip = self.ip["value"]
        self.app.state.data["last_probe"] = {"ip": old_ip, "verdict": "works", "at": time.time()}
        self.app.state.save()
        self._resume_stub([{"ok": False, "reason": "free-limit", "session_id": "ses_blocked01", "forked": False, "note": "limit"}])
        self._handoff_stub([{"ok": False, "reason": "free-limit", "back_at": until, "note": "limit"}])
        self._hop_stub(True)

        self.guard._tick_locked()
        self.assertEqual(self.resumes, [("ses_blocked01", False)])
        self.assertEqual(self.continuations, ["ses_blocked01"])
        burned = self.app.state.data["burned"][old_ip]
        self.assertAlmostEqual(burned["until"], until, places=3)
        self.assertEqual(burned["reason"], "fresh continuation hit the free limit")
        self.assertEqual(self.app.state.data["guard"]["consecutive_burned"], 1)
        self.assertEqual(self.hops, ["fresh continuation hit the free limit"])
        self.assertNotEqual(self.ip["value"], old_ip)
        rec = self.app.state.data["sessions"]["ses_blocked01"]
        self.assertTrue(rec["stale"], "chat proven stale after two resume free-limits stays stale after a spent continuation")
        self.assertEqual(rec["status"], "blocked")
        stats = self.app.state.data["stats"]
        self.assertEqual(stats["handoff_attempts"], 1)
        self.assertEqual(stats["handoffs_failed"], 1)
        self.assertEqual(stats["continuations"], 0)
        self.assertEqual(self.app.state.data["guard"]["state"], "hopping")

    def test_second_resume_free_limit_without_probe_marks_stale(self) -> None:
        self.app.settings.update({"probe_before_resume": False})
        self._session(resume_free_limits=1)
        self._write_state()
        self._resume_stub([{"ok": False, "reason": "free-limit", "session_id": "ses_blocked01", "forked": False, "note": "limit"}])
        self._handoff_stub([{"ok": False, "reason": "error", "note": "CLI crashed"}])

        self.guard._tick_locked()
        self.assertEqual(self.resumes, [("ses_blocked01", False)])
        self.assertEqual(self.continuations, ["ses_blocked01"])
        rec = self.app.state.data["sessions"]["ses_blocked01"]
        self.assertTrue(rec["stale"])
        self.assertEqual(rec["status"], "blocked")
        self.assertEqual(self.hops, [])
        self.assertEqual(self.app.state.data["burned"], {})
        self.assertEqual(self.app.state.data["guard"]["last_note"], "Fresh continuation failed; will retry")

    def test_burned_ip_with_auto_hop_off_backs_off(self) -> None:
        self._session()
        self._write_state()
        self.app.settings.update({"auto_hop_idle": False})
        self.app.burn_ip(self.ip["value"], time.time() + 600, "probe", "ses_blocked01")
        self._hop_stub(True)

        self.guard._tick_locked()
        self.assertEqual(self.hops, [])
        self.assertEqual(self.app.state.data["guard"]["state"], "backoff")
        self.assertIn("auto-hop is off", self.app.state.data["guard"]["last_note"].lower())

    def test_burned_ip_on_custom_lane_waits_in_backoff(self) -> None:
        self.app.settings.update({"custom_proxy": "socks5://127.0.0.1:1080", "lane": "custom", "auto_hop_idle": True})
        self._session()
        self._write_state()
        self.app.state.data["current_lane"] = "custom"
        self.app.burn_ip(self.ip["value"], time.time() + 600, "probe", "ses_blocked01")
        self._hop_stub(True)

        self.guard._tick_locked()
        self.assertEqual(self.hops, [])
        self.assertEqual(self.app.state.data["guard"]["state"], "backoff")
        self.assertIn("rate-limited", self.app.state.data["guard"]["last_note"].lower())

    def test_burned_ip_auto_hops_before_touching_sessions(self) -> None:
        self._session()
        self._write_state()
        self.app.burn_ip(self.ip["value"], time.time() + 600, "probe", "ses_blocked01")
        self._hop_stub(True)
        self._resume_stub([{"ok": True, "reason": "ok", "session_id": "ses_blocked01", "forked": False}])

        self.guard._tick_locked()
        self.assertEqual(len(self.hops), 1)
        self.assertEqual(self.hops[0], "current egress is rate-limited")
        self.assertEqual(self.resumes, [])
        self.assertEqual(self.probes, [])

    def test_burned_ip_cools_down_when_streak_reaches_max(self) -> None:
        self._session()
        self._write_state()
        self.app.state.data["guard"]["consecutive_burned"] = 3
        self.app.settings.update({"auto_hop_idle": True, "max_hops_without_success": 3})
        self.app.burn_ip(self.ip["value"], time.time() + 600, "probe", "ses_blocked01")
        self._hop_stub(True)

        self.guard._tick_locked()
        self.assertEqual(self.hops, [])
        guard = self.app.state.data["guard"]
        self.assertEqual(guard["state"], "backoff")
        self.assertEqual(guard["consecutive_burned"], 0)
        self.assertGreater(guard["backoff_until"], time.time() + 50)

    def test_unavailable_warp_lane_triggers_prepare_and_backoff_on_failure(self) -> None:
        self.egress_lane_available = False
        self._session()
        self._write_state()
        called = []

        def prepare_warp():
            called.append(True)
            return False, "WARP not connected"

        self.app.egress.prepare_warp = prepare_warp  # type: ignore[method-assign]
        self.guard._tick_locked()
        self.assertEqual(called, [True])
        self.assertEqual(self.app.state.data["guard"]["state"], "backoff")
        self.assertIn("WARP not ready", self.app.state.data["guard"]["last_note"])

    def test_refresh_ip_failure_backs_off(self) -> None:
        self._session()
        self._write_state()
        self.app.refresh_ip = lambda force=False: {"ok": False, "error": "timeout"}  # type: ignore[method-assign]
        self.guard._tick_locked()
        self.assertEqual(self.app.state.data["guard"]["state"], "backoff")
        self.assertIn("Could not verify", self.app.state.data["guard"]["last_note"])


class HopAndProbeTests(TempEnvTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = self.make_app(start_proxy=True)
        self.app.settings.update({"lane": "warp", "probe_before_resume": True})
        self.rotate_result = (True, "WARP reconnected with fresh keys")
        self.ip_results: list[dict] = []
        self.app.egress.rotate = lambda lane: (self._record_rotate(lane), self.rotate_result)[1]  # type: ignore[method-assign]
        self.app.refresh_ip = lambda force=False: self.ip_results.pop(0) if self.ip_results else {"ok": False, "error": "no stub ip"}  # type: ignore[method-assign]

    def _record_rotate(self, lane: str) -> bool:
        self.rotated = getattr(self, "rotated", [])
        self.rotated.append(lane)
        return self.rotate_result[0]

    def test_good_hop_keeps_consecutive_burned_counter(self) -> None:
        st = self.app.state.data
        st.update(current_ip="203.0.113.1", current_ip_at=time.time(), current_lane="warp", protection=True)
        st["guard"].update({"consecutive_burned": 2, "backoff_until": 123.0})
        st["last_probe"] = {"ip": "203.0.113.1", "verdict": "spent"}
        self.app.state.save()
        self.ip_results = [{"ok": True, "ip": "203.0.113.2", "warp": "on", "colo": "OSL", "loc": "NO"}]

        res = self.app.hop_now(reason="test", manual=False)
        self.assertTrue(res["ok"])
        self.assertEqual(self.rotated, ["warp"])
        st = self.app.state.data
        self.assertEqual(st["guard"]["consecutive_burned"], 2, "a good hop must not clear the spent streak")
        self.assertEqual(st["guard"]["backoff_until"], 0.0)
        self.assertEqual(st["last_probe"], {})
        self.assertEqual(st["stats"]["hops_ok"], 1)
        self.assertEqual(st["hop_count"], 1)
        self.assertEqual(st["hops"][-1]["from_ip"], "203.0.113.1")
        self.assertEqual(st["hops"][-1]["to_ip"], "203.0.113.2")
        self.assertTrue(st["hops"][-1]["ok"])

    def test_same_ip_hop_is_failed_and_increments_counter(self) -> None:
        st = self.app.state.data
        st.update(current_ip="203.0.113.1", current_ip_at=time.time(), current_lane="warp")
        st["guard"].update({"consecutive_burned": 2, "backoff_until": 0.0})
        self.app.state.save()
        self.ip_results = [{"ok": True, "ip": "203.0.113.1", "warp": "on"}]

        res = self.app.hop_now(reason="test", manual=False)
        self.assertFalse(res["ok"])
        self.assertIn("spent or unchanged", res["message"])
        st = self.app.state.data
        self.assertEqual(st["guard"]["consecutive_burned"], 3)
        self.assertEqual(st["stats"]["hops_failed"], 1)
        self.assertEqual(len(st["hops"]), 1)
        self.assertTrue(st["hops"][0]["same_ip"])

    def test_hop_on_custom_lane_rejected_without_rotation(self) -> None:
        self.app.settings.update({"custom_proxy": "socks5://127.0.0.1:1080", "lane": "custom"})
        res = self.app.hop_now(manual=False)
        self.assertFalse(res["ok"])
        self.assertIn("no rotation hook", res["message"])

    def test_hop_failure_reports_and_increments_failed_stats(self) -> None:
        self.rotate_result = (False, "WARP rotate failed")
        st = self.app.state.data
        st.update(current_ip="203.0.113.1", current_ip_at=time.time(), current_lane="warp")
        self.app.state.save()
        res = self.app.hop_now(manual=False)
        self.assertFalse(res["ok"])
        self.assertEqual(res["message"], "WARP rotate failed")
        self.assertEqual(self.app.state.data["stats"]["hops_failed"], 1)

    def test_manual_hop_retries_after_unchanged_ip(self) -> None:
        st = self.app.state.data
        st.update(current_ip="203.0.113.1", current_ip_at=time.time(), current_lane="warp")
        st["guard"]["consecutive_burned"] = 1
        self.app.state.save()
        self.ip_results = [
            {"ok": True, "ip": "203.0.113.1", "warp": "on"},  # unchanged: manual retries
            {"ok": True, "ip": "203.0.113.3", "warp": "on"},
        ]
        res = self.app.hop_now(manual=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["to_ip"], "203.0.113.3")
        self.assertEqual(len(self.rotated), 2)
        st = self.app.state.data
        self.assertEqual(st["guard"]["consecutive_burned"], 2)
        self.assertEqual(st["stats"]["hops_failed"], 1)
        self.assertEqual(st["stats"]["hops_ok"], 1)
        self.assertEqual(len(st["hops"]), 2)

    def test_hop_drives_desktop_popup_lifecycle(self) -> None:
        events: list[tuple] = []

        class FakePopup:
            def hop_begin(self, lane: str = "warp") -> bool:
                events.append(("begin", lane))
                return True

            def hop_progress(self, fraction=None) -> bool:
                events.append(("progress", round(float(fraction), 2)))
                return True

            def hop_finish(self, ok: bool, lane: str = "warp", ip: str = "", detail: str = "") -> bool:
                events.append(("finish", ok, lane, ip, detail))
                return True

        self.app.set_popup(FakePopup())
        st = self.app.state.data
        st.update(current_ip="203.0.113.1", current_ip_at=time.time(), current_lane="warp", protection=True)
        self.app.state.save()

        # Success: progress climbs, completion carries the fresh IP.
        self.ip_results = [{"ok": True, "ip": "203.0.113.2", "warp": "on"}]
        res = self.app.hop_now(reason="test", manual=False)
        self.assertTrue(res["ok"])
        self.assertEqual(
            events,
            [
                ("begin", "warp"),
                ("progress", 0.12),
                ("progress", 0.55),
                ("finish", True, "warp", "203.0.113.2", ""),
            ],
        )

        # Rotation failure closes the card with the failure detail.
        events.clear()
        self.rotate_result = (False, "WARP rotate failed")
        res = self.app.hop_now(reason="test", manual=False)
        self.assertFalse(res["ok"])
        self.assertEqual(
            events,
            [("begin", "warp"), ("progress", 0.12), ("finish", False, "warp", "", "WARP rotate failed")],
        )

        # Unchanged IP after a retry: card goes through both attempts and fails.
        events.clear()
        self.rotate_result = (True, "rotated")
        self.ip_results = [
            {"ok": True, "ip": "203.0.113.1", "warp": "on"},
            {"ok": True, "ip": "203.0.113.1", "warp": "on"},
        ]
        with mock.patch("couchhop.app.time.sleep"):
            res = self.app.hop_now(reason="test", manual=True)
        self.assertFalse(res["ok"])
        self.assertEqual(events[0], ("begin", "warp"))
        self.assertEqual(events[-1][0:3], ("finish", False, "warp"))
        self.assertIn("spent or unchanged", events[-1][4])
        self.assertEqual([e[1] for e in events if e[0] == "progress"], [0.12, 0.55, 0.54, 0.85])

        # Turning Desktop popups off suppresses the whole rotation card.
        events.clear()
        self.app.settings.update({"notifications_enabled": False})
        self.ip_results = [{"ok": True, "ip": "203.0.113.2", "warp": "on"}]
        res = self.app.hop_now(reason="test", manual=False)
        self.assertTrue(res["ok"])
        self.assertEqual(events, [])
        self.app.settings.update({"notifications_enabled": True})

    def test_hop_on_custom_lane_never_opens_popup(self) -> None:
        called: list[tuple] = []
        self.app.set_popup(
            SimpleNamespace(
                hop_begin=lambda lane: called.append(("begin", lane)),
                hop_progress=lambda fraction=None: called.append(("progress", fraction)),
                hop_finish=lambda *a, **k: called.append(("finish", a, k)),
            )
        )
        self.app.settings.update({"custom_proxy": "socks5://127.0.0.1:1080", "lane": "custom"})
        res = self.app.hop_now(manual=False)
        self.assertFalse(res["ok"])
        self.assertEqual(called, [])

    def test_run_probe_works_resets_counter_and_stores_last_probe(self) -> None:
        self.app.state.data.update(current_ip="198.51.100.1", current_ip_at=time.time())
        self.app.state.data["guard"]["consecutive_burned"] = 2
        self.app.state.save()
        self.app.opencode.probe_quota = lambda model, port, timeout=45, cleanup=True: {  # type: ignore[method-assign]
            "verdict": "works", "note": "answered", "elapsed": 1.2, "session_id": "ses_probeX", "back_at": 0.0
        }
        res = self.app.run_probe(model="opencode/demo#max", reason="manual")
        self.assertTrue(res["ok"])
        self.assertEqual(res["verdict"], "works")
        st = self.app.state.data
        self.assertEqual(st["guard"]["consecutive_burned"], 0)
        self.assertEqual(st["last_probe"]["verdict"], "works")
        self.assertEqual(st["last_probe"]["ip"], "198.51.100.1")
        self.assertEqual(st["stats"]["probes"], 1)

    def test_run_probe_spent_burns_current_ip_with_back_at(self) -> None:
        self.app.state.data.update(current_ip="198.51.100.2", current_ip_at=time.time(), protection=True)
        self.app.state.save()
        self.app.opencode.probe_quota = lambda model, port, timeout=45, cleanup=True: {  # type: ignore[method-assign]
            "verdict": "spent", "note": "limit", "elapsed": 1.0, "session_id": "ses_probeY", "back_at": 4102444800.0
        }
        res = self.app.run_probe(model="opencode/demo#max", reason="manual")
        self.assertFalse(res["ok"])
        self.assertEqual(res["verdict"], "spent")
        st = self.app.state.data
        self.assertEqual(st["burned"]["198.51.100.2"]["until"], 4102444800.0)
        self.assertEqual(st["burned"]["198.51.100.2"]["reason"], "fresh probe hit the free limit")
        self.assertEqual(st["last_probe"]["verdict"], "spent")
        self.assertTrue(self.app.guard._wake.is_set(), "protection on + manual spent probe wakes guard")

    def test_run_probe_unknown_does_not_burn(self) -> None:
        self.app.state.data.update(current_ip="198.51.100.3", current_ip_at=time.time())
        self.app.state.save()
        self.app.opencode.probe_quota = lambda model, port, timeout=45, cleanup=True: {  # type: ignore[method-assign]
            "verdict": "unknown", "note": "timeout", "elapsed": 45.0, "session_id": "", "back_at": 0.0
        }
        res = self.app.run_probe(model="opencode/demo#max", reason="manual")
        self.assertFalse(res["ok"])
        self.assertEqual(res["verdict"], "unknown")
        self.assertNotIn("198.51.100.3", self.app.state.data["burned"])
        self.assertEqual(self.app.state.data["last_probe"]["verdict"], "unknown")

    def test_run_probe_requires_model(self) -> None:
        self.app.state.data.update(current_ip="198.51.100.4")
        self.app.state.save()
        self.app.opencode.detect_model_from_log = lambda: ""  # type: ignore[method-assign]
        res = self.app.run_probe(model="", reason="manual")
        self.assertFalse(res["ok"])
        self.assertEqual(res["verdict"], "unknown")
        self.assertIn("No model available", res["note"])


if __name__ == "__main__":
    unittest.main()
