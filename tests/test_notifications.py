"""Tests for the notification rules, history, dedupe, native dispatch, and app wiring."""
from __future__ import annotations

import unittest

from couchhop.notifications import (
    NotificationCenter,
    match_rule,
    resolve_tone,
)
from tests.support import TempEnvTestCase


class FakeEvents:
    def __init__(self) -> None:
        self.subs: list = []
        self.next_id = 1

    def subscribe(self, callback):
        self.subs.append(callback)

        def _unsub() -> None:
            try:
                self.subs.remove(callback)
            except ValueError:
                pass

        return _unsub

    def emit(self, level: str, kind: str, message: str) -> dict:
        event = {"id": self.next_id, "ts": 0.0, "level": level, "kind": kind, "message": message}
        self.next_id += 1
        for callback in list(self.subs):
            callback(dict(event))
        return event


class FakeSettings(dict):
    def get(self, key, default=None):  # type: ignore[override]
        return super().get(key, default)


class FakeClock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_center(*, enabled: bool = True, notifier=None, clock: FakeClock | None = None):
    events = FakeEvents()
    settings = FakeSettings(notifications_enabled=enabled)
    clock = clock or FakeClock()
    center = NotificationCenter(events, settings, clock=clock, notifier=notifier)
    return center, events, settings, clock


class RuleMatchingTests(unittest.TestCase):
    def test_free_limit_and_egress_rules(self) -> None:
        rule = match_rule("warn", "opencode", "Free limit hit in “Chat A” (back around 12:00).")
        self.assertIsNotNone(rule)
        self.assertEqual((rule.category, rule.tone, rule.title), ("limit", "warn", "Free limit detected"))
        self.assertTrue(rule.native)
        self.assertEqual(rule.dedupe, "free-limit")

        rule = match_rule("ok", "egress", "Egress hopped: 198.51.100.1 → 203.0.113.9")
        self.assertEqual((rule.category, rule.tone, rule.title), ("egress", "ok", "Egress hopped"))
        # Hop outcomes are announced by the popup lifecycle, not a second notice.
        self.assertFalse(rule.native)

        rule = match_rule("warn", "egress", "Hop failed: no response")
        self.assertEqual((rule.title, rule.tone), ("Hop failed", "error"))
        rule = match_rule("warn", "egress", "Hop returned the same IP (203.0.113.9).")
        self.assertEqual(rule.title, "Hop returned the same IP")
        rule = match_rule("warn", "egress", "New egress IP 203.0.113.9 is already on the rate-limit burn list.")
        self.assertEqual(rule.title, "New IP is already spent")
        rule = match_rule("ok", "egress", "Egress IP: 203.0.113.9 (WARP on)")
        self.assertEqual((rule.title, rule.native), ("Egress IP verified", False))

    def test_probe_resume_and_handoff_rules(self) -> None:
        cases = [
            ("warn", "probe", "Fresh probe hit the free limit (back around 12:00).", "probe", "Fresh probe hit the free limit", "warn"),
            ("ok", "probe", "Fresh probe answered — this egress has free quota.", "probe", "Fresh probe answered", "ok"),
            ("warn", "probe", "Quota probe inconclusive: timeout", "probe", "Quota probe inconclusive", "warn"),
            ("warn", "guard", "Quota probe was inconclusive (no answer); trying the session directly.", "probe", "Quota probe inconclusive", "warn"),
            ("ok", "resume", "Resumed “Chat A”.", "recovery", "Old chat resumed", "ok"),
            ("warn", "resume", "Old chat “Chat A” still hit the free limit.", "recovery", "Old chat still limited", "warn"),
            ("warn", "resume", "Old chat “Chat A” still reports a free limit", "recovery", "Old chat still limited", "warn"),
            ("warn", "guard", "Old chat “Chat A” hit the free limit again after a fresh egress; creating a fresh continuation chat.", "recovery", "Old chat still limited", "warn"),
            ("warn", "resume", "Resume of “Chat A” failed: timeout", "recovery", "Old-chat retry failed", "error"),
            ("ok", "handoff", "Continued “Chat A” in fresh chat “Chat A · continued” (ses_new).", "recovery", "Continued in a fresh chat", "ok"),
            ("warn", "handoff", "Fresh chat for “Chat A” also hit the free limit.", "recovery", "Fresh chat also hit the limit", "error"),
            ("warn", "handoff", "Fresh continuation of “Chat A” failed: boom", "recovery", "Continuation failed", "error"),
        ]
        for level, kind, message, category, title, tone in cases:
            with self.subTest(message=message):
                rule = match_rule(level, kind, message)
                self.assertIsNotNone(rule)
                self.assertEqual(rule.category, category)
                self.assertEqual(rule.title, title)
                self.assertEqual(resolve_tone(rule.tone, level), tone)

    def test_protection_and_system_rules(self) -> None:
        self.assertEqual(match_rule("ok", "protection", "Protection is on. OpenCode is routed through CouchHop.").title, "Protection is on")
        self.assertEqual(match_rule("info", "protection", "Protection paused.").title, "Protection paused")
        self.assertEqual(match_rule("error", "guard", "Guard error: boom").title, "Guard error")
        self.assertEqual(match_rule("warn", "guard", "Several egress IPs in a row are spent; pausing hops for 60s.").title, "Hop cooldown")
        self.assertEqual(match_rule("warn", "app", "OpenCode is not wired to CouchHop yet. Press Fix everything.").title, "OpenCode not wired")
        self.assertEqual(match_rule("warn", "app", "Startup launch could not be updated. Nope").title, "Startup setting not applied")
        self.assertEqual(match_rule("warn", "watcher", "Watcher error: boom").title, "Watcher error")
        self.assertEqual(match_rule("error", "api", "/api/x: ValueError: bad").title, "Local API error")
        self.assertEqual(match_rule("warn", "proxy", "Proxy error: reset").title, "Proxy error")
        self.assertEqual(match_rule("error", "proxy", "Local proxy could not start on 127.0.0.1:1: busy").title, "Local proxy could not start")

    def test_wiring_and_backup_rules(self) -> None:
        wired = match_rule("ok", "opencode", "OpenCode is wired to CouchHop.")
        self.assertEqual((wired.title, wired.tone, wired.native), ("OpenCode wired", "ok", True))
        wired_url = match_rule("ok", "opencode", "OpenCode is wired to CouchHop (http://127.0.0.1:42828).")
        self.assertEqual((wired_url.title, wired_url.tone), ("OpenCode wired", "ok"))
        wired_warn_url = match_rule(
            "warn",
            "opencode",
            "OpenCode is wired to CouchHop (http://127.0.0.1:42828). Saved, but the service restart failed (boom); restart OpenCode manually.",
        )
        self.assertEqual((wired_warn_url.title, wired_warn_url.tone), ("OpenCode wired — restart OpenCode", "warn"))
        wired_warn = match_rule("warn", "opencode", "OpenCode wired, but service restart failed.")
        self.assertEqual((wired_warn.title, wired_warn.tone), ("OpenCode wired — restart OpenCode", "warn"))
        restored = match_rule("ok", "opencode", "OpenCode restored to direct.")
        self.assertEqual((restored.title, restored.tone), ("OpenCode restored", "ok"))
        restored_warn = match_rule("warn", "opencode", "OpenCode restored to direct. Restart OpenCode to apply it; restart failed.")
        self.assertEqual((restored_warn.title, restored_warn.tone), ("OpenCode restored — restart OpenCode", "warn"))
        backup = match_rule("ok", "opencode", "OpenCode service.json restored.")
        self.assertEqual((backup.title, backup.tone), ("Backup restored", "ok"))
        exit_restore = match_rule("ok", "opencode", "Restored OpenCode to its normal connection on exit.")
        self.assertEqual((exit_restore.title, exit_restore.tone, exit_restore.native), ("OpenCode restored on exit", "ok", False))
        failed_exit = match_rule("warn", "opencode", "Could not restore OpenCode on exit: locked")
        self.assertEqual((failed_exit.title, failed_exit.tone), ("OpenCode restore failed", "error"))
        # Catch-all rules for other warn/error messages.
        self.assertEqual(match_rule("warn", "opencode", "Something odd happened").title, "OpenCode wiring issue")
        self.assertEqual(match_rule("error", "fix", "Something odd happened").title, "Fix failed")

    def test_skipped_kinds_and_noisy_messages(self) -> None:
        for kind in ("settings", "sessions", "desktop"):
            self.assertIsNone(match_rule("error", kind, "Anything"))
        skipped = [
            ("egress", "Hopping egress via WARP…"),
            ("warp", "Configuring WARP proxy mode on 127.0.0.1:40000…"),
            ("warp", "WARP proxy mode needs MASQUE; switching tunnel protocol…"),
            ("warp", "Connecting Cloudflare WARP…"),
            ("probe", "Testing free-tier quota with a fresh probe chat (model)…"),
            ("resume", "Trying old chat “Chat A”…"),
            ("handoff", "Creating a fresh continuation chat for “Chat A”…"),
            ("app", "CouchHop 2.3.2 starting…"),
            ("app", "CouchHop stopped."),
            ("app", "Protection was on; resuming the guard."),
            ("fix", "Egress lane ready: WARP."),
            ("fix", "OpenCode is already wired to CouchHop."),
            ("guard", "No model detected for a quota probe; trying the session directly."),
            ("proxy", "Local proxy listening on 127.0.0.1:42828"),
        ]
        for kind, message in skipped:
            with self.subTest(message=message):
                self.assertIsNone(match_rule("info", kind, message))
        # Ordinary info messages are not noise but simply uninteresting.
        self.assertIsNone(match_rule("info", "opencode", "Something quiet"))
        self.assertIsNone(match_rule("debug", "opencode", "Free limit hit in “Chat A”"))
        self.assertIsNone(match_rule("ok", "sessions", "Dismissed “Chat A”."))

    def test_fallback_rule_for_unmatched_warn_and_error(self) -> None:
        rule = match_rule("WARN", "custom", "Something odd")
        self.assertIsNotNone(rule)
        self.assertEqual(rule.title, "Custom issue")
        self.assertEqual(rule.category, "system")
        self.assertEqual(rule.tone, "auto")
        self.assertFalse(rule.native)
        self.assertEqual(rule.dedupe, "issue-custom")
        self.assertEqual(resolve_tone(rule.tone, "warn"), "warn")
        error_rule = match_rule("error", "custom", "Something worse")
        self.assertEqual(resolve_tone(error_rule.tone, "error"), "error")

    def test_resolve_tone_variants(self) -> None:
        self.assertEqual(resolve_tone("ok", "warn"), "ok")
        self.assertEqual(resolve_tone("warn", "ok"), "warn")
        self.assertEqual(resolve_tone("error", "info"), "error")
        self.assertEqual(resolve_tone("info", "error"), "info")
        self.assertEqual(resolve_tone("auto", "ok"), "ok")
        self.assertEqual(resolve_tone("auto", "info"), "info")
        self.assertEqual(resolve_tone("auto", "unknown"), "info")
        self.assertEqual(resolve_tone("bogus", "warn"), "info")


class NotificationCenterTests(unittest.TestCase):
    def test_captures_matching_events_newest_first(self) -> None:
        center, events, _settings, clock = make_center()
        events.emit("warn", "opencode", "Free limit hit in “Chat A” (back around 12:00).")
        clock.advance(1.0)
        events.emit("ok", "probe", "Fresh probe answered — this egress has free quota.")
        snap = center.snapshot()
        self.assertEqual(snap["total"], 2)
        self.assertEqual(snap["unread"], 2)
        self.assertTrue(snap["enabled"])
        self.assertFalse(snap["native"])
        self.assertEqual([i["id"] for i in snap["items"]], [2, 1])
        newest, oldest = snap["items"]
        self.assertEqual((newest["category"], newest["tone"], newest["title"]), ("probe", "ok", "Fresh probe answered"))
        self.assertEqual(newest["ts"], 101.0)
        self.assertEqual((newest["kind"], newest["level"], newest["event_id"]), ("probe", "ok", 2))
        self.assertFalse(newest["read"])
        self.assertFalse(newest["native"])
        self.assertEqual((oldest["category"], oldest["tone"], oldest["title"]), ("limit", "warn", "Free limit detected"))
        self.assertEqual(oldest["event_id"], 1)

    def test_uninteresting_events_are_ignored(self) -> None:
        center, events, _settings, _clock = make_center()
        events.emit("info", "app", "CouchHop 2.3.2 starting…")
        events.emit("info", "settings", "Settings updated.")
        events.emit("debug", "opencode", "Free limit hit in “Chat A”")
        self.assertEqual(center.snapshot()["total"], 0)
        # Malformed events must not raise.
        center._on_event(None)  # type: ignore[arg-type]
        center._on_event("not a dict")  # type: ignore[arg-type]
        center._on_event({})
        self.assertEqual(center.snapshot()["total"], 0)

    def test_dedupe_cooldown_per_rule(self) -> None:
        center, events, _settings, clock = make_center()
        free_limit = "Free limit hit in “Chat A” (back around 12:00)."
        events.emit("warn", "opencode", free_limit)
        clock.advance(1.0)
        events.emit("warn", "opencode", free_limit)
        # A different rule still gets through during the first rule's cooldown.
        events.emit("info", "opencode", "Found blocked session “Chat B” from recent OpenCode history.")
        self.assertEqual(center.snapshot()["total"], 2)

        clock.advance(1.1)  # 2.1s after the first free-limit item
        events.emit("warn", "opencode", free_limit)
        snap = center.snapshot()
        self.assertEqual(snap["total"], 3)
        self.assertEqual(snap["items"][0]["id"], 3)
        self.assertEqual(snap["items"][0]["category"], "limit")

    def test_disabled_center_ignores_events_until_reenabled(self) -> None:
        calls: list[tuple[str, str, str]] = []
        center, events, settings, _clock = make_center(enabled=False, notifier=lambda *a: calls.append(a) or True)
        events.emit("warn", "opencode", "Free limit hit in “Chat A” (back around 12:00).")
        snap = center.snapshot()
        self.assertEqual((snap["total"], snap["enabled"]), (0, False))
        self.assertEqual(calls, [])

        settings["notifications_enabled"] = True
        events.emit("warn", "opencode", "Free limit hit in “Chat A” (back around 12:00).")
        self.assertEqual(center.snapshot()["total"], 1)
        self.assertEqual(len(calls), 1)

        settings["notifications_enabled"] = False
        snap = center.snapshot()
        self.assertEqual((snap["total"], snap["enabled"]), (1, False))
        events.emit("ok", "probe", "Fresh probe answered — this egress has free quota.")
        self.assertEqual(center.snapshot()["total"], 1)

    def test_native_dispatch_and_burst_cap(self) -> None:
        calls: list[tuple[str, str, str]] = []

        def notifier(title: str, message: str, tone: str) -> bool:
            calls.append((title, message, tone))
            return True

        center, events, _settings, clock = make_center(notifier=notifier)
        events.emit("warn", "opencode", "Free limit hit in “Chat A” (back around 12:00).")
        events.emit("ok", "egress", "Egress hopped: 198.51.100.1 → 203.0.113.9")
        events.emit("ok", "resume", "Resumed “Chat B”.")
        events.emit("ok", "handoff", "Continued “Chat C” in fresh chat “Chat C · continued” (ses_new).")
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0], ("Free limit detected", "Free limit hit in “Chat A” (back around 12:00).", "warn"))
        self.assertEqual(calls[1][0], "Old chat resumed")
        self.assertEqual(calls[2][0], "Continued in a fresh chat")

        snap = center.snapshot()
        self.assertTrue(snap["native"])
        self.assertEqual(snap["total"], 4)
        by_title = {i["title"]: i for i in snap["items"]}
        self.assertTrue(by_title["Free limit detected"]["native"])
        self.assertFalse(by_title["Egress hopped"]["native"])

        # Native notices are capped at four per 10s burst window; the fifth
        # event inside the window is kept in history but does not pop up.
        events.emit("ok", "probe", "Fresh probe answered — this egress has free quota.")
        self.assertEqual(len(calls), 4)
        events.emit("ok", "protection", "Protection is on. OpenCode is routed through CouchHop.")
        self.assertEqual(len(calls), 4)
        snap = center.snapshot()
        self.assertEqual(snap["total"], 6)
        by_title = {i["title"]: i for i in snap["items"]}
        self.assertTrue(by_title["Fresh probe answered"]["native"])
        self.assertFalse(by_title["Protection is on"]["native"])

        # Non-native rules never call the notifier.
        events.emit("info", "opencode", "Found blocked session “Chat D” from recent OpenCode history.")
        events.emit("ok", "egress", "Egress IP: 203.0.113.9 (WARP on)")
        self.assertEqual(len(calls), 4)

        # Once the burst window clears, the next eligible event gets through.
        clock.advance(11.0)
        events.emit("ok", "probe", "Fresh probe answered — this egress has free quota.")
        self.assertEqual(len(calls), 5)
        self.assertEqual(calls[-1][0], "Fresh probe answered")
        newest = center.snapshot()["items"][0]
        self.assertTrue(newest["native"])

    def test_notifier_failure_or_false_keeps_item_but_not_native(self) -> None:
        def boom(title: str, message: str, tone: str) -> bool:
            raise RuntimeError("no tray")

        center, events, _settings, _clock = make_center(notifier=boom)
        events.emit("warn", "opencode", "Free limit hit in “Chat A” (back around 12:00).")
        snap = center.snapshot()
        self.assertEqual(snap["total"], 1)
        self.assertFalse(snap["items"][0]["native"])
        self.assertTrue(snap["native"])

        center2, events2, _settings2, _clock2 = make_center(notifier=lambda *a: False)
        events2.emit("warn", "opencode", "Free limit hit in “Chat A” (back around 12:00).")
        self.assertFalse(center2.snapshot()["items"][0]["native"])

    def test_set_notifier_and_close(self) -> None:
        center, events, _settings, clock = make_center()
        self.assertFalse(center.snapshot()["native"])
        calls: list[tuple[str, str, str]] = []
        center.set_notifier(lambda t, m, tone: calls.append((t, m, tone)) or True)
        self.assertTrue(center.snapshot()["native"])
        events.emit("warn", "opencode", "Free limit hit in “Chat A” (back around 12:00).")
        self.assertEqual(len(calls), 1)
        self.assertTrue(center.snapshot()["items"][0]["native"])

        center.set_notifier(None)
        self.assertFalse(center.snapshot()["native"])
        clock.advance(5.0)
        events.emit("warn", "opencode", "Free limit hit in “Chat B” (back around 12:00).")
        self.assertEqual(len(calls), 1)
        self.assertFalse(center.snapshot()["items"][0]["native"])

        center.close()
        clock.advance(5.0)
        events.emit("warn", "opencode", "Free limit hit in “Chat C” (back around 12:00).")
        self.assertEqual(center.snapshot()["total"], 2)
        center.close()  # idempotent

    def test_mark_read_by_ids_and_all(self) -> None:
        center, events, _settings, _clock = make_center()
        events.emit("warn", "opencode", "Free limit hit in “Chat A” (back around 12:00).")
        events.emit("ok", "probe", "Fresh probe answered — this egress has free quota.")
        events.emit("info", "opencode", "Found blocked session “Chat B” from recent OpenCode history.")
        self.assertEqual(center.snapshot()["unread"], 3)

        # Empty/invalid selections change nothing.
        self.assertEqual(center.mark_read(), 0)
        self.assertEqual(center.mark_read(mark_all=False, ids=None), 0)
        self.assertEqual(center.mark_read(mark_all=False, ids=True), 0)
        self.assertEqual(center.mark_read(mark_all=False, ids=[]), 0)
        self.assertEqual(center.mark_read(mark_all=False, ids=["999", "", None, False]), 0)
        self.assertEqual(center.snapshot()["unread"], 3)

        # Mark a single item by string/int ids.
        self.assertEqual(center.mark_read(ids="2"), 1)
        self.assertEqual(center.snapshot()["unread"], 2)
        self.assertEqual(center.mark_read(ids=[2]), 0)  # already read
        self.assertEqual(center.mark_read(ids=["1", 3]), 2)
        snap = center.snapshot()
        self.assertEqual(snap["unread"], 0)
        self.assertTrue(all(i["read"] for i in snap["items"]))

        # New items arrive unread; mark_all clears them.
        events.emit("ok", "egress", "Egress hopped: 198.51.100.1 → 203.0.113.9")
        self.assertEqual(center.snapshot()["unread"], 1)
        self.assertEqual(center.mark_read(mark_all=True), 1)
        self.assertEqual(center.snapshot()["unread"], 0)
        self.assertEqual(center.mark_read(mark_all=True), 0)

    def test_clear_keeps_ids_monotonic(self) -> None:
        center, events, _settings, clock = make_center()
        events.emit("warn", "opencode", "Free limit hit in “Chat A” (back around 12:00).")
        events.emit("ok", "probe", "Fresh probe answered — this egress has free quota.")
        self.assertEqual(center.clear(), 2)
        snap = center.snapshot()
        self.assertEqual((snap["total"], snap["unread"], snap["items"]), (0, 0, []))
        self.assertEqual(center.clear(), 0)
        clock.advance(5.0)  # let the probe rule cooldown pass
        events.emit("ok", "probe", "Fresh probe answered — this egress has free quota.")
        snap = center.snapshot()
        self.assertEqual(snap["total"], 1)
        self.assertEqual(snap["items"][0]["id"], 3)

    def test_history_is_bounded_and_snapshot_is_a_copy(self) -> None:
        center, events, _settings, clock = make_center()
        for n in range(center.MAX_ITEMS + 5):
            events.emit("warn", "opencode", f"Free limit hit in “Chat {n}” (back around 12:00).")
            clock.advance(5.0)
        snap = center.snapshot()
        self.assertEqual(snap["total"], center.MAX_ITEMS)
        self.assertEqual(snap["items"][0]["message"], f"Free limit hit in “Chat {center.MAX_ITEMS + 4}” (back around 12:00).")
        self.assertEqual(snap["items"][-1]["message"], "Free limit hit in “Chat 5” (back around 12:00).")
        self.assertEqual([i["id"] for i in snap["items"]][:2], [center.MAX_ITEMS + 5, center.MAX_ITEMS + 4])

        snap["items"][0]["title"] = "mutated"
        snap["items"][0]["read"] = True
        again = center.snapshot()
        self.assertEqual(again["items"][0]["title"], "Free limit detected")
        self.assertFalse(again["items"][0]["read"])
        self.assertEqual(again["unread"], center.MAX_ITEMS)


class NotificationAppTests(TempEnvTestCase):
    def test_app_captures_notifications_and_marks_read_and_clear(self) -> None:
        app = self.make_app()
        events = list(app.events.recent(50))
        before = len(events)
        app.events.emit("warn", "opencode", "Free limit hit in “Chat A” (back around 12:00).")
        app.events.emit("ok", "probe", "Fresh probe answered — this egress has free quota.")
        self.assertEqual(len(app.events.recent(50)), before + 2)

        snap = app.snapshot()["notifications"]
        self.assertEqual((snap["total"], snap["unread"]), (2, 2))
        self.assertTrue(snap["enabled"])
        self.assertFalse(snap["native"])
        ids = [i["id"] for i in snap["items"]]
        self.assertEqual(len(set(ids)), 2)

        res = app.mark_notifications_read(ids=[ids[0]])
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["notifications"]["unread"], 1)
        res = app.mark_notifications_read(mark_all=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["notifications"]["unread"], 0)
        res = app.mark_notifications_read(mark_all=True)
        self.assertEqual(res["count"], 0)

        res = app.clear_notifications()
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["notifications"]["total"], 0)
        self.assertEqual(app.snapshot()["notifications"]["items"], [])

    def test_app_notifier_and_settings_toggle(self) -> None:
        app = self.make_app()
        calls: list[tuple[str, str, str]] = []
        app.set_notifier(lambda title, message, tone: calls.append((title, message, tone)) or True)
        self.assertTrue(app.snapshot()["notifications"]["native"])
        app.events.emit("warn", "opencode", "Free limit hit in “Chat A” (back around 12:00).")
        self.assertEqual(len(calls), 1)
        self.assertTrue(app.snapshot()["notifications"]["items"][0]["native"])

        res = app.update_settings({"notifications_enabled": False})
        self.assertTrue(res["ok"])
        app.events.emit("ok", "probe", "Fresh probe answered — this egress has free quota.")
        snap = app.snapshot()["notifications"]
        self.assertFalse(snap["enabled"])
        self.assertEqual(snap["total"], 1)
        self.assertEqual(len(calls), 1)

        # Trusting the TrayIcon's real notify return value: falsy means "not delivered".
        app.set_notifier(lambda title, message, tone: False)
        res = app.update_settings({"notifications_enabled": True})
        self.assertTrue(res["ok"])
        app.events.emit("ok", "probe", "Fresh probe answered — this egress has free quota.")
        snap = app.snapshot()["notifications"]
        self.assertTrue(snap["enabled"])
        self.assertEqual(snap["total"], 2)
        self.assertFalse(snap["items"][0]["native"])


if __name__ == "__main__":
    unittest.main()
