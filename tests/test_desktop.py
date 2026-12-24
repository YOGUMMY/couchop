"""Tests for the desktop window host, tray controller, startup CLI, and brand assets."""
from __future__ import annotations

import contextlib
import io
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from couchhop import __version__, desktop, tray  # noqa: E402
from couchhop.__main__ import build_parser  # noqa: E402
from tests.support import FakeStartupRegistry, TempEnvTestCase  # noqa: E402

ASSETS = ROOT / "assets"
WEB = SRC / "couchhop" / "web"


class FakeTray:
    def __init__(self, *, start_ok: bool = True, notify_ok: bool = True) -> None:
        self.start_ok = start_ok
        self.notify_ok = notify_ok
        self.kwargs: dict[str, object] = {}
        self.started = 0
        self.stopped = 0
        self.notifications: list[tuple[str, str, str]] = []
        self.alive = False

    def start(self) -> bool:
        self.started += 1
        if self.start_ok:
            self.alive = True
        return self.start_ok

    def stop(self) -> None:
        self.stopped += 1
        self.alive = False

    def notify(self, title: str, message: str, tone: str = "info") -> bool:
        self.notifications.append((title, message, tone))
        return self.notify_ok


class FakePopup:
    def __init__(self, *, start_ok: bool = True) -> None:
        self.start_ok = start_ok
        self.kwargs: dict[str, object] = {}
        self.started = 0
        self.stopped = 0
        self.alive = False
        self.notices: list[tuple[str, str, str]] = []
        self.hop_events: list[tuple] = []

    def start(self) -> bool:
        self.started += 1
        if self.start_ok:
            self.alive = True
        return self.start_ok

    def stop(self) -> None:
        self.stopped += 1
        self.alive = False

    def notify(self, title: str, message: str, tone: str = "info") -> bool:
        self.notices.append((title, message, tone))
        return self.alive

    def hop_begin(self, lane: str = "warp") -> bool:
        self.hop_events.append(("begin", lane))
        return self.alive

    def hop_progress(self, fraction=None) -> bool:
        self.hop_events.append(("progress", fraction))
        return self.alive

    def hop_finish(self, ok: bool, lane: str = "warp", ip: str = "", detail: str = "") -> bool:
        self.hop_events.append(("finish", ok, lane, ip, detail))
        return self.alive


class FakeWindow:
    def __init__(self) -> None:
        self.hidden = 0
        self.shown = 0
        self.restored = 0
        self.destroyed = 0
        self.closed = 0
        self.js: list[str] = []

    def hide(self) -> None:
        self.hidden += 1

    def show(self) -> None:
        self.shown += 1

    def restore(self) -> None:
        self.restored += 1

    def destroy(self) -> None:
        self.destroyed += 1

    def close(self) -> None:
        self.closed += 1

    def evaluate_js(self, code: str) -> None:
        self.js.append(code)


class FakeSettings(dict):
    def get(self, key, default=None):  # type: ignore[override]
        return super().get(key, default)


class FakeApp:
    def __init__(self, **settings: object) -> None:
        base = {"run_in_background": True, "start_on_login": False, "notifications_enabled": True}
        base.update(settings)
        self.settings = FakeSettings(base)
        self.notifier = None
        self.popup = None
        self.shutdown = False
        self._event = threading.Event()

    def set_notifier(self, fn) -> None:
        self.notifier = fn

    def set_popup(self, popup) -> None:
        self.popup = popup

    def request_shutdown(self) -> None:
        self.shutdown = True
        self._event.set()

    def wait_for_shutdown(self, timeout=None) -> bool:
        return self._event.wait(timeout)


def wait_until(predicate, timeout: float = 2.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class DesktopTests(unittest.TestCase):
    def test_version_is_2_6_0(self) -> None:
        self.assertEqual(__version__, "2.6.0")

    def test_custom_window_chrome_is_rounded_and_has_no_maximize(self) -> None:
        html = (WEB / "index.html").read_text(encoding="utf-8")
        js = (WEB / "app.js").read_text(encoding="utf-8")
        css = (WEB / "app.css").read_text(encoding="utf-8")
        py = (SRC / "couchhop" / "desktop.py").read_text(encoding="utf-8")

        # Title bar exposes only minimize and close; no maximize/fullscreen path.
        self.assertIn('id="win-min"', html)
        self.assertIn('id="win-close"', html)
        self.assertNotIn("win-max", html)
        self.assertNotIn("win-max", js)
        self.assertNotIn("toggle_maximize", js)
        self.assertNotIn("toggle_maximize", py)
        self.assertNotIn("toggleMaximizeWindow", js)
        self.assertNotIn("is-maximized", js)
        self.assertNotIn("is-maximized", css)
        self.assertNotIn("_prepare_maximize", py)
        self.assertNotIn("move_window", py)
        public_bridge = sorted(name for name in vars(desktop.WindowChromeBridge) if not name.startswith("_"))
        self.assertEqual(
            public_bridge,
            ["begin_drag", "begin_resize", "close_window", "get_window_state", "minimize_window", "set_window_size"],
        )

        # Rounded corners are owned by Windows 11's native DWM compositor:
        # anti-aliased alpha clipping with no window region, no outline/rim, and
        # no duplicate SVG/CSS radius that could leave a halo inside the clip.
        self.assertNotIn("frame-edge", html)
        self.assertNotIn("frame-edge", css)
        self.assertNotIn("frame-edge", js)
        self.assertNotIn("<polyline", html)
        self.assertNotIn("--frame-radius", css)
        self.assertNotIn("--frame-cut", css)
        titlebar_block = css.split("body.has-titlebar .titlebar {", 1)[1].split("}", 1)[0]
        self.assertNotIn("clip-path", titlebar_block)
        self.assertNotIn("border-radius", titlebar_block)
        self.assertIn('id="frame-accent-top"', html)
        self.assertIn('id="frame-accent-left"', html)
        self.assertNotIn('edge.setAttribute("rx"', js)
        self.assertIn("const corner = 8;", js)
        self.assertNotIn("_FRAME_RADIUS_CSS", py)
        self.assertNotIn("_apply_rounded_region", py)
        self.assertNotIn("CreateRoundRectRgn", py)
        self.assertNotIn("SetWindowRgn", py)
        self.assertNotIn("CreatePolygonRgn", py)
        self.assertNotIn("_apply_chamfer_region", py)
        # DWM owns the native rounded outline and suppresses the 1px border rim;
        # the Mica system backdrop is off so transparent corners stay clear.
        self.assertIn("(33, 2)", py)  # DWMWCP_ROUND
        self.assertNotIn("(33, 1)", py)
        self.assertIn("(34, 0xFFFFFFFE)", py)  # DWMWA_COLOR_NONE
        self.assertIn("(38, 1)", py)  # DWMWA_SYSTEMBACKDROP_TYPE = DWMSBT_NONE
        self.assertNotIn("0x003C202A", py)
        self.assertNotIn("(38, 2)", py)
        self.assertIn("MaximizeBox = False", py)
        self.assertIn("FormWindowState.Maximized", py)

        # In-page brand is hidden when the desktop title bar is active.
        self.assertIn("body.has-titlebar .brand { display: none; }", css)
        self.assertIn('class="titlebar-brand"', html)
        self.assertIn('<span class="titlebar-name">CouchHop</span>', html)
        self.assertIn('<span class="titlebar-sub">for OpenCode</span>', html)
        self.assertIn("OpenCode Control Center", html)

        # View switch and settings dock into the compact hero; Advanced grows.
        self.assertIn('id="overview-hero-body"', html)
        self.assertIn('id="overview-hero-dock"', html)
        self.assertIn('id="overview-facts"', html)
        self.assertIn('id="overview-actions"', html)
        self.assertIn('class="overview-extra"', html)
        self.assertIn('id="overview-recent"', html)
        self.assertIn('class="topbar-rail"', html)
        self.assertIn('id="btn-settings"', html)
        self.assertIn('class="view-switch"', html)
        self.assertNotIn('id="overview-bell-slot"', html)
        self.assertNotIn("overview-bottom", html)
        self.assertIn("overview-hero-dock", js)
        self.assertIn("overview-hero-body", js)
        self.assertIn("syncOverviewLayout", js)
        self.assertIn("for (const el of items)", js)
        self.assertIn("set_window_size", js)
        self.assertIn("VIEW_SIZES", js)
        self.assertIn('body.has-titlebar[data-view="simple"] .topbar { display: none; }', css)
        self.assertIn(".ov-hero-dock", css)
        self.assertNotIn(".overview-bell-slot", css)
        self.assertNotIn(".ov-status", css)
        self.assertNotIn(".ov-status", js)
        self.assertNotIn("Simple view — overview", html)
        self.assertNotIn("Simple view — overview", js)

        # App-wide scrollbars stay hidden while panes remain scrollable.
        self.assertIn("* { scrollbar-width: none; -ms-overflow-style: none; }", css)
        self.assertIn("*::-webkit-scrollbar { width: 0; height: 0; display: none; }", css)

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

        # Edge's fileicon service needs uncompressed BMP entries for 16-128px;
        # only the 256px frame should be PNG-compressed.
        sizes = set()
        for i in range(count):
            w, h, _cc, _res, _planes, _bpp, size, offset = struct.unpack_from(
                "<BBBBHHII", raw, 6 + i * 16
            )
            w = w or 256
            h = h or 256
            sizes.add((w, h))
            blob = raw[offset:offset + size]
            if w >= 256:
                self.assertTrue(blob.startswith(b"\x89PNG\r\n\x1a\n"), "256px icon should be PNG")
            else:
                self.assertEqual(struct.unpack_from("<I", blob, 0)[0], 40, f"{w}px icon should be BMP")
        self.assertEqual(sizes, {(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)})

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

    def test_ui_uses_native_popups_and_background_settings(self) -> None:
        html = (WEB / "index.html").read_text(encoding="utf-8")
        js = (WEB / "app.js").read_text(encoding="utf-8")
        css = (WEB / "app.css").read_text(encoding="utf-8")
        popup_py = (SRC / "couchhop" / "popup.py").read_text(encoding="utf-8")

        # Clickable bell/notification UI is gone; client results relay to native popups.
        for marker in (
            'id="overview-hero-dock"',
            'id="overview-facts"',
            'id="overview-actions"',
            'id="overview-recent"',
            'id="btn-settings"',
            'data-action="set-view"',
        ):
            self.assertIn(marker, html)
        for gone in (
            'id="btn-notifications"',
            'data-action="notifications"',
            'id="bell-badge"',
            'class="bell-wrap"',
            "notification-toast",
        ):
            self.assertNotIn(gone, html)
        for marker in (
            '"/api/notify"',
            "function toast(",
            "Desktop popups",
            "Background &amp; notifications",
            "Desktop & startup",
            "start_on_login",
            "run_in_background",
            "notifications_enabled",
            "window.couchhopOpenSettings",
            "renderOverview",
            "openSettingsModal",
        ):
            self.assertIn(marker, js)
        for gone in (
            "/api/notifications/read",
            "/api/notifications/clear",
            "openNotificationsModal",
            "renderNotificationsModal",
            "syncBell",
            "syncNotifications",
            "markNotificationsRead",
            "clearNotifications",
            "toast-stack",
            "notify-item",
            "overview-controls",
            "ov-kicker",
        ):
            self.assertNotIn(gone, js)
        for gone in (
            ".bell-wrap",
            ".bell-badge",
            ".bell-btn",
            ".notify-item",
            ".notify-chip",
            ".toast-stack",
            ".toast {",
            ".overview-controls",
            ".ov-kicker",
        ):
            self.assertNotIn(gone, css)
        for marker in (
            ".ov-hero-dock",
            ".overview-recent",
            ".ov-feed-row",
            ".switch {",
            "@media (prefers-reduced-motion: reduce)",
        ):
            self.assertIn(marker, css)
        # Warm coffee palette replaces graphite.
        self.assertIn("--muted: #ad9c88", css)
        self.assertIn("--bg: #18130f", css)
        self.assertIn("--accent: #e8a25f", css)

        # Native popup notifier module owns animation, progress and the ding.
        for marker in (
            "class PopupNotifier",
            "def notify(",
            "def hop_begin(",
            "def hop_progress(",
            "def hop_finish(",
            "def build_ding_wav(",
            "def play_ding(",
            "UpdateLayeredWindow",
        ):
            self.assertIn(marker, popup_py)
        self.assertNotIn("Shell_NotifyIcon", popup_py)

        # Minimal two-view layout: compact overview by default, advanced on demand.
        self.assertIn('data-view="simple"', html)
        self.assertIn('id="overview-panel"', html)
        self.assertIn('data-action="set-view"', html)
        self.assertIn('data-view="advanced"', html)
        self.assertIn('id="advanced-view"', html)
        self.assertIn("couchhop.view.v1", js)
        self.assertIn("applyView", js)
        self.assertIn("renderOverview", js)
        self.assertIn('body[data-view="simple"] .advanced-view', css)
        # The former bright amber brand color must not remain in the UI bundle.
        for blob in (html, js, css):
            self.assertNotIn("#f2b318", blob.lower())
        self.assertNotIn("#f2b318", (WEB / "favicon.svg").read_text(encoding="utf-8").lower())
        # Keep the UI asset local-only: no external resources in the shell.
        self.assertNotIn("http://", html.replace("http://www.w3.org", ""))
        self.assertNotIn("https://", html)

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
            controller = desktop.DesktopController(mode="webview", hidden_start=True)
            desktop.run_desktop_window(
                "http://127.0.0.1:42817/",
                profile_dir=Path("profile"),
                hidden=True,
                controller=controller,
            )
        browser_mock.assert_called_once()
        self.assertIs(browser_mock.call_args.kwargs["controller"], controller)
        self.assertTrue(browser_mock.call_args.kwargs["hidden"])
        self.assertEqual(browser_mock.call_args.kwargs["profile_dir"], Path("profile"))

        with mock.patch.object(desktop, "_run_webview", return_value=False) as webview_mock, mock.patch.object(
            desktop, "_run_app_browser", return_value=False
        ):
            with self.assertRaises(RuntimeError):
                desktop.run_desktop_window("http://127.0.0.1:42817/")
        self.assertTrue(webview_mock.call_args.kwargs["hidden"] is False)
        self.assertIsNone(webview_mock.call_args.kwargs["controller"])

    def test_cli_defaults_to_window_and_accepts_headless_aliases(self) -> None:
        parser = build_parser()
        self.assertFalse(parser.parse_args([]).headless)
        self.assertFalse(parser.parse_args([]).background)
        self.assertTrue(parser.parse_args(["--background"]).background)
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

    def test_main_background_attach_to_existing_backend_is_silent_noop(self) -> None:
        from couchhop import __main__ as entry

        with mock.patch.object(entry, "_port_free", return_value=False), mock.patch.object(
            entry, "_existing_couchhop", return_value={"app": "CouchHop"}
        ), mock.patch.object(entry, "run_desktop_window") as webview_mock, contextlib.redirect_stdout(io.StringIO()):
            rc = entry.main(["--background"])
        self.assertEqual(rc, 0)
        webview_mock.assert_not_called()

    def test_main_version_flag_prints_version_without_starting(self) -> None:
        from couchhop import __main__ as entry

        buf = io.StringIO()
        with mock.patch.object(entry, "CouchHopApp") as app_cls, contextlib.redirect_stdout(buf):
            rc = entry.main(["--version"])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), f"CouchHop {__version__}")
        app_cls.assert_not_called()


class DesktopControllerTests(unittest.TestCase):
    def _controller(self, app: FakeApp | None = None, *, mode: str = "webview", hidden_start: bool = False, **tray_kwargs):
        app = app or FakeApp()
        trays: list[FakeTray] = []
        factory_kwargs: dict[str, object] = {}

        def factory(**kwargs):
            factory_kwargs.update(kwargs)
            tray_obj = FakeTray(**tray_kwargs)
            tray_obj.kwargs = dict(kwargs)
            trays.append(tray_obj)
            return tray_obj

        controller = desktop.DesktopController(
            app,
            tray_factory=factory,
            icon=Path("icon.ico"),
            mode=mode,
            hidden_start=hidden_start,
        )
        return controller, app, trays, factory_kwargs

    def test_headless_status_is_static(self) -> None:
        controller, _app, _trays, _kwargs = self._controller(mode="headless")
        self.assertEqual(
            controller.status(),
            {"mode": "headless", "tray": False, "window": False, "background": False, "quitting": False},
        )
        self.assertTrue(controller.start_tray())  # factory still works, status stays headless
        self.assertEqual(controller.status()["mode"], "headless")
        self.assertFalse(controller.status()["tray"])

    def test_start_tray_registers_notifier_and_status(self) -> None:
        controller, app, trays, kwargs = self._controller()
        self.assertEqual(controller.status()["tray"], False)
        self.assertTrue(controller.start_tray())
        self.assertEqual(len(trays), 1)
        t = trays[0]
        self.assertEqual((t.started, t.alive), (1, True))
        self.assertEqual(kwargs["icon_path"], Path("icon.ico"))
        for name in ("on_open", "on_settings", "on_quit"):
            self.assertTrue(callable(kwargs[name]))
        self.assertEqual(app.notifier, t.notify)
        status = controller.status()
        self.assertEqual(status, {"mode": "webview", "tray": True, "window": False, "background": True, "quitting": False})
        # Calling again reuses the live tray.
        self.assertTrue(controller.start_tray())
        self.assertEqual(len(trays), 1)
        self.assertEqual(t.started, 1)

        controller.stop_tray()
        self.assertEqual((t.stopped, t.alive), (1, False))
        self.assertIsNone(app.notifier)
        self.assertFalse(controller.status()["tray"])
        self.assertFalse(controller.tray_alive)

    def test_tray_start_failure_is_reported(self) -> None:
        controller, app, trays, _kwargs = self._controller(start_ok=False)
        self.assertFalse(controller.start_tray())
        self.assertEqual(len(trays), 1)
        self.assertEqual(trays[0].stopped, 1)
        self.assertIsNone(app.notifier)
        self.assertFalse(controller.tray_alive)

        class BoomTray:
            def start(self):
                raise RuntimeError("boom")

            def stop(self):
                raise RuntimeError("stop boom")

        def boom_factory(**kwargs):
            return BoomTray()

        controller2 = desktop.DesktopController(app, tray_factory=boom_factory)
        self.assertFalse(controller2.start_tray())
        self.assertFalse(controller2.tray_alive)

    def test_hidden_start_and_show_and_close_to_tray(self) -> None:
        controller, app, trays, kwargs = self._controller(hidden_start=True)
        self.assertTrue(controller.hidden)
        self.assertTrue(controller.start_tray())
        window = FakeWindow()
        controller.attach_window(window, visible=True)
        self.assertFalse(controller.hidden)
        status = controller.status()
        self.assertEqual((status["tray"], status["window"], status["background"]), (True, True, False))

        # Closing the window hides it to the tray when background is enabled.
        self.assertFalse(controller.on_closing())
        self.assertTrue(wait_until(lambda: window.hidden == 1))
        self.assertTrue(controller.hidden)
        status = controller.status()
        self.assertEqual((status["window"], status["background"]), (False, True))
        self.assertIsNone(controller.consume_reopen())

        # Tray "Open" shows the window again.
        open_cb = kwargs["on_open"]
        open_cb()
        self.assertTrue(wait_until(lambda: window.shown == 1 and window.restored >= 1))
        self.assertFalse(controller.hidden)
        status = controller.status()
        self.assertEqual((status["window"], status["background"]), (True, False))

        # Tray "Settings" shows and asks the UI to open the settings modal.
        controller.on_closing()
        self.assertTrue(wait_until(lambda: window.hidden == 2))
        settings_cb = kwargs["on_settings"]
        settings_cb()
        self.assertTrue(wait_until(lambda: window.shown == 2 and bool(window.js)))
        self.assertIn("window.couchhopOpenSettings", window.js[-1])

        # Tray "Quit" requests application shutdown and clears background state.
        quit_cb = kwargs["on_quit"]
        quit_cb()
        self.assertTrue(wait_until(lambda: app.shutdown))
        self.assertTrue(controller.quitting)
        self.assertFalse(controller.status()["background"])
        self.assertEqual(trays[0].alive, True)

    def test_closing_without_background_lets_window_close(self) -> None:
        controller, app, _trays, _kwargs = self._controller()
        self.assertTrue(controller.start_tray())
        window = FakeWindow()
        controller.attach_window(window, visible=True)
        app.settings["run_in_background"] = False
        self.assertTrue(controller.on_closing())
        self.assertEqual(window.hidden, 0)
        self.assertFalse(controller.hidden)
        status = controller.status()
        self.assertEqual((status["window"], status["background"]), (False, False))

        # Without a tray, background mode still lets the close happen.
        controller2, app2, trays2, _kwargs2 = self._controller()
        controller2.attach_window(FakeWindow(), visible=True)
        self.assertTrue(controller2.on_closing())
        self.assertEqual(controller2.status()["window"], False)

    def test_on_closing_when_quitting_lets_window_close(self) -> None:
        controller, _app, _trays, _kwargs = self._controller()
        controller.start_tray()
        window = FakeWindow()
        controller.attach_window(window, visible=True)
        controller.request_quit()
        self.assertTrue(controller.quitting)
        self.assertTrue(controller.on_closing())
        self.assertEqual(window.hidden, 0)
        self.assertEqual(controller.status()["window"], False)

    def test_show_when_visible_restores_without_changing_state(self) -> None:
        controller, _app, _trays, _kwargs = self._controller()
        controller.start_tray()
        window = FakeWindow()
        controller.attach_window(window, visible=True)
        controller.show()
        self.assertEqual(window.restored, 1)
        self.assertEqual((window.shown, window.hidden), (0, 0))
        self.assertTrue(controller.status()["window"])

        # Hidden but alive window is shown + restored.
        controller2, _app2, _trays2, _kwargs2 = self._controller()
        controller2.start_tray()
        window2 = FakeWindow()
        controller2.attach_window(window2, visible=True)
        self.assertFalse(controller2.on_closing())
        self.assertTrue(wait_until(lambda: window2.hidden == 1))
        controller2.show()
        self.assertEqual((window2.shown, window2.restored), (1, 1))
        self.assertTrue(controller2.status()["window"])

        # show() on a closed (not alive) window is a safe no-op.
        controller2.mark_window_closed()
        controller2.show()
        self.assertFalse(controller2.status()["window"])

    def test_close_window_and_request_quit(self) -> None:
        controller, app, _trays, _kwargs = self._controller()
        window = FakeWindow()
        controller.attach_window(window, visible=True)
        controller.close_window()
        self.assertEqual(window.destroyed, 1)
        self.assertTrue(controller.quitting)
        self.assertEqual(controller.status()["window"], False)
        self.assertFalse(app.shutdown)

        controller2, app2, _trays2, _kwargs2 = self._controller()
        controller2.request_quit()
        self.assertTrue(controller2.quitting)
        self.assertTrue(app2.shutdown)

    def test_browser_mode_reopen_flow(self) -> None:
        app = FakeApp()
        controller = desktop.DesktopController(app, mode="browser")
        self.assertEqual(controller.status()["mode"], "browser")
        launched: list[str] = []
        window = FakeWindow()
        controller.set_browser("http://127.0.0.1:42817/", launcher=launched.append)
        controller.attach_window(window, visible=True)

        controller.open_settings()
        self.assertEqual(window.closed, 1)
        self.assertEqual(launched, [])
        self.assertEqual(controller.consume_reopen(), "#settings")
        self.assertIsNone(controller.consume_reopen())

        # Hidden browser window: "open" queues a plain reopen.
        controller.mark_window_hidden()
        self.assertTrue(controller.hidden)
        self.assertFalse(controller.status()["window"])
        controller.show()
        self.assertEqual(controller.consume_reopen(), "")

        # Settings requested while the browser window is gone just queues "#settings".
        controller.open_settings()
        self.assertEqual(controller.consume_reopen(), "#settings")

        # show() on an already-visible browser window is a no-op.
        window2 = FakeWindow()
        controller.attach_window(window2, visible=True)
        controller.show()
        self.assertEqual((window2.restored, window2.shown), (0, 0))
        self.assertIsNone(controller.consume_reopen())

    def test_tray_launch_requests_first_window_lazily(self) -> None:
        controller, _app, _trays, _kwargs = self._controller()
        self.assertTrue(controller.start_tray())
        self.assertFalse(controller.wait_for_show(0))
        controller.enable_tray_launch()
        controller.show()
        self.assertTrue(controller.wait_for_show(0))
        self.assertFalse(controller.status()["window"])
        self.assertTrue(controller.consume_show_request())
        self.assertFalse(controller.wait_for_show(0))
        self.assertFalse(controller.consume_show_request())
        # After the lazy request is consumed, show() without a window is a no-op.
        controller.show()
        self.assertFalse(controller.wait_for_show(0))

    def test_tray_launch_settings_records_reopen_suffix(self) -> None:
        controller, _app, _trays, _kwargs = self._controller()
        controller.start_tray()
        controller.enable_tray_launch()
        controller.open_settings()
        self.assertTrue(controller.wait_for_show(0))
        self.assertEqual(controller.consume_reopen(), "#settings")
        self.assertIsNone(controller.consume_reopen())
        self.assertTrue(controller.consume_show_request())

    def test_notifier_starts_independently_binds_app_and_stops_cleanly(self) -> None:
        app = FakeApp()
        created: list[FakePopup] = []

        def popup_factory(**kwargs):
            popup = FakePopup()
            popup.kwargs = dict(kwargs)
            created.append(popup)
            return popup

        controller = desktop.DesktopController(app, popup_factory=popup_factory, mode="webview")
        self.assertFalse(controller.notifier_alive)
        self.assertTrue(controller.start_notifier())
        self.assertEqual(len(created), 1)
        p = created[0]
        self.assertEqual((p.started, p.alive), (1, True))
        self.assertTrue(callable(p.kwargs["on_click"]))
        self.assertTrue(controller.notifier_alive)
        self.assertEqual(app.notifier, p.notify)
        self.assertIs(app.popup, p)

        # Starting again reuses the live popup while it is alive.
        self.assertTrue(controller.start_notifier())
        self.assertEqual(len(created), 1)
        self.assertEqual(p.started, 1)

        controller.stop_notifier()
        self.assertEqual((p.stopped, p.alive), (1, False))
        self.assertFalse(controller.notifier_alive)
        self.assertIsNone(app.notifier)
        self.assertIsNone(app.popup)
        # Stopping twice and starting from empty is harmless.
        controller.stop_notifier()

    def test_start_notifier_failure_is_reported_and_cleaned_up(self) -> None:
        app = FakeApp()
        popups: list[FakePopup] = []

        def failing_factory(**kwargs):
            popup = FakePopup(start_ok=False)
            popups.append(popup)
            return popup

        controller = desktop.DesktopController(app, popup_factory=failing_factory, mode="webview")
        self.assertFalse(controller.start_notifier())
        self.assertEqual(len(popups), 1)
        self.assertEqual((popups[0].started, popups[0].stopped), (1, 1))
        self.assertFalse(controller.notifier_alive)
        self.assertIsNone(app.notifier)
        self.assertIsNone(app.popup)

        class BoomPopup:
            def start(self):
                raise RuntimeError("gdi+ unavailable")

            def stop(self):
                raise RuntimeError("teardown boom")

        controller2 = desktop.DesktopController(app, popup_factory=lambda **kw: BoomPopup(), mode="webview")
        self.assertFalse(controller2.start_notifier())
        self.assertFalse(controller2.notifier_alive)
        controller2.stop_notifier()

        def boom_factory(**kw):
            raise RuntimeError("no thread")

        controller3 = desktop.DesktopController(app, popup_factory=boom_factory, mode="webview")
        self.assertFalse(controller3.start_notifier())
        self.assertFalse(controller3.notifier_alive)

    def test_notifier_supersedes_tray_for_event_alerts(self) -> None:
        app = FakeApp()
        popup = FakePopup()
        controller = desktop.DesktopController(
            app,
            tray_factory=lambda **kwargs: FakeTray(),
            popup_factory=lambda **kwargs: popup,
            mode="webview",
        )
        self.assertTrue(controller.start_tray())
        self.assertTrue(controller.start_notifier())
        self.assertEqual(app.notifier, popup.notify)
        self.assertTrue(app.notifier("Free limit detected", "Limit hit", "warn"))
        self.assertEqual(popup.notices, [("Free limit detected", "Limit hit", "warn")])
        controller.stop_notifier()
        controller.stop_tray()
        self.assertIsNone(app.notifier)

    def test_tray_launch_applies_to_browser_mode_only_when_window_is_absent(self) -> None:
        controller = desktop.DesktopController(FakeApp(), mode="browser")
        launched: list[str] = []
        controller.set_browser("http://127.0.0.1:42817/", launcher=launched.append)
        controller.enable_tray_launch()
        controller.open_settings()
        self.assertTrue(controller.wait_for_show(0))
        self.assertEqual(controller.consume_reopen(), "#settings")
        self.assertTrue(controller.consume_show_request())
        self.assertEqual(launched, [])

        # A live webview window takes the normal show path, never the lazy one.
        live, _app, _trays, _kwargs = self._controller()
        window = FakeWindow()
        live.attach_window(window, visible=True)
        live.enable_tray_launch()
        live.show()
        self.assertFalse(live.wait_for_show(0))
        self.assertEqual(window.restored, 1)

        # Headless mode never wakes a lazy window.
        headless = desktop.DesktopController(FakeApp(), mode="headless")
        headless.enable_tray_launch()
        headless.show()
        self.assertFalse(headless.wait_for_show(0))


class AppDesktopWiringTests(TempEnvTestCase):
    def test_app_snapshot_reports_controller_desktop_status(self) -> None:
        app = self.make_app(startup_registry=FakeStartupRegistry())
        self.assertEqual(
            app.desktop_status(),
            {"mode": "headless", "tray": False, "window": False, "background": False, "quitting": False},
        )
        tray_obj = FakeTray()
        controller = desktop.DesktopController(
            app,
            tray_factory=lambda **kwargs: tray_obj,
            mode="webview",
        )
        self.assertTrue(controller.start_tray())
        app.set_desktop(controller)
        snap = app.snapshot()
        self.assertEqual(snap["app"]["desktop"], controller.status())
        self.assertEqual(snap["app"]["desktop"]["mode"], "webview")
        self.assertTrue(snap["app"]["desktop"]["tray"])

        class Broken:
            def status(self):
                raise RuntimeError("boom")

        app.set_desktop(Broken(), mode="browser")
        self.assertEqual(
            app.desktop_status(),
            {"mode": "browser", "tray": False, "window": False, "background": False, "quitting": False},
        )

    def test_app_notifier_reaches_tray_on_free_limit(self) -> None:
        app = self.make_app(startup_registry=FakeStartupRegistry())
        tray_obj = FakeTray()
        controller = desktop.DesktopController(app, tray_factory=lambda **kwargs: tray_obj, mode="webview")
        self.assertTrue(controller.start_tray())
        app.set_desktop(controller)
        app.events.emit("warn", "opencode", "Free limit hit in “Chat A” (back around 12:00).")
        self.assertEqual(
            tray_obj.notifications,
            [("Free limit detected", "Free limit hit in “Chat A” (back around 12:00).", "warn")],
        )
        snap = app.snapshot()["notifications"]
        self.assertTrue(snap["native"])
        self.assertTrue(snap["items"][0]["native"])
        controller.stop_tray()
        self.assertFalse(app.snapshot()["notifications"]["native"])

    def test_app_notify_desktop_titles_and_tones(self) -> None:
        app = self.make_app(startup_registry=FakeStartupRegistry())
        self.assertEqual(app.notify_desktop("No popup yet"), {"ok": False, "message": "Desktop popups are not running."})

        popup = FakePopup()
        popup.start()
        app.set_popup(popup)
        cases = [
            ("Saved the settings.", "info", "CouchHop"),
            ("Copied the chat ID.", "ok", "Done"),
            ("WARP is still connecting.", "warn", "Heads up"),
            ("Could not open the link.", "error", "Something went wrong"),
            ("Unknown tone falls back.", "LOUD", "CouchHop"),
        ]
        for message, tone, title in cases:
            result = app.notify_desktop(f"  {message}  ", tone)
            self.assertEqual(result, {"ok": True, "message": "Popup queued."})
            self.assertEqual(popup.notices[-1], (title, message, tone if tone in ("info", "ok", "warn", "error") else "info"))

        self.assertEqual(app.notify_desktop("   ", "ok"), {"ok": False, "message": "Message is required."})

        app.settings.update({"notifications_enabled": False})
        self.assertEqual(
            app.notify_desktop("Quiet please", "ok"),
            {"ok": False, "message": "Desktop popups are disabled."},
        )
        self.assertEqual(len(popup.notices), len(cases))
        app.settings.update({"notifications_enabled": True})

        popup.alive = False  # notify() returns False once the popup thread is gone
        self.assertEqual(app.notify_desktop("Gone", "ok"), {"ok": False, "message": "Desktop popup could not be queued."})
        app.set_popup(None)
        self.assertEqual(app.notify_desktop("Gone again"), {"ok": False, "message": "Desktop popups are not running."})

    def test_app_notification_center_dispatches_to_popup_notifier(self) -> None:
        app = self.make_app(startup_registry=FakeStartupRegistry())
        popup = FakePopup()
        popup.start()
        controller = desktop.DesktopController(
            app,
            popup_factory=lambda **kwargs: popup,
            tray_factory=lambda **kwargs: FakeTray(),
            mode="webview",
        )
        self.assertTrue(controller.start_notifier())
        app.events.emit("warn", "opencode", "Free limit hit in “Chat A” (back around 12:00).")
        self.assertEqual(
            popup.notices,
            [("Free limit detected", "Free limit hit in “Chat A” (back around 12:00).", "warn")],
        )
        # Egress hop outcomes are owned by the popup's hop lifecycle, not a second notice.
        app.events.emit("ok", "egress", "Egress hopped: 198.51.100.1 → 203.0.113.9")
        self.assertEqual(len(popup.notices), 1)
        controller.stop_notifier()


class MainStartupAndBackgroundTests(unittest.TestCase):
    def _run_main(
        self,
        argv: list[str],
        *,
        settings: dict | None = None,
        show_on_wait: bool = True,
        shutdown_after: int | None = None,
        reopen_suffix: str | None = None,
    ):
        from couchhop import __main__ as entry

        events: list[tuple[str, str, str]] = []
        instances: dict[str, object] = {}

        class FakeCliApp:
            def __init__(self, paths=None, ui_port=None, proxy_port=None, startup_registry=None) -> None:
                self.paths = paths
                self.ui_port = ui_port
                self.proxy_port = proxy_port or 51001
                base = {"run_in_background": True, "start_on_login": False}
                base.update(settings or {})
                self.settings = FakeSettings(base)
                self.startup_registry = startup_registry or object()
                self.proxy = SimpleNamespace(port=self.proxy_port)
                self.started = False
                self.stopped = False
                self.wait_calls = 0
                self.shutdown_after = shutdown_after

                class _Events:
                    def emit(self, level, kind, message, **data):
                        events.append((level, kind, message))

                self.events = _Events()
                instances["app"] = self

            def set_desktop(self, controller, mode=None) -> None:
                self.desktop = controller

            def start(self) -> None:
                self.started = True

            def stop(self) -> None:
                self.stopped = True

            def wait_for_shutdown(self, timeout=None) -> bool:
                self.wait_calls += 1
                if self.shutdown_after is None:
                    return False
                return self.wait_calls >= int(self.shutdown_after)

        class FakeController:
            def __init__(self, app=None, icon=None, **kwargs) -> None:
                self.app = app
                self.icon = icon
                self.mode = "webview"
                self.hidden_start = False
                self.tray_alive = False
                self.started_tray = 0
                self.stopped_tray = 0
                self.enable_tray_calls = 0
                self.wait_show_calls = 0
                self.show_requested = bool(show_on_wait)
                self.reopen_suffix = reopen_suffix
                instances["controller"] = self

            def start_tray(self) -> bool:
                self.started_tray += 1
                self.tray_alive = True
                return True

            def stop_tray(self) -> None:
                self.stopped_tray += 1
                self.tray_alive = False

            def enable_tray_launch(self) -> None:
                self.enable_tray_calls += 1

            def wait_for_show(self, timeout=None) -> bool:
                self.wait_show_calls += 1
                return self.show_requested

            def consume_show_request(self) -> bool:
                was = self.show_requested
                self.show_requested = False
                return was

            def consume_reopen(self):
                return self.reopen_suffix

        class FakeServer:
            def __init__(self, app, host="127.0.0.1", port=0, **kwargs) -> None:
                self.app = app
                self.port = port
                self.url = f"http://{host}:{port}/"
                self.started = False
                self.stopped = False
                instances["server"] = self

            def start(self) -> None:
                self.started = True

            def stop(self) -> None:
                self.stopped = True

        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(entry, "_port_free", return_value=True), mock.patch.object(
                entry, "Paths", return_value=SimpleNamespace(data_dir=lambda: Path(tmp))
            ), mock.patch.object(entry, "CouchHopApp", FakeCliApp), mock.patch.object(
                entry, "DesktopController", FakeController
            ), mock.patch.object(entry, "WebServer", FakeServer), mock.patch.object(
                entry, "run_desktop_window"
            ) as run_mock, mock.patch.object(entry, "app_icon", return_value=Path("icon.ico")):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    rc = entry.main(argv)
                result = {
                    "rc": rc,
                    "out": out.getvalue(),
                    "err": err.getvalue(),
                    "run_args": run_mock.call_args.args if run_mock.called else None,
                    "run_kwargs": run_mock.call_args.kwargs if run_mock.called else None,
                    "run_called": run_mock.called,
                    "app": instances.get("app"),
                    "controller": instances.get("controller"),
                    "server": instances.get("server"),
                    "events": events,
                }
        return result

    def test_background_login_starts_tray_only_until_show(self) -> None:
        res = self._run_main(["--background", "--ui-port", "51000", "--proxy-port", "51001"])
        self.assertEqual(res["rc"], 0)
        controller = res["controller"]
        self.assertTrue(res["run_called"])
        self.assertEqual(res["run_args"][0], "http://127.0.0.1:51000/")
        self.assertFalse(res["run_kwargs"]["hidden"])
        self.assertTrue(res["run_kwargs"]["controller"] is controller)
        self.assertTrue(controller.hidden_start)
        self.assertEqual(controller.enable_tray_calls, 1)
        self.assertEqual(controller.wait_show_calls, 1)
        self.assertIn("Running in the background", res["out"])
        self.assertIn("http://127.0.0.1:51000/", res["out"])
        self.assertNotIn("Press Ctrl+C", res["out"])
        self.assertTrue(res["app"].started)
        self.assertTrue(res["app"].stopped)
        self.assertTrue(res["controller"].stopped_tray)
        self.assertTrue(res["server"].stopped)

    def test_background_login_settings_show_appends_settings_hash(self) -> None:
        res = self._run_main(["--background"], reopen_suffix="#settings")
        self.assertEqual(res["rc"], 0)
        self.assertTrue(res["run_called"])
        self.assertTrue(res["run_args"][0].endswith("#settings"))
        self.assertFalse(res["run_kwargs"]["hidden"])
        self.assertEqual(res["controller"].enable_tray_calls, 1)

    def test_background_login_quit_before_show_skips_window(self) -> None:
        res = self._run_main(["--background"], show_on_wait=False, shutdown_after=2)
        self.assertEqual(res["rc"], 0)
        self.assertFalse(res["run_called"])
        self.assertEqual(res["controller"].enable_tray_calls, 1)
        self.assertEqual(res["controller"].wait_show_calls, 1)
        self.assertTrue(res["app"].stopped)
        self.assertTrue(res["server"].stopped)
        self.assertTrue(res["controller"].stopped_tray)

    def test_background_flag_stays_visible_when_background_disabled(self) -> None:
        res = self._run_main(["--background"], settings={"run_in_background": False})
        self.assertEqual(res["rc"], 0)
        self.assertTrue(res["run_called"])
        self.assertFalse(res["run_kwargs"]["hidden"])
        self.assertFalse(res["controller"].hidden_start)
        self.assertEqual(res["controller"].enable_tray_calls, 0)
        self.assertNotIn("Running in the background", res["out"])

    def test_main_has_no_launch_time_startup_sync(self) -> None:
        from couchhop import __main__ as entry

        self.assertFalse(hasattr(entry, "startup"))
        res = self._run_main(["--background"])
        self.assertEqual(res["rc"], 0)
        self.assertFalse(any("startup" in message.lower() for _lvl, kind, message in res["events"] if kind == "app"))


class TrayQueueTests(unittest.TestCase):
    def test_tone_flags(self) -> None:
        self.assertEqual(tray._tone_flag("info"), tray.NIIF_INFO)
        self.assertEqual(tray._tone_flag("ok"), tray.NIIF_INFO)
        self.assertEqual(tray._tone_flag("warn"), tray.NIIF_WARNING)
        self.assertEqual(tray._tone_flag("error"), tray.NIIF_ERROR)
        self.assertEqual(tray._tone_flag(""), tray.NIIF_INFO)
        self.assertEqual(tray._tone_flag("bogus"), tray.NIIF_INFO)

    def test_balloon_queue_enforces_cooldown(self) -> None:
        now = [10.0]
        queue = tray.BalloonQueue(cooldown=3.0, clock=lambda: now[0])
        self.assertEqual(queue.next_due(), (None, None))
        self.assertEqual(queue.push("a"), 1)
        self.assertEqual(queue.push("b"), 2)
        self.assertEqual(queue.pending, 2)
        self.assertEqual(queue.next_due(), ("a", 0.0))
        self.assertEqual(queue.pending, 1)
        item, wait = queue.next_due()
        self.assertIsNone(item)
        self.assertAlmostEqual(wait, 3.0)
        now[0] += 2.0
        item, wait = queue.next_due()
        self.assertIsNone(item)
        self.assertAlmostEqual(wait, 1.0)
        now[0] += 1.0
        self.assertEqual(queue.next_due(), ("b", 0.0))
        self.assertEqual(queue.next_due(), (None, None))
        self.assertEqual(queue.pending, 0)

    def test_balloon_queue_handles_zero_or_invalid_cooldown(self) -> None:
        for cooldown in (0, -5, "nope", None):
            queue = tray.BalloonQueue(cooldown=cooldown)  # type: ignore[arg-type]
            self.assertEqual(queue.cooldown, 0.0)
            queue.push("x")
            self.assertEqual(queue.next_due(), ("x", 0.0))


if __name__ == "__main__":
    unittest.main()
