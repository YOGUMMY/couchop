"""Tests for utilities, settings validation, and egress lane detection."""
from __future__ import annotations

import socketserver
import threading
import time
import unittest
from unittest import mock

from couchhop import egress as egress_mod
from couchhop.settings import DEFAULT_SETTINGS
from couchhop.util import (
    atomic_write_json,
    format_clock,
    format_duration,
    next_utc_midnight,
    parse_proxy_url,
    parse_host_port,
    read_json,
    redact_text,
    redact_url,
    strip_ansi,
)
from tests.support import TempEnvTestCase, free_port


class UtilTests(unittest.TestCase):
    def test_parse_proxy_url_variants(self) -> None:
        p = parse_proxy_url("http://user:p%40ss@proxy.example:8080")
        self.assertEqual((p["scheme"], p["host"], p["port"], p["username"], p["password"]), ("http", "proxy.example", 8080, "user", "p@ss"))
        p = parse_proxy_url("proxy.example:3128")
        self.assertEqual((p["scheme"], p["host"], p["port"]), ("http", "proxy.example", 3128))
        p = parse_proxy_url("socks5h://127.0.0.1")
        self.assertEqual((p["scheme"], p["port"]), ("socks5", 1080))
        p = parse_proxy_url("https://[::1]:8443")
        self.assertEqual((p["host"], p["port"]), ("::1", 8443))
        for bad in ("", "ftp://host:21", "http://:8080", "http://host:99999", "http://host:notaport"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    parse_proxy_url(bad)

    def test_parse_host_port(self) -> None:
        self.assertEqual(parse_host_port("example.com"), ("example.com", 80))
        self.assertEqual(parse_host_port("example.com:443"), ("example.com", 443))
        self.assertEqual(parse_host_port("[::1]:8080"), ("::1", 8080))
        self.assertEqual(parse_host_port("[::1]"), ("::1", 80))

    def test_redaction_helpers(self) -> None:
        self.assertEqual(redact_url("http://alice:secret@host:8080/path"), "http://***@host:8080/path")
        self.assertEqual(redact_url("socks5://host:1080"), "socks5://host:1080")
        text = redact_text("password=supersecret token: abc123 https://u:p@x.test")
        self.assertNotIn("supersecret", text)
        self.assertNotIn("abc123", text)
        self.assertNotIn("u:p", text)
        self.assertIn("<redacted>", text)
        self.assertEqual(strip_ansi("\x1b[31mred\x1b[0m"), "red")

    def test_duration_and_clock_formatters(self) -> None:
        self.assertEqual(format_duration(0), "0s")
        self.assertEqual(format_duration(59), "59s")
        self.assertEqual(format_duration(60), "1m")
        self.assertEqual(format_duration(61), "1m 01s")
        self.assertEqual(format_duration(3600), "1h 00m")
        self.assertEqual(format_duration(3661), "1h 01m")
        self.assertEqual(format_duration(90000), "1d 01h")
        self.assertEqual(format_clock(0), "—")
        self.assertRegex(format_clock(time.time()), r"^\d{2}:\d{2}$")

    def test_next_utc_midnight(self) -> None:
        self.assertEqual(next_utc_midnight(0), 86400 + 300)
        self.assertEqual(next_utc_midnight(86400), 172800 + 300)
        self.assertEqual(next_utc_midnight(86400 + 299), 172800 + 300)

    def test_atomic_json_roundtrip_and_invalid_json(self) -> None:
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "nested" / "data.json"
            atomic_write_json(path, {"a": 1, "b": "ü"})
            self.assertEqual(read_json(path), {"a": 1, "b": "ü"})
            self.assertFalse(any(p.name.endswith(".tmp") for p in path.parent.iterdir()))
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual(read_json(path, {"default": True}), {"default": True})
            self.assertEqual(read_json(Path(d) / "missing.json", "fallback"), "fallback")


class SettingsStoreTests(TempEnvTestCase):
    def test_defaults_and_validation(self) -> None:
        app = self.make_app()
        s = app.settings
        self.assertEqual(s.get("lane"), "warp")
        self.assertEqual(s.get("proxy_port"), app.proxy.port)
        self.assertTrue(s.get("probe_before_resume"))
        # Unknown keys are ignored; booleans/numbers are normalized and clamped.
        updated = s.update({"unknown_key": 123, "auto_resume": "off", "probe_timeout": 9999, "max_hops_without_success": 0})
        self.assertNotIn("unknown_key", updated)
        self.assertFalse(updated["auto_resume"])
        self.assertEqual(updated["probe_timeout"], 180)
        self.assertEqual(updated["max_hops_without_success"], 1)

    def test_custom_lane_requires_valid_proxy(self) -> None:
        app = self.make_app()
        s = app.settings
        with self.assertRaises(ValueError):
            s.update({"lane": "custom"})
        with self.assertRaises(ValueError):
            s.update({"custom_proxy": "ftp://invalid"})
        updated = s.update({"custom_proxy": "socks5://u:p@127.0.0.1:1080", "lane": "custom"})
        self.assertEqual(updated["lane"], "custom")
        self.assertEqual(updated["custom_proxy"], "socks5://u:p@127.0.0.1:1080")
        with self.assertRaises(ValueError):
            s.update({"custom_proxy": ""})
        updated = s.update({"lane": "warp", "custom_proxy": ""})
        self.assertEqual(updated["lane"], "warp")
        self.assertEqual(updated["custom_proxy"], "")
        with self.assertRaises(ValueError):
            s.update({"lane": "nope"})

    def test_settings_and_state_persist_to_disk(self) -> None:
        app = self.make_app()
        app.settings.update({"auto_hop_idle": False, "ip_refresh_seconds": 123})
        app.state.data["current_ip"] = "192.0.2.5"
        app.state.save()
        from couchhop.app import CouchHopApp
        from couchhop.settings import SettingsStore, StateStore

        s2 = SettingsStore(self.paths.settings_file())
        self.assertFalse(s2.get("auto_hop_idle"))
        self.assertEqual(s2.get("ip_refresh_seconds"), 123)
        st2 = StateStore(self.paths.state_file())
        self.assertEqual(st2.data["current_ip"], "192.0.2.5")
        self.assertIn("guard", st2.data)
        self.assertEqual(DEFAULT_SETTINGS["lane"], "warp")

    def test_state_reload_keeps_sessions_burned_and_transient_maps(self) -> None:
        app = self.make_app()
        now = 1_700_000_000.0
        app.state.data.update(
            {
                "burned": {"203.0.113.7": {"at": now, "until": now + 3600, "reason": "spent", "session": "ses_old"}},
                "transient_sessions": {"ses_tmp": now},
                "last_probe": {"ip": "203.0.113.7", "verdict": "works", "at": now},
                "current_ip_info": {"warp": "on", "loc": "US", "colo": "IAD"},
                "handoffs": [{"old": "ses_old", "new": "ses_new", "at": now}],
                "sessions": {
                    "ses_old": {
                        "id": "ses_old",
                        "title": "Old chat",
                        "status": "handed_off",
                        "handoff_to": "ses_new",
                        "resolved_at": now,
                        "attempts": 2,
                    }
                },
                "guard": {"state": "watching", "custom_note": "kept"},
                "stats": {"continuations": 3, "extra_stat": 9},
            }
        )
        app.state.save()

        from couchhop.settings import StateStore

        st2 = StateStore(self.paths.state_file())
        self.assertEqual(st2.data["sessions"]["ses_old"]["status"], "handed_off")
        self.assertEqual(st2.data["sessions"]["ses_old"]["handoff_to"], "ses_new")
        self.assertEqual(st2.data["burned"]["203.0.113.7"]["reason"], "spent")
        self.assertEqual(st2.data["transient_sessions"]["ses_tmp"], now)
        self.assertEqual(st2.data["last_probe"]["verdict"], "works")
        self.assertEqual(st2.data["current_ip_info"]["warp"], "on")
        self.assertEqual(st2.data["handoffs"][0]["new"], "ses_new")
        # Defaults are still merged into structured sections.
        self.assertEqual(st2.data["guard"]["state"], "watching")
        self.assertEqual(st2.data["guard"]["custom_note"], "kept")
        self.assertIn("backoff_until", st2.data["guard"])
        self.assertEqual(st2.data["stats"]["continuations"], 3)
        self.assertEqual(st2.data["stats"]["extra_stat"], 9)
        self.assertIn("resumes", st2.data["stats"])


class EgressTests(TempEnvTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = self.make_app()
        self.egress = self.app.egress

    def test_custom_status_and_upstream_credentials(self) -> None:
        st = self.egress.custom_status()
        self.assertFalse(st["configured"])
        self.assertFalse(st["available"])
        self.app.settings.update({"custom_proxy": "socks5://user:pa%40ss@proxy.test:1080"})
        st = self.egress.custom_status()
        self.assertTrue(st["valid"])
        self.assertTrue(st["available"])
        self.assertEqual(st["url"], "socks5://***@proxy.test:1080")
        self.assertNotIn("pa%40ss", str(st))
        up = self.egress.upstream_for_lane("custom")
        self.assertEqual(up["kind"], "socks5")
        self.assertEqual(up["host"], "proxy.test")
        self.assertEqual(up["port"], 1080)
        self.assertEqual(up["username"], "user")
        self.assertEqual(up["password"], "pa@ss")

    def test_custom_http_upstream_and_invalid_config(self) -> None:
        self.app.settings.update({"custom_proxy": "https://u:p@proxy.test:8443"})
        up = self.egress.upstream_for_lane("custom")
        self.assertEqual(up["kind"], "http")
        self.assertEqual(up["port"], 8443)
        with self.app.settings._lock:
            self.app.settings._data["custom_proxy"] = "ftp://bad"
        st = self.egress.custom_status()
        self.assertFalse(st["valid"])
        self.assertFalse(st["available"])
        up = self.egress.upstream_for_lane("custom")
        self.assertEqual(up["kind"], "error")

    def test_direct_and_unavailable_local_lanes(self) -> None:
        direct = self.egress.lane_status("direct")
        self.assertTrue(direct["available"])
        self.assertEqual(self.egress.upstream_for_lane("direct")["kind"], "direct")
        self.assertEqual(self.egress.upstream_for_lane("nope")["kind"], "error")
        # Point WARP/Tor at closed local ports so tests never touch real services.
        port = free_port()
        self.app.settings.update({"warp_proxy_port": port, "tor_socks_port": port})
        self.egress.invalidate()
        with mock.patch.object(egress_mod, "port_open", return_value=False):
            warp_up = self.egress.upstream_for_lane("warp")
            tor_up = self.egress.upstream_for_lane("tor")
        self.assertEqual(warp_up["kind"], "error")
        self.assertIn("WARP proxy", warp_up["message"])
        self.assertEqual(tor_up["kind"], "error")
        self.assertIn("Tor SOCKS5", tor_up["message"])

    def test_warp_status_parses_proxy_mode(self) -> None:
        fake_bin = self.tmp / "warp-cli.exe"
        fake_bin.write_bytes(b"fake")
        self.app.paths.warp_cli = lambda: fake_bin  # type: ignore[method-assign]
        self.app.settings.update({"warp_proxy_port": 40000})
        self.egress.invalidate()

        def fake_run(bin_path, args, timeout=12.0):
            if args == ["status"]:
                return 0, "Status update: Connected\nNetwork: healthy", ""
            if args == ["settings"]:
                return 0, "Mode: WarpProxy on port 40000\nAlways On: true", ""
            return 1, "", "unexpected"

        with mock.patch.object(egress_mod, "run_warp", side_effect=fake_run), mock.patch.object(egress_mod, "port_open", return_value=True):
            st = self.egress.warp_status(force=True)
        self.assertTrue(st["installed"])
        self.assertTrue(st["connected"])
        self.assertTrue(st["available"])
        self.assertEqual(st["mode"], "proxy")
        self.assertEqual(st["proxy_port"], 40000)
        self.assertIn("WarpProxy on :40000", st["detail"])

    def test_warp_status_reports_disconnected_and_wrong_mode(self) -> None:
        fake_bin = self.tmp / "warp-cli.exe"
        fake_bin.write_bytes(b"fake")
        self.app.paths.warp_cli = lambda: fake_bin  # type: ignore[method-assign]
        self.egress.invalidate()

        def disconnected(bin_path, args, timeout=12.0):
            if args == ["status"]:
                return 0, "Status update: Disconnected", ""
            return 0, "Mode: WarpProxy on port 40000", ""

        with mock.patch.object(egress_mod, "run_warp", side_effect=disconnected), mock.patch.object(egress_mod, "port_open", return_value=True):
            st = self.egress.warp_status(force=True)
        self.assertFalse(st["connected"])
        self.assertFalse(st["available"])
        self.assertEqual(st["status_text"], "Disconnected")

        self.egress.invalidate()

        def tunnel_mode(bin_path, args, timeout=12.0):
            if args == ["status"]:
                return 0, "Status update: Connected", ""
            return 0, "Mode: Warp with MASQUE", ""

        with mock.patch.object(egress_mod, "run_warp", side_effect=tunnel_mode), mock.patch.object(egress_mod, "port_open", return_value=True):
            st = self.egress.warp_status(force=True)
        self.assertTrue(st["connected"])
        self.assertFalse(st["available"])
        self.assertEqual(st["mode"], "warp")
        self.assertIn("needs WarpProxy", st["detail"])

    def test_warp_missing_cli(self) -> None:
        self.app.paths.warp_cli = lambda: None  # type: ignore[method-assign]
        self.egress.invalidate()
        st = self.egress.warp_status(force=True)
        self.assertFalse(st["installed"])
        self.assertFalse(st["available"])

    def test_prepare_warp_configures_proxy_mode_without_external_calls(self) -> None:
        fake_bin = self.tmp / "warp-cli.exe"
        fake_bin.write_bytes(b"fake")
        self.app.paths.warp_cli = lambda: fake_bin  # type: ignore[method-assign]
        self.app.settings.update({"warp_proxy_port": 40000})
        self.egress.invalidate()
        state = {"connected": False, "proxy_port": 40000, "mode": "tunnel", "calls": []}

        def fake_run(bin_path, args, timeout=12.0):
            args = list(args)
            state["calls"].append(args)
            if args == ["status"]:
                return 0, ("Status update: Connected" if state["connected"] else "Status update: Disconnected"), ""
            if args == ["settings"]:
                if state["mode"] == "proxy":
                    text = f"Mode: WarpProxy on port {state['proxy_port']}"
                else:
                    text = "Mode: Warp with MASQUE"
                return 0, text, ""
            if args[:2] == ["proxy", "port"]:
                state["proxy_port"] = int(args[2])
                return 0, "Success", ""
            if args == ["mode", "proxy"]:
                state["mode"] = "proxy"
                state["connected"] = True
                return 0, "Success", ""
            if args == ["connect"]:
                state["connected"] = True
                return 0, "Success", ""
            return 0, "", ""

        def fake_port_open(host, port, timeout=0.6):
            return state["connected"] and state["mode"] == "proxy" and int(port) == state["proxy_port"]

        with mock.patch.object(egress_mod, "run_warp", side_effect=fake_run), mock.patch.object(
            egress_mod, "port_open", side_effect=fake_port_open
        ), mock.patch.object(egress_mod.time, "sleep", return_value=None):
            ok, detail = self.egress.prepare_warp()
        self.assertTrue(ok)
        self.assertIn("WarpProxy on :40000", detail)
        self.assertIn(["proxy", "port", "40000"], state["calls"])
        self.assertIn(["mode", "proxy"], state["calls"])
        self.assertNotIn(["connect"], state["calls"])

    def _prepare_warp_harness(self, *, reg_show, reg_new=(0, "Success", "")):
        fake_bin = self.tmp / "warp-cli.exe"
        fake_bin.write_bytes(b"fake")
        self.app.paths.warp_cli = lambda: fake_bin  # type: ignore[method-assign]
        self.app.settings.update({"warp_proxy_port": 40000})
        self.egress.invalidate()
        state = {"calls": [], "mode": "proxy", "port": 40000, "connected": True}

        def fake_run(bin_path, args, timeout=12.0):
            args = list(args)
            state["calls"].append(args)
            if args == ["registration", "show"]:
                return reg_show
            if args == ["--accept-tos", "registration", "new"]:
                return reg_new
            if args == ["status"]:
                return 0, ("Status update: Connected" if state["connected"] else "Status update: Disconnected"), ""
            if args == ["settings"]:
                if state["mode"] == "proxy":
                    return 0, f"Mode: WarpProxy on port {state['port']}", ""
                return 0, "Mode: Warp with MASQUE", ""
            if args == ["connect"]:
                state["connected"] = True
                return 0, "Success", ""
            if args[:2] == ["proxy", "port"]:
                state["port"] = int(args[2])
                return 0, "Success", ""
            if args == ["mode", "proxy"]:
                state["mode"] = "proxy"
                return 0, "Success", ""
            return 0, "", ""

        def fake_port_open(host, port, timeout=0.6):
            return state["connected"] and state["mode"] == "proxy" and int(port) == state["port"]

        return state, fake_run, fake_port_open

    def _run_prepare(self, fake_run, fake_port_open):
        with mock.patch.object(egress_mod, "run_warp", side_effect=fake_run), mock.patch.object(
            egress_mod, "port_open", side_effect=fake_port_open
        ), mock.patch.object(egress_mod.time, "sleep", return_value=None):
            return self.egress.prepare_warp()

    def test_prepare_warp_registers_unregistered_client(self) -> None:
        state, fake_run, fake_port_open = self._prepare_warp_harness(
            reg_show=(1, "", "Error: registration missing"), reg_new=(0, "Success", "")
        )
        ok, detail = self._run_prepare(fake_run, fake_port_open)
        self.assertTrue(ok)
        self.assertIn("WarpProxy on :40000", detail)
        self.assertIn(["registration", "show"], state["calls"])
        self.assertIn(["--accept-tos", "registration", "new"], state["calls"])
        self.assertNotIn(["mode", "proxy"], state["calls"])
        self.assertTrue(any("Registering Cloudflare WARP client" in e["message"] for e in self.app.events.recent(50)))

    def test_prepare_warp_skips_registration_when_already_registered(self) -> None:
        state, fake_run, fake_port_open = self._prepare_warp_harness(reg_show=(0, "Registration: abc", ""))
        ok, detail = self._run_prepare(fake_run, fake_port_open)
        self.assertTrue(ok)
        self.assertIn(["registration", "show"], state["calls"])
        self.assertNotIn(["--accept-tos", "registration", "new"], state["calls"])
        self.assertFalse(any("Registering Cloudflare WARP client" in e["message"] for e in self.app.events.recent(50)))

    def test_prepare_warp_continues_when_registration_fails(self) -> None:
        state, fake_run, fake_port_open = self._prepare_warp_harness(
            reg_show=(1, "", "Error: no registration"),
            reg_new=(1, "", "Error: registration failed\nError: upstream 429"),
        )
        ok, detail = self._run_prepare(fake_run, fake_port_open)
        self.assertTrue(ok)
        self.assertIn("WarpProxy on :40000", detail)
        self.assertIn(["--accept-tos", "registration", "new"], state["calls"])
        messages = [e["message"] for e in self.app.events.recent(50)]
        self.assertTrue(any("Could not register WARP: Error: upstream 429" in msg for msg in messages))

    def test_ensure_lane_ready_dispatches_to_prepare_warp(self) -> None:
        self.egress.prepare_warp = mock.Mock(return_value=(True, "ready"))  # type: ignore[method-assign]
        ok, detail = self.egress.ensure_lane_ready("warp")
        self.assertTrue(ok)
        self.assertEqual(detail, "ready")
        self.egress.prepare_warp.assert_called_once_with()

    def test_tor_newnym_success_and_failure(self) -> None:
        port = free_port()
        self.app.settings.update({"tor_control_port": port})
        ok, detail = self.egress.tor_newnym()
        self.assertFalse(ok)
        self.assertIn("not listening", detail)

        class TorHandler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                while True:
                    line = self.rfile.readline()
                    if not line:
                        return
                    cmd = line.decode("ascii", "replace").strip()
                    if cmd.startswith("AUTHENTICATE"):
                        self.wfile.write(b"250 OK\r\n")
                    elif cmd == "SIGNAL NEWNYM":
                        self.wfile.write(b"250 OK\r\n")
                    else:
                        self.wfile.write(b"510 Unrecognized command\r\n")
                    self.wfile.flush()

        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), TorHandler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.app.settings.update({"tor_control_port": int(server.server_address[1])})
        ok, detail = self.egress.tor_newnym()
        self.assertTrue(ok)
        self.assertEqual(detail, "Tor circuit rotated (NEWNYM).")

    def test_check_ip_trace_and_fallbacks(self) -> None:
        with mock.patch.object(egress_mod, "http_get_via_proxy") as get:
            get.return_value = (200, "ip=203.0.113.5\nwarp=on\nloc=NO\ncolo=OSL\n")
            info = self.egress.check_ip("http://127.0.0.1:42828", timeout=1.0)
        self.assertTrue(info["ok"])
        self.assertEqual(info["ip"], "203.0.113.5")
        self.assertEqual(info["warp"], "on")
        self.assertEqual(info["loc"], "NO")
        self.assertEqual(info["colo"], "OSL")
        self.assertEqual(info["source"], "cloudflare-trace")
        self.assertIn("cdn-cgi/trace", get.call_args[0][1])

        with mock.patch.object(egress_mod, "http_get_via_proxy") as get:
            get.side_effect = [RuntimeError("trace down"), (200, '{"ip":"198.51.100.9"}')]
            info = self.egress.check_ip("http://127.0.0.1:42828", timeout=1.0)
        self.assertTrue(info["ok"])
        self.assertEqual(info["ip"], "198.51.100.9")
        self.assertEqual(info["source"], "ipify")
        self.assertEqual(info["warp"], "")

        with mock.patch.object(egress_mod, "http_get_via_proxy", side_effect=[RuntimeError("trace down"), RuntimeError("ipify down")]):
            info = self.egress.check_ip("http://127.0.0.1:42828", timeout=1.0)
        self.assertFalse(info["ok"])
        self.assertIn("trace down", info["error"])
        self.assertIn("ipify down", info["error"])


if __name__ == "__main__":
    unittest.main()
