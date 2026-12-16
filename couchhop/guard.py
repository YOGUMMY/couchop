"""Watch OpenCode's log for the free limit: hop WARP to a fresh /64 and send 'continue'."""

from __future__ import annotations

import re
import threading
import time
from typing import Callable

from . import config, resume, util, warp

POLL_SECONDS = 3.0
COOLDOWN_SECONDS = 75.0     # normal wait between hops
REWALL_SECONDS = 180.0      # a limit this soon after a hop means the new address was already used up
HUNT_GAP_SECONDS = 12.0     # then try the next address quickly instead of waiting the full cooldown
STRAGGLER_SECONDS = 20.0    # other tabs hitting the same old wall right after a hop just get 'continue'
MAX_HOPS = 8
PENDING_MAX_AGE = 30 * 60.0
MAX_PENDING = 12
BURNT_KEEP = 120
MAX_READ_BYTES = 8_000_000
SESSION_RE = re.compile(r"sessionID=(ses_[A-Za-z0-9]+)")
NO_SESSION = "*"            # wall seen without a chat id: resume the latest chat after the hop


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


class Guard:
    def __init__(
        self,
        port: int,
        *,
        hop: Callable[[str], str] | None = None,
        egress: Callable[..., str] | None = None,
        resume_fn: Callable[[list[str], int], int] | None = None,
        now: Callable[[], float] | None = None,
    ) -> None:
        self.port = port
        self._hop = hop or warp.hop
        self._egress = egress or warp.egress_ip
        self._resume = resume_fn or resume.resume_sessions
        self._now = now or time.time
        self.state = self._load()

    # --- state ---------------------------------------------------------------------

    def _default_state(self) -> dict:
        try:
            offset = config.OPENCODE_LOG.stat().st_size  # only react to limits hit from now on
        except OSError:
            offset = 0
        return {
            "offset": offset,
            "pending": {},
            "resumed": {},
            "last_hop": 0.0,
            "last_ok_hop": 0.0,
            "hops": 0,
            "day": util.today_key(),
            "day_hops": 0,
            "current": "",
            "burnt": [],
        }

    def _load(self) -> dict:
        raw = util.read_json(config.GUARD_STATE_FILE, None)
        state = self._default_state()
        if isinstance(raw, dict):
            state.update(raw)
        return state

    def _save(self) -> None:
        util.write_json(config.GUARD_STATE_FILE, self.state)

    def _roll_day(self) -> None:
        today = util.today_key()
        if self.state.get("day") != today:
            self.state["day"] = today
            self.state["day_hops"] = 0
            self.state["burnt"] = []

    # --- log following -------------------------------------------------------------

    def scan_log(self) -> tuple[bool, list[str]]:
        """Read complete new lines from OpenCode's log and report (wall, session ids)."""
        if not config.OPENCODE_LOG.is_file():
            return False, []
        try:
            size = config.OPENCODE_LOG.stat().st_size
        except OSError:
            return False, []
        offset = int(self.state.get("offset", 0) or 0)
        if size < offset or size - offset > MAX_READ_BYTES:
            offset = max(0, size - MAX_READ_BYTES)
        if size <= offset:
            return False, []
        try:
            with config.OPENCODE_LOG.open("rb") as fh:
                fh.seek(offset)
                data = fh.read(size - offset)
        except OSError:
            return False, []
        cut = data.rfind(b"\n")
        if cut < 0:
            return False, []  # only a partial line so far: wait for the writer to finish it
        complete = data[: cut + 1]
        self.state["offset"] = offset + len(complete)
        wall, sessions = scan_text(complete.decode("utf-8", errors="replace"))
        self._save()
        return wall, sessions

    # --- pending walls -------------------------------------------------------------

    def _remember_wall(self, sessions: list[str]) -> None:
        now = self._now()
        pending = self.state.setdefault("pending", {})
        if sessions:
            for sid in sessions[:MAX_PENDING]:
                pending.setdefault(sid, now)
        else:
            pending.setdefault(NO_SESSION, now)

    def _prune(self) -> None:
        cutoff = self._now() - PENDING_MAX_AGE
        for key in ("pending", "resumed"):
            bucket = self.state.get(key) or {}
            self.state[key] = {k: v for k, v in bucket.items() if float(v or 0) >= cutoff}

    # --- rotation ------------------------------------------------------------------

    def _rotate(self) -> str:
        """Try up to MAX_HOPS fresh WARP addresses; returns the new IP or ''."""
        old_ip = ""
        try:
            old_ip = self._egress(timeout=8.0) or ""
        except Exception:
            pass
        old_prefix = warp.normalize_prefix(old_ip)
        burnt = set(self.state.get("burnt") or [])
        if old_prefix:
            burnt.add(old_prefix)
        _log(f"rotating WARP (current address {old_ip or 'unknown'})")
        new_ip = ""
        with util.warp_pause(420.0, "guard"):
            for attempt in range(1, MAX_HOPS + 1):
                try:
                    candidate = self._hop(old_prefix)
                except Exception as exc:
                    _log(f"hop {attempt}/{MAX_HOPS} failed: {exc}")
                    candidate = ""
                if not candidate:
                    _log(f"hop {attempt}/{MAX_HOPS}: WARP did not come back with an address")
                    continue
                prefix = warp.normalize_prefix(candidate)
                if old_prefix and prefix == old_prefix:
                    _log(f"hop {attempt}/{MAX_HOPS}: same /64 again ({candidate}) — trying again")
                    continue
                if prefix in burnt:
                    _log(f"hop {attempt}/{MAX_HOPS}: {prefix} was already used up today — trying again")
                    continue
                new_ip = candidate
                break
        self.state["burnt"] = list(burnt)[-BURNT_KEEP:]
        return new_ip

    def _after_hop(self, new_ip: str) -> None:
        now = self._now()
        self.state["current"] = new_ip
        self.state["hops"] = int(self.state.get("hops", 0) or 0) + 1
        self.state["day_hops"] = int(self.state.get("day_hops", 0) or 0) + 1
        self.state["last_hop"] = now
        self.state["last_ok_hop"] = now
        pending = self.state.get("pending") or {}
        sids = [sid for sid in pending if sid != NO_SESSION]
        if not sids:
            latest = resume.latest_session()
            if latest:
                sids = [latest]
        self._save()
        util.bump_epoch()
        _log(
            f"new address {new_ip} (/64 {warp.normalize_prefix(new_ip)}) — "
            f"hop #{self.state['hops']} ({self.state['day_hops']} today)"
        )
        if sids:
            time.sleep(1.5)  # the proxy closes OpenCode's old tunnels on the epoch bump by now
            try:
                self._resume(sids, self.port)
            except Exception as exc:
                _log(f"resume failed: {exc}")
        else:
            _log("no waiting chat to continue")
        for sid in list(pending):
            self.state.setdefault("resumed", {})[sid] = now
            pending.pop(sid, None)
        self._save()

    def _after_failed_hop(self) -> None:
        self.state["last_hop"] = self._now()
        self.state["last_ok_hop"] = 0.0
        self._save()

    # --- one pass ------------------------------------------------------------------

    def tick(self) -> bool:
        """Run one pass of the loop. Returns True when a rotation was attempted."""
        self._roll_day()
        wall, sessions = self.scan_log()
        if wall:
            self._remember_wall(sessions)
            if sessions:
                _log(f"limit line seen for {len(set(sessions))} chat(s)")
            else:
                _log("limit line seen (no chat id)")
        self._prune()
        pending = self.state.get("pending") or {}
        self._save()
        if not pending:
            return False

        now = self._now()
        last_ok = float(self.state.get("last_ok_hop") or 0)
        if wall and last_ok and 0 <= now - last_ok <= STRAGGLER_SECONDS:
            resumed = self.state.setdefault("resumed", {})
            already = [sid for sid in sessions if float(resumed.get(sid, 0) or 0) >= last_ok - 1.0]
            stragglers = [sid for sid in sessions if sid not in already]
            if stragglers and not already and NO_SESSION not in pending:
                # Other tabs that hit the same wall on the old address: they only need 'continue'.
                _log(f"{len(stragglers)} more chat(s) hit the old wall — sending 'continue' on the new address")
                try:
                    self._resume(stragglers, self.port)
                except Exception as exc:
                    _log(f"resume failed: {exc}")
                for sid in stragglers:
                    resumed[sid] = now
                    pending.pop(sid, None)
                self._save()
                return False

        age = now - float(self.state.get("last_hop") or 0)
        recent_ok = last_ok > 0 and now - last_ok <= REWALL_SECONDS
        wait = HUNT_GAP_SECONDS if recent_ok else COOLDOWN_SECONDS
        if age < wait:
            if wall:
                _log(f"cooldown: wall seen {int(age)}s after the last hop — waiting {int(wait - age) + 1}s")
            return False

        if util.is_paused():
            _log("another rotation is already in progress — waiting")
            return False
        _log(f"rotating for {len(pending)} waiting chat(s)")
        new_ip = self._rotate()
        if new_ip:
            self._after_hop(new_ip)
        else:
            self._after_failed_hop()
            _log(f"rotation failed — next try in {int(COOLDOWN_SECONDS)}s")
        return True


def guard_loop(stop: threading.Event, port: int) -> None:
    guard = Guard(port)
    _log(f"watching {config.OPENCODE_LOG}")
    while not stop.wait(POLL_SECONDS):
        try:
            guard.tick()
        except Exception as exc:
            _log(f"error: {exc}")
