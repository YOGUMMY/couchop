"""Tests for the local web server: auth, origin checks, static UI, and security headers."""
from __future__ import annotations

import http.client
import json
import re
import unittest
from unittest import mock

from couchhop import __version__
from couchhop.server import WebServer
from tests.support import TempEnvTestCase


class ServerTests(TempEnvTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = self.make_app()
        self.app.snapshot = lambda: {  # type: ignore[method-assign]
            "busy": False,
            "app": {"name": "CouchHop", "protection": False},
            "ok": True,
        }
        self.server = WebServer(self.app, host="127.0.0.1", port=0, token="test-token-abc123")
        self.server.start()
        self.addCleanup(self.server.stop)
        self.port = self.server.port
        self.origin = f"http://127.0.0.1:{self.port}"

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, hdrs, data
        finally:
            conn.close()

    def _json(self, method: str, path: str, payload=None, *, token: str | None = "test-token-abc123", origin: str | None = None):
        headers: dict[str, str] = {}
        if token is not None:
            headers["X-CouchHop-Token"] = token
        if origin is not None:
            headers["Origin"] = origin
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode("utf-8")
        status, hdrs, raw = self._request(method, path, body=body, headers=headers)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            data = None
        return status, hdrs, data, raw

    # ------------------------------------------------------------------ static
    def test_index_serves_ui_with_token_and_security_headers(self) -> None:
        status, hdrs, raw = self._request("GET", "/")
        self.assertEqual(status, 200)
        html = raw.decode("utf-8")
        self.assertIn("CouchHop", html)
        self.assertIn('name="couchhop-token" content="test-token-abc123"', html)
        self.assertIn(f'name="couchhop-version" content="{__version__}"', html)
        self.assertNotIn("__COUCHHOP_TOKEN__", html)
        self.assertNotIn("__COUCHHOP_VERSION__", html)
        self.assertIn("text/html", hdrs["content-type"])
        self.assertEqual(hdrs["cache-control"], "no-store")
        self.assertEqual(hdrs["x-content-type-options"], "nosniff")
        self.assertEqual(hdrs["x-frame-options"], "DENY")
        self.assertEqual(hdrs["referrer-policy"], "no-referrer")
        csp = hdrs["content-security-policy"]
        self.assertIn("default-src 'self'", csp)
        self.assertIn("script-src 'self'", csp)
        self.assertIn("style-src 'self'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertEqual(hdrs["connection"], "close")
        # No inline scripts, styles, event handlers, or external resources.
        self.assertIsNone(re.search(r"<script(?![^>]*\bsrc=)", html, re.IGNORECASE))
        self.assertIsNone(re.search(r"<style\b", html, re.IGNORECASE))
        self.assertIsNone(re.search(r"\sstyle\s*=", html, re.IGNORECASE))
        self.assertIsNone(re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE))
        self.assertNotIn("http://", html.replace("http://www.w3.org", ""))
        self.assertNotIn("https://", html)

    def test_static_assets_are_served(self) -> None:
        expected = {
            "/app.css": ("text/css", "CouchHop"),
            "/app.js": ("text/javascript", "couchhop-token"),
            "/favicon.svg": ("image/svg+xml", "<svg"),
            "/index.html": ("text/html", "__COUCHHOP_TOKEN__"),
        }
        for path, (mime, marker) in expected.items():
            with self.subTest(path=path):
                status, hdrs, raw = self._request("GET", path)
                self.assertEqual(status, 200)
                self.assertIn(mime, hdrs["content-type"])
                self.assertEqual(hdrs["x-content-type-options"], "nosniff")
                text = raw.decode("utf-8")
                if path == "/index.html":
                    self.assertNotIn(marker, text)
                else:
                    self.assertIn(marker, text)

    def test_static_unknown_and_traversal_paths_404(self) -> None:
        for path in ("/nope", "/../couchhop/settings.json", "/%2e%2e/settings.json", "/app.js/extra", "/index.html/../settings"):
            with self.subTest(path=path):
                status, hdrs, raw = self._request("GET", path)
                self.assertEqual(status, 404)
                self.assertEqual(hdrs["x-content-type-options"], "nosniff")
                self.assertNotIn(b"COUCHHOP", raw)

    # ------------------------------------------------------------------ health / auth
    def test_health_is_public_and_does_not_leak_secrets(self) -> None:
        status, hdrs, raw = self._request("GET", "/api/health")
        self.assertEqual(status, 200)
        data = json.loads(raw.decode("utf-8"))
        self.assertEqual(data["ok"], True)
        self.assertEqual(data["app"], "CouchHop")
        self.assertEqual(data["version"], __version__)
        self.assertEqual(data["ui_port"], self.port)
        self.assertEqual(data["proxy_port"], self.app.proxy.port)
        self.assertNotIn("token", json.dumps(data).lower())
        self.assertIn("content-security-policy", hdrs)

    def test_state_requires_token(self) -> None:
        status, _, data, _ = self._json("GET", "/api/state", token=None)
        self.assertEqual(status, 403)
        self.assertFalse(data["ok"])
        status, _, data, _ = self._json("GET", "/api/state", token="wrong-token")
        self.assertEqual(status, 403)
        status, _, data, _ = self._json("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(data["app"]["name"], "CouchHop")
        self.assertTrue(data["ok"])

    def test_unknown_api_and_auth(self) -> None:
        status, _, data, _ = self._json("GET", "/api/does-not-exist")
        self.assertEqual(status, 404)
        self.assertFalse(data["ok"])
        status, _, data, _ = self._json("GET", "/api/logs", token=None)
        self.assertEqual(status, 403)

    def test_logs_and_events_endpoints(self) -> None:
        self.app.events.emit("info", "test", "hello event")
        self.app.events.emit("warn", "test", "second event")
        status, _, data, _ = self._json("GET", "/api/logs?lines=5")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(any("hello event" in line for line in data["lines"]))
        status, _, data, _ = self._json("GET", "/api/events?after=0&limit=1")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["events"]), 1)
        self.assertEqual(data["events"][0]["message"], "second event")
        # Bad query values fall back to defaults instead of failing.
        status, _, data, _ = self._json("GET", "/api/events?after=abc&limit=xyz")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(data["events"]), 2)

    # ------------------------------------------------------------------ POST validation
    def test_post_requires_token_and_same_origin(self) -> None:
        status, _, data, _ = self._json("POST", "/api/guard/wake", {}, token=None, origin=self.origin)
        self.assertEqual(status, 403)
        self.assertFalse(self.app.guard._wake.is_set())

        status, _, data, _ = self._json("POST", "/api/guard/wake", {}, origin="http://evil.example")
        self.assertEqual(status, 403)
        self.assertIn("Cross-origin", data["message"])

        status, _, data, _ = self._json("POST", "/api/guard/wake", {}, origin=f"http://127.0.0.1:{self.port + 1}")
        self.assertEqual(status, 403)
        self.assertFalse(self.app.guard._wake.is_set())

        status, _, data, _ = self._json("POST", "/api/guard/wake", {}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(self.app.guard._wake.is_set())

    def test_post_without_origin_header_is_allowed_with_token(self) -> None:
        status, _, data, _ = self._json("POST", "/api/guard/wake", {}, origin=None)
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])

    def test_post_invalid_json_and_non_object_rejected(self) -> None:
        headers = {"X-CouchHop-Token": "test-token-abc123", "Content-Type": "application/json"}
        status, _, raw = self._request("POST", "/api/guard/wake", body=b"{bad json", headers=headers)
        self.assertEqual(status, 400)
        self.assertIn("valid JSON", json.loads(raw)["message"])
        status, _, raw = self._request("POST", "/api/guard/wake", body=b"[1,2,3]", headers=headers)
        self.assertEqual(status, 400)
        self.assertIn("JSON object", json.loads(raw)["message"])

    def test_post_body_too_large_is_rejected(self) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.putrequest("POST", "/api/guard/wake")
            conn.putheader("X-CouchHop-Token", "test-token-abc123")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", "70000")
            conn.endheaders()
            resp = conn.getresponse()
            raw = resp.read()
            self.assertEqual(resp.status, 413)
            self.assertIn("too large", json.loads(raw)["message"])
        finally:
            conn.close()

    def test_unknown_post_returns_ok_false(self) -> None:
        status, _, data, _ = self._json("POST", "/api/nope", {}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertIn("Unknown API endpoint", data["message"])

    # ------------------------------------------------------------------ dispatch
    def test_settings_roundtrip_via_api(self) -> None:
        status, _, data, _ = self._json("POST", "/api/settings", {"auto_resume": False, "max_hops_without_success": 5}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(self.app.settings.get("auto_resume"), False)
        self.assertEqual(self.app.settings.get("max_hops_without_success"), 5)
        # Invalid custom proxy is rejected with ok=false and does not persist.
        status, _, data, _ = self._json("POST", "/api/settings", {"custom_proxy": "ftp://bad"}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertEqual(self.app.settings.get("custom_proxy"), "")

    def test_notification_endpoints_mark_read_and_clear(self) -> None:
        self.app.events.emit("warn", "opencode", "Free limit hit in “Chat A” (back around 12:00).")
        self.app.events.emit("ok", "probe", "Fresh probe answered — this egress has free quota.")
        ids = [item["id"] for item in self.app.notifications.snapshot()["items"]]
        self.assertEqual(len(ids), 2)

        # Cross-origin POSTs must not mutate notifications.
        status, _, data, _ = self._json(
            "POST", "/api/notifications/read", {"all": True}, origin="http://evil.example"
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.app.notifications.snapshot()["unread"], 2)

        status, _, data, _ = self._json("POST", "/api/notifications/read", {"ids": [ids[0]]}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["notifications"]["unread"], 1)

        status, _, data, _ = self._json("POST", "/api/notifications/read", {"all": True}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["notifications"]["unread"], 0)

        status, _, data, _ = self._json("POST", "/api/notifications/clear", {}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["notifications"]["total"], 0)
        self.assertEqual(data["notifications"]["items"], [])

    def test_session_endpoints_validate_input(self) -> None:
        status, _, data, _ = self._json("POST", "/api/resume", {"session_id": ""}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertIn("session_id", data["message"])
        status, _, data, _ = self._json("POST", "/api/continue", {"session_id": ""}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertIn("session_id", data["message"])
        status, _, data, _ = self._json("POST", "/api/sessions/dismiss", {"session_id": "ses_missing"}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])

    def test_continue_endpoint_calls_continue_session(self) -> None:
        calls: list[tuple[str, bool]] = []

        def continue_session(sid: str, manual: bool = False):
            calls.append((sid, manual))
            return {"ok": True, "handoff": True, "forked": False, "session_id": "ses_new0000001", "title": "Old · continued"}

        self.app.continue_session = continue_session  # type: ignore[method-assign]
        status, _, data, _ = self._json("POST", "/api/continue", {"session_id": "ses_old0000001"}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["handoff"])
        self.assertEqual(data["session_id"], "ses_new0000001")
        self.assertEqual(calls, [("ses_old0000001", True)])

    def test_resume_endpoint_maps_legacy_fork_to_continue_session(self) -> None:
        resume_calls: list[tuple[str, bool, bool]] = []
        continue_calls: list[tuple[str, bool]] = []

        def resume_session(sid: str, fork: bool = False, manual: bool = False):
            resume_calls.append((sid, fork, manual))
            return {"ok": True, "forked": False, "session_id": sid, "title": "Old"}

        def continue_session(sid: str, manual: bool = False):
            continue_calls.append((sid, manual))
            return {"ok": True, "handoff": True, "forked": False, "session_id": "ses_new0000002", "title": "Old · continued"}

        self.app.resume_session = resume_session  # type: ignore[method-assign]
        self.app.continue_session = continue_session  # type: ignore[method-assign]

        status, _, data, _ = self._json("POST", "/api/resume", {"session_id": "ses_old0000002", "fork": True}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["handoff"])
        self.assertEqual(continue_calls, [("ses_old0000002", True)])
        self.assertEqual(resume_calls, [])

        status, _, data, _ = self._json("POST", "/api/resume", {"session_id": "ses_old0000003"}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertFalse(data.get("handoff", False))
        self.assertEqual(resume_calls, [("ses_old0000003", False, True)])
        self.assertEqual(continue_calls, [("ses_old0000002", True)])

        status, _, data, _ = self._json("POST", "/api/resume", {"session_id": "ses_old0000004", "fork": False}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertEqual(resume_calls[-1], ("ses_old0000004", False, True))

    def test_open_link_endpoint_uses_allowlist(self) -> None:
        with mock.patch("couchhop.app._open_external") as open_external:
            status, _, data, _ = self._json("POST", "/api/open-link", {"target": "github"}, origin=self.origin)
            self.assertEqual(status, 200)
            self.assertTrue(data["ok"])
            open_external.assert_called_once_with("https://github.com/YOGUMMY")

            open_external.reset_mock()
            status, _, data, _ = self._json("POST", "/api/open-link", {"target": "https://evil.example"}, origin=self.origin)
            self.assertEqual(status, 200)
            self.assertFalse(data["ok"])
            self.assertIn("Unknown link", data["message"])
            open_external.assert_not_called()

    def test_shutdown_endpoint_requests_shutdown(self) -> None:
        self.assertFalse(self.app._shutdown_event.is_set())
        status, _, data, _ = self._json("POST", "/api/shutdown", {}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(self.app.wait_for_shutdown(1.5))

    def test_tokens_are_unique_and_strong(self) -> None:
        other = WebServer(self.app, port=0, token=None)
        self.assertNotEqual(other.token, "test-token-abc123")
        self.assertGreaterEqual(len(other.token), 24)
        self.assertFalse(other.running)
        self.assertEqual(other.host, "127.0.0.1")

    # ------------------------------------------------------------------ /api/notify
    def test_notify_endpoint_dispatches_to_desktop_popup(self) -> None:
        calls: list[tuple[str, str]] = []

        def fake_notify(message: str, tone: str = "info"):
            calls.append((message, tone))
            return {"ok": True, "message": "Popup queued."}

        self.app.notify_desktop = fake_notify  # type: ignore[method-assign]
        status, _, data, _ = self._json(
            "POST",
            "/api/notify",
            {"message": "  Moved the chat to a fresh session.  ", "tone": "OK"},
            origin=self.origin,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data, {"ok": True, "message": "Popup queued."})
        self.assertEqual(calls, [("Moved the chat to a fresh session.", "ok")])

        # Unknown tones fall back to info; missing/blank message is rejected.
        status, _, data, _ = self._json("POST", "/api/notify", {"message": "Hello", "tone": "loud"}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertEqual(calls[-1], ("Hello", "info"))

        for body in ({}, {"message": "   "}, {"message": None}):
            status, _, data, _ = self._json("POST", "/api/notify", body, origin=self.origin)
            self.assertEqual(status, 200)
            self.assertFalse(data["ok"])
            self.assertIn("Message is required", data["message"])
        self.assertEqual(len(calls), 2)

        # Cross-origin and unauthenticated POSTs never reach the popup layer.
        status, _, _data, _ = self._json(
            "POST", "/api/notify", {"message": "bad origin"}, origin="http://evil.example"
        )
        self.assertEqual(status, 403)
        status, _, _data, _ = self._json(
            "POST", "/api/notify", {"message": "no token"}, origin=self.origin, token="wrong"
        )
        self.assertEqual(status, 403)
        self.assertEqual(len(calls), 2)

    def test_notify_endpoint_truncates_long_messages(self) -> None:
        calls: list[tuple[str, str]] = []

        def fake_notify(message: str, tone: str = "info"):
            calls.append((message, tone))
            return {"ok": True, "message": "Popup queued."}

        self.app.notify_desktop = fake_notify  # type: ignore[method-assign]
        long_text = "x" * 600
        status, _, data, _ = self._json("POST", "/api/notify", {"message": long_text}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        sent, tone = calls[0]
        self.assertEqual(len(sent), 399)
        self.assertTrue(sent.endswith("\u2026"))
        self.assertEqual(tone, "info")

    def test_desktop_popup_route_reports_unavailable_notifier(self) -> None:
        self.app.set_popup(None)
        status, _, data, _ = self._json("POST", "/api/notify", {"message": "Hello"}, origin=self.origin)
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertIn("Desktop popups", data["message"])


if __name__ == "__main__":
    unittest.main()
