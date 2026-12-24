"""Native bottom-right desktop popups for CouchHop.

One layered, always-on-top Win32 window is driven by a dedicated message-loop
thread.  Every frame is painted into a 32-bit premultiplied DIB with GDI+ and
pushed to the compositor with ``UpdateLayeredWindow``, which gives true
per-pixel transparency, rounded corners and a soft shadow without any UI
framework.

Popups behave like OpenHop's hop alerts, only richer:

* ``notify()`` shows a normal notice for a few seconds (slide up + fade).
* ``hop_begin()`` shows a sticky progress card ("Rotating WARP…", animated
  progress bar) while a rotation is in flight.
* ``hop_finish()`` swaps the same card to the completion/failure state and
  plays a short ding on a successful WARP switch.

The notifier is self-contained: it keeps working while the CouchHop window is
minimized or hidden in the tray.  On non-Windows platforms everything degrades
to a quiet no-op so imports and tests keep working.
"""
from __future__ import annotations

import ctypes
import io
import math
import struct
import sys
import tempfile
import threading
import time
import wave
from collections import deque
from pathlib import Path
from typing import Any, Callable

APP_NAME = "CouchHop"

# ------------------------------------------------------------------ timing (seconds)
ENTER_SECONDS = 0.24
LEAVE_SECONDS = 0.20
NOTICE_SECONDS = 5.5
RESULT_SECONDS = 6.5
FAILED_SECONDS = 6.5
FRAME_MS = 16
QUEUE_LIMIT = 12

# ------------------------------------------------------------------ geometry (logical px @ 96 DPI)
CARD_WIDTH = 392
SHADOW_PAD = 24
SCREEN_MARGIN = 16
RADIUS = 12
ICON_X = 16
ICON_Y = 13
ICON_SIZE = 34
TEXT_X = 62
TEXT_RIGHT = 16
BODY_TOP = 35
BODY_MAX_HEIGHT = 70
BAR_GAP = 9
BAR_HEIGHT = 4
BOTTOM_PAD = 14

# ------------------------------------------------------------------ palette (warm coffee)
CARD_RGB = (35, 28, 23)
BORDER_RGBA = (246, 235, 220, 46)
TITLE_RGB = (246, 236, 221)
BODY_RGB = (203, 188, 169)
MUTED_RGB = (150, 133, 115)
TRACK_RGBA = (246, 236, 221, 30)
ACCENT_RGB = (232, 167, 101)

TONES: dict[str, tuple[int, int, int]] = {
    "info": (155, 185, 207),
    "ok": (148, 199, 161),
    "warn": (233, 189, 110),
    "error": (238, 139, 122),
}

_MDL2_GLYPHS = {"info": "\uE946", "ok": "\uE73E", "warn": "\uE7BA", "error": "\uE783"}
_SYMBOL_FALLBACK = {"info": "i", "ok": "\u2713", "warn": "!", "error": "\u00d7"}

_WM_APP = 0x8000
_WM_POPUP_WAKE = _WM_APP + 11
_WM_TIMER_ANIM = 1
_WM_LBUTTONUP = 0x0202
_WM_CLOSE = 0x0010
_WM_DESTROY = 0x0002
_WM_TIMER = 0x0113
_SW_HIDE = 0
_SW_SHOWNOACTIVATE = 4
_HWND_TOPMOST = -1
_SWP_NOMOVE = 0x0002
_SWP_NOSIZE = 0x0001
_SWP_NOACTIVATE = 0x0010
_WS_POPUP = 0x80000000
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_LAYERED = 0x00080000
_WS_EX_NOACTIVATE = 0x08000000
_ULW_ALPHA = 0x02
_SPI_GETWORKAREA = 0x0030
_DIB_RGB_COLORS = 0
_AC_SRC_OVER = 0
_AC_SRC_ALPHA = 1


# ------------------------------------------------------------------ sound
def build_ding_wav() -> bytes:
    """Return a short, warm two-note chime as a mono 16-bit WAV."""
    rate = 44100
    duration = 0.52
    notes = (
        (1318.51, 0.000, 0.78),  # E6
        (1760.00, 0.085, 0.72),  # A6
        (2637.02, 0.000, 0.10),  # shimmer
    )
    frames = bytearray()
    total = int(rate * duration)
    for i in range(total):
        t = i / rate
        value = 0.0
        for freq, start, gain in notes:
            if t < start:
                continue
            lt = t - start
            env = math.exp(-lt * 9.5) * min(1.0, lt / 0.004)
            value += gain * env * (
                math.sin(2.0 * math.pi * freq * lt)
                + 0.32 * math.sin(2.0 * math.pi * freq * 2.0 * lt) * math.exp(-lt * 16.0)
                + 0.10 * math.sin(2.0 * math.pi * freq * 3.0 * lt) * math.exp(-lt * 22.0)
            )
        # Fade the tail so PlaySound never clicks at the end of the buffer.
        fade = min(1.0, (duration - t) / 0.02)
        value = max(-1.0, min(1.0, value * 0.36 * max(0.0, fade)))
        frames += struct.pack("<h", int(value * 32767))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(bytes(frames))
    return buf.getvalue()


def ding_path() -> Path:
    return Path(tempfile.gettempdir()) / "couchhop" / "chime.wav"


def play_ding(custom: Callable[[], Any] | None = None) -> bool:
    """Play the CouchHop ding asynchronously.  Never raises."""
    if callable(custom):
        try:
            return bool(custom())
        except Exception:
            return False
    if sys.platform != "win32":
        return False
    try:
        import winsound
    except Exception:
        return False
    path = ding_path()
    try:
        if not path.is_file() or path.stat().st_size < 1024:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(build_ding_wav())
            tmp.replace(path)
        winsound.PlaySound(
            str(path),
            winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
        )
        return True
    except Exception:
        pass
    try:
        winsound.PlaySound(
            "SystemNotification",
            winsound.SND_ALIAS | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
        )
        return True
    except Exception:
        return False


def tone_color(tone: Any) -> tuple[int, int, int]:
    return TONES.get(str(tone or "info").lower(), TONES["info"])


def _ease_out(p: float) -> float:
    p = max(0.0, min(1.0, p))
    return 1.0 - (1.0 - p) ** 3


# ------------------------------------------------------------------ platform backend
if sys.platform == "win32":  # pragma: no cover - exercised on Windows only
    from ctypes import wintypes

    class _WNDCLASSEXW(ctypes.Structure):  # type: ignore[name-defined]
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", ctypes.c_void_p),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    class _BLENDFUNCTION(ctypes.Structure):  # type: ignore[name-defined]
        _fields_ = [
            ("BlendOp", ctypes.c_ubyte),
            ("BlendFlags", ctypes.c_ubyte),
            ("SourceConstantAlpha", ctypes.c_ubyte),
            ("AlphaFormat", ctypes.c_ubyte),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):  # type: ignore[name-defined]
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):  # type: ignore[name-defined]
        _fields_ = [
            ("bmiHeader", _BITMAPINFOHEADER),
            ("bmiColors", wintypes.DWORD * 3),
        ]

    class _RectF(ctypes.Structure):  # type: ignore[name-defined]
        _fields_ = [
            ("X", ctypes.c_float),
            ("Y", ctypes.c_float),
            ("Width", ctypes.c_float),
            ("Height", ctypes.c_float),
        ]

    class _GdiplusStartupInput(ctypes.Structure):  # type: ignore[name-defined]
        _fields_ = [
            ("GdiplusVersion", ctypes.c_uint32),
            ("DebugEventCallback", ctypes.c_void_p),
            ("SuppressBackgroundThread", ctypes.c_int),
            ("SuppressExternalCodecs", ctypes.c_int),
        ]

    _WNDPROC = ctypes.WINFUNCTYPE(  # type: ignore[attr-defined]
        ctypes.c_ssize_t,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )

    class _Win32:
        """Win32 handles with explicit prototypes (64-bit safe)."""

        def __init__(self) -> None:
            self.user32 = ctypes.WinDLL("user32", use_last_error=True)
            self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
            self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            u = self.user32
            g = self.gdi32
            k = self.kernel32

            u.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
            u.RegisterClassExW.restype = wintypes.ATOM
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
            u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u.DefWindowProcW.restype = ctypes.c_ssize_t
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
            u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            u.ShowWindow.restype = wintypes.BOOL
            u.SetWindowPos.argtypes = [
                wintypes.HWND,
                wintypes.HWND,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ]
            u.SetWindowPos.restype = wintypes.BOOL
            u.GetDC.argtypes = [wintypes.HWND]
            u.GetDC.restype = wintypes.HDC
            u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
            u.ReleaseDC.restype = ctypes.c_int
            u.UpdateLayeredWindow.argtypes = [
                wintypes.HWND,
                wintypes.HDC,
                ctypes.POINTER(wintypes.POINT),
                ctypes.POINTER(wintypes.SIZE),
                wintypes.HDC,
                ctypes.POINTER(wintypes.POINT),
                wintypes.COLORREF,
                ctypes.POINTER(_BLENDFUNCTION),
                wintypes.DWORD,
            ]
            u.UpdateLayeredWindow.restype = wintypes.BOOL
            u.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
            u.SystemParametersInfoW.restype = wintypes.BOOL
            u.GetDpiForSystem.argtypes = []
            u.GetDpiForSystem.restype = wintypes.UINT
            u.IsWindow.argtypes = [wintypes.HWND]
            u.IsWindow.restype = wintypes.BOOL

            g.CreateCompatibleDC.argtypes = [wintypes.HDC]
            g.CreateCompatibleDC.restype = wintypes.HDC
            g.DeleteDC.argtypes = [wintypes.HDC]
            g.DeleteDC.restype = wintypes.BOOL
            g.CreateDIBSection.argtypes = [
                wintypes.HDC,
                ctypes.POINTER(_BITMAPINFO),
                wintypes.UINT,
                ctypes.POINTER(ctypes.c_void_p),
                wintypes.HANDLE,
                wintypes.DWORD,
            ]
            g.CreateDIBSection.restype = wintypes.HBITMAP
            g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
            g.SelectObject.restype = wintypes.HGDIOBJ
            g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
            g.DeleteObject.restype = wintypes.BOOL

            k.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            k.GetModuleHandleW.restype = wintypes.HMODULE

    class _GdiPlus:
        """Minimal GDI+ flat-API binding used for drawing the popup card."""

        def __init__(self) -> None:
            d = ctypes.WinDLL("gdiplus", use_last_error=True)
            self.dll = d
            p = ctypes.c_void_p

            def sig(name: str, argtypes: list[Any], restype: Any = ctypes.c_int) -> Any:
                fn = getattr(d, name)
                fn.argtypes = argtypes
                fn.restype = restype
                return fn

            self.GdiplusStartup = sig(
                "GdiplusStartup",
                [ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(_GdiplusStartupInput), ctypes.c_void_p],
            )
            self.GdiplusShutdown = sig("GdiplusShutdown", [ctypes.c_size_t], None)
            self.CreateFromHDC = sig("GdipCreateFromHDC", [wintypes.HDC, ctypes.POINTER(p)])
            self.DeleteGraphics = sig("GdipDeleteGraphics", [p])
            self.SetSmoothingMode = sig("GdipSetSmoothingMode", [p, ctypes.c_int])
            self.SetTextRenderingHint = sig("GdipSetTextRenderingHint", [p, ctypes.c_int])
            self.SetPixelOffsetMode = sig("GdipSetPixelOffsetMode", [p, ctypes.c_int])
            self.SetInterpolationMode = sig("GdipSetInterpolationMode", [p, ctypes.c_int])
            self.CreatePath = sig("GdipCreatePath", [ctypes.c_int, ctypes.POINTER(p)])
            self.DeletePath = sig("GdipDeletePath", [p])
            self.AddPathArc = sig(
                "GdipAddPathArc",
                [p, ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float],
            )
            self.AddPathEllipse = sig(
                "GdipAddPathEllipse", [p, ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float]
            )
            self.ClosePathFigure = sig("GdipClosePathFigure", [p])
            self.CreateSolidFill = sig("GdipCreateSolidFill", [ctypes.c_uint32, ctypes.POINTER(p)])
            self.DeleteBrush = sig("GdipDeleteBrush", [p])
            self.FillPath = sig("GdipFillPath", [p, p, p])
            self.DrawPath = sig("GdipDrawPath", [p, p, p])
            self.CreatePen1 = sig("GdipCreatePen1", [ctypes.c_uint32, ctypes.c_float, ctypes.c_int, ctypes.POINTER(p)])
            self.DeletePen = sig("GdipDeletePen", [p])
            self.SetPenStartCap = sig("GdipSetPenStartCap", [p, ctypes.c_int])
            self.SetPenEndCap = sig("GdipSetPenEndCap", [p, ctypes.c_int])
            self.DrawArc = sig(
                "GdipDrawArc",
                [p, p, ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float],
            )
            self.CreateFontFamilyFromName = sig(
                "GdipCreateFontFamilyFromName",
                [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(p)],
            )
            self.DeleteFontFamily = sig("GdipDeleteFontFamily", [p])
            self.CreateFont = sig(
                "GdipCreateFont",
                [p, ctypes.c_float, ctypes.c_int, ctypes.c_int, ctypes.POINTER(p)],
            )
            self.DeleteFont = sig("GdipDeleteFont", [p])
            self.CreateStringFormat = sig("GdipCreateStringFormat", [ctypes.c_int, wintypes.WORD, ctypes.POINTER(p)])
            self.DeleteStringFormat = sig("GdipDeleteStringFormat", [p])
            self.SetStringFormatAlign = sig("GdipSetStringFormatAlign", [p, ctypes.c_int])
            self.SetStringFormatLineAlign = sig("GdipSetStringFormatLineAlign", [p, ctypes.c_int])
            self.SetStringFormatTrimming = sig("GdipSetStringFormatTrimming", [p, ctypes.c_int])
            self.DrawString = sig(
                "GdipDrawString",
                [p, wintypes.LPCWSTR, ctypes.c_int, p, ctypes.POINTER(_RectF), p, p],
            )
            self.MeasureString = sig(
                "GdipMeasureString",
                [p, wintypes.LPCWSTR, ctypes.c_int, p, ctypes.POINTER(_RectF), p, ctypes.POINTER(_RectF), p, p],
            )
            self._token = ctypes.c_size_t()
            startup = _GdiplusStartupInput(1, None, 0, 0)
            status = self.GdiplusStartup(ctypes.byref(self._token), ctypes.byref(startup), None)
            if status != 0:
                raise OSError(f"GdiplusStartup failed ({status})")

        def startup_token(self) -> int:
            return int(self._token.value or 0)

        def shutdown(self) -> None:
            token = self._token.value
            if token:
                try:
                    self.GdiplusShutdown(token)
                except Exception:
                    pass
                self._token = ctypes.c_size_t()


else:  # pragma: no cover - non-Windows fallback

    class _Win32:  # type: ignore[no-redef]
        pass

    class _GdiPlus:  # type: ignore[no-redef]
        pass

    wintypes = None  # type: ignore[assignment]


_BACKEND_LOCK = threading.Lock()
_WIN32: Any = None


def _win32() -> Any:
    global _WIN32
    if sys.platform != "win32":
        return None
    with _BACKEND_LOCK:
        if _WIN32 is None:
            try:
                _WIN32 = _Win32()
            except Exception:
                _WIN32 = False
        return _WIN32 or None


def _argb(a: int, r: int, g: int, b: int) -> int:
    return ((int(a) & 0xFF) << 24) | ((int(r) & 0xFF) << 16) | ((int(g) & 0xFF) << 8) | (int(b) & 0xFF)


class PopupNotifier:
    """Animated bottom-right desktop popups with a hop progress lifecycle."""

    def __init__(
        self,
        *,
        on_click: Callable[[], Any] | None = None,
        sound: Callable[[], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._on_click = on_click
        self._sound = sound
        self._clock = clock
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._alive = False
        self._hwnd: int = 0
        self._ready = threading.Event()
        self._queue: deque[dict[str, Any]] = deque()
        self._urgent: dict[str, Any] | None = None
        self._active: dict[str, Any] | None = None
        self._hop: dict[str, Any] | None = None
        self._class_name = f"CouchHopPopup_{id(self):x}"
        self._wndproc_cb: Any = None
        self._api: Any = None
        self._gp: Any = None
        self._phase = "hidden"
        self._phase_t0 = 0.0
        self._dismiss_at: float | None = None
        self._dirty = True
        self._timer_on = False
        self._last_tick = 0.0
        self._screen_dc = 0
        self._measure_gfx = None
        self._memdc = 0
        self._dib = 0
        self._bits = 0
        self._dib_w = 0
        self._dib_h = 0
        self._scale = 1.0
        self._families: dict[str, Any] = {}
        self._fonts: dict[str, Any] = {}
        self._icon_font_kind = "mdl2"
        self._last_frame: dict[str, Any] = {}

    # ------------------------------------------------------------------ state
    @property
    def alive(self) -> bool:
        with self._lock:
            thread = self._thread
            return bool(self._alive and thread is not None and thread.is_alive())

    def start(self, timeout: float = 4.0) -> bool:
        if self.alive:
            return True
        if sys.platform != "win32":
            return False
        if _win32() is None:
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._ready.clear()
            self._alive = False
            self._thread = threading.Thread(target=self._thread_main, name="couchhop-popup", daemon=True)
            self._thread.start()
        self._ready.wait(timeout)
        return self.alive

    def stop(self, timeout: float = 3.0) -> None:
        with self._lock:
            thread = self._thread
            hwnd = self._hwnd
            self._queue.clear()
            self._urgent = None
            self._hop = None
        if thread is None or not thread.is_alive():
            with self._lock:
                self._alive = False
            return
        if hwnd and sys.platform == "win32":
            api = _win32()
            if api is not None:
                try:
                    api.user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
                except Exception:
                    pass
        try:
            thread.join(timeout)
        except Exception:
            pass
        if not thread.is_alive():
            with self._lock:
                self._alive = False
                self._hwnd = 0

    # ------------------------------------------------------------------ queue API
    def _post_wake(self) -> None:
        with self._lock:
            hwnd = self._hwnd
        if hwnd:
            api = _win32()
            if api is not None:
                try:
                    api.user32.PostMessageW(hwnd, _WM_POPUP_WAKE, 0, 0)
                except Exception:
                    pass

    def notify(self, title: str, message: str, tone: str = "info") -> bool:
        """Queue a standard notice popup.  Returns False when not running."""
        with self._lock:
            if not self._alive:
                return False
            clean_tone = str(tone or "info").lower()
            if clean_tone not in TONES:
                clean_tone = "info"
            item: dict[str, Any] = {
                "kind": "notice",
                "title": str(title or APP_NAME).strip() or APP_NAME,
                "message": str(message or "").strip(),
                "tone": clean_tone,
                "dwell": NOTICE_SECONDS,
                "progress": None,
                "ding": False,
            }
            if len(self._queue) >= QUEUE_LIMIT:
                self._queue.popleft()
            self._queue.append(item)
        self._post_wake()
        return True

    def hop_begin(self, lane: str = "warp") -> bool:
        """Show the sticky rotation card with the animated progress bar."""
        lane_key = "tor" if str(lane or "").lower() == "tor" else "warp"
        label = "Tor" if lane_key == "tor" else "WARP"
        with self._lock:
            if not self._alive:
                return False
            item: dict[str, Any] = {
                "kind": "hop",
                "lane": lane_key,
                "title": f"Rotating {label}\u2026",
                "message": f"OpenCode is paused until the new {label} address is ready.",
                "tone": "info",
                "dwell": 0.0,
                "progress": None,
                "ding": False,
            }
            self._hop = item
            self._urgent = item
        self._post_wake()
        return True

    def hop_progress(self, fraction: float | None = None) -> bool:
        """Update the in-flight rotation progress (None keeps the sweep)."""
        with self._lock:
            item = self._hop
            if item is None or not self._alive:
                return False
            if fraction is not None:
                try:
                    item["progress"] = max(0.0, min(1.0, float(fraction)))
                except (TypeError, ValueError):
                    return False
        return True

    def hop_finish(self, ok: bool, lane: str = "warp", ip: str = "", detail: str = "") -> bool:
        """Swap the rotation card to its completion or failure state."""
        lane_key = "tor" if str(lane or "").lower() == "tor" else "warp"
        label = "Tor" if lane_key == "tor" else "WARP"
        with self._lock:
            if not self._alive:
                return False
            self._hop = None
            ip_text = str(ip or "").strip()
            if ok:
                if lane_key == "tor":
                    title = "New Tor exit live"
                else:
                    title = "New IP live"
                if ip_text:
                    message = f"Rotated to {ip_text}. OpenCode is unblocked \u2014 check your chat."
                else:
                    message = "OpenCode is unblocked \u2014 check your chat."
                item: dict[str, Any] = {
                    "kind": "done",
                    "lane": lane_key,
                    "title": title,
                    "message": message,
                    "tone": "ok",
                    "dwell": RESULT_SECONDS,
                    "progress": None,
                    # The ding belongs to a successful WARP switch.
                    "ding": lane_key == "warp",
                }
            else:
                note = str(detail or "").strip() or "The new address could not be verified. Try Hop now or switch lanes."
                item = {
                    "kind": "failed",
                    "lane": lane_key,
                    "title": f"Couldn't rotate {label}",
                    "message": note,
                    "tone": "error",
                    "dwell": FAILED_SECONDS,
                    "progress": None,
                    "ding": False,
                }
            self._urgent = item
        self._post_wake()
        return True

    # ------------------------------------------------------------------ thread
    def _thread_main(self) -> None:
        try:
            self._run()
        except Exception:
            pass
        finally:
            with self._lock:
                self._alive = False
                self._hwnd = 0
            self._ready.set()

    def _run(self) -> None:  # pragma: no cover - Windows message loop
        api = _win32()
        if api is None:
            return
        self._api = api
        gp = _GdiPlus()
        self._gp = gp
        u = api.user32
        ctypes_mod = ctypes
        hinstance = api.kernel32.GetModuleHandleW(None)
        self._wndproc_cb = _WNDPROC(self._window_proc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes_mod.sizeof(_WNDCLASSEXW)
        wc.style = 0
        wc.lpfnWndProc = ctypes_mod.cast(self._wndproc_cb, ctypes.c_void_p)
        wc.hInstance = hinstance
        wc.lpszClassName = self._class_name
        atom = u.RegisterClassExW(ctypes_mod.byref(wc))
        if not atom:
            gp.shutdown()
            return
        hwnd = 0
        try:
            hwnd = u.CreateWindowExW(
                _WS_EX_TOPMOST | _WS_EX_TOOLWINDOW | _WS_EX_LAYERED | _WS_EX_NOACTIVATE,
                self._class_name,
                APP_NAME,
                _WS_POPUP,
                0,
                0,
                10,
                10,
                None,
                None,
                hinstance,
                None,
            )
            if not hwnd:
                return
            try:
                self._scale = max(1.0, float(u.GetDpiForSystem()) / 96.0)
            except Exception:
                self._scale = 1.0
            self._screen_dc = int(u.GetDC(None) or 0)
            try:
                mgfx = ctypes.c_void_p()
                if gp.CreateFromHDC(self._screen_dc, ctypes.byref(mgfx)) == 0 and mgfx.value:
                    self._measure_gfx = mgfx
            except Exception:
                self._measure_gfx = None
            try:
                self._load_fonts()
            except Exception:
                pass
            with self._lock:
                self._hwnd = int(hwnd)
                self._alive = True
            self._ready.set()

            msg = wintypes.MSG()
            while True:
                ret = u.GetMessageW(ctypes_mod.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                u.TranslateMessage(ctypes_mod.byref(msg))
                u.DispatchMessageW(ctypes_mod.byref(msg))
        finally:
            self._cleanup_gdi()
            try:
                self._free_fonts()
            except Exception:
                pass
            self._gp = None
            try:
                gp.shutdown()
            except Exception:
                pass
            with self._lock:
                self._alive = False
                self._hwnd = 0
            if hwnd:
                try:
                    u.DestroyWindow(hwnd)
                except Exception:
                    pass
            try:
                u.UnregisterClassW(self._class_name, hinstance)
            except Exception:
                pass
            self._wndproc_cb = None

    def _window_proc(self, hwnd: Any, msg: int, wparam: int, lparam: int) -> int:  # pragma: no cover
        api = self._api
        if api is None:
            return 0
        u = api.user32
        try:
            if msg == _WM_POPUP_WAKE:
                self._ensure_timer()
                self._tick()
                return 0
            if msg == _WM_TIMER and int(wparam or 0) == _WM_TIMER_ANIM:
                self._tick()
                return 0
            if msg == _WM_LBUTTONUP:
                callback = self._on_click
                if callable(callback):
                    def _run() -> None:
                        try:
                            callback()
                        except Exception:
                            pass
                    try:
                        threading.Thread(target=_run, name="couchhop-popup-click", daemon=True).start()
                    except Exception:
                        pass
                return 0
            if msg == _WM_CLOSE:
                try:
                    u.DestroyWindow(hwnd)
                except Exception:
                    pass
                return 0
            if msg == _WM_DESTROY:
                try:
                    u.KillTimer(hwnd, _WM_TIMER_ANIM)
                except Exception:
                    pass
                self._timer_on = False
                try:
                    u.PostQuitMessage(0)
                except Exception:
                    pass
                return 0
        except Exception:
            pass
        try:
            return int(u.DefWindowProcW(hwnd, msg, wparam, lparam))
        except Exception:
            return 0

    def _ensure_timer(self) -> None:
        if self._timer_on or not self._hwnd or self._api is None:
            return
        try:
            self._api.user32.SetTimer(self._hwnd, _WM_TIMER_ANIM, FRAME_MS, None)
            self._timer_on = True
        except Exception:
            pass

    def _stop_timer(self) -> None:
        if not self._timer_on or not self._hwnd or self._api is None:
            return
        try:
            self._api.user32.KillTimer(self._hwnd, _WM_TIMER_ANIM)
        except Exception:
            pass
        self._timer_on = False

    # ------------------------------------------------------------------ state machine
    def _activate(self, item: dict[str, Any], now: float) -> None:
        self._active = item
        self._dirty = True
        self._last_frame = {}
        if item.get("ding"):
            item["ding"] = False
            try:
                play_ding(self._sound)
            except Exception:
                pass
        if item.get("kind") == "hop":
            self._dismiss_at = None
        else:
            self._dismiss_at = now + float(item.get("dwell") or NOTICE_SECONDS)
        if self._phase in ("hidden", "leaving", "entering"):
            self._phase = "entering"
            self._phase_t0 = now
        else:
            self._phase = "visible"
            self._phase_t0 = now

    def _tick(self) -> None:  # pragma: no cover - exercised live
        now = float(self._clock())
        if now - self._last_tick < 0.011:
            return
        self._last_tick = now
        with self._lock:
            urgent = self._urgent
            self._urgent = None
        if urgent is not None:
            self._activate(urgent, now)
        if self._phase == "hidden":
            with self._lock:
                queued = self._queue.popleft() if self._queue else None
            if queued is None:
                self._stop_timer()
                return
            self._activate(queued, now)

        active = self._active
        if active is None:
            self._phase = "hidden"
            self._stop_timer()
            return

        alpha = 1.0
        offset = 0.0
        render = self._dirty
        if self._phase == "entering":
            p = (now - self._phase_t0) / ENTER_SECONDS
            if p >= 1.0:
                p = 1.0
                self._phase = "visible"
                self._phase_t0 = now
            eased = _ease_out(p)
            alpha = eased
            offset = (1.0 - eased) * 14.0
            render = True
        elif self._phase == "visible":
            if active.get("kind") == "hop":
                render = True
            if self._dismiss_at is not None and now >= self._dismiss_at:
                self._phase = "leaving"
                self._phase_t0 = now
                render = True
        if self._phase == "leaving":
            p = (now - self._phase_t0) / LEAVE_SECONDS
            if p >= 1.0:
                self._finish_leaving(now)
                return
            eased = p * p
            alpha = 1.0 - eased
            offset = eased * 10.0
            render = True

        if render:
            self._dirty = False
            try:
                self._render(active, now, alpha, offset)
            except Exception:
                pass

    def _finish_leaving(self, now: float) -> None:
        self._active = None
        self._last_frame = {}
        self._phase = "hidden"
        self._dismiss_at = None
        self._dirty = True
        with self._lock:
            has_work = bool(self._queue or self._urgent)
        if not has_work:
            self._stop_timer()
        if self._hwnd and self._api is not None:
            try:
                self._api.user32.ShowWindow(self._hwnd, _SW_HIDE)
            except Exception:
                pass

    # ------------------------------------------------------------------ GDI+ helpers (thread only)
    def _load_fonts(self) -> None:
        gp = self._gp
        if gp is None:
            return
        fam: dict[str, Any] = {}
        for key, names in (
            ("ui", ("Segoe UI",)),
            ("semibold", ("Segoe UI Semibold", "Segoe UI")),
            ("mdl2", ("Segoe MDL2 Assets",)),
            ("symbol", ("Segoe UI Symbol", "Segoe UI")),
        ):
            for name in names:
                ptr = ctypes.c_void_p()
                status = gp.CreateFontFamilyFromName(name, None, ctypes.byref(ptr))
                if status == 0 and ptr.value:
                    fam[key] = (ptr, name)
                    break
        self._families = fam
        if "mdl2" in fam:
            self._icon_font_kind = "mdl2"
        elif "symbol" in fam:
            self._icon_font_kind = "symbol"
        else:
            self._icon_font_kind = "ui"

    def _free_fonts(self) -> None:
        gp = self._gp
        if gp is not None:
            for font in list(self._fonts.values()):
                try:
                    gp.DeleteFont(font)
                except Exception:
                    pass
            for family, _name in list(self._families.values()):
                try:
                    gp.DeleteFontFamily(family)
                except Exception:
                    pass
        self._fonts = {}
        self._families = {}

    def _font(self, key: str) -> Any:
        font = self._fonts.get(key)
        if font is not None:
            return font
        gp = self._gp
        scale = self._scale
        style = 0
        if key == "title" and "segui-semibold" not in self._families:
            pass
        if key == "title":
            family = self._families.get("semibold", self._families.get("ui"))
            size = 13.6 * scale
            if self._families.get("semibold", (None, ""))[1] != "Segoe UI Semibold":
                style = 1
        elif key == "body":
            family = self._families.get("ui")
            size = 12.4 * scale
        elif key == "app":
            family = self._families.get("ui")
            size = 10.4 * scale
        elif key == "glyph":
            if self._icon_font_kind == "mdl2":
                family = self._families.get("mdl2")
                size = 15.0 * scale
            elif self._icon_font_kind == "symbol":
                family = self._families.get("symbol")
                size = 15.5 * scale
                style = 1
            else:
                family = self._families.get("ui")
                size = 15.5 * scale
                style = 1
        elif key == "spinner":
            family = None
            size = 0.0
        else:
            family = self._families.get("ui")
            size = 12.4 * scale
        ptr = ctypes.c_void_p()
        if family is not None:
            status = gp.CreateFont(family[0], float(size), style, 2, ctypes.byref(ptr))
            if status != 0:
                ptr = ctypes.c_void_p()
        self._fonts[key] = ptr
        return ptr

    def _glyph(self, tone: str) -> str:
        if self._icon_font_kind == "mdl2":
            return _MDL2_GLYPHS.get(tone, _MDL2_GLYPHS["info"])
        if tone == "info":
            return "i"
        return _SYMBOL_FALLBACK.get(tone, "i")

    def _round_path(self, x: float, y: float, w: float, h: float, radius: float) -> Any:
        gp = self._gp
        r = max(0.0, min(float(radius), w / 2.0, h / 2.0))
        path = ctypes.c_void_p()
        gp.CreatePath(0, ctypes.byref(path))
        d = r * 2.0
        gp.AddPathArc(path, x, y, d, d, 180.0, 90.0)
        gp.AddPathArc(path, x + w - d, y, d, d, 270.0, 90.0)
        gp.AddPathArc(path, x + w - d, y + h - d, d, d, 0.0, 90.0)
        gp.AddPathArc(path, x, y + h - d, d, d, 90.0, 90.0)
        gp.ClosePathFigure(path)
        return path

    def _fill_round(self, x: float, y: float, w: float, h: float, radius: float, color: int) -> None:
        gp = self._gp
        path = self._round_path(x, y, w, h, radius)
        brush = ctypes.c_void_p()
        gp.CreateSolidFill(color, ctypes.byref(brush))
        gp.FillPath(self._gfx, brush, path)
        gp.DeleteBrush(brush)
        gp.DeletePath(path)

    def _string_format(self, *, wrap: bool, align: int = 0, line_center: bool = False, ellipsis: int | None = None) -> Any:
        gp = self._gp
        fmt = ctypes.c_void_p()
        gp.CreateStringFormat(0 if wrap else 0x1000, 0, ctypes.byref(fmt))
        gp.SetStringFormatAlign(fmt, align)
        gp.SetStringFormatLineAlign(fmt, 1 if line_center else 0)
        if ellipsis is not None:
            gp.SetStringFormatTrimming(fmt, ellipsis)
        return fmt

    def _measure(self, text: str, font: Any, width: float, max_height: float, *, wrap: bool) -> float:
        gp = self._gp
        gfx = self._measure_gfx
        if gp is None or gfx is None:
            return max_height
        fmt = self._string_format(wrap=wrap, ellipsis=4 if wrap else 3)
        rect = _RectF(0.0, 0.0, float(width), float(max_height))
        bounds = _RectF()
        try:
            gp.MeasureString(gfx, text, -1, font, ctypes.byref(rect), fmt, ctypes.byref(bounds), None, None)
            return float(bounds.Height)
        finally:
            gp.DeleteStringFormat(fmt)

    def _draw_text(
        self,
        text: str,
        font: Any,
        rgb: tuple[int, int, int],
        x: float,
        y: float,
        w: float,
        h: float,
        *,
        wrap: bool,
        align: int = 0,
        line_center: bool = False,
        ellipsis: int | None = None,
        alpha: int = 255,
    ) -> None:
        if not text or font is None or not font.value:
            return
        gp = self._gp
        fmt = self._string_format(wrap=wrap, align=align, line_center=line_center, ellipsis=ellipsis)
        brush = ctypes.c_void_p()
        gp.CreateSolidFill(_argb(alpha, rgb[0], rgb[1], rgb[2]), ctypes.byref(brush))
        rect = _RectF(float(x), float(y), float(w), float(h))
        try:
            gp.DrawString(self._gfx, text, -1, font, ctypes.byref(rect), fmt, brush)
        finally:
            gp.DeleteBrush(brush)
            gp.DeleteStringFormat(fmt)

    # ------------------------------------------------------------------ bitmap/render
    def _ensure_dib(self, width: int, height: int) -> bool:  # pragma: no cover - Windows only
        if width <= 0 or height <= 0:
            return False
        if self._dib and self._dib_w == width and self._dib_h == height:
            return True
        self._release_dib()
        api = self._api
        if api is None:
            return False
        g = api.gdi32
        memdc = g.CreateCompatibleDC(self._screen_dc)
        if not memdc:
            return False
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        dib = g.CreateDIBSection(memdc, ctypes.byref(bmi), _DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
        if not dib or not bits.value:
            g.DeleteDC(memdc)
            return False
        g.SelectObject(memdc, dib)
        self._memdc = int(memdc)
        self._dib = int(dib)
        self._bits = int(bits.value)
        self._dib_w = width
        self._dib_h = height
        return True

    def _release_dib(self) -> None:  # pragma: no cover - Windows only
        """Free the current frame bitmap but keep the screen DC alive.

        The measuring graphics context is bound to the screen DC, so it must
        survive resize/re-render passes; only teardown releases it.
        """
        api = self._api
        if api is None:
            return
        g = api.gdi32
        if self._memdc:
            try:
                g.DeleteDC(self._memdc)
            except Exception:
                pass
        if self._dib:
            try:
                g.DeleteObject(self._dib)
            except Exception:
                pass
        self._memdc = 0
        self._dib = 0
        self._bits = 0
        self._dib_w = 0
        self._dib_h = 0

    def _cleanup_gdi(self) -> None:  # pragma: no cover - Windows only
        api = self._api
        if api is None:
            return
        self._release_dib()
        mgfx = self._measure_gfx
        if mgfx is not None and self._gp is not None:
            try:
                self._gp.DeleteGraphics(mgfx)
            except Exception:
                pass
            self._measure_gfx = None
        if self._screen_dc:
            try:
                api.user32.ReleaseDC(None, self._screen_dc)
            except Exception:
                pass
        self._screen_dc = 0

    def _render(self, item: dict[str, Any], now: float, alpha: float, offset: float) -> None:  # pragma: no cover
        api = self._api
        gp = self._gp
        if api is None or gp is None or not self._hwnd:
            return
        S = self._scale
        kind = str(item.get("kind") or "notice")
        tone = str(item.get("tone") or "info")
        if kind in ("hop", "done"):
            tone_key = "info"
        elif kind == "failed":
            tone_key = "error"
        else:
            tone_key = tone if tone in TONES else "info"
        tone_rgb = tone_color(tone_key if kind != "done" else "ok")

        text_x = TEXT_X * S
        text_w = (CARD_WIDTH - TEXT_X - TEXT_RIGHT) * S
        body_y = BODY_TOP * S
        body_font = self._font("body")
        body_h = self._measure(
            str(item.get("message") or ""),
            body_font,
            text_w,
            BODY_MAX_HEIGHT * S,
            wrap=True,
        )
        body_h = max(body_h, 16.0 * S)
        body_h = float(math.ceil(min(body_h, BODY_MAX_HEIGHT * S)))
        has_bar = kind == "hop"
        extra = (BAR_GAP + BAR_HEIGHT + 1) * S if has_bar else 0.0
        card_h = float(math.ceil(body_y + body_h + extra + BOTTOM_PAD * S))
        card_x = SHADOW_PAD * S
        card_y = SHADOW_PAD * S
        card_w = CARD_WIDTH * S
        win_w = int(math.ceil((CARD_WIDTH + SHADOW_PAD * 2) * S))
        win_h = int(math.ceil(card_h + SHADOW_PAD * 2))
        if not self._ensure_dib(win_w, win_h):
            return

        # Clear to fully transparent.
        ctypes.memset(self._bits, 0, win_w * win_h * 4)
        gfx = ctypes.c_void_p()
        gp.CreateFromHDC(self._memdc, ctypes.byref(gfx))
        self._gfx = gfx
        gp.SetSmoothingMode(gfx, 4)
        gp.SetTextRenderingHint(gfx, 3)
        gp.SetPixelOffsetMode(gfx, 4)
        gp.SetInterpolationMode(gfx, 7)
        try:
            # ---- soft shadow
            for grow, sa, dy in ((7.0, 6, 5.0), (5.0, 8, 4.0), (3.0, 11, 3.0), (1.5, 14, 2.0)):
                gr = grow * S
                self._fill_round(
                    card_x - gr,
                    card_y - gr + dy * S,
                    card_w + gr * 2.0,
                    card_h + gr * 2.0,
                    (RADIUS + grow) * S,
                    _argb(sa, 0, 0, 0),
                )
            # ---- card
            self._fill_round(card_x, card_y, card_w, card_h, RADIUS * S, _argb(249, *CARD_RGB))
            border = self._round_path(card_x + 0.5, card_y + 0.5, card_w - 1.0, card_h - 1.0, RADIUS * S)
            pen = ctypes.c_void_p()
            gp.CreatePen1(_argb(*BORDER_RGBA), max(1.0, 1.0 * S), 2, ctypes.byref(pen))
            gp.DrawPath(gfx, pen, border)
            gp.DeletePen(pen)
            gp.DeletePath(border)

            # ---- icon tile
            tile_x = card_x + ICON_X * S
            tile_y = card_y + ICON_Y * S
            tile = ICON_SIZE * S
            self._fill_round(tile_x, tile_y, tile, tile, 9.0 * S, _argb(34, *tone_rgb))
            if kind == "hop":
                # Rotating arc spinner.
                arc_pen = ctypes.c_void_p()
                gp.CreatePen1(_argb(255, *ACCENT_RGB), max(1.5, 2.4 * S), 2, ctypes.byref(arc_pen))
                gp.SetPenStartCap(arc_pen, 2)
                gp.SetPenEndCap(arc_pen, 2)
                inset = 9.5 * S
                angle = (now * 300.0) % 360.0
                gp.DrawArc(
                    gfx,
                    arc_pen,
                    tile_x + inset,
                    tile_y + inset,
                    tile - inset * 2.0,
                    tile - inset * 2.0,
                    angle,
                    250.0,
                )
                gp.DeletePen(arc_pen)
            else:
                glyph = self._glyph(tone_key)
                glyph_font = self._font("glyph")
                self._draw_text(
                    glyph,
                    glyph_font,
                    tone_rgb,
                    tile_x,
                    tile_y + (1.0 if self._icon_font_kind == "mdl2" else 0.0),
                    tile,
                    tile,
                    wrap=False,
                    align=1,
                    line_center=True,
                    ellipsis=None,
                )

            # ---- text
            title_h = 20.0 * S
            self._draw_text(
                str(item.get("title") or APP_NAME),
                self._font("title"),
                TITLE_RGB,
                text_x,
                card_y + 12.0 * S,
                text_w - 58.0 * S,
                title_h,
                wrap=False,
                align=0,
                line_center=True,
                ellipsis=3,
            )
            self._draw_text(
                APP_NAME,
                self._font("app"),
                MUTED_RGB,
                text_x + text_w - 70.0 * S,
                card_y + 13.0 * S,
                70.0 * S,
                18.0 * S,
                wrap=False,
                align=2,
                line_center=True,
                ellipsis=None,
                alpha=220,
            )
            self._draw_text(
                str(item.get("message") or ""),
                body_font,
                BODY_RGB,
                text_x,
                card_y + body_y,
                text_w,
                body_h + 1.0,
                wrap=True,
                align=0,
                ellipsis=4,
            )

            # ---- progress bar
            if has_bar:
                bar_x = text_x
                bar_y = card_y + body_y + body_h + BAR_GAP * S
                bar_w = text_w
                bar_h = BAR_HEIGHT * S
                self._fill_round(bar_x, bar_y, bar_w, bar_h, bar_h / 2.0, _argb(*TRACK_RGBA))
                progress = item.get("progress")
                if progress is None:
                    seg_w = bar_w * 0.34
                    phase = 0.5 - 0.5 * math.cos(now * 5.2)
                    seg_x = bar_x + (bar_w - seg_w) * phase
                    self._fill_round(seg_x, bar_y, seg_w, bar_h, bar_h / 2.0, _argb(255, *ACCENT_RGB))
                else:
                    p = max(0.0, min(1.0, float(progress)))
                    if p > 0.0:
                        fill_w = max(bar_h, bar_w * p)
                        fill_w = min(bar_w, fill_w)
                        self._fill_round(bar_x, bar_y, fill_w, bar_h, bar_h / 2.0, _argb(255, *ACCENT_RGB))
        finally:
            try:
                gp.DeleteGraphics(gfx)
            except Exception:
                pass

        # ---- push the frame to the compositor
        u = api.user32
        work = wintypes.RECT()
        try:
            u.SystemParametersInfoW(_SPI_GETWORKAREA, 0, ctypes.byref(work), 0)
        except Exception:
            work = wintypes.RECT(0, 0, 1920, 1080)
        margin = int(round(SCREEN_MARGIN * S))
        slide_x = 0
        slide_y = int(round(offset * S))
        dst_x = int(work.right) - win_w - margin + slide_x
        dst_y = int(work.bottom) - win_h - margin + slide_y
        dst = wintypes.POINT(dst_x, dst_y)
        size = wintypes.SIZE(win_w, win_h)
        src = wintypes.POINT(0, 0)
        clamped = max(0, min(255, int(round(alpha * 255.0))))
        blend = _BLENDFUNCTION(_AC_SRC_OVER, 0, clamped, _AC_SRC_ALPHA)
        try:
            if not self._last_frame.get("shown"):
                u.ShowWindow(self._hwnd, _SW_SHOWNOACTIVATE)
                u.SetWindowPos(self._hwnd, _HWND_TOPMOST, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE)
                self._last_frame["shown"] = True
            ok = u.UpdateLayeredWindow(
                self._hwnd,
                self._screen_dc,
                ctypes.byref(dst),
                ctypes.byref(size),
                self._memdc,
                ctypes.byref(src),
                0,
                ctypes.byref(blend),
                _ULW_ALPHA,
            )
            self._last_frame.update({"ok": bool(ok), "x": dst_x, "y": dst_y, "w": win_w, "h": win_h, "alpha": clamped})
        except Exception:
            pass


__all__ = [
    "APP_NAME",
    "PopupNotifier",
    "TONES",
    "build_ding_wav",
    "ding_path",
    "play_ding",
    "tone_color",
]
