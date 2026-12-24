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

import ctypes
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
# Compact Overview is the default window; Advanced expands to its own size.
WINDOW_WIDTH = 900
WINDOW_HEIGHT = 640
MIN_WIDTH = 820
MIN_HEIGHT = 560
BACKGROUND = "#18130f"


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
        popup_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.app = app
        self._tray_factory = tray_factory
        self._popup_factory = popup_factory
        self._popup: Any = None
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
        self._tray_launch = False
        self._show_event = threading.Event()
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

    # ------------------------------------------------------------------ popup notifier
    def start_notifier(self) -> bool:
        """Start the native animated bottom-right popup layer.

        Independent from the tray and from the main window so alerts still
        animate (and ding) while CouchHop is minimized, hidden to the tray, or
        running as a tray-only background instance.
        """
        with self._lock:
            popup = self._popup
            if popup is not None and bool(getattr(popup, "alive", True)):
                return True
            factory = self._popup_factory
        if factory is None:
            from .popup import PopupNotifier

            factory = PopupNotifier
        try:
            popup = factory(on_click=self._on_tray_open)
        except Exception:
            return False
        ok = False
        try:
            ok = bool(popup.start())
        except Exception:
            ok = False
        if not ok:
            try:
                popup.stop()
            except Exception:
                pass
            return False
        with self._lock:
            self._popup = popup
        if self.app is not None:
            try:
                setter = getattr(self.app, "set_notifier", None)
                if callable(setter):
                    setter(getattr(popup, "notify", None))
                binder = getattr(self.app, "set_popup", None)
                if callable(binder):
                    binder(popup)
            except Exception:
                pass
        return True

    @property
    def notifier_alive(self) -> bool:
        with self._lock:
            popup = self._popup
        if popup is None:
            return False
        try:
            return bool(popup.alive)
        except Exception:
            return False

    def stop_notifier(self) -> None:
        with self._lock:
            popup = self._popup
            self._popup = None
        if self.app is not None:
            try:
                setter = getattr(self.app, "set_notifier", None)
                if callable(setter):
                    setter(None)
                binder = getattr(self.app, "set_popup", None)
                if callable(binder):
                    binder(None)
            except Exception:
                pass
        if popup is not None:
            try:
                popup.stop()
            except Exception:
                pass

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
    def enable_tray_launch(self) -> None:
        """Allow tray Open/Settings to request the first window while hidden."""
        with self._lock:
            self._tray_launch = True

    def wait_for_show(self, timeout: float | None = None) -> bool:
        return self._show_event.wait(timeout)

    def consume_show_request(self) -> bool:
        with self._lock:
            requested = self._show_event.is_set()
            self._show_event.clear()
            self._tray_launch = False
            return requested

    def show(self) -> None:
        with self._lock:
            mode = self.mode
            window = self._window
            visible = bool(self._window_alive and self._window_visible and not self._hidden)
            quitting = self._quitting
            lazy = self._tray_launch and window is None and mode in ("webview", "browser")
        if quitting:
            return
        if lazy:
            self._show_event.set()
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
            lazy = self._tray_launch and window is None and mode in ("webview", "browser")
        if quitting:
            return
        if lazy:
            with self._lock:
                self._reopen_requested = True
                self._reopen_settings = True
                self._show_event.set()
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


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", ctypes.c_ulong),
    ]


_USER32_LOCK = threading.Lock()
_USER32: Any = None

_WM_NCLBUTTONDOWN = 0x00A1
_HTCAPTION = 2
_SW_MINIMIZE = 6
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SPI_GETWORKAREA = 0x0030
_MONITOR_DEFAULTTONEAREST = 2
_WINDOW_MARGIN = 16


def _user32() -> Any:
    """Load user32 once with explicit signatures so 64-bit handles stay intact."""
    global _USER32
    if sys.platform != "win32":
        return None
    if _USER32 is not None:
        return _USER32
    with _USER32_LOCK:
        if _USER32 is not None:
            return _USER32
        try:
            api = ctypes.WinDLL("user32", use_last_error=True)
        except Exception:
            return None
        signatures: tuple[tuple[str, list[Any], Any], ...] = (
            ("GetWindowRect", [ctypes.c_void_p, ctypes.POINTER(_RECT)], ctypes.c_int),
            ("GetDpiForWindow", [ctypes.c_void_p], ctypes.c_uint),
            ("IsZoomed", [ctypes.c_void_p], ctypes.c_int),
            ("IsIconic", [ctypes.c_void_p], ctypes.c_int),
            ("IsWindowVisible", [ctypes.c_void_p], ctypes.c_int),
            ("ShowWindow", [ctypes.c_void_p, ctypes.c_int], ctypes.c_int),
            ("ReleaseCapture", [], ctypes.c_int),
            ("GetCursorPos", [ctypes.POINTER(_POINT)], ctypes.c_int),
            ("SendMessageW", [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t], ctypes.c_ssize_t),
            ("PostMessageW", [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t], ctypes.c_int),
            ("SetWindowPos", [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint], ctypes.c_int),
            ("MonitorFromWindow", [ctypes.c_void_p, ctypes.c_uint], ctypes.c_void_p),
            ("GetMonitorInfoW", [ctypes.c_void_p, ctypes.POINTER(_MONITORINFO)], ctypes.c_int),
            ("SystemParametersInfoW", [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint], ctypes.c_int),
        )
        for name, argtypes, restype in signatures:
            func = getattr(api, name, None)
            if func is None:
                continue
            try:
                func.argtypes = argtypes
                func.restype = restype
            except Exception:
                pass
        _USER32 = api
    return _USER32


def _window_handle(window: Any) -> int:
    if window is None:
        return 0
    try:
        native = getattr(window, "native", None)
        handle = getattr(native, "Handle", None)
        if handle is None:
            return 0
        to_int64 = getattr(handle, "ToInt64", None)
        if callable(to_int64):
            return int(to_int64())
        return int(handle)
    except Exception:
        return 0


def _window_scale(hwnd: int) -> float:
    user32 = _user32()
    if not hwnd or user32 is None:
        return 1.0
    getter = getattr(user32, "GetDpiForWindow", None)
    if getter is None:
        return 1.0
    try:
        scale = float(getter(ctypes.c_void_p(hwnd))) / 96.0
        if 0.5 <= scale <= 4.0:
            return scale
    except Exception:
        pass
    return 1.0


def _style_window_chrome(hwnd: int) -> None:
    """Tune Win11 DWM attributes for the dark frameless window.

    Corners use Windows 11's native DWM rounding (``DWMWCP_ROUND``) with no
    window region, so the compositor clips every corner with anti-aliased alpha
    transparency and no 1px border rim.  pywebview's dark-theme init turns on
    Mica (``DWMWA_SYSTEMBACKDROP_TYPE=2``), which fills the full window
    rectangle behind the rounded corners with the WinUI backdrop colour
    (``#202020`` dark / ``#F3F3F3`` light); turning the system backdrop off
    keeps the transparent corner cutouts clear.  These attributes are
    re-asserted on resize and Windows theme changes because pywebview may
    re-enable Mica when the theme flips.
    """
    if not hwnd or sys.platform != "win32":
        return
    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        setter = dwmapi.DwmSetWindowAttribute
        setter.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        setter.restype = ctypes.c_long
        # 20: dark mode. 33: DWMWCP_ROUND (native anti-aliased corners).
        # 34: DWMWA_COLOR_NONE (no system border rim).
        # 38: DWMWA_SYSTEMBACKDROP_TYPE = DWMSBT_NONE (no Mica corner fill).
        for attribute, value in ((20, 1), (33, 2), (34, 0xFFFFFFFE), (38, 1)):
            data = ctypes.c_int(value)
            setter(ctypes.c_void_p(hwnd), attribute, ctypes.byref(data), ctypes.sizeof(data))
    except Exception:
        pass


class WindowChromeBridge:
    """JS API backing CouchHop's custom frameless title bar and resize edges.

    Public methods are exposed by pywebview as ``window.pywebview.api.<name>``.
    Drag and edge resizing use native Win32 move/size loops so the window stays
    smooth, snaps like a normal Windows app, and respects the minimum size.
    """

    _RESIZE_CODES = {
        "n": 12,
        "s": 15,
        "e": 11,
        "w": 10,
        "nw": 13,
        "ne": 14,
        "sw": 16,
        "se": 17,
    }

    def __init__(self, window: Any = None, controller: DesktopController | None = None) -> None:
        self._window = window
        self._controller = controller
        self._lock = threading.RLock()
        self._styled_hwnd = 0
        self._hooked_hwnd = 0
        self._resize_handler = None
        self._theme_handler = None
        self._normalizing = False

    def _bind(self, window: Any, controller: DesktopController | None = None) -> None:
        with self._lock:
            self._window = window
            self._controller = controller
            self._styled_hwnd = 0
            self._hooked_hwnd = 0
            self._resize_handler = None
            self._theme_handler = None
            self._normalizing = False

    def _window_ref(self) -> Any:
        with self._lock:
            return self._window

    def _hwnd(self) -> int:
        return _window_handle(self._window_ref())

    def _ensure_native(self, window: Any, hwnd: int) -> None:
        """One-time native setup: DWM chrome, native rounded corners, no maximize.

        DWM owns the anti-aliased rounded outline, so chrome attributes are
        re-asserted on the form's Resize event instead of rebuilding a window
        region. MaximizeBox is disabled and any maximize attempt (Win+Up,
        snap-to-top, system menu) is reverted so the app cannot enter
        fullscreen/maximized mode.
        """
        if not hwnd:
            return
        with self._lock:
            done = self._styled_hwnd == hwnd and self._hooked_hwnd == hwnd
        if done:
            return
        _style_window_chrome(hwnd)
        native = getattr(window, "native", None) if window is not None else None
        invoke = getattr(native, "Invoke", None)
        if not callable(invoke):
            with self._lock:
                self._styled_hwnd = hwnd
            return
        bridge = self

        def _setup() -> None:
            try:
                from System import EventHandler  # type: ignore[import-not-found]
                from System.Windows.Forms import FormWindowState  # type: ignore[import-not-found]
            except Exception:
                return
            try:
                native.MaximizeBox = False
                native.MinimizeBox = True
            except Exception:
                pass
            # Override pywebview's dark-theme Mica backdrop on the UI thread too.
            _style_window_chrome(hwnd)
            with bridge._lock:
                already = bridge._hooked_hwnd == hwnd
            if not already:

                def _on_resize(sender: Any, args: Any) -> None:
                    try:
                        state = native.WindowState
                        if state == FormWindowState.Maximized:
                            if not bridge._normalizing:
                                bridge._normalizing = True
                                try:
                                    native.WindowState = FormWindowState.Normal
                                finally:
                                    bridge._normalizing = False
                            return
                        if state == FormWindowState.Minimized:
                            return
                        _style_window_chrome(hwnd)
                    except Exception:
                        pass

                handler = EventHandler(_on_resize)
                try:
                    native.Resize += handler
                except Exception:
                    return
                with bridge._lock:
                    bridge._resize_handler = handler
                    bridge._hooked_hwnd = hwnd
                # pywebview re-enables Mica when Windows flips light/dark theme;
                # re-assert our chrome attributes after its handler runs.
                try:
                    from Microsoft.Win32 import SystemEvents  # type: ignore[import-not-found]

                    def _on_preferences_changed(sender: Any, args: Any) -> None:
                        _style_window_chrome(hwnd)

                    SystemEvents.UserPreferenceChanged += _on_preferences_changed
                    with bridge._lock:
                        bridge._theme_handler = _on_preferences_changed
                except Exception:
                    pass

            try:
                state = native.WindowState
                if state != FormWindowState.Minimized:
                    _style_window_chrome(hwnd)
            except Exception:
                pass

        try:
            from System import Func, Type  # type: ignore[import-not-found]

            invoke(Func[Type](_setup))
            with self._lock:
                self._styled_hwnd = hwnd
        except Exception:
            pass

    def _state(self) -> dict[str, Any]:
        hwnd = self._hwnd()
        window = self._window_ref()
        user32 = _user32()
        scale = _window_scale(hwnd) if hwnd else 1.0
        state: dict[str, Any] = {
            "ok": False,
            "x": 0,
            "y": 0,
            "width": 0,
            "height": 0,
            "scale": round(scale, 4),
            "maximized": False,
            "minimized": False,
            "visible": False,
        }
        if hwnd and user32 is not None:
            self._ensure_native(window, hwnd)
            state["ok"] = True
            rect = _RECT()
            try:
                if user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
                    state["x"] = int(round(rect.left / scale))
                    state["y"] = int(round(rect.top / scale))
                    state["width"] = int(round((rect.right - rect.left) / scale))
                    state["height"] = int(round((rect.bottom - rect.top) / scale))
                state["maximized"] = bool(user32.IsZoomed(ctypes.c_void_p(hwnd)))
                state["minimized"] = bool(user32.IsIconic(ctypes.c_void_p(hwnd)))
                state["visible"] = bool(user32.IsWindowVisible(ctypes.c_void_p(hwnd)))
            except Exception:
                pass
        elif window is not None:
            state["ok"] = hasattr(window, "minimize")
        return state

    # ------------------------------------------------------------------ js API
    def get_window_state(self) -> dict[str, Any]:
        return self._state()

    def minimize_window(self) -> dict[str, Any]:
        window = self._window_ref()
        hwnd = self._hwnd()
        ok = False
        if window is not None:
            try:
                window.minimize()
                ok = True
            except Exception:
                ok = False
        if not ok and hwnd:
            user32 = _user32()
            if user32 is not None:
                try:
                    user32.ShowWindow(ctypes.c_void_p(hwnd), _SW_MINIMIZE)
                    ok = True
                except Exception:
                    ok = False
        return {"ok": ok}

    def close_window(self) -> dict[str, Any]:
        window = self._window_ref()
        if window is None:
            return {"ok": False}
        try:
            # Window.destroy() runs pywebview's closing event, so the controller's
            # close-to-tray decision (hide vs. really close) still applies.
            window.destroy()
            return {"ok": True}
        except Exception:
            hwnd = self._hwnd()
            user32 = _user32()
            if hwnd and user32 is not None:
                try:
                    user32.PostMessageW(ctypes.c_void_p(hwnd), 0x0010, ctypes.c_size_t(0), ctypes.c_ssize_t(0))
                    return {"ok": True}
                except Exception:
                    pass
            return {"ok": False}

    def begin_drag(self) -> dict[str, Any]:
        return self._native_loop(_HTCAPTION)

    def begin_resize(self, edge: str) -> dict[str, Any]:
        code = self._RESIZE_CODES.get(str(edge or "").strip().lower())
        if code is None:
            return {"ok": False}
        return self._native_loop(code)

    def set_window_size(self, width: Any, height: Any) -> dict[str, Any]:
        """Resize the app window for compact Overview or expanded Advanced.

        Sizes are logical (96-dpi) pixels, clamped to the current monitor's
        work area and kept fully on-screen. The window stays normal (never
        maximized) and hidden windows remain hidden.
        """
        try:
            wanted_w = int(round(float(width)))
            wanted_h = int(round(float(height)))
        except (TypeError, ValueError):
            return {"ok": False}
        if wanted_w <= 0 or wanted_h <= 0:
            return {"ok": False}
        wanted_w = max(MIN_WIDTH, min(wanted_w, 4000))
        wanted_h = max(MIN_HEIGHT, min(wanted_h, 3000))
        hwnd = self._hwnd()
        window = self._window_ref()
        user32 = _user32()
        if sys.platform != "win32" or not hwnd or user32 is None:
            if window is None:
                return {"ok": False}
            try:
                window.resize(wanted_w, wanted_h)
                return {"ok": True, "width": wanted_w, "height": wanted_h}
            except Exception:
                return {"ok": False}

        scale = _window_scale(hwnd)
        rect = _RECT()
        try:
            if not user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
                return {"ok": False}
        except Exception:
            return {"ok": False}
        work = _RECT()
        work_ok = False
        try:
            monitor = user32.MonitorFromWindow(ctypes.c_void_p(hwnd), _MONITOR_DEFAULTTONEAREST)
            info = _MONITORINFO()
            info.cbSize = ctypes.sizeof(_MONITORINFO)
            if monitor and user32.GetMonitorInfoW(ctypes.c_void_p(monitor), ctypes.byref(info)):
                work = info.rcWork
                work_ok = True
        except Exception:
            work_ok = False
        if not work_ok:
            try:
                work_ok = bool(user32.SystemParametersInfoW(_SPI_GETWORKAREA, 0, ctypes.byref(work), 0))
            except Exception:
                work_ok = False

        target_w = int(round(wanted_w * scale))
        target_h = int(round(wanted_h * scale))
        left = int(rect.left)
        top = int(rect.top)
        if work_ok:
            margin = int(round(_WINDOW_MARGIN * scale))
            max_w = max(int(round(MIN_WIDTH * scale * 0.75)), (work.right - work.left) - margin * 2)
            max_h = max(int(round(MIN_HEIGHT * scale * 0.75)), (work.bottom - work.top) - margin * 2)
            target_w = min(target_w, max_w)
            target_h = min(target_h, max_h)
            if left + target_w > work.right - margin:
                left = (work.right - margin) - target_w
            if left < work.left + margin:
                left = work.left + margin
            if top + target_h > work.bottom - margin:
                top = (work.bottom - margin) - target_h
            if top < work.top + margin:
                top = work.top + margin

        try:
            moved = user32.SetWindowPos(
                ctypes.c_void_p(hwnd),
                None,
                left,
                top,
                target_w,
                target_h,
                _SWP_NOZORDER | _SWP_NOACTIVATE,
            )
        except Exception:
            moved = 0
        if not moved:
            # Fall back to pywebview's resize path when Win32 refuses.
            if window is not None:
                try:
                    window.resize(wanted_w, wanted_h)
                    return {"ok": True, "width": wanted_w, "height": wanted_h}
                except Exception:
                    pass
            return {"ok": False}
        final = _RECT()
        try:
            if user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(final)):
                return {
                    "ok": True,
                    "width": int(round((final.right - final.left) / scale)),
                    "height": int(round((final.bottom - final.top) / scale)),
                }
        except Exception:
            pass
        return {"ok": True, "width": wanted_w, "height": wanted_h}

    # ------------------------------------------------------------------ native loops
    def _native_loop(self, hit_code: int) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False}
        window = self._window_ref()
        hwnd = self._hwnd()
        user32 = _user32()
        if window is None or not hwnd or user32 is None:
            return {"ok": False}
        self._ensure_native(window, hwnd)
        native = getattr(window, "native", None)
        invoke = getattr(native, "Invoke", None)
        if not callable(invoke):
            return {"ok": False}

        def _start() -> None:
            try:
                point = _POINT()
                lparam = 0
                if user32.GetCursorPos(ctypes.byref(point)):
                    lparam = ((point.y & 0xFFFF) << 16) | (point.x & 0xFFFF)
                user32.ReleaseCapture()
                user32.SendMessageW(
                    ctypes.c_void_p(hwnd),
                    _WM_NCLBUTTONDOWN,
                    ctypes.c_size_t(hit_code),
                    ctypes.c_ssize_t(lparam),
                )
            except Exception:
                pass

        try:
            # pythonnet is already loaded by pywebview's WinForms backend. Running
            # the hit-test message on the form thread gives the OS native move and
            # resize loops, including Aero snap and the WinForms minimum size.
            from System import Func, Type  # type: ignore[import-not-found]

            invoke(Func[Type](_start))
            return {"ok": True}
        except Exception:
            return {"ok": False}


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
    bridge = WindowChromeBridge()
    try:
        window = webview.create_window(
            WINDOW_TITLE,
            url,
            width=WINDOW_WIDTH,
            height=WINDOW_HEIGHT,
            min_size=(MIN_WIDTH, MIN_HEIGHT),
            resizable=True,
            frameless=True,
            easy_drag=False,
            hidden=bool(hidden),
            background_color=BACKGROUND,
            text_select=True,
            zoomable=False,
            confirm_close=False,
            js_api=bridge,
        )
    except Exception:
        if controller is not None:
            controller.mark_window_closed()
        return False
    if window is None:
        if controller is not None:
            controller.mark_window_closed()
        return False
    bridge._bind(window, controller)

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
