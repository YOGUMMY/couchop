"""Native desktop window hosting the CouchHop control center.

On Windows the UI runs inside a pywebview / Edge WebView2 app window with the
CouchHop icon, dark background, and no browser chrome. If pywebview is not
available, CouchHop falls back to a chromeless Edge/Chrome ``--app`` window so
it still behaves like an app instead of a browser tab.

``DesktopController`` coordinates that window with the tray icon: closing the
window can tuck the app into the notification area, and the tray can reopen
or quit the app from any thread.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .tray import TrayIcon

APP_NAME = "CouchHop"
WINDOW_TITLE = "CouchHop"
WINDOW_WIDTH = 1320
WINDOW_HEIGHT = 900
MIN_WIDTH = 1020
MIN_HEIGHT = 680
BACKGROUND = "#110d19"


def app_icon() -> Path | None:
    """Locate CouchHop's application icon in source or frozen builds."""
    candidates: list[Path] = []
    env_icon = os.environ.get("COUCHHOP_ICON", "").strip().strip('"')
    if env_icon:
        candidates.append(Path(env_icon).expanduser())
    frozen = getattr(sys, "_MEIPASS", None)
    if frozen:
        candidates.extend(
            [
                Path(frozen) / "assets" / "couchhop.ico",
                Path(frozen) / "couchhop" / "web" / "couchhop.ico",
            ]
        )
    here = Path(__file__).resolve().parent
    candidates.append(here / "web" / "couchhop.ico")
    try:
        candidates.append(here.parents[1] / "assets" / "couchhop.ico")
    except IndexError:
        pass
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def backend_monitor(base_url: str, *, timeout: float = 0.6, misses: int = 2) -> Callable[[], bool]:
    """Return a stop check that fires after CouchHop's local API disappears."""
    health_url = base_url.rstrip("/") + "/api/health"
    state = {"misses": 0}

    def _healthy() -> bool:
        try:
            with urllib.request.urlopen(health_url, timeout=timeout) as resp:
                data = json.loads(resp.read(4096).decode("utf-8"))
            return isinstance(data, dict) and data.get("app") == APP_NAME
        except Exception:
            return False

    def _check() -> bool:
        if _healthy():
            state["misses"] = 0
            return False
        state["misses"] += 1
        return state["misses"] >= misses

    return _check


def _safe_stop(stop_check: Callable[[], bool] | None) -> bool:
    if stop_check is None:
        return False
    try:
        return bool(stop_check())
    except Exception:
        return False


def _terminate_proc(proc: Any) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
    except Exception:
        pass


class _BrowserWindow:
    """Process-backed stand-in for a browser app window."""

    def __init__(self, proc: Any = None) -> None:
        self._lock = threading.Lock()
        self._proc = proc

    def set_proc(self, proc: Any) -> None:
        with self._lock:
            self._proc = proc

    def get_proc(self) -> Any:
        with self._lock:
            return self._proc

    def alive(self) -> bool:
        proc = self.get_proc()
        if proc is None:
            return False
        try:
            return proc.poll() is None
        except Exception:
            return False

    def close(self) -> None:
        _terminate_proc(self.get_proc())


class DesktopController:
    """Coordinates the tray icon and the foreground desktop window."""

    def __init__(
        self,
        app: Any = None,
        *,
        tray_factory: Callable[..., Any] | None = None,
        icon: Path | None = None,
        mode: str = "webview",
        hidden_start: bool = False,
    ) -> None:
        self.app = app
        self._tray_factory = tray_factory
        self.icon = icon
        self.mode = str(mode or "headless")
        self.hidden_start = bool(hidden_start)
        self._lock = threading.RLock()
        self._tray: Any = None
        self._window: Any = None
        self._window_alive = False
        self._window_visible = False
        self._hidden = bool(hidden_start)
        self._quitting = False
        self._reopen_requested = False
        self._reopen_settings = False
        self._url = ""
        self._browser_launcher: Callable[[str], Any] | None = None

    # ------------------------------------------------------------------ settings
    def _setting(self, key: str, default: bool) -> bool:
        try:
            settings = getattr(self.app, "settings", None)
            if settings is not None:
                return bool(settings.get(key, default))
        except Exception:
            pass
        return bool(default)

    def background_enabled(self) -> bool:
        return self._setting("run_in_background", True)

    # ------------------------------------------------------------------ tray
    def start_tray(self) -> bool:
        with self._lock:
            tray = self._tray
            if tray is not None and self.tray_alive:
                return True
            factory = self._tray_factory or TrayIcon
        icon = self.icon if self.icon is not None else app_icon()
        try:
            tray = factory(
                icon_path=icon,
                on_open=self._on_tray_open,
                on_settings=self._on_tray_settings,
                on_quit=self._on_tray_quit,
            )
        except Exception:
            return False
        ok = False
        try:
            ok = bool(tray.start())
        except Exception:
            ok = False
        if not ok:
            try:
                tray.stop()
            except Exception:
                pass
            return False
        with self._lock:
            self._tray = tray
        if self.app is not None:
            try:
                setter = getattr(self.app, "set_notifier", None)
                if callable(setter):
                    setter(getattr(tray, "notify", None))
            except Exception:
                pass
        return True

    @property
    def tray_alive(self) -> bool:
        with self._lock:
            tray = self._tray
        if tray is None:
            return False
        try:
            return bool(tray.alive)
        except Exception:
            return False

    def stop_tray(self) -> None:
        with self._lock:
            tray = self._tray
            self._tray = None
        if self.app is not None:
            try:
                setter = getattr(self.app, "set_notifier", None)
                if callable(setter):
                    setter(None)
            except Exception:
                pass
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass

    # ------------------------------------------------------------------ window state
    def attach_window(self, window: Any, *, visible: bool = True) -> None:
        with self._lock:
            self._window = window
            self._window_alive = True
            self._window_visible = bool(visible)
            self._hidden = not bool(visible)

    def mark_window_hidden(self) -> None:
        with self._lock:
            self._window_alive = False
            self._window_visible = False
            self._hidden = True

    def mark_window_shown(self) -> None:
        with self._lock:
            self._window_alive = True
            self._window_visible = True
            self._hidden = False

    def mark_window_closed(self) -> None:
        with self._lock:
            self._window_alive = False
            self._window_visible = False

    @property
    def quitting(self) -> bool:
        with self._lock:
            return bool(self._quitting)

    @property
    def hidden(self) -> bool:
        with self._lock:
            return bool(self._hidden)

    def status(self) -> dict[str, Any]:
        with self._lock:
            mode = self.mode
            if mode == "headless":
                return {"mode": "headless", "tray": False, "window": False, "background": False, "quitting": False}
            tray = self.tray_alive
            window = bool(self._window_alive and self._window_visible and not self._hidden)
            quitting = bool(self._quitting)
            background = bool(tray and not window and not quitting and self.background_enabled())
        return {
            "mode": mode,
            "tray": tray,
            "window": window,
            "background": background,
            "quitting": quitting,
        }

    # ------------------------------------------------------------------ close / quit
    def on_closing(self) -> bool:
        """Return True to let the window close, False to hide it to the tray."""
        with self._lock:
            if self._quitting:
                self._window_alive = False
                self._window_visible = False
                return True
        background = self.background_enabled()
        tray_alive = self.tray_alive
        with self._lock:
            if self._quitting:
                self._window_alive = False
                self._window_visible = False
                return True
            if background and tray_alive:
                self._hidden = True
                self._window_visible = False
                window = self._window

                def _hide() -> None:
                    try:
                        if window is not None:
                            window.hide()
                    except Exception:
                        pass

                try:
                    threading.Thread(target=_hide, name="couchhop-hide-window", daemon=True).start()
                except Exception:
                    pass
                return False
            self._window_alive = False
            self._window_visible = False
            self._hidden = False
            return True

    def close_window(self) -> None:
        with self._lock:
            self._quitting = True
            window = self._window
            self._window_alive = False
            self._window_visible = False
        if window is not None:
            try:
                destroy = getattr(window, "destroy", None)
                if callable(destroy):
                    destroy()
                else:
                    close = getattr(window, "close", None)
                    if callable(close):
                        close()
            except Exception:
                pass

    def request_quit(self) -> None:
        with self._lock:
            self._quitting = True
        app = self.app
        if app is not None:
            try:
                app.request_shutdown()
            except Exception:
                pass

    # ------------------------------------------------------------------ showing
    def show(self) -> None:
        with self._lock:
            mode = self.mode
            window = self._window
            visible = bool(self._window_alive and self._window_visible and not self._hidden)
            quitting = self._quitting
        if quitting:
            return
        if mode == "browser":
            if visible:
                return
            with self._lock:
                self._reopen_requested = True
            return
        if window is None:
            return
        if visible:
            try:
                window.restore()
            except Exception:
                pass
            return
        with self._lock:
            if not self._window_alive:
                return
        try:
            window.show()
            window.restore()
        except Exception:
            return
        with self._lock:
            if self._window is window and self._window_alive:
                self._hidden = False
                self._window_visible = True

    def open_settings(self) -> None:
        with self._lock:
            mode = self.mode
            window = self._window
            visible = bool(self._window_alive and self._window_visible and not self._hidden)
            quitting = self._quitting
            url = self._url
            launcher = self._browser_launcher
        if quitting:
            return
        if mode == "browser":
            with self._lock:
                self._reopen_requested = True
                self._reopen_settings = True
            if visible and window is not None:
                close = getattr(window, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass
                elif callable(launcher) and url:
                    with self._lock:
                        self._reopen_requested = False
                        self._reopen_settings = False
                    try:
                        launcher(url + "#settings")
                    except Exception:
                        pass
            return
        self.show()
        with self._lock:
            window = self._window
        if window is None:
            return
        try:
            window.evaluate_js("window.couchhopOpenSettings && window.couchhopOpenSettings();")
        except Exception:
            pass

    def consume_reopen(self) -> str | None:
        with self._lock:
            if not self._reopen_requested:
                return None
            self._reopen_requested = False
            settings = self._reopen_settings
            self._reopen_settings = False
        return "#settings" if settings else ""

    def set_browser(self, url: str, launcher: Callable[[str], Any] | None = None) -> None:
        with self._lock:
            self._url = str(url or "")
            self._browser_launcher = launcher

    # ------------------------------------------------------------------ tray callbacks
    def _spawn_worker(self, name: str, fn: Callable[[], Any]) -> None:
        def _runner() -> None:
            try:
                fn()
            except Exception:
                pass

        try:
            threading.Thread(target=_runner, name=name, daemon=True).start()
        except Exception:
            pass

    def _on_tray_open(self) -> None:
        self._spawn_worker("couchhop-tray-open", self.show)

    def _on_tray_settings(self) -> None:
        self._spawn_worker("couchhop-tray-settings", self.open_settings)

    def _on_tray_quit(self) -> None:
        self._spawn_worker("couchhop-tray-quit", self.request_quit)


def _run_webview(
    url: str,
    *,
    stop_check: Callable[[], bool] | None,
    icon: Path | None,
    hidden: bool = False,
    controller: DesktopController | None = None,
) -> bool:
    try:
        import webview
    except Exception:
        return False

    closed = threading.Event()
    shown = threading.Event()
    try:
        window = webview.create_window(
            WINDOW_TITLE,
            url,
            width=WINDOW_WIDTH,
            height=WINDOW_HEIGHT,
            min_size=(MIN_WIDTH, MIN_HEIGHT),
            resizable=True,
            hidden=bool(hidden),
            background_color=BACKGROUND,
            text_select=True,
            zoomable=False,
            confirm_close=False,
        )
    except Exception:
        if controller is not None:
            controller.mark_window_closed()
        return False
    if window is None:
        if controller is not None:
            controller.mark_window_closed()
        return False

    if controller is not None:
        controller.mode = "webview"
        controller.attach_window(window, visible=not hidden)

    def _on_closed() -> None:
        closed.set()
        if controller is not None:
            try:
                controller.mark_window_closed()
            except Exception:
                pass

    def _on_shown() -> None:
        shown.set()

    window.events.closed += _on_closed
    window.events.shown += _on_shown

    if controller is not None:

        def _on_closing() -> bool:
            try:
                return bool(controller.on_closing())
            except Exception:
                return True

        window.events.closing += _on_closing

    def _watcher() -> None:
        if stop_check is None:
            return
        while not closed.is_set():
            try:
                if stop_check():
                    break
            except Exception:
                pass
            time.sleep(0.2)
        if not closed.is_set():
            try:
                if controller is not None:
                    controller.close_window()
                else:
                    window.destroy()
            except Exception:
                pass

    gui = "edgechromium" if sys.platform == "win32" else None
    try:
        webview.start(_watcher if stop_check is not None else None, gui=gui, icon=str(icon) if icon else None)
    except Exception:
        if not shown.is_set():
            if controller is not None:
                controller.mark_window_closed()
            return False
        raise
    if not closed.is_set() and controller is not None:
        controller.mark_window_closed()
    return True


def _find_app_browser() -> Path | None:
    if sys.platform != "win32":
        for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
            hit = shutil.which(name)
            if hit:
                return Path(hit)
        return None
    roots = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))),
    ]
    relatives = [
        Path("Microsoft/Edge/Application/msedge.exe"),
        Path("Google/Chrome/Application/chrome.exe"),
    ]
    for root in roots:
        for rel in relatives:
            candidate = root / rel
            if candidate.is_file():
                return candidate
    for name in ("msedge.exe", "msedge", "chrome.exe", "chrome"):
        hit = shutil.which(name)
        if hit:
            return Path(hit)
    return None


def _browser_args(exe: Path, url: str, profile_dir: Path) -> list[str]:
    return [
        str(exe),
        f"--app={url}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-background-mode",
        f"--window-size={WINDOW_WIDTH},{WINDOW_HEIGHT}",
    ]


def _run_app_browser(
    url: str,
    *,
    stop_check: Callable[[], bool] | None,
    profile_dir: Path | None,
    hidden: bool = False,
    controller: DesktopController | None = None,
) -> bool:
    exe = _find_app_browser()
    if not exe:
        return False
    if profile_dir is None:
        profile_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "CouchHop" / "window-profile"
    try:
        profile_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass

    def _spawn(target_url: str) -> Any:
        try:
            return subprocess.Popen(
                _browser_args(exe, target_url, profile_dir),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            return None

    proc = _spawn(url)
    if proc is None:
        return False
    handle = _BrowserWindow(proc)

    if controller is None:
        try:
            while handle.alive():
                if stop_check is not None:
                    try:
                        if stop_check():
                            handle.close()
                            break
                    except Exception:
                        pass
                time.sleep(0.2)
        except KeyboardInterrupt:
            handle.close()
        return True

    # A hidden start has no browser equivalent, so fall back to a visible window.
    controller.mode = "browser"
    controller.set_browser(url, launcher=_spawn)
    controller.attach_window(handle, visible=True)
    try:
        while True:
            if _safe_stop(stop_check) or controller.quitting:
                handle.close()
                break
            if handle.alive():
                time.sleep(0.2)
                continue
            suffix = controller.consume_reopen()
            if suffix is not None:
                new_proc = _spawn(url + suffix)
                if new_proc is None:
                    break
                handle.set_proc(new_proc)
                controller.mark_window_shown()
                continue
            if _safe_stop(stop_check) or controller.quitting:
                break
            if controller.background_enabled() and controller.tray_alive:
                controller.mark_window_hidden()
                reopened: str | None = None
                while True:
                    if _safe_stop(stop_check) or controller.quitting:
                        break
                    if not controller.background_enabled() or not controller.tray_alive:
                        break
                    reopened = controller.consume_reopen()
                    if reopened is not None:
                        break
                    time.sleep(0.2)
                if _safe_stop(stop_check) or controller.quitting:
                    break
                if reopened is not None:
                    new_proc = _spawn(url + reopened)
                    if new_proc is None:
                        break
                    handle.set_proc(new_proc)
                    controller.mark_window_shown()
                    continue
                break
            break
    finally:
        controller.mark_window_closed()
    return True


def run_desktop_window(
    url: str,
    *,
    stop_check: Callable[[], bool] | None = None,
    icon: Path | None = None,
    profile_dir: Path | None = None,
    hidden: bool = False,
    controller: DesktopController | None = None,
) -> None:
    """Show CouchHop in a native app window and block until it closes.

    ``stop_check`` is polled a few times per second; when it returns True the
    window closes automatically (used when CouchHop shuts down from the API).
    """
    if _run_webview(
        url,
        stop_check=stop_check,
        icon=icon or app_icon(),
        hidden=hidden,
        controller=controller,
    ):
        return
    if _run_app_browser(
        url,
        stop_check=stop_check,
        profile_dir=profile_dir,
        hidden=hidden,
        controller=controller,
    ):
        return
    raise RuntimeError(
        "No desktop window backend is available. Install Microsoft Edge WebView2 Runtime and try again."
    )
