"""Native Windows notification-area (system tray) icon for CouchHop.

The tray runs a tiny hidden Win32 window on a dedicated daemon thread. It
shows tray balloons for CouchHop notifications, opens the control center or
settings on click, and exposes Quit. On non-Windows platforms every entry
point degrades to a safe no-op so the rest of the app stays importable.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

if sys.platform == "win32":
    from ctypes import wintypes
else:  # pragma: no cover - non-Windows fallback
    wintypes = None  # type: ignore[assignment]

APP_NAME = "CouchHop"
TIP_TEXT = "CouchHop — OpenCode control center"

NIM_ADD = 0
NIM_MODIFY = 1
NIM_DELETE = 2

NIF_MESSAGE = 0x1
NIF_ICON = 0x2
NIF_TIP = 0x4
NIF_INFO = 0x10

NIIF_INFO = 0x1
NIIF_WARNING = 0x2
NIIF_ERROR = 0x3

TRAY_ICON_ID = 1
WM_APP = 0x8000
WM_TRAYICON = WM_APP + 1
WM_TRAY_WAKE = WM_APP + 2
TIMER_BALLOON = 1

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_NULL = 0x0000
WM_TIMER = 0x0113
WM_CONTEXTMENU = 0x007B
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

MF_STRING = 0x0000
MF_SEPARATOR = 0x0800
TPM_RIGHTBUTTON = 0x0002
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

WS_POPUP = 0x80000000
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
IDI_APPLICATION = 32512

MENU_OPEN = 1
MENU_SETTINGS = 2
MENU_QUIT = 3

_TONE_FLAGS = {
    "info": NIIF_INFO,
    "ok": NIIF_INFO,
    "warn": NIIF_WARNING,
    "error": NIIF_ERROR,
}


def _tone_flag(tone: str) -> int:
    return _TONE_FLAGS.get(str(tone or "info").lower(), NIIF_INFO)


def _platform_supported() -> bool:
    return sys.platform == "win32"


class BalloonQueue:
    """Queues tray balloons and enforces a minimum gap between them."""

    def __init__(self, cooldown: float = 0.0, clock: Callable[[], float] = time.time) -> None:
        try:
            self.cooldown = max(0.0, float(cooldown))
        except (TypeError, ValueError):
            self.cooldown = 0.0
        self._clock = clock
        self._items: deque[Any] = deque()
        self._last: float | None = None
        self._lock = threading.Lock()

    def push(self, item: Any) -> int:
        with self._lock:
            self._items.append(item)
            return len(self._items)

    def next_due(self) -> tuple[Any | None, float | None]:
        """Return ``(item, 0.0)`` when one is due, ``(None, wait)`` while cooling
        down, or ``(None, None)`` when the queue is empty."""
        with self._lock:
            if not self._items:
                return None, None
            now = float(self._clock())
            if self._last is not None and self.cooldown > 0.0:
                elapsed = now - self._last
                if elapsed < self.cooldown:
                    return None, max(0.0, self.cooldown - elapsed)
            item = self._items.popleft()
            self._last = now
            return item, 0.0

    @property
    def pending(self) -> int:
        with self._lock:
            return len(self._items)


if _platform_supported():  # pragma: no cover - exercised on Windows only

    class GUID(ctypes.Structure):  # type: ignore[name-defined]  # noqa: F821
        _fields_ = [
            ("Data1", wintypes.DWORD),  # type: ignore[name-defined]  # noqa: F821
            ("Data2", wintypes.WORD),  # type: ignore[name-defined]  # noqa: F821
            ("Data3", wintypes.WORD),  # type: ignore[name-defined]  # noqa: F821
            ("Data4", ctypes.c_ubyte * 8),  # type: ignore[name-defined]  # noqa: F821
        ]

    class NOTIFYICONDATAW(ctypes.Structure):  # type: ignore[name-defined]  # noqa: F821
        _fields_ = [
            ("cbSize", wintypes.DWORD),  # type: ignore[name-defined]  # noqa: F821
            ("hWnd", wintypes.HWND),  # type: ignore[name-defined]  # noqa: F821
            ("uID", wintypes.UINT),  # type: ignore[name-defined]  # noqa: F821
            ("uFlags", wintypes.UINT),  # type: ignore[name-defined]  # noqa: F821
            ("uCallbackMessage", wintypes.UINT),  # type: ignore[name-defined]  # noqa: F821
            ("hIcon", wintypes.HICON),  # type: ignore[name-defined]  # noqa: F821
            ("szTip", wintypes.WCHAR * 128),  # type: ignore[name-defined]  # noqa: F821
            ("dwState", wintypes.DWORD),  # type: ignore[name-defined]  # noqa: F821
            ("dwStateMask", wintypes.DWORD),  # type: ignore[name-defined]  # noqa: F821
            ("szInfo", wintypes.WCHAR * 256),  # type: ignore[name-defined]  # noqa: F821
            ("uTimeout", wintypes.UINT),  # type: ignore[name-defined]  # noqa: F821
            ("szInfoTitle", wintypes.WCHAR * 64),  # type: ignore[name-defined]  # noqa: F821
            ("dwInfoFlags", wintypes.DWORD),  # type: ignore[name-defined]  # noqa: F821
            ("guidItem", GUID),
            ("hBalloonIcon", wintypes.HICON),  # type: ignore[name-defined]  # noqa: F821
        ]

    _WNDPROC = ctypes.WINFUNCTYPE(  # type: ignore[attr-defined]  # noqa: F821
        ctypes.c_ssize_t,  # type: ignore[name-defined]  # noqa: F821
        wintypes.HWND,  # type: ignore[name-defined]  # noqa: F821
        wintypes.UINT,  # type: ignore[name-defined]  # noqa: F821
        wintypes.WPARAM,  # type: ignore[name-defined]  # noqa: F821
        wintypes.LPARAM,  # type: ignore[name-defined]  # noqa: F821
    )

    class WNDCLASSW(ctypes.Structure):  # type: ignore[name-defined]  # noqa: F821
        _fields_ = [
            ("style", wintypes.UINT),  # type: ignore[name-defined]  # noqa: F821
            ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int),  # type: ignore[name-defined]  # noqa: F821
            ("cbWndExtra", ctypes.c_int),  # type: ignore[name-defined]  # noqa: F821
            ("hInstance", wintypes.HINSTANCE),  # type: ignore[name-defined]  # noqa: F821
            ("hIcon", wintypes.HICON),  # type: ignore[name-defined]  # noqa: F821
            ("hCursor", wintypes.HANDLE),  # type: ignore[name-defined]  # noqa: F821
            ("hbrBackground", wintypes.HANDLE),  # type: ignore[name-defined]  # noqa: F821
            ("lpszMenuName", wintypes.LPCWSTR),  # type: ignore[name-defined]  # noqa: F821
            ("lpszClassName", wintypes.LPCWSTR),  # type: ignore[name-defined]  # noqa: F821
        ]

    class _WinAPI:
        """Lazily configured Win32 DLL handles with explicit prototypes."""

        def __init__(self) -> None:
            import ctypes
            from ctypes import wintypes

            self.ctypes = ctypes
            self.wintypes = wintypes
            self.user32 = ctypes.WinDLL("user32", use_last_error=True)
            self.shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

            u = self.user32
            u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u.DefWindowProcW.restype = ctypes.c_ssize_t
            u.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
            u.RegisterClassW.restype = wintypes.ATOM
            u.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
            u.UnregisterClassW.restype = wintypes.BOOL
            u.CreateWindowExW.argtypes = [
                wintypes.DWORD,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
                wintypes.DWORD,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.HWND,
                wintypes.HMENU,
                wintypes.HINSTANCE,
                wintypes.LPVOID,
            ]
            u.CreateWindowExW.restype = wintypes.HWND
            u.DestroyWindow.argtypes = [wintypes.HWND]
            u.DestroyWindow.restype = wintypes.BOOL
            u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
            u.GetMessageW.restype = ctypes.c_int
            u.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
            u.TranslateMessage.restype = wintypes.BOOL
            u.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
            u.DispatchMessageW.restype = ctypes.c_ssize_t
            u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u.PostMessageW.restype = wintypes.BOOL
            u.PostQuitMessage.argtypes = [ctypes.c_int]
            u.PostQuitMessage.restype = None
            u.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
            u.SetTimer.restype = ctypes.c_size_t
            u.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
            u.KillTimer.restype = wintypes.BOOL
            u.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
            u.RegisterWindowMessageW.restype = wintypes.UINT
            u.LoadImageW.argtypes = [
                wintypes.HINSTANCE,
                wintypes.LPCWSTR,
                wintypes.UINT,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ]
            u.LoadImageW.restype = wintypes.HANDLE
            u.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
            u.LoadIconW.restype = wintypes.HICON
            u.DestroyIcon.argtypes = [wintypes.HICON]
            u.DestroyIcon.restype = wintypes.BOOL
            u.CreatePopupMenu.argtypes = []
            u.CreatePopupMenu.restype = wintypes.HMENU
            u.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
            u.AppendMenuW.restype = wintypes.BOOL
            u.DestroyMenu.argtypes = [wintypes.HMENU]
            u.DestroyMenu.restype = wintypes.BOOL
            u.TrackPopupMenuEx.argtypes = [
                wintypes.HMENU,
                wintypes.UINT,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.HWND,
                wintypes.LPVOID,
            ]
            u.TrackPopupMenuEx.restype = wintypes.UINT
            u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
            u.GetCursorPos.restype = wintypes.BOOL
            u.SetForegroundWindow.argtypes = [wintypes.HWND]
            u.SetForegroundWindow.restype = wintypes.BOOL
            self.shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
            self.shell32.Shell_NotifyIconW.restype = wintypes.BOOL
            self.kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            self.kernel32.GetModuleHandleW.restype = wintypes.HMODULE
            self.kernel32.GetCurrentThreadId.argtypes = []
            self.kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    _API_LOCK = threading.Lock()
    _API: _WinAPI | None = None

    def _get_api() -> _WinAPI:
        global _API
        with _API_LOCK:
            if _API is None:
                _API = _WinAPI()
            return _API

else:  # pragma: no cover - non-Windows fallback

    NOTIFYICONDATAW = None  # type: ignore[assignment]

    def _get_api() -> Any:
        return None


class TrayIcon:
    """System tray icon with click actions, context menu, and balloon alerts."""

    def __init__(
        self,
        icon_path: str | Path | None = None,
        *,
        on_open: Callable[[], Any] | None = None,
        on_settings: Callable[[], Any] | None = None,
        on_quit: Callable[[], Any] | None = None,
        balloon_cooldown: float = 3.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.icon_path = Path(icon_path) if icon_path else None
        self.on_open = on_open
        self.on_settings = on_settings
        self.on_quit = on_quit
        self._queue = BalloonQueue(balloon_cooldown, clock=clock)
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._hwnd: int | None = None
        self._alive = False
        self._ready = threading.Event()
        self._class_name = f"CouchHopTray_{id(self):x}_{int(time.time() * 1000) & 0xFFFF:x}"
        self._wndproc_cb: Any = None
        self._api: Any = None
        self._hicon: Any = None
        self._owned_icon = False
        self._taskbar_msg = 0

    # ------------------------------------------------------------------ state
    @property
    def alive(self) -> bool:
        with self._lock:
            thread = self._thread
            return bool(self._alive and thread is not None and thread.is_alive())

    def start(self, timeout: float = 3.0) -> bool:
        if self.alive:
            return True
        if not _platform_supported():
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._ready.clear()
            self._alive = False
            self._thread = threading.Thread(target=self._thread_main, name="couchhop-tray", daemon=True)
            self._thread.start()
        self._ready.wait(timeout)
        return self.alive

    def stop(self, timeout: float = 3.0) -> None:
        with self._lock:
            thread = self._thread
            hwnd = self._hwnd
            tid = self._thread_id
            self._alive = False
        if thread is None or not thread.is_alive():
            return
        posted = False
        if hwnd and _platform_supported():
            try:
                api = self._api or _get_api()
                posted = bool(api.user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))
            except Exception:
                posted = False
        if not posted and tid and _platform_supported():
            try:
                api = self._api or _get_api()
                api.user32.PostThreadMessageW(tid, 0x0012, 0, 0)  # WM_QUIT
            except Exception:
                pass
        thread.join(timeout)

    # ------------------------------------------------------------------ balloons
    def notify(self, title: str, message: str, tone: str = "info") -> bool:
        with self._lock:
            if not self._alive:
                return False
            hwnd = self._hwnd
        if not hwnd:
            return False
        clean_title = str(title or APP_NAME).replace("\x00", " ").strip()[:63] or APP_NAME
        clean_message = str(message or "").replace("\x00", " ").strip()[:255]
        self._queue.push((clean_title, clean_message, str(tone or "info").lower()))
        try:
            api = self._api or _get_api()
            api.user32.PostMessageW(hwnd, WM_TRAY_WAKE, 0, 0)
        except Exception:
            pass
        return True

    # ------------------------------------------------------------------ thread
    def _thread_main(self) -> None:
        try:
            self._run_message_loop()
        except Exception:
            pass
        finally:
            with self._lock:
                self._alive = False
                self._hwnd = None
            self._ready.set()

    def _run_message_loop(self) -> None:
        api = _get_api()
        if api is None:
            return
        self._api = api
        ctypes_mod = api.ctypes
        wintypes = api.wintypes
        user32 = api.user32
        shell32 = api.shell32
        kernel32 = api.kernel32

        with self._lock:
            self._thread_id = int(kernel32.GetCurrentThreadId())

        hinstance = kernel32.GetModuleHandleW(None)
        self._wndproc_cb = _WNDPROC(self._window_proc)
        wc = WNDCLASSW()
        wc.style = 0
        wc.lpfnWndProc = self._wndproc_cb
        wc.cbClsExtra = 0
        wc.cbWndExtra = 0
        wc.hInstance = hinstance
        wc.hIcon = None
        wc.hCursor = None
        wc.hbrBackground = None
        wc.lpszMenuName = None
        wc.lpszClassName = self._class_name
        atom = user32.RegisterClassW(ctypes_mod.byref(wc))
        if not atom:
            return

        hwnd = None
        try:
            hwnd = user32.CreateWindowExW(
                0,
                self._class_name,
                APP_NAME,
                WS_POPUP,
                0,
                0,
                0,
                0,
                None,
                None,
                hinstance,
                None,
            )
            if not hwnd:
                return
            with self._lock:
                self._hwnd = int(hwnd)

            try:
                self._taskbar_msg = int(user32.RegisterWindowMessageW("TaskbarCreated"))
            except Exception:
                self._taskbar_msg = 0

            self._load_icon(api)
            if not self._add_icon(api):
                return
            with self._lock:
                self._alive = True
            self._ready.set()

            msg = wintypes.MSG()
            while True:
                ret = user32.GetMessageW(ctypes_mod.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                user32.TranslateMessage(ctypes_mod.byref(msg))
                user32.DispatchMessageW(ctypes_mod.byref(msg))
        finally:
            self._teardown_icon(api)
            with self._lock:
                self._alive = False
                self._hwnd = None
            if hwnd:
                try:
                    user32.DestroyWindow(hwnd)
                except Exception:
                    pass
            try:
                user32.UnregisterClassW(self._class_name, hinstance)
            except Exception:
                pass
            if self._hicon and self._owned_icon:
                try:
                    user32.DestroyIcon(self._hicon)
                except Exception:
                    pass
            self._hicon = None
            self._owned_icon = False
            self._wndproc_cb = None

    # ------------------------------------------------------------------ icon helpers
    def _load_icon(self, api: Any) -> None:
        user32 = api.user32
        ctypes_mod = api.ctypes
        icon = None
        owned = False
        if self.icon_path is not None:
            try:
                if self.icon_path.is_file():
                    icon = user32.LoadImageW(
                        None,
                        str(self.icon_path),
                        IMAGE_ICON,
                        0,
                        0,
                        LR_LOADFROMFILE | LR_DEFAULTSIZE,
                    )
                    if icon:
                        owned = True
            except Exception:
                icon = None
                owned = False
        if not icon:
            try:
                icon = user32.LoadIconW(None, ctypes_mod.c_void_p(IDI_APPLICATION))
            except Exception:
                icon = None
            owned = False
        self._hicon = icon
        self._owned_icon = bool(icon and owned)

    def _make_nid(
        self,
        flags: int,
        *,
        tip: str | None = None,
        info: str | None = None,
        title: str | None = None,
        tone: str | None = None,
    ) -> Any:
        wintypes = self._api.wintypes
        nid = NOTIFYICONDATAW()
        nid.cbSize = self._api.ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = TRAY_ICON_ID
        nid.uFlags = flags
        if flags & NIF_MESSAGE:
            nid.uCallbackMessage = WM_TRAYICON
        if flags & NIF_ICON:
            nid.hIcon = self._hicon
        if flags & NIF_TIP:
            nid.szTip = (tip if tip is not None else TIP_TEXT)[:127]
        if flags & NIF_INFO:
            nid.szInfo = (info or "")[:255]
            nid.szInfoTitle = (title or APP_NAME)[:63]
            nid.dwInfoFlags = _tone_flag(tone or "info")
        return nid

    def _add_icon(self, api: Any) -> bool:
        try:
            nid = self._make_nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)
            return bool(api.shell32.Shell_NotifyIconW(NIM_ADD, api.ctypes.byref(nid)))
        except Exception:
            return False

    def _delete_icon(self, api: Any) -> None:
        try:
            nid = self._make_nid(0)
            api.shell32.Shell_NotifyIconW(NIM_DELETE, api.ctypes.byref(nid))
        except Exception:
            pass

    def _teardown_icon(self, api: Any) -> None:
        with self._lock:
            was_alive = self._alive
        hwnd = self._hwnd
        if hwnd:
            try:
                api.user32.KillTimer(hwnd, TIMER_BALLOON)
            except Exception:
                pass
        if was_alive:
            self._delete_icon(api)

    # ------------------------------------------------------------------ balloons pump
    def _pump_balloons(self) -> None:
        api = self._api
        if api is None:
            return
        while True:
            item, wait = self._queue.next_due()
            if item is not None:
                title, message, tone = item
                try:
                    nid = self._make_nid(NIF_INFO, info=message, title=title, tone=tone)
                    api.shell32.Shell_NotifyIconW(NIM_MODIFY, api.ctypes.byref(nid))
                except Exception:
                    pass
                continue
            if wait is not None and self._hwnd:
                ms = max(1, int(wait * 1000.0 + 0.999))
                try:
                    api.user32.SetTimer(self._hwnd, TIMER_BALLOON, ms, None)
                except Exception:
                    pass
            break

    # ------------------------------------------------------------------ menu / callbacks
    def _show_menu(self) -> int:
        api = self._api
        if api is None:
            return 0
        user32 = api.user32
        wintypes = api.wintypes
        menu = None
        try:
            menu = user32.CreatePopupMenu()
            if not menu:
                return 0
            user32.AppendMenuW(menu, MF_STRING, MENU_OPEN, "Open CouchHop")
            user32.AppendMenuW(menu, MF_STRING, MENU_SETTINGS, "Open Settings")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, MENU_QUIT, "Quit CouchHop")
            pt = wintypes.POINT()
            user32.GetCursorPos(api.ctypes.byref(pt))
            if self._hwnd:
                user32.SetForegroundWindow(self._hwnd)
            cmd = user32.TrackPopupMenuEx(
                menu,
                TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_NONOTIFY,
                int(pt.x),
                int(pt.y),
                self._hwnd,
                None,
            )
            if self._hwnd:
                try:
                    user32.PostMessageW(self._hwnd, WM_NULL, 0, 0)
                except Exception:
                    pass
            return int(cmd or 0)
        except Exception:
            return 0
        finally:
            if menu:
                try:
                    user32.DestroyMenu(menu)
                except Exception:
                    pass

    def _invoke(self, callback: Callable[[], Any] | None) -> None:
        if not callable(callback):
            return

        def _runner() -> None:
            try:
                callback()
            except Exception:
                pass

        try:
            threading.Thread(target=_runner, name="couchhop-tray-action", daemon=True).start()
        except Exception:
            pass

    def _window_proc(self, hwnd: Any, msg: int, wparam: int, lparam: int) -> int:
        api = self._api
        if api is None:
            return 0
        user32 = api.user32
        try:
            if self._taskbar_msg and msg == self._taskbar_msg:
                self._add_icon(api)
                return 0
            if msg == WM_TRAYICON:
                event = int(lparam or 0) & 0xFFFF
                if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self._invoke(self.on_open)
                elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    cmd = self._show_menu()
                    if cmd == MENU_OPEN:
                        self._invoke(self.on_open)
                    elif cmd == MENU_SETTINGS:
                        self._invoke(self.on_settings)
                    elif cmd == MENU_QUIT:
                        self._invoke(self.on_quit)
                return 0
            if msg == WM_TRAY_WAKE:
                self._pump_balloons()
                return 0
            if msg == WM_TIMER and int(wparam or 0) == TIMER_BALLOON:
                try:
                    user32.KillTimer(hwnd, TIMER_BALLOON)
                except Exception:
                    pass
                self._pump_balloons()
                return 0
            if msg == WM_CLOSE:
                self._teardown_icon(api)
                try:
                    user32.DestroyWindow(hwnd)
                except Exception:
                    pass
                try:
                    user32.PostQuitMessage(0)
                except Exception:
                    pass
                return 0
            if msg == WM_DESTROY:
                try:
                    user32.PostQuitMessage(0)
                except Exception:
                    pass
                return 0
        except Exception:
            pass
        try:
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))
        except Exception:
            return 0
