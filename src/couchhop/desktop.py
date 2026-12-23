"""Native desktop window hosting the CouchHop control center.

On Windows the UI runs inside a pywebview / Edge WebView2 app window with the
CouchHop icon, dark background, and no browser chrome. If pywebview is not
available, CouchHop falls back to a chromeless Edge/Chrome ``--app`` window so
it still behaves like an app instead of a browser tab.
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
from typing import Callable

APP_NAME = "CouchHop"
WINDOW_TITLE = "CouchHop"
WINDOW_WIDTH = 1320
WINDOW_HEIGHT = 900
MIN_WIDTH = 1020
MIN_HEIGHT = 680
BACKGROUND = "#151619"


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


def _run_webview(
    url: str,
    *,
    stop_check: Callable[[], bool] | None,
    icon: Path | None,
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
            background_color=BACKGROUND,
            text_select=True,
            zoomable=False,
            confirm_close=False,
        )
    except Exception:
        return False
    if window is None:
        return False

    def _on_closed() -> None:
        closed.set()

    def _on_shown() -> None:
        shown.set()

    window.events.closed += _on_closed
    window.events.shown += _on_shown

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
                window.destroy()
            except Exception:
                pass

    gui = "edgechromium" if sys.platform == "win32" else None
    try:
        webview.start(_watcher if stop_check is not None else None, gui=gui, icon=str(icon) if icon else None)
    except Exception:
        if not shown.is_set():
            return False
        raise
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


def _run_app_browser(
    url: str,
    *,
    stop_check: Callable[[], bool] | None,
    profile_dir: Path | None,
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
    args = [
        str(exe),
        f"--app={url}",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-background-mode",
        f"--window-size={WINDOW_WIDTH},{WINDOW_HEIGHT}",
    ]
    try:
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False
    try:
        while proc.poll() is None:
            if stop_check is not None:
                try:
                    if stop_check():
                        proc.terminate()
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                        break
                except Exception:
                    pass
            time.sleep(0.2)
    except KeyboardInterrupt:
        try:
            proc.terminate()
        except Exception:
            pass
    return True


def run_desktop_window(
    url: str,
    *,
    stop_check: Callable[[], bool] | None = None,
    icon: Path | None = None,
    profile_dir: Path | None = None,
) -> None:
    """Show CouchHop in a native app window and block until it closes.

    ``stop_check`` is polled a few times per second; when it returns True the
    window closes automatically (used when CouchHop shuts down from the API).
    """
    if _run_webview(url, stop_check=stop_check, icon=icon or app_icon()):
        return
    if _run_app_browser(url, stop_check=stop_check, profile_dir=profile_dir):
        return
    raise RuntimeError(
        "No desktop window backend is available. Install Microsoft Edge WebView2 Runtime and try again."
    )
