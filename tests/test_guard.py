"""Tests for the recovery guard and egress hop/probe state transitions."""
from __future__ import annotations

import time
import unittest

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

    def test_working_probe_forks_stale_session_after_two_attempts(self) -> None:
        self._session(attempts=2, last_failure="free-limit", fork_attempts=0)
        self._write_state()
        self.app.state.data["last_probe"] = {"ip": self.ip["value"], "verdict": "works", "at": time.time()}
        self._resume_stub([{"ok": True, "reason": "ok", "session_id": "ses_forknew", "forked": True, "note": "continue delivered"}])

        self.guard._tick_locked()
        self.assertEqual(self.probes, [], "fresh working probe for this IP is reused")
        self.assertEqual(self.resumes, [("ses_blocked01", True)])
        self.assertEqual(self.app.state.data["guard"]["state"], "watching")

    def test_fork_free_limit_on_working_egress_does_not_burn_ip(self) -> None:
        self._session(attempts=2, last_failure="free-limit", fork_attempts=0)
        self._write_state()
        self.app.state.data["last_probe"] = {"ip": self.ip["value"], "verdict": "works", "at": time.time()}
        self._resume_stub([{"ok": False, "reason": "free-limit", "session_id": "ses_blocked01", "forked": True, "note": "limit"}])
        self._hop_stub(True)

        self.guard._tick_locked()
        self.assertEqual(self.resumes, [("ses_blocked01", True)])
        self.assertEqual(self.app.state.data["burned"], {})
        self.assertEqual(self.hops, [])
        self.assertEqual(self.app.state.data["guard"]["state"], "watching")
        self.assertIn("waiting to retry", self.app.state.data["guard"]["last_note"].lower())

    def test_two_failed_forks_triggers_cooldown_not_constant_retry(self) -> None:
        self._session(attempts=4, last_failure="free-limit", fork_attempts=2)
        self._write_state()
        self.app.state.data["last_probe"] = {"ip": self.ip["value"], "verdict": "works", "at": time.time()}

        self.guard._tick_locked()
        guard = self.app.state.data["guard"]
        self.assertEqual(self.resumes, [])
        self.assertEqual(guard["state"], "backoff")
        self.assertGreater(guard["backoff_until"], time.time() + 50)
        self.assertIn("two fork attempts", guard["last_note"].lower())

    def test_forked_chat_is_paused_without_forking_again(self) -> None:
        self._session(
            sid="ses_forkchild1",
            is_fork=True,
            fork_of="ses_root00001",
            attempts=2,
            last_failure="free-limit",
            fork_attempts=2,
        )
        self._write_state()
        self.app.state.data["last_probe"] = {"ip": self.ip["value"], "verdict": "works", "at": time.time()}

        self.guard._tick_locked()
        guard = self.app.state.data["guard"]
        self.assertEqual(self.resumes, [], "a forked chat must never be forked again")
        self.assertEqual(guard["state"], "backoff")
        self.assertGreater(guard["backoff_until"], time.time() + 50)
        rec = self.app.state.data["sessions"]["ses_forkchild1"]
        self.assertGreater(rec["next_attempt_at"], time.time() + 800)
        self.assertIn("other chats", guard["last_note"].lower())

    def test_forked_chat_without_tracked_fork_attempts_still_never_forks(self) -> None:
        self._session(
            sid="ses_forkchild2",
            is_fork=True,
            fork_of="ses_root00001",
            attempts=2,
            last_failure="free-limit",
            fork_attempts=0,
        )
        self._write_state()
        self.app.state.data["last_probe"] = {"ip": self.ip["value"], "verdict": "works", "at": time.time()}
        self._resume_stub([
            {"ok": True, "reason": "ok", "session_id": "ses_forkchild2", "forked": False, "note": "continue delivered"}
        ])

        self.guard._tick_locked()
        self.assertEqual(self.resumes, [("ses_forkchild2", False)])

    def test_stuck_session_cooldown_moves_on_to_other_blocked_chats(self) -> None:
        now = time.time()
        self._session(sid="ses_stuck00001", attempts=4, last_failure="free-limit", fork_attempts=2, last_seen=now - 20)
        self._session(sid="ses_next000002", last_seen=now - 10, last_failure="free-limit")
        self._write_state()
        self.app.state.data["last_probe"] = {"ip": self.ip["value"], "verdict": "works", "at": now}
        self._resume_stub([
            {"ok": True, "reason": "ok", "session_id": "ses_next000002", "forked": False, "note": "continue delivered"}
        ])

        self.guard._tick_locked()
        self.assertEqual(self.resumes, [])
        self.assertIn("two fork attempts", self.app.state.data["guard"]["last_note"].lower())
        self.assertGreater(self.app.state.data["sessions"]["ses_stuck00001"]["next_attempt_at"], now + 800)

        # Once the global cooldown ends, the other due chat is handled instead of the stuck one.
        self.app.state.data["guard"]["backoff_until"] = 0.0
        self.guard._tick_locked()
        self.assertEqual(self.resumes, [("ses_next000002", False)])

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

    def test_resume_free_limit_without_probe_burns_and_hops(self) -> None:
        self.app.settings.update({"probe_before_resume": False})
        self._session()
        self._write_state()
        self._hop_stub(True)
        until = time.time() + 7200
        old_ip = self.ip["value"]
        self._resume_stub([{"ok": False, "reason": "free-limit", "session_id": "ses_blocked01", "forked": False, "note": "limit"}])
        self.app.state.data["sessions"]["ses_blocked01"]["back_at"] = until
        self.app.state.save()

        self.guard._tick_locked()
        burned = self.app.state.data["burned"][old_ip]
        self.assertAlmostEqual(burned["until"], until, places=3)
        self.assertEqual(burned["reason"], "resume hit the free limit")
        self.assertEqual(self.app.state.data["guard"]["consecutive_burned"], 1)
        self.assertEqual(len(self.hops), 1)
        self.assertEqual(self.hops[0], "resume hit the free limit")
        self.assertNotEqual(self.ip["value"], old_ip)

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
