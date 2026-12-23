"""Command-line and desktop entry point for CouchHop."""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import urllib.request

from . import __version__
from .app import CouchHopApp
from .desktop import app_icon, backend_monitor, run_desktop_window
from .paths import Paths
from .server import WebServer


def _say(message: str, *, err: bool = False) -> None:
    stream = sys.stderr if err else sys.stdout
    if stream is None:
        return
    try:
        print(message, file=stream)
    except Exception:
        pass


def _port_free(host: str, port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, int(port)))
            return True
    except OSError:
        return False


def _next_free_port(host: str, start: int, tries: int = 20) -> int:
    for port in range(start, start + tries):
        if _port_free(host, port):
            return port
    raise RuntimeError(f"No free port found near {start}")


def _existing_couchhop(port: int) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.5) as resp:
            data = json.loads(resp.read(8192).decode("utf-8"))
        if isinstance(data, dict) and data.get("app") == "CouchHop":
            return data
    except Exception:
        pass
    return None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="couchhop", description="CouchHop — OpenCode control center")
    p.add_argument("--ui-port", type=int, default=None, help="local UI port (default 42817)")
    p.add_argument("--proxy-port", type=int, default=None, help="local proxy port (default 42828)")
    p.add_argument(
        "--headless",
        "--no-window",
        "--no-browser",
        dest="headless",
        action="store_true",
        help="run without the desktop window (local API/proxy only)",
    )
    p.add_argument("--home", default=None, help="override the user home used for discovery (testing)")
    p.add_argument("--version", action="store_true", help="print version and exit")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.version:
        _say(f"CouchHop {__version__}")
        return 0

    host = "127.0.0.1"
    paths = Paths(home=args.home)
    env_ui = os.environ.get("COUCHHOP_UI_PORT", "").strip()
    env_proxy = os.environ.get("COUCHHOP_PROXY_PORT", "").strip()
    requested_ui = args.ui_port or (int(env_ui) if env_ui.isdigit() else None) or 42817
    requested_proxy = args.proxy_port or (int(env_proxy) if env_proxy.isdigit() else None) or 42828

    # If CouchHop is already serving this UI port, attach a desktop window to it.
    if not _port_free(host, requested_ui):
        health = _existing_couchhop(requested_ui)
        if health:
            url = f"http://{host}:{requested_ui}/"
            _say(f"CouchHop is already running at {url}")
            if args.headless:
                return 0
            try:
                run_desktop_window(
                    url,
                    stop_check=backend_monitor(url),
                    icon=app_icon(),
                    profile_dir=paths.data_dir() / "window-profile",
                )
            except Exception as exc:
                _say(f"CouchHop window could not open: {exc}", err=True)
                return 1
            return 0
        try:
            requested_ui = _next_free_port(host, requested_ui + 1)
        except RuntimeError as exc:
            _say(f"CouchHop: {exc}", err=True)
            return 1

    if not _port_free(host, requested_proxy):
        try:
            requested_proxy = _next_free_port(host, requested_proxy + 1)
        except RuntimeError as exc:
            _say(f"CouchHop: {exc}", err=True)
            return 1

    app = CouchHopApp(paths=paths, ui_port=requested_ui, proxy_port=requested_proxy)
    server = WebServer(app, host=host, port=requested_ui)
    try:
        app.start()
        server.start()
    except Exception as exc:
        _say(f"CouchHop could not start: {exc}", err=True)
        try:
            server.stop()
        except Exception:
            pass
        try:
            app.stop()
        except Exception:
            pass
        return 1

    url = server.url
    _say(f"CouchHop {__version__}")
    _say(f"  App:   {url}")
    _say(f"  Proxy: http://{host}:{app.proxy.port}")
    _say(f"  Data:  {paths.data_dir()}")
    if args.headless:
        _say("Press Ctrl+C to stop. OpenCode is restored to its normal connection on exit.")

    rc = 0
    if args.headless:
        try:
            while not app.wait_for_shutdown(0.5):
                pass
        except KeyboardInterrupt:
            _say("\nStopping CouchHop…")
            app.request_shutdown()
    else:
        try:
            run_desktop_window(
                url,
                stop_check=lambda: app.wait_for_shutdown(0),
                icon=app_icon(),
                profile_dir=paths.data_dir() / "window-profile",
            )
        except Exception as exc:
            _say(f"CouchHop window could not open: {exc}", err=True)
            rc = 1
    try:
        server.stop()
    except Exception:
        pass
    try:
        app.stop()
    except Exception:
        pass
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
