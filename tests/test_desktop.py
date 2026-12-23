"""Tests for the desktop window host, brand icon assets, and CLI defaults."""
from __future__ import annotations

import contextlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from couchhop import __version__, desktop  # noqa: E402
from couchhop.__main__ import build_parser  # noqa: E402

ASSETS = ROOT / "assets"
WEB = SRC / "couchhop" / "web"


class DesktopTests(unittest.TestCase):
    def test_version_is_2_3_1(self) -> None:
        self.assertEqual(__version__, "2.3.1")

    def test_brand_assets_exist_and_match_web_bundle(self) -> None:
        for name in (
            "couchhop.svg",
            "couchhop.ico",
            "couchhop.png",
            "couchhop-512.png",
            "screenshot.png",
            "banner.png",
        ):
            path = ASSETS / name
            self.assertTrue(path.is_file(), f"missing {path}")
            self.assertGreater(path.stat().st_size, 0)
        self.assertEqual((ASSETS / "couchhop.ico").read_bytes(), (WEB / "couchhop.ico").read_bytes())
        self.assertTrue((WEB / "favicon.svg").is_file())

        # The .ico must carry several sizes for Explorer, taskbar and title bar.
        raw = (ASSETS / "couchhop.ico").read_bytes()
        reserved, kind, count = struct.unpack_from("<HHH", raw, 0)
        self.assertEqual((reserved, kind), (0, 1))
        self.assertGreaterEqual(count, 5, "expected a multi-size .ico")

        # Header uses the inline chamfer couch-and-arrow mark and new favicon.
        html = (WEB / "index.html").read_text(encoding="utf-8")
        self.assertIn("/favicon.svg", html)
        self.assertIn("M4 4h28l8 8v28H12l-8-8z", html)
        self.assertIn("Desktop app", html)
        self.assertIn("Inspired by openhop", html)
        self.assertIn("Made by YOGUMMY", html)
        self.assertIn('data-action="open-link"', html)
        self.assertIn('data-target="github"', html)
        self.assertNotIn("feather", html.lower())

    def test_app_icon_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            icon = Path(tmp) / "custom.ico"
            icon.write_bytes(b"icon")
            with mock.patch.dict(os.environ, {"COUCHHOP_ICON": str(icon)}):
                self.assertEqual(desktop.app_icon(), icon)

    def test_app_icon_falls_back_to_bundled_icon(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("COUCHHOP_ICON", None)
            found = desktop.app_icon()
        self.assertIsNotNone(found)
        self.assertEqual(found.name, "couchhop.ico")
        self.assertTrue(found.is_file())

    def test_backend_monitor_stops_after_repeated_misses(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=OSError("down")):
            check = desktop.backend_monitor("http://127.0.0.1:9/", misses=2)
            self.assertFalse(check())
            self.assertTrue(check())

        ok = mock.MagicMock()
        ok.__enter__.return_value.read.return_value = json.dumps({"app": "CouchHop"}).encode()
        with mock.patch("urllib.request.urlopen", return_value=ok):
            check = desktop.backend_monitor("http://127.0.0.1:9/", misses=2)
            self.assertFalse(check())
            self.assertFalse(check())

    def test_run_desktop_window_prefers_webview_then_falls_back(self) -> None:
        with mock.patch.object(desktop, "_run_webview", return_value=True) as webview_mock, mock.patch.object(
            desktop, "_run_app_browser"
        ) as browser_mock:
            desktop.run_desktop_window("http://127.0.0.1:42817/")
        webview_mock.assert_called_once()
        browser_mock.assert_not_called()

        with mock.patch.object(desktop, "_run_webview", return_value=False), mock.patch.object(
            desktop, "_run_app_browser", return_value=True
        ) as browser_mock:
            desktop.run_desktop_window("http://127.0.0.1:42817/", profile_dir=Path("profile"))
        browser_mock.assert_called_once()

        with mock.patch.object(desktop, "_run_webview", return_value=False), mock.patch.object(
            desktop, "_run_app_browser", return_value=False
        ):
            with self.assertRaises(RuntimeError):
                desktop.run_desktop_window("http://127.0.0.1:42817/")

    def test_cli_defaults_to_window_and_accepts_headless_aliases(self) -> None:
        parser = build_parser()
        self.assertFalse(parser.parse_args([]).headless)
        for flag in ("--headless", "--no-window", "--no-browser"):
            self.assertTrue(parser.parse_args([flag]).headless)
        args = parser.parse_args(["--ui-port", "50000", "--proxy-port", "50001"])
        self.assertEqual((args.ui_port, args.proxy_port), (50000, 50001))

    def test_main_attaches_window_to_existing_backend(self) -> None:
        from couchhop import __main__ as entry

        calls: dict[str, object] = {}

        def fake_run(url: str, **kwargs: object) -> None:
            calls["url"] = url
            calls["icon"] = kwargs.get("icon")

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(entry, "_port_free", return_value=False), mock.patch.object(
                entry, "_existing_couchhop", return_value={"app": "CouchHop", "version": "2.1.0"}
            ), mock.patch.object(entry, "run_desktop_window", side_effect=fake_run), mock.patch.object(
                entry, "app_icon", return_value=Path("icon.ico")
            ), mock.patch.object(entry, "backend_monitor", return_value=lambda: False), mock.patch.object(
                entry, "Paths"
            ) as paths_cls:
                paths_cls.return_value.data_dir.return_value = Path(tmp)
                with contextlib.redirect_stdout(io.StringIO()):
                    rc = entry.main([])
        self.assertEqual(rc, 0)
        self.assertEqual(calls["url"], "http://127.0.0.1:42817/")
        self.assertEqual(calls["icon"], Path("icon.ico"))

    def test_main_headless_attach_does_not_open_window(self) -> None:
        from couchhop import __main__ as entry

        with mock.patch.object(entry, "_port_free", return_value=False), mock.patch.object(
            entry, "_existing_couchhop", return_value={"app": "CouchHop"}
        ), mock.patch.object(entry, "run_desktop_window") as webview_mock:
            with contextlib.redirect_stdout(io.StringIO()):
                rc = entry.main(["--headless"])
        self.assertEqual(rc, 0)
        webview_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
