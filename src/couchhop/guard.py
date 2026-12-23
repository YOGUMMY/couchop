"""Automatic recovery loop: hop spent egress, probe fresh quota, resume or fork sessions."""
from __future__ import annotations

import threading
import time
from typing import Any

from .util import format_clock, format_duration, next_utc_midnight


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

        # 2. Find a blocked session that is due.
        blocked = app.get_blocked_sessions(due_only=True)
        if not blocked:
            self._set_state("watching", "No blocked sessions", 0.0)
            return
        if not settings.get("auto_resume", True):
            self._set_state("watching", "Auto-resume is off", 0.0)
            return

        session = blocked[0]
        sid = session["id"]
        model = (
            session.get("model")
            or settings.get("probe_model")
            or app.opencode.detect_model_from_log()
            or app.opencode.model_for_session(sid)
        )

        # 3. Test quota with a fresh probe chat before resuming, once per egress IP.
        probe = dict(st.get("last_probe") or {})
        probe_ip = str(probe.get("ip") or "")
        probe_verdict = str(probe.get("verdict") or "")
        if settings.get("probe_before_resume", True) and probe_ip != current_ip:
            if model:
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
                else:
                    self._emit_throttled("warn", "guard", f"Quota probe was inconclusive ({result.get('note') or 'no answer'}); trying the session directly.")
                    probe_verdict = "unknown"
                    probe_ip = current_ip
            else:
                self._emit_throttled("info", "guard", "No model detected for a quota probe; trying the session directly.")

        # 4. Resume, or fork when the old session stays blocked on a working IP.
        attempts = int(session.get("attempts") or 0)
        fork_attempts = int(session.get("fork_attempts") or 0)
        is_fork = bool(session.get("is_fork") or session.get("fork_of"))
        if "is_fork" not in session and sid:
            # Backfill lineage once for records created before fork tracking.
            info = app.opencode.session_info(sid)
            fork_parent = str((info or {}).get("fork_session_id") or "").strip()
            is_fork = bool(fork_parent)
            with app.state_lock:
                rec = app.state.data.get("sessions", {}).get(sid, {})
                rec["is_fork"] = is_fork
                if is_fork:
                    rec["fork_of"] = fork_parent
                    rec["fork_attempts"] = max(int(rec.get("fork_attempts") or 0), 2)
                app.state.save()
            if is_fork:
                fork_attempts = max(fork_attempts, 2)
        working_probe = bool(
            settings.get("probe_before_resume", True)
            and probe_verdict == "works"
            and probe_ip == current_ip
        )
        if working_probe and attempts >= 2 and fork_attempts >= 2:
            # Two fresh forks were made on a working egress and still reported
            # a limit, or this chat is itself a fork. Stop hammering it and move
            # its next attempt out so other blocked chats can still recover.
            with app.state_lock:
                rec = app.state.data.get("sessions", {}).get(sid, {})
                rec["next_attempt_at"] = now + 900.0
                if is_fork:
                    rec["note"] = "Forked chat still hits the free limit; paused"
                app.state.save()
            note = (
                "Forked chat is still blocked; cooling down and trying other chats"
                if is_fork
                else "Session still blocked after two fork attempts; cooling down"
            )
            self._set_state("backoff", note, now + 60.0)
            self._emit_throttled(
                "warn",
                "guard",
                f"“{session.get('title') or sid}” is still blocked; pausing it so other chats can recover.",
                60.0,
            )
            return
        use_fork = bool(
            not is_fork
            and attempts >= 2
            and session.get("last_failure") == "free-limit"
            and working_probe
            and fork_attempts < 2
        )
        self._set_state("resuming", f"Handing off {session.get('title') or sid} to a forked chat" if use_fork else f"Resuming {session.get('title') or sid}")
        result = app.resume_session(sid, fork=use_fork, manual=False)
        if result.get("ok"):
            with app.state_lock:
                app.state.data.setdefault("guard", {})["consecutive_burned"] = 0
                app.state.save()
            self._set_state("watching", "Session resumed", 0.0)
            self.wake()
            return

        if result.get("reason") == "free-limit":
            if working_probe:
                # The egress works (fresh probe answered), so the old chat is stale.
                self._emit_throttled(
                    "warn",
                    "guard",
                    "Session still reports a free limit on a working egress; it will be handed off to a forked chat.",
                    10.0,
                )
                with app.state_lock:
                    rec = app.state.data.get("sessions", {}).get(sid, {})
                    next_at = float(rec.get("next_attempt_at") or 0.0) or (time.time() + 5.0)
                self._set_state("watching", "Waiting to retry or fork the stale session", next_at)
                return
            # No working probe: treat the egress as spent.
            until = float(session.get("back_at") or 0.0) or next_utc_midnight()
            app.burn_ip(current_ip, until, "resume hit the free limit", sid)
            with app.state_lock:
                guard = app.state.data.setdefault("guard", {})
                guard["consecutive_burned"] = int(guard.get("consecutive_burned") or 0) + 1
                consecutive = int(guard["consecutive_burned"])
                app.state.save()
            self._handle_burned_ip(lane, settings, current_ip, until, time.time(), reason="resume hit the free limit", already_counted=True, consecutive=consecutive)
            return

        # Other errors: app.resume_session already scheduled a retry.
        with app.state_lock:
            rec = app.state.data.get("sessions", {}).get(sid, {})
            next_at = float(rec.get("next_attempt_at") or 0.0)
        self._set_state("watching", "Resume failed; will retry", next_at)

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
