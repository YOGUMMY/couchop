"""Watch OpenCode for free limits and WARP-rotate /64s with probe-first resume.

This mirrors OpenHop's guard behavior: probe the new address in a hidden test chat, ignore
probe-chat wall lines, remember burnt /64s until the daily reset, effectively back off after
repeated bad addresses, wait for an address whose messages come back soon, and rescue chats
that were already stuck at startup.
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Callable

from . import config, probe, resume, util, warp

POLL_SECONDS = 10.0
COOLDOWN_SECONDS = 75.0
REWALL_SECONDS = 180.0
FAILED_HOPS_MAX = 15
HUNT_GAP_SECONDS = 12.0
BACKOFF_SECONDS = 3 * 60.0
MAX_HOP_TRIES = 8
BLACKLIST_MAX = 200
MAX_READ_BYTES = 50_000_000
PENDING_MAX_AGE = 30 * 60.0
STUCK_LOOKBACK = 30 * 60.0
WAIT_FOR_BACK_SECONDS = 150.0
BACK_MARGIN_SECONDS = 5.0
ROTATE_PAUSE_SECONDS = 300.0
SESSION_RE = re.compile(r"\bsessionID=(ses_[A-Za-z0-9]+)")

_back_cache: dict = {"at": 0.0, "value": None}


def _log(message: str) -> None:
    util.append_log(config.LOG_FILE, f"guard: {message}")


def scan_text(text: str) -> tuple[bool, list[str]]:
    """Find limit lines and the chat ids they belong to."""
    wall = False
    sessions: list[str] = []
    for line in text.splitlines():
        low = line.lower()
        if any(pattern in low for pattern in config.WALL_PATTERNS):
            wall = True
            match = SESSION_RE.search(line)
            if match and match.group(1) not in sessions:
                sessions.append(match.group(1))
    return wall, sessions


def session_id_in(line: str) -> str:
    match = SESSION_RE.search(line or "")
    return match.group(1) if match else ""


def free_limit_back(now: float | None = None) -> dict:
    """When OpenCode's free messages come back: newest retryAfterMs, else daily 00:00-01:00 UTC."""
    now = time.time() if now is None else now
    cached = _back_cache.get("value")
    if cached and now - float(_back_cache.get("at", 0) or 0) < 60 and float(cached["to"] or cached["at"]) > now:
        return dict(cached)
    value = None
    db = resume.opencode_db_path()
    if db.is_file():
        import sqlite3

        con = None
        try:
            con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=3.0)
            rows = con.execute(
                "SELECT time_created, data FROM session_message WHERE data LIKE '%provider.free-limit%' "
                "ORDER BY time_created DESC LIMIT 5"
            ).fetchall()
        except sqlite3.Error:
            rows = []
        finally:
            if con is not None:
                con.close()
        for created, data in rows:
            try:
                d = json.loads(data)
                err = d.get("error") or {}
                ms = float(err.get("retryAfterMs", d.get("retryAfterMs")) or 0)
                at = float(created or 0) / 1000.0 + ms / 1000.0
            except (TypeError, ValueError):
                continue
            if ms > 0 and now < at < now + 26 * 3600:
                value = {"at": int(at), "to": 0}
                break
    if value is None:
        day = int(now // 86400) * 86400
        if now >= day + 3600:
            day += 86400
        value = {"at": max(day, int(now)), "to": day + 3600}
    _back_cache.update(at=now, value=value)
    return dict(value)


def used_up_line(now: float | None = None) -> str:
    """Plain words for the guard log when every address is tried up, in local time."""
    back = free_limit_back(now)
    clock = time.strftime("%H:%M", time.localtime(back["at"]))
    when = (f"between {clock} and {time.strftime('%H:%M', time.localtime(back['to']))}" if back["to"]
            else f"around {clock}")
    return (f"every address tried today is used up. OpenCode refills them {when} (your time). "
            f"couchhop keeps trying.")


class Guard:
    def __init__(
        self,
        port: int,
        *,
        hop: Callable[[], str] | None = None,
        egress: Callable[..., str] | None = None,
        resume_fn: Callable[[list[str], int], int] | None = None,
        now: Callable[[], float] | None = None,
    ) -> None:
        self.port = port
        self._uses_default_hop = hop is None
        self._hop = hop or warp.hop_once
        self._egress = egress or warp.egress_ip
        self._resume_fn = resume_fn
        self._now = now or time.time
        self.state = self._load()

    # --- state ---------------------------------------------------------------------

    def _default_state(self) -> dict:
        try:
            offset = config.OPENCODE_LOG.stat().st_size  # ignore limits seen before start
        except OSError:
            offset = 0
        return {
            "blacklist": [],
            "burnt_until": {},
            "offset": offset,
            "last_hop": 0,
            "hops": 0,
            "current": "",
            "pending": {},
            "resumed": {},
            "failed_hops": 0,
            "backoff_until": 0,
            "hop_counted": 0,
            "backoff_logged": 0,
            "pause_started": 0,
            "day_key": int(util.next_free_reset(self._now())),
            "day_hops": 0,
            "last_ok_hop": 0,
            "good_hops": 0,
            "good_hop_at": 0,
            "hops_max": FAILED_HOPS_MAX,
        }

    def _load(self) -> dict:
        raw = util.read_json(config.GUARD_STATE_FILE, None)
        state = self._default_state()
        if isinstance(raw, dict):
            legacy_burnt = raw.get("burnt")
            legacy_day = raw.get("day")
            state.update(raw)
            state.pop("burnt", None)
            state.pop("day", None)
            state["pending"] = {
                str(k): v for k, v in (state.get("pending") or {}).items() if k and k != "*"
            }
            state["resumed"] = {str(k): v for k, v in (state.get("resumed") or {}).items() if k}
            now = self._now()
            if "day_key" not in raw:
                state["day_key"] = int(util.next_free_reset(now))
                if legacy_day != util.today_key():
                    state["day_hops"] = 0
            else:
                state["day_key"] = int(state.get("day_key") or 0)
            if "burnt_until" not in raw:
                until: dict[str, float] = {}
                expiry = int(util.next_free_reset(now))
                for item in legacy_burnt or []:
                    prefix = warp.normalize_prefix(str(item))
                    if prefix:
                        until[prefix] = expiry
                state["burnt_until"] = until
            if not isinstance(state.get("burnt_until"), dict):
                state["burnt_until"] = {}
            state["blacklist"] = list(state["burnt_until"].keys())
            state["offset"] = int(state.get("offset", state["offset"]) or 0)
            state["pending"] = state.get("pending") or {}
            state["resumed"] = state.get("resumed") or {}
        return state

    def _save(self) -> None:
        until = self.state.get("burnt_until")
        if isinstance(until, dict):
            self.state["blacklist"] = list(until.keys())
        util.write_json(config.GUARD_STATE_FILE, self.state)

    def _roll_day(self) -> None:
        day = int(util.next_free_reset(self._now()))
        if int(self.state.get("day_key", 0) or 0) != day:
            self.state["day_key"] = day
            self.state["day_hops"] = 0

    # --- counters (OpenHop _count_* parity) ----------------------------------------

    def _count_new_ip(self, state: dict, now: float | None = None) -> None:
        now = self._now() if now is None else now
        day = int(util.next_free_reset(now))
        if int(state.get("day_key", 0) or 0) != day:
            state["day_key"] = day
            state["day_hops"] = 0
        state["day_hops"] = int(state.get("day_hops", 0) or 0) + 1

    def _count_good_ip(self, state: dict, verified: bool) -> None:
        hop = float(state.get("last_ok_hop", 0) or 0)
        if float(state.get("good_hop_at", 0) or 0) != hop:
            state["good_hop_at"] = hop
            state["good_hops"] = int(state.get("good_hops", 0) or 0) + 1
            if not verified:
                state["good_unverified"] = hop
                return
        if verified:
            state.pop("good_unverified", None)

    def _uncount_unverified_ip(self, state: dict) -> None:
        hop = float(state.get("good_unverified", 0) or 0)
        if hop and hop == float(state.get("last_ok_hop", 0) or 0):
            state["good_hops"] = max(0, int(state.get("good_hops", 0) or 0) - 1)
            state.pop("good_unverified", None)
            state.pop("good_hop_at", None)

    # --- database helpers ----------------------------------------------------------

    def _stuck_sessions(self, max_age: float = STUCK_LOOKBACK, min_age: float = 0.0) -> list[str]:
        return resume.stuck_sessions(max_age=max_age, min_age=min_age, now=self._now())

    def _archived_chats(self, sids: list[str]) -> set[str]:
        return resume.archived_chats(sids)

    def _resumable(self, state: dict) -> list[str]:
        last_hop = float(state.get("last_ok_hop", 0) or 0)
        resumed = state.get("resumed") or {}
        try:
            ours = set(probe.test_chats())
        except Exception:
            ours = set()
        sids = [sid for sid in (state.get("pending") or {})
                if sid not in ours and float(resumed.get(sid, 0) or 0) < last_hop]
        archived = self._archived_chats(sids)
        return [sid for sid in sids if sid not in archived]

    def _prune(self, state: dict) -> None:
        cutoff = self._now() - PENDING_MAX_AGE
        for key in ("pending", "resumed"):
            state[key] = {k: v for k, v in (state.get(key) or {}).items() if float(v or 0) >= cutoff}

    # --- blacklist / free reset ----------------------------------------------------

    def _blacklist_add(self, state: dict, addr: str) -> None:
        prefix = warp.normalize_prefix(addr)
        if not prefix:
            return
        now = self._now()
        until = {k: v for k, v in (state.get("burnt_until") or {}).items() if float(v or 0) > now}
        until.pop(prefix, None)
        until[prefix] = util.next_free_reset(now)
        state["burnt_until"] = dict(list(until.items())[-BLACKLIST_MAX:])
        state["blacklist"] = list(state["burnt_until"].keys())

    def _is_burnt(self, state: dict, addr: str) -> bool:
        prefix = warp.normalize_prefix(addr)
        if not prefix:
            return False
        return float((state.get("burnt_until") or {}).get(prefix, 0) or 0) > self._now()

    # --- probe helpers -------------------------------------------------------------

    def _probe_model(self, sids: list[str]) -> str:
        try:
            for sid in sids:
                model = resume.session_model(sid)
                if model:
                    return model
            info = resume.latest_session_info()
            if info:
                return resume.session_model(info[0])
        except Exception:
            pass
        return ""

    def _test_ip_first(self, state: dict, sids: list[str]) -> str:
        model = self._probe_model(sids)
        try:
            verdict, note = probe.check_ip(
                model, ip=str(state.get("current") or ""), wait=probe.WAIT_SECONDS, port=self.port
            )
        except Exception as exc:
            verdict, note = probe.UNKNOWN, str(exc)
        n = len(sids) or 1
        if verdict == probe.WORKS:
            _log(f"tested the new IP in couchhop's own hidden chat: it answered ✓ — "
                 f"sending 'continue' to {n} chat(s)")
        elif verdict == probe.SPENT:
            _log(f"tested the new IP in couchhop's own hidden chat: {note} — your chats "
                 f"get no 'continue' on this IP yet")
        else:
            _log(f"couldn't test the new IP ({note}) — sending 'continue' directly")
        return verdict

    def _wait_for_back(self, state: dict, now: float | None = None) -> bool:
        now = self._now() if now is None else now
        try:
            back = probe.last_back_at()
        except Exception:
            back = 0.0
        if not back or not 0 < back - now <= WAIT_FOR_BACK_SECONDS:
            return False
        state["wait_back_until"] = back + BACK_MARGIN_SECONDS
        state["wait_back_hop"] = float(state.get("last_ok_hop", 0) or 0)
        state.pop("probe_spent", None)
        self._save()
        _log(f"this address gets its free messages back in {int(back - now) + 1}s — waiting for "
             f"it instead of skipping it, then testing it again")
        return True

    def _check_wait_for_back(self, state: dict, now: float, sessions: list[str]) -> bool:
        until = float(state.get("wait_back_until", 0) or 0)
        if not until:
            return False
        if float(state.get("wait_back_hop", 0) or 0) != float(state.get("last_ok_hop", 0) or 0):
            state.pop("wait_back_until", None)
            state.pop("wait_back_hop", None)
            self._save()
            return False
        if sessions:
            pending = state.setdefault("pending", {})
            for sid in sessions:
                pending.setdefault(sid, now)
            self._save()
        if now < until:
            return True
        state.pop("wait_back_until", None)
        state.pop("wait_back_hop", None)
        self._save()
        _log("the address should have its free messages back now — testing it again")
        self._dispatch_auto_resume(state)
        return True

    def _ip_known_spent(self, state: dict) -> bool:
        spent = float(state.get("probe_spent", 0) or 0)
        return bool(spent) and spent == float(state.get("last_ok_hop", 0) or 0)

    # --- auto resume dispatch ------------------------------------------------------

    def _resume_default(self, sids: list[str], port: int) -> int:
        ok, message = resume.resume_active_session(sids or None, port)
        if not ok:
            _log(f"[auto-resume] request not started: {message}")
        return 1 if ok else 0

    def _dispatch_auto_resume(self, state: dict) -> None:
        try:
            try:
                resume.clear_client_locks()
            except Exception:
                pass
            sids = self._resumable(state)
            time.sleep(3.0)  # the proxy closes OpenCode's old tunnels within ~2 s of the IP change
            verdict = self._test_ip_first(state, sids)
            if verdict == probe.SPENT:
                if self._wait_for_back(state):
                    return
                _log("trying the next address")
                state["probe_spent"] = float(state.get("last_ok_hop", 0) or 0)
                self._save()
                return
            self._count_good_ip(state, verified=verdict == probe.WORKS)
            caller = self._resume_fn or self._resume_default
            try:
                sent = caller(sids, self.port)
            except Exception as exc:
                _log(f"[auto-resume] note: {exc}")
                sent = 0
            ok = bool(sent)
            if self._resume_fn is None and ok:
                _log(f"[auto-resume] request started for {len(sids) or 1} chat(s)")
            elif self._resume_fn is not None:
                _log(f"[auto-resume] {'request started' if ok else 'request not started'}: "
                     f"sent 'continue' to {int(sent or 0)} chat(s)")
            now = self._now()
            for sid in sids:
                state.setdefault("resumed", {})[sid] = now
                (state.get("pending") or {}).pop(sid, None)
            self._prune(state)
            self._save()
        except Exception as exc:
            _log(f"[auto-resume] note: {exc}")

    # --- log following -------------------------------------------------------------

    def _read_new_log_bytes(self, state: dict, *, scan: bool = True) -> tuple[bool, list[str]]:
        if not config.OPENCODE_LOG.is_file():
            return False, []
        try:
            size = config.OPENCODE_LOG.stat().st_size
        except OSError:
            return False, []
        offset = int(state.get("offset", 0) or 0)
        if not scan:
            if size != offset:
                state["offset"] = size
                self._save()
            return False, []
        if size < offset:
            offset = 0
        delta = size - offset
        wall = False
        sessions: list[str] = []
        if 0 < delta < MAX_READ_BYTES:
            try:
                with config.OPENCODE_LOG.open("rb") as fh:
                    fh.seek(offset)
                    chunk = fh.read(delta).decode("utf-8", errors="replace")
                chunk_lower = chunk.lower()
                if any(pattern in chunk_lower for pattern in config.WALL_PATTERNS):
                    try:
                        ours = set(probe.test_chats())
                    except Exception:
                        ours = set()
                    for line in chunk.splitlines():
                        low = line.lower()
                        if any(pattern in low for pattern in config.WALL_PATTERNS):
                            sid = session_id_in(line)
                            if sid and sid in ours:
                                continue
                            wall = True
                            if sid and sid not in sessions:
                                sessions.append(sid)
            except OSError:
                pass
        state["offset"] = size
        self._save()
        return wall, sessions

    def scan_log(self) -> tuple[bool, list[str]]:
        """Backward-compatible wrapper: read new log bytes into self.state."""
        return self._read_new_log_bytes(self.state)

    # --- wall bookkeeping ----------------------------------------------------------

    def _note_wall(self, state: dict, now: int) -> bool:
        backoff_until = int(state.get("backoff_until", 0) or 0)
        if backoff_until and now >= backoff_until:
            state["backoff_until"] = 0
            state["failed_hops"] = 0
            _log("rotation pause is over — trying again on the next limit")
        if now < int(state.get("backoff_until", 0) or 0):
            if now - int(state.get("backoff_logged", 0) or 0) >= 60:
                state["backoff_logged"] = now
                self._save()
                left = max(0, (int(state["backoff_until"]) - now) // 60)
                _log(f"limit seen again, but auto-rotation is paused for ~{left} more min "
                     f"(new IPs kept hitting the limit immediately)")
            return True

        hops_max = FAILED_HOPS_MAX
        state["hops_max"] = hops_max
        last_hop = int(state.get("last_ok_hop", 0) or 0)
        if last_hop and now - last_hop <= REWALL_SECONDS:
            if int(state.get("hop_counted", 0) or 0) != last_hop:
                state["hop_counted"] = last_hop
                state["failed_hops"] = int(state.get("failed_hops", 0) or 0) + 1
                self._uncount_unverified_ip(state)
                _log(f"limit came back {now - last_hop}s after the last IP change "
                     f"(failed attempt {state['failed_hops']} of {hops_max})")
        elif last_hop:
            state["failed_hops"] = 0

        if int(state.get("failed_hops", 0) or 0) >= hops_max:
            state["backoff_until"] = now + int(BACKOFF_SECONDS)
            state["backoff_logged"] = now
            state["pause_started"] = now
            _log(f"pausing auto-rotation for {int(BACKOFF_SECONDS) // 60} min: the last "
                 f"{hops_max} new addresses hit the limit again immediately. "
                 f"It will try one more address by itself after that; you can also press 'New IP'.")
            _log(used_up_line(now))
        self._save()
        return now < int(state.get("backoff_until", 0) or 0)

    # --- rotation ------------------------------------------------------------------

    def _rotate(self, state: dict) -> str:
        if self._uses_default_hop and not warp.find_warp_cli():
            _log("wall detected but warp-cli is not installed for WARP rotation")
            return ""
        if util.is_paused():
            _log("another rotation is already in progress — waiting")
            return ""
        try:
            old_v6 = self._egress(timeout=8.0) or ""
        except Exception:
            old_v6 = ""
        if not old_v6:
            try:
                old_v6 = warp.get_warp_local_v6() or ""
            except Exception:
                old_v6 = ""
        old_prefix = warp.normalize_prefix(old_v6)
        now = int(self._now())
        _log(f"wall detected — rotating WARP /64 (was: {old_v6 or '?'})")
        self._blacklist_add(state, old_v6)
        self._save()

        new_v6 = ""
        with util.warp_pause(ROTATE_PAUSE_SECONDS, "guard"):
            for attempt in range(1, MAX_HOP_TRIES + 1):
                try:
                    cand = self._hop()
                except Exception as exc:
                    _log(f"try {attempt}: hop error: {exc}")
                    cand = ""
                if not cand:
                    if warp.warp_path_leaking(max_age=60):
                        _log(f"try {attempt}: WARP is connected but traffic leaves with your own IP — "
                             f"not rotating further; OpenCode stays blocked until WARP is repaired")
                        break
                    _log(f"try {attempt}: tunnel repair failed")
                    continue
                if old_prefix and warp.normalize_prefix(cand) == old_prefix:
                    _log(f"try {attempt}: WARP returned the same address again ({cand}) — not a new IP")
                    continue
                if self._is_burnt(state, cand):
                    _log(f"try {attempt}: cloudflare returned a blacklisted /64 ({cand}) — again")
                    continue
                new_v6 = cand
                break
            if not new_v6 and not warp.warp_path_leaking(max_age=60):
                _log("everything blacklisted — recycling oldest block")
                try:
                    cand = self._hop()
                except Exception:
                    cand = ""
                if cand:
                    new_v6 = cand

        state["last_hop"] = now
        same_address = bool(old_prefix) and bool(new_v6) and warp.normalize_prefix(new_v6) == old_prefix
        if new_v6 and not same_address:
            state["current"] = new_v6
            state["hops"] = int(state.get("hops", 0) or 0) + 1
            self._count_new_ip(state)
            self._save()
            _log(f"rotated #{state['hops']}: {old_v6} -> {new_v6} ✓")
            util.bump_epoch()
            state["last_ok_hop"] = self._now()
            self._dispatch_auto_resume(state)
        elif same_address:
            state["last_ok_hop"] = self._now()
            state["hop_counted"] = state["last_ok_hop"]
            state["failed_hops"] = int(state.get("failed_hops", 0) or 0) + 1
            self._save()
            _log(f"rotation ended on the same address ({new_v6}) — chat left paused instead of looping")
        else:
            self._save()
            _log("rotation failed — keeper will keep the tunnel alive, retrying next wall")
        return new_v6

    def _end_pause(self, state: dict, now: int) -> bool:
        if not state.get("backoff_until") or now < int(state["backoff_until"]):
            return False
        state["backoff_until"] = 0
        state["failed_hops"] = 0
        state["backoff_logged"] = 0
        state["hop_counted"] = 0
        self._save()
        _log("rotation pause is over")
        if not state.get("pending"):
            return False
        _log(f"trying a fresh IP for {len(state['pending'])} chat(s) that are still waiting")
        self._rotate(state)
        return True

    def _rescue_stuck_at_start(self, state: dict, asked: bool = False) -> bool:
        """Fix a free limit that happened before the guard was running."""
        try:
            now = int(self._now())
            if asked:
                if now < int(state.get("backoff_until", 0) or 0):
                    state["backoff_until"] = 0
                    state["failed_hops"] = 0
                    state["backoff_logged"] = 0
                    state["hop_counted"] = 0
            elif now < int(state.get("backoff_until", 0) or 0):
                return False
            stuck = self._stuck_sessions()
            if not asked and stuck and now - int(state.get("last_hop", 0) or 0) < COOLDOWN_SECONDS:
                return False
            if not stuck:
                if asked:
                    _log("asked to help chats stopped at the free limit, but none are stopped now")
                return False
            if asked:
                _log(f"the user asked to help {len(stuck)} chat(s) stopped at the free limit — "
                     f"getting a new IP and sending them 'continue'")
            else:
                _log(f"{len(stuck)} chat(s) were already stuck on the free limit when the guard "
                     f"started — getting a new IP and sending them 'continue'")
            pending = state.setdefault("pending", {})
            for sid in stuck:
                pending.setdefault(sid, now)
            self._save()
            self._rotate(state)
            return True
        except Exception as exc:
            _log(f"start-up check failed: {exc}")
            return False

    # --- one pass ------------------------------------------------------------------

    def tick(self) -> bool:
        """Run one pass of the loop. Returns True when a rotation was attempted."""
        self._roll_day()
        now = int(self._now())
        attempted = False

        if config.KICK_FILE.is_file():
            try:
                config.KICK_FILE.unlink()
            except OSError:
                pass
            if int(self.state.get("backoff_until", 0) or 0) > now:
                _log("the user asked to try again now")
                self.state["backoff_until"] = now
        if config.RESCUE_FILE.is_file():
            try:
                config.RESCUE_FILE.unlink()
            except OSError:
                pass
            return self._rescue_stuck_at_start(self.state, asked=True)

        if self._end_pause(self.state, now):
            attempted = True

        wall, sessions = self._read_new_log_bytes(self.state)
        if self._check_wait_for_back(self.state, now, sessions):
            return attempted

        probe_wall = self._ip_known_spent(self.state)
        wall = wall or probe_wall
        if not wall:
            return attempted

        if self._note_wall(self.state, now):
            self.state.pop("probe_spent", None)
            self._save()
            return attempted

        pending = self.state.setdefault("pending", {})
        for sid in sessions:
            pending.setdefault(sid, now)
        self._save()

        last_hop = int(self.state.get("last_hop", 0) or 0)
        age = now - last_hop
        hunting = (
            int(self.state.get("failed_hops", 0) or 0) > 0
            and now - int(self.state.get("last_ok_hop", 0) or 0) <= REWALL_SECONDS
        )
        if age >= COOLDOWN_SECONDS or (hunting and age >= HUNT_GAP_SECONDS):
            if hunting and age < COOLDOWN_SECONDS:
                _log("that address was already used up — trying the next one right away")
            self.state.pop("probe_spent", None)
            self._rotate(self.state)
            attempted = True
        elif probe_wall:
            _log(f"that address was already used up — trying the next one in "
                 f"{max(1, int(HUNT_GAP_SECONDS) - age)}s")
        elif self._resumable(self.state):
            _log(f"{len(self._resumable(self.state))} more chat(s) hit the limit around the last IP change "
                 f"({age}s ago) — sending them 'continue'")
            self._dispatch_auto_resume(self.state)
        else:
            _log(f"wall seen but in cooldown ({age}s < {int(COOLDOWN_SECONDS)}s) — waiting")
        return attempted


def guard_loop(stop: threading.Event, port: int) -> None:
    guard = Guard(port)
    warp_bin = warp.find_warp_cli()
    _log(f"guard up (poll {int(POLL_SECONDS)}s, cooldown {int(COOLDOWN_SECONDS)}s, "
         f"warp={'found' if warp_bin else 'none'})")
    guard._rescue_stuck_at_start(guard.state)
    while not stop.wait(POLL_SECONDS):
        try:
            guard.tick()
        except Exception as exc:
            _log(f"error: {exc}")
