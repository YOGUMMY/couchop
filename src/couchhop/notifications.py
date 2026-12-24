"""Notification center: turns interesting CouchHop events into a readable feed.

The center keeps a bounded newest-first history for the UI, applies dedupe
cooldowns per rule, caps native desktop alerts to a small burst per window, and
forwards selected notifications to an optional notifier (the tray icon).
"""
from __future__ import annotations

import copy
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

SKIP_KINDS = frozenset({"settings", "sessions", "desktop"})

_SKIP_MESSAGES: dict[str, tuple[re.Pattern[str], ...]] = {
    "egress": (re.compile(r"^Hopping egress via "),),
    "warp": (
        re.compile(r"^Configuring WARP proxy mode"),
        re.compile(r"^WARP proxy mode needs MASQUE"),
        re.compile(r"^Connecting Cloudflare WARP"),
    ),
    "probe": (re.compile(r"^Testing free-tier quota with a fresh probe chat"),),
    "resume": (re.compile(r"^Trying old chat "),),
    "handoff": (re.compile(r"^Creating a fresh continuation chat "),),
    "app": (
        re.compile(r"^CouchHop \S+ starting"),
        re.compile(r"^CouchHop stopped\.?$"),
        re.compile(r"^Protection was on; resuming the guard\.$"),
    ),
    "fix": (
        re.compile(r"^Egress lane ready:"),
        re.compile(r"^OpenCode is already wired to CouchHop\."),
    ),
    "guard": (re.compile(r"^No model detected for a quota probe; trying the session directly\.$"),),
    "proxy": (re.compile(r"^Local proxy listening on "),),
}


@dataclass(frozen=True)
class Rule:
    kinds: tuple[str, ...]
    pattern: str | None
    category: str
    tone: str
    title: str
    native: bool
    dedupe: str
    cooldown: float
    levels: tuple[str, ...] | None = None
    regex: re.Pattern[str] | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.pattern is not None:
            object.__setattr__(self, "regex", re.compile(self.pattern))


RULES: tuple[Rule, ...] = (
    # ---- limits / infrastructure issues -----------------------------------
    Rule(("opencode",), r"^Free limit hit in ", "limit", "warn", "Free limit detected", True, "free-limit", 2.0),
    Rule(("opencode",), r"^Found blocked session ", "limit", "info", "Blocked chat found", False, "blocked-session-found", 5.0),
    Rule(("proxy",), r"^Proxy error: ", "system", "warn", "Proxy error", False, "proxy-error", 30.0),
    Rule(("proxy",), r"^Local proxy could not start", "system", "error", "Local proxy could not start", True, "proxy-start-failed", 30.0),
    Rule(("opencode",), r"^Could not back up service\.json", "system", "warn", "Backup failed", False, "backup-failed", 30.0),
    Rule(("api",), None, "system", "error", "Local API error", False, "api-error", 15.0, ("error",)),
    Rule(("app",), r"^Startup launch could not be updated", "system", "warn", "Startup setting not applied", False, "startup-sync", 30.0),
    # ---- OpenCode wiring / restore ----------------------------------------
    Rule(
        ("opencode", "fix"),
        r"^Restored OpenCode service\.json from .*restart failed",
        "protection",
        "warn",
        "Backup restored — restart OpenCode",
        True,
        "backup-restored",
        10.0,
        ("warn", "error"),
    ),
    Rule(
        ("opencode", "fix"),
        r"^(?:Restored OpenCode service\.json from .*\.|OpenCode service\.json restored\.)$",
        "protection",
        "ok",
        "Backup restored",
        True,
        "backup-restored",
        10.0,
        ("ok",),
    ),
    Rule(
        ("opencode", "fix"),
        r"^(?:OpenCode is back on its normal connection \(direct\)|OpenCode restored to direct)\.?.*restart failed",
        "protection",
        "warn",
        "OpenCode restored — restart OpenCode",
        True,
        "opencode-restored",
        10.0,
        ("warn", "error"),
    ),
    Rule(
        ("opencode", "fix"),
        r"^(?:OpenCode is back on its normal connection \(direct\)\.|OpenCode restored to direct\.)$",
        "protection",
        "ok",
        "OpenCode restored",
        True,
        "opencode-restored",
        10.0,
        ("ok",),
    ),
    Rule(
        ("opencode", "fix"),
        r"restart failed|^OpenCode wired, but service restart failed",
        "protection",
        "warn",
        "OpenCode wired — restart OpenCode",
        True,
        "opencode-wired",
        10.0,
        ("warn", "error"),
    ),
    Rule(
        ("opencode", "fix"),
        r"^(?!.*restart failed)(?:OpenCode is wired to CouchHop\b.*|OpenCode wired\.)$",
        "protection",
        "ok",
        "OpenCode wired",
        True,
        "opencode-wired",
        10.0,
        ("ok",),
    ),
    Rule(
        ("opencode",),
        r"^Restored OpenCode to its normal connection on exit\.",
        "protection",
        "ok",
        "OpenCode restored on exit",
        False,
        "opencode-exit-restore",
        10.0,
    ),
    Rule(
        ("opencode",),
        r"^Could not restore OpenCode on exit: ",
        "protection",
        "error",
        "OpenCode restore failed",
        False,
        "opencode-exit-restore-failed",
        30.0,
    ),
    Rule(
        ("opencode",),
        r"^Could not restore OpenCode on exit\.?$",
        "protection",
        "warn",
        "Could not restore OpenCode on exit",
        False,
        "opencode-exit-restore-failed",
        30.0,
    ),
    # ---- quota probe -------------------------------------------------------
    Rule(("probe",), r"^Fresh probe hit the free limit", "probe", "warn", "Fresh probe hit the free limit", True, "probe-spent", 3.0),
    Rule(("probe",), r"^Fresh probe answered", "probe", "ok", "Fresh probe answered", True, "probe-works", 3.0),
    Rule(
        ("probe", "guard"),
        r"^Quota probe (?:was )?inconclusive",
        "probe",
        "warn",
        "Quota probe inconclusive",
        False,
        "probe-inconclusive",
        30.0,
    ),
    # ---- resume / continuation --------------------------------------------
    Rule(("resume",), r"^Resumed ", "recovery", "ok", "Old chat resumed", True, "chat-resumed", 2.0),
    Rule(
        ("resume", "guard"),
        r"^(?:Old chat .+ still hit the free limit|Old chat .+ still reports a free limit|Old chat .+ hit the free limit again after a fresh egress)",
        "recovery",
        "warn",
        "Old chat still limited",
        False,
        "old-chat-limited",
        5.0,
    ),
    Rule(("resume",), r"^Resume of .+ failed: ", "recovery", "error", "Old-chat retry failed", True, "resume-failed", 3.0),
    Rule(("handoff",), r"^Continued ", "recovery", "ok", "Continued in a fresh chat", True, "handoff-ok", 2.0),
    Rule(
        ("handoff",),
        r"^Fresh chat for .+ also hit the free limit",
        "recovery",
        "error",
        "Fresh chat also hit the limit",
        True,
        "handoff-limited",
        3.0,
    ),
    Rule(("handoff",), r"^Fresh continuation of .+ failed: ", "recovery", "error", "Continuation failed", True, "handoff-failed", 3.0),
    # ---- egress ------------------------------------------------------------
    # Hop outcomes are announced by the popup layer's hop_begin/hop_finish
    # lifecycle card, so these history rules stay quiet to avoid a second popup.
    Rule(("egress",), r"^Egress IP: ", "egress", "ok", "Egress IP verified", False, "egress-ip-verified", 10.0),
    Rule(("egress",), r"^Egress hopped: ", "egress", "ok", "Egress hopped", False, "egress-hopped", 2.0),
    Rule(("egress",), r"^Hop failed: ", "egress", "error", "Hop failed", False, "egress-hop-failed", 30.0),
    Rule(
        ("egress",),
        r"^Egress rotated, but the new IP could not be verified",
        "egress",
        "warn",
        "New egress IP not verified",
        False,
        "egress-unverified",
        30.0,
    ),
    Rule(("egress",), r"^Hop returned the same IP", "egress", "warn", "Hop returned the same IP", False, "hop-same-ip", 20.0),
    Rule(
        ("egress",),
        r"^New egress IP .+ is already on the rate-limit burn list",
        "egress",
        "warn",
        "New IP is already spent",
        False,
        "hop-burned",
        20.0,
    ),
    Rule(
        ("egress",),
        r"^WARP says connected, but traffic is leaving outside WARP",
        "egress",
        "warn",
        "WARP leak detected",
        True,
        "warp-leak",
        30.0,
    ),
    Rule(("egress",), r"^Egress lane set to ", "egress", "ok", "Egress lane changed", False, "egress-lane", 10.0),
    Rule(
        ("egress", "guard"),
        r"^(?:Could not check egress IP: |Could not verify egress IP: )",
        "egress",
        "warn",
        "Egress IP check failed",
        False,
        "ip-check-failed",
        30.0,
    ),
    Rule(("warp",), r"^Could not enable WARP proxy mode", "egress", "warn", "WARP proxy setup failed", False, "warp-setup-failed", 30.0),
    Rule(("warp",), r"^WARP is ready: ", "egress", "ok", "WARP is ready", False, "warp-ready", 10.0),
    Rule(("warp",), r"^WARP repair failed: ", "egress", "error", "WARP repair failed", True, "warp-repair-failed", 30.0),
    Rule(("guard",), r"^WARP is not ready: ", "egress", "warn", "WARP is not ready", True, "warp-not-ready", 30.0),
    Rule(
        ("guard", "fix"),
        r"^Egress lane is not ready: ",
        "egress",
        "warn",
        "Egress lane is not ready",
        True,
        "lane-not-ready",
        30.0,
    ),
    Rule(
        ("guard",),
        r"^Current egress is rate-limited until ",
        "egress",
        "warn",
        "Current egress is rate-limited",
        True,
        "egress-rate-limited",
        60.0,
    ),
    Rule(("app",), r"^Startup IP check failed: ", "egress", "warn", "Startup IP check failed", False, "startup-ip-failed", 30.0),
    # ---- protection / guard / watcher / launch ----------------------------
    Rule(
        ("protection", "fix"),
        r"^(?:Protection is on\. OpenCode is routed through CouchHop\.|Protection is on\.)$",
        "protection",
        "ok",
        "Protection is on",
        True,
        "protection-on",
        10.0,
    ),
    Rule(("protection",), r"^Protection paused\.", "protection", "info", "Protection paused", False, "protection-off", 5.0),
    Rule(("guard",), r"^Guard error: ", "system", "error", "Guard error", True, "guard-error", 30.0),
    Rule(("guard",), r"^Several egress IPs in a row are spent", "recovery", "warn", "Hop cooldown", True, "spent-cooldown", 30.0),
    Rule(("app",), r"^OpenCode is not wired to CouchHop yet\.", "protection", "warn", "OpenCode not wired", False, "not-wired", 30.0),
    Rule(("watcher",), r"^Watcher initialization failed: ", "system", "error", "Watcher initialization failed", True, "watcher-init", 60.0),
    Rule(("watcher",), r"^Watcher error: ", "system", "warn", "Watcher error", False, "watcher-error", 30.0),
    Rule(("watcher",), r"^Initial database scan failed: ", "system", "warn", "Database scan failed", False, "watcher-scan", 30.0),
    Rule(("launch",), r"^OpenCode (?:Desktop|CLI) is opening", "system", "ok", "OpenCode is opening", False, "opencode-opening", 5.0),
    Rule(("launch",), r"^OpenCode (?:Desktop|CLI) was not found\.", "system", "warn", "OpenCode not found", False, "opencode-not-found", 30.0),
    Rule(
        ("launch",),
        r"^Could not launch OpenCode (?:Desktop|CLI): ",
        "system",
        "error",
        "OpenCode launch failed",
        False,
        "opencode-launch-failed",
        30.0,
    ),
    # ---- catch-alls for wiring / fix operations ---------------------------
    Rule(("opencode",), None, "protection", "auto", "OpenCode wiring issue", True, "opencode-issue", 10.0, ("warn", "error")),
    Rule(("fix",), None, "protection", "auto", "Fix failed", True, "fix-failed", 10.0, ("warn", "error")),
)


def _is_skipped(kind: str, message: str) -> bool:
    for regex in _SKIP_MESSAGES.get(kind, ()):
        if regex.search(message):
            return True
    return False


def match_rule(level: str, kind: str, message: str) -> Rule | None:
    """Return the rule matching an event, or the generic warn/error fallback."""
    level = str(level or "info").lower()
    kind = str(kind or "app")
    message = str(message or "")
    if level == "debug" or kind in SKIP_KINDS:
        return None
    if _is_skipped(kind, message):
        return None
    for rule in RULES:
        if kind not in rule.kinds:
            continue
        if rule.levels is not None and level not in rule.levels:
            continue
        if rule.regex is not None and not rule.regex.search(message):
            continue
        return rule
    if level in ("warn", "error"):
        return Rule(
            (kind,),
            None,
            "system",
            "auto",
            f"{kind.capitalize()} issue",
            False,
            f"issue-{kind}",
            15.0,
        )
    return None


def resolve_tone(rule_tone: str, level: str) -> str:
    if rule_tone == "auto":
        return level if level in ("ok", "warn", "error") else "info"
    if rule_tone in ("info", "ok", "warn", "error"):
        return rule_tone
    return "info"


def _normalize_ids(ids: Any) -> set[str]:
    if ids is None:
        return set()
    if isinstance(ids, bool):
        return set()
    if isinstance(ids, (int, str)):
        raw = str(ids).strip()
        return {raw} if raw else set()
    try:
        values = list(ids)
    except TypeError:
        return set()
    out: set[str] = set()
    for value in values:
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, str)):
            raw = str(value).strip()
            if raw:
                out.add(raw)
    return out


class NotificationCenter:
    """Subscribes to the event bus, keeps history, and dispatches native alerts."""

    MAX_ITEMS = 80
    BURST_LIMIT = 4
    BURST_WINDOW = 10.0

    def __init__(
        self,
        events: Any,
        settings: Any,
        clock: Callable[[], float] = time.time,
        notifier: Callable[[str, str, str], Any] | None = None,
    ) -> None:
        self._events = events
        self._settings = settings
        self._clock = clock
        self._notifier = notifier if callable(notifier) else None
        self._lock = threading.RLock()
        self._items: deque[dict[str, Any]] = deque(maxlen=self.MAX_ITEMS)
        self._next_id = 1
        self._last_emit: dict[str, float] = {}
        self._native_attempts: deque[float] = deque()
        self._closed = False
        self._unsubscribe: Callable[[], Any] | None = None
        if events is not None:
            try:
                self._unsubscribe = events.subscribe(self._on_event)
            except Exception:
                self._unsubscribe = None

    # ------------------------------------------------------------------ wiring
    def set_notifier(self, fn: Callable[[str, str, str], Any] | None) -> None:
        with self._lock:
            self._notifier = fn if callable(fn) else None

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            unsubscribe = self._unsubscribe
            self._unsubscribe = None
        if callable(unsubscribe):
            try:
                unsubscribe()
            except Exception:
                pass

    def _enabled(self) -> bool:
        try:
            return bool(self._settings.get("notifications_enabled", True))
        except Exception:
            return True

    # ------------------------------------------------------------------ events
    def _on_event(self, event: dict[str, Any]) -> None:
        if self._closed or not isinstance(event, dict):
            return
        level = str(event.get("level") or "info").lower()
        kind = str(event.get("kind") or "app")
        message = str(event.get("message") or "")
        rule = match_rule(level, kind, message)
        if rule is None:
            return
        if not self._enabled():
            return

        now = float(self._clock())
        with self._lock:
            if self._closed or not self._enabled():
                return
            last = self._last_emit.get(rule.dedupe)
            if last is not None and (now - last) < rule.cooldown:
                return
            self._last_emit[rule.dedupe] = now

            while self._native_attempts and (now - self._native_attempts[0]) >= self.BURST_WINDOW:
                self._native_attempts.popleft()
            notifier = None
            if rule.native and self._notifier is not None and len(self._native_attempts) < self.BURST_LIMIT:
                self._native_attempts.append(now)
                notifier = self._notifier

            tone = resolve_tone(rule.tone, level)
            item: dict[str, Any] = {
                "id": self._next_id,
                "ts": now,
                "category": rule.category,
                "tone": tone,
                "title": rule.title,
                "message": message,
                "read": False,
                "native": False,
                "event_id": event.get("id"),
                "kind": kind,
                "level": level,
            }
            self._next_id += 1
            self._items.appendleft(item)
            item_id = item["id"]

        if notifier is not None:
            delivered = False
            try:
                delivered = bool(notifier(rule.title, message, tone))
            except Exception:
                delivered = False
            if delivered:
                with self._lock:
                    for existing in self._items:
                        if existing.get("id") == item_id:
                            existing["native"] = True
                            break

    # ------------------------------------------------------------------ queries
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            items = [copy.deepcopy(item) for item in self._items]
            enabled = self._enabled()
            native = self._notifier is not None
        unread = sum(1 for item in items if not item.get("read"))
        return {
            "items": items,
            "unread": unread,
            "total": len(items),
            "enabled": enabled,
            "native": native,
        }

    def mark_read(self, mark_all: bool = False, ids: Any = None) -> int:
        wanted = _normalize_ids(ids)
        with self._lock:
            changed = 0
            for item in self._items:
                if item.get("read"):
                    continue
                if mark_all or str(item.get("id")) in wanted:
                    item["read"] = True
                    changed += 1
            return changed

    def clear(self) -> int:
        with self._lock:
            removed = len(self._items)
            self._items.clear()
            return removed
