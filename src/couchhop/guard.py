"""Automatic recovery loop: hop spent egress, probe fresh quota, resume or continue fresh."""
from __future__ import annotations

import copy
import threading
import time
from typing import Any

from .util import format_clock, format_duration, next_utc_midnight

PROBE_TTL_SECONDS = 120.0


class Guard:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.settings = app.settings
        self.events = app.events
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._emit_cache: dict[str, float] = {}

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="couchhop-guard", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)

    def wake(self) -> None:
        self._wake.set()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _emit_throttled(self, level: str, kind: str, msg: str, seconds: float = 30.0) -> None:
        now = time.time()
        last = self._emit_cache.get(msg, 0.0)
        if now - last >= seconds:
            self._emit_cache[msg] = now
            self.events.emit(level, kind, msg)

    # ------------------------------------------------------------------ loop
    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(timeout=2.0)
            self._wake.clear()
            if self._stop.is_set():
                break
            try:
                self.tick()
            except Exception as exc:
                self._emit_throttled("error", "guard", f"Guard error: {type(exc).__name__}: {exc}", 10.0)
                self._set_state("backoff", f"guard error: {exc}", time.time() + 10.0)

    def _set_state(self, state: str, note: str = "", next_action_at: float = 0.0) -> None:
        limit = float(next_action_at or 0.0)
        with self.app.state_lock:
            g = self.app.state.data.setdefault("guard", {})
            g["state"] = state
            g["last_tick"] = time.time()
            g["last_note"] = note
            g["next_action_at"] = limit
            if state == "backoff":
                g["backoff_until"] = limit
            else:
                g["backoff_until"] = 0.0
            self.app.state.save()

    def tick(self) -> None:
        if not self.app.action_lock.acquire(blocking=False):
            return
        try:
            self._tick_locked()
        finally:
            self.app.action_lock.release()

    def _tick_locked(self) -> None:
        app = self.app
        st = app.state.data
        if not st.get("protection"):
            self._set_state("off", "Protection is paused")
            return
        if not app.proxy.running:
            self._set_state("backoff", "Local proxy is not running", time.time() + 10.0)
            return
        guard = st.setdefault("guard", {})
        now = time.time()
        backoff_until = float(guard.get("backoff_until") or 0.0)
        if now < backoff_until:
            self._set_state("backoff", guard.get("last_note") or "Cooling down", backoff_until)
            return

        settings = self.settings.all()
        lane = settings["lane"]
        lane_st = app.egress.lane_status(lane)
        if not lane_st["available"]:
            if lane == "warp":
                ok, detail = app.egress.prepare_warp()
                if not ok:
                    self._emit_throttled("warn", "guard", f"WARP is not ready: {detail}")
                    self._set_state("backoff", f"WARP not ready: {detail}", now + 20.0)
                    return
            else:
                self._emit_throttled("warn", "guard", f"Egress lane is not ready: {lane_st['detail']}")
                self._set_state("backoff", lane_st["detail"], now + 30.0)
                return

        ip_info = app.refresh_ip(force=False)
        if not ip_info.get("ok"):
            self._emit_throttled("warn", "guard", f"Could not verify egress IP: {ip_info.get('error') or 'unknown error'}")
            self._set_state("backoff", "Could not verify egress IP", now + 15.0)
            return
        current_ip = str(st.get("current_ip") or "")
        if not current_ip:
            self._set_state("backoff", "No egress IP yet", now + 10.0)
            return

        # 1. If the current IP is known-spent, hop before touching any session.
        burned = app.burned_entry(current_ip)
        if burned:
            until = float(burned.get("until") or 0.0)
            if until > now:
                self._handle_burned_ip(lane, settings, current_ip, until, now, reason="current egress is rate-limited")
                return

        # 2. Find a blocked session that is due. Legacy fork children of a chat
        # that already continues in a fresh top-level chat are superseded first,
        # and original chats are always handled before their fork children.
        app.supersede_legacy_forks()
        blocked = app.get_blocked_sessions(due_only=True)
        if not blocked:
            self._set_state("watching", "No blocked sessions", 0.0)
            return
        if not settings.get("auto_resume", True):
            self._set_state("watching", "Auto-resume is off", 0.0)
            return

        session = self._pick_session(blocked)
        if session is None:
            self._set_state("watching", "No blocked sessions", 0.0)
            return
        sid = str(session["id"])
        model = (
            session.get("model")
            or settings.get("probe_model")
            or app.opencode.detect_model_from_log()
            or app.opencode.model_for_session(sid)
        )

        # 3. Test quota with a fresh probe chat before resuming. Cached probe
        # results are only trusted briefly on the same egress IP, otherwise an
        # old "works" verdict could hide an IP that has since been exhausted.
        probe = dict(st.get("last_probe") or {})
        probe_ip = str(probe.get("ip") or "")
        probe_verdict = str(probe.get("verdict") or "")
        probe_valid = False
        if settings.get("probe_before_resume", True):
            if self._probe_is_fresh(probe, current_ip, now):
                probe_valid = True
                probe_verdict = str(probe.get("verdict") or "unknown")
                probe_ip = current_ip
            elif model:
                self._set_state("probing", "Testing free-tier quota with a fresh probe chat")
                result = app.run_probe(model, reason="guard")
                verdict = result.get("verdict", "unknown")
                if verdict == "spent":
                    with app.state_lock:
                        guard = app.state.data.setdefault("guard", {})
                        guard["consecutive_burned"] = int(guard.get("consecutive_burned") or 0) + 1
                        consecutive = int(guard["consecutive_burned"])
                    if settings.get("auto_hop_idle", True) and lane in ("warp", "tor"):
                        if consecutive >= int(settings.get("max_hops_without_success", 3)):
                            self._cool_down(now, "Several egress IPs in a row are spent; pausing hops for 60s.")
                            return
                        self._set_state("hopping", "Fresh probe hit the free limit; hopping egress")
                        hop = app.hop_now(reason="fresh probe hit the free limit", manual=False)
                        if not hop.get("ok"):
                            self._set_state("backoff", hop.get("message") or "Hop failed", time.time() + 20.0)
                        return
                    self._set_state("backoff", "Current egress is spent; waiting for reset or a lane switch", time.time() + 30.0)
                    return
                if verdict == "works":
                    with app.state_lock:
                        app.state.data.setdefault("guard", {})["consecutive_burned"] = 0
                        app.state.save()
                    probe_verdict = "works"
                    probe_ip = current_ip
                    probe_valid = True
                else:
                    self._emit_throttled("warn", "guard", f"Quota probe was inconclusive ({result.get('note') or 'no answer'}); trying the session directly.")
                    probe_verdict = "unknown"
                    probe_ip = current_ip
                    probe_valid = True
            else:
                self._emit_throttled("info", "guard", "No model detected for a quota probe; trying the session directly.")

        # 4. Recover: try the old chat on a working egress. The first resume
        # free-limit burns the current IP, hops, and retries the same chat on a
        # fresh egress. If it refuses twice, hand off to a brand-new chat seeded
        # with compact context instead of forking or retrying the old chat.
        if "is_fork" not in session and sid:
            # Backfill lineage once for records created before fork tracking.
            info = app.opencode.session_info(sid)
            fork_parent = str((info or {}).get("fork_session_id") or "").strip()
            if fork_parent:
                with app.state_lock:
                    rec = app.state.data.get("sessions", {}).get(sid)
                    if isinstance(rec, dict):
                        rec["is_fork"] = True
                        rec["fork_of"] = fork_parent
                        rec["fork_attempts"] = max(int(rec.get("fork_attempts") or 0), 2)
                        app.state.save()
                session["is_fork"] = True
                session["fork_of"] = fork_parent
        working_probe = bool(
            settings.get("probe_before_resume", True)
            and probe_valid
            and probe_verdict == "works"
            and probe_ip == current_ip
        )
        stale = bool(session.get("stale"))
        title = str(session.get("title") or sid)

        if not stale:
            failures_before = int(session.get("resume_free_limits") or 0)
            self._set_state("resuming", f"Trying old chat “{title}”")
            result = app.resume_session(sid, fork=False, manual=False)
            if result.get("ok"):
                with app.state_lock:
                    app.state.data.setdefault("guard", {})["consecutive_burned"] = 0
                    app.state.save()
                self._set_state("watching", "Session resumed", 0.0)
                self.wake()
                return
            if result.get("reason") == "free-limit":
                with app.state_lock:
                    rec = (app.state.data.get("sessions") or {}).get(sid)
                    failures = int((rec or {}).get("resume_free_limits") or 0)
                    if failures <= failures_before:
                        failures = failures_before + 1
                        if isinstance(rec, dict):
                            rec["resume_free_limits"] = failures
                            app.state.save()
                if failures >= 2:
                    app.mark_session_stale(
                        sid,
                        "Old chat hit the free limit again after a fresh egress; continuing in a fresh chat",
                    )
                    self._emit_throttled(
                        "warn",
                        "guard",
                        f"Old chat “{title}” hit the free limit again after a fresh egress; creating a fresh continuation chat.",
                        10.0,
                    )
                    stale = True
                else:
                    # First resume free-limit on this chat: treat the current
                    # egress as spent, hop, and retry the same chat once.
                    reason = (
                        "chat hit the free limit after a working probe"
                        if working_probe
                        else "chat hit the free limit on this egress"
                    )
                    with app.state_lock:
                        st2 = app.state.data
                        rec = (st2.get("sessions") or {}).get(sid)
                        back_at = 0.0
                        if isinstance(rec, dict):
                            back_at = float(rec.get("back_at") or 0.0)
                        if not back_at:
                            back_at = float(result.get("back_at") or 0.0)
                        now_ts = time.time()
                        if not back_at or back_at <= now_ts:
                            back_at = next_utc_midnight(now_ts)
                        guard = st2.setdefault("guard", {})
                        guard["consecutive_burned"] = int(guard.get("consecutive_burned") or 0) + 1
                        consecutive = int(guard["consecutive_burned"])
                        if isinstance(rec, dict):
                            rec["stale"] = False
                            rec["stale_at"] = 0.0
                            rec["status"] = "blocked"
                            rec["next_attempt_at"] = now_ts
                        ip_now = str(st2.get("current_ip") or current_ip)
                        if ip_now:
                            app.burn_ip(ip_now, back_at, reason, sid)
                        app.state.save()
                    self._handle_burned_ip(
                        lane,
                        settings,
                        ip_now,
                        back_at,
                        time.time(),
                        reason=reason,
                        consecutive=consecutive,
                    )
                    return
            else:
                # Other errors: app.resume_session already scheduled a retry.
                with app.state_lock:
                    rec = app.state.data.get("sessions", {}).get(sid, {})
                    next_at = float(rec.get("next_attempt_at") or 0.0)
                self._set_state("watching", "Resume failed; will retry", next_at)
                return

        if stale:
            self._set_state("resuming", f"Continuing “{title}” in a fresh chat")
            result = app.continue_session(sid, manual=False)
            if result.get("ok"):
                with app.state_lock:
                    app.state.data.setdefault("guard", {})["consecutive_burned"] = 0
                    app.state.save()
                self._set_state("watching", "Session continued in a fresh chat", 0.0)
                self.wake()
                return
            if result.get("reason") == "free-limit":
                # app.continue_session already burned the IP and counted it.
                with app.state_lock:
                    guard = app.state.data.setdefault("guard", {})
                    consecutive = int(guard.get("consecutive_burned") or 0)
                    current_ip = str(app.state.data.get("current_ip") or current_ip)
                burned = app.burned_entry(current_ip)
                until = float((burned or {}).get("until") or 0.0) or next_utc_midnight()
                self._handle_burned_ip(
                    lane,
                    settings,
                    current_ip,
                    until,
                    time.time(),
                    reason="fresh continuation hit the free limit",
                    already_counted=True,
                    consecutive=consecutive,
                )
                return
            with app.state_lock:
                rec = app.state.data.get("sessions", {}).get(sid, {})
                next_at = float(rec.get("next_attempt_at") or 0.0)
            self._set_state("watching", "Fresh continuation failed; will retry", next_at)

    @staticmethod
    def _probe_is_fresh(probe: dict[str, Any], current_ip: str, now: float) -> bool:
        if not probe or not current_ip:
            return False
        if str(probe.get("ip") or "") != current_ip:
            return False
        if str(probe.get("verdict") or "") not in ("works", "spent", "unknown"):
            return False
        try:
            at = float(probe.get("at") or 0.0)
        except (TypeError, ValueError):
            return False
        if at <= 0:
            return False
        age = now - at
        return -5.0 <= age <= PROBE_TTL_SECONDS

    def _pick_session(self, blocked: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Pick the next due chat, promoting an original chat over its legacy forks."""
        if not blocked:
            return None
        app = self.app
        now = time.time()
        first = blocked[0]
        if first.get("is_fork") or first.get("fork_of"):
            root_id = str(first.get("fork_of") or "")
            with app.state_lock:
                root = (app.state.data.get("sessions") or {}).get(root_id)
                if isinstance(root, dict) and root.get("status") in ("blocked", "resuming"):
                    if float(root.get("next_attempt_at") or 0.0) > now:
                        root["next_attempt_at"] = now
                        app.state.save()
                    return copy.deepcopy(root)
        return first

    def _handle_burned_ip(
        self,
        lane: str,
        settings: dict[str, Any],
        current_ip: str,
        until: float,
        now: float,
        *,
        reason: str,
        already_counted: bool = False,
        consecutive: int | None = None,
    ) -> None:
        app = self.app
        if consecutive is None:
            with app.state_lock:
                consecutive = int(app.state.data.setdefault("guard", {}).get("consecutive_burned") or 0)
        max_hops = int(settings.get("max_hops_without_success", 3))
        if lane not in ("warp", "tor"):
            self._emit_throttled(
                "warn",
                "guard",
                f"Current egress is rate-limited until {format_clock(until)}. Switch to WARP/Tor or wait.",
                60.0,
            )
            self._set_state("backoff", f"Egress rate-limited until {format_clock(until)}", min(until, now + 60.0))
            return
        if not settings.get("auto_hop_idle", True):
            self._set_state("backoff", f"Egress rate-limited until {format_clock(until)} (auto-hop is off)", min(until, now + 60.0))
            return
        if consecutive >= max_hops:
            self._cool_down(now, f"Several egress IPs in a row are spent; pausing hops for 60s.")
            return
        self._set_state("hopping", f"{reason}; hopping egress")
        hop = app.hop_now(reason=reason, manual=False)
        if not hop.get("ok"):
            self._set_state("backoff", hop.get("message") or "Hop failed", time.time() + 20.0)

    def _cool_down(self, now: float, message: str) -> None:
        self._emit_throttled("warn", "guard", message, 30.0)
        with self.app.state_lock:
            g = self.app.state.data.setdefault("guard", {})
            g["consecutive_burned"] = 0
            g["backoff_until"] = now + 60.0
            self.app.state.save()
        self._set_state("backoff", message, now + 60.0)
