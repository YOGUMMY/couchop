"""Command-line entry point for CouchHop."""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

from . import __version__
from .app import CouchHopApp
from .paths import Paths
from .server import WebServer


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


def _open_browser(url: str) -> None:
    def _go() -> None:
        time.sleep(0.45)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=_go, daemon=True).start()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="couchhop", description="CouchHop — OpenCode control center")
    p.add_argument("--ui-port", type=int, default=None, help="local web UI port (default 42817)")
    p.add_argument("--proxy-port", type=int, default=None, help="local proxy port (default 42828)")
    p.add_argument("--no-browser", action="store_true", help="do not open the web UI automatically")
    p.add_argument("--home", default=None, help="override the user home used for discovery (testing)")
    p.add_argument("--version", action="store_true", help="print version and exit")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.version:
        print(f"CouchHop {__version__}")
        return 0

    host = "127.0.0.1"
    paths = Paths(home=args.home)
    env_ui = os.environ.get("COUCHHOP_UI_PORT", "").strip()
    env_proxy = os.environ.get("COUCHHOP_PROXY_PORT", "").strip()
    requested_ui = args.ui_port or (int(env_ui) if env_ui.isdigit() else None) or 42817
    requested_proxy = args.proxy_port or (int(env_proxy) if env_proxy.isdigit() else None) or 42828

    # If CouchHop is already serving this UI port, just open it.
    if not _port_free(host, requested_ui):
        health = _existing_couchhop(requested_ui)
        if health:
            url = f"http://{host}:{requested_ui}/"
            print(f"CouchHop is already running at {url}")
            if not args.no_browser and not os.environ.get("COUCHHOP_NO_BROWSER"):
                _open_browser(url)
            return 0
        try:
            requested_ui = _next_free_port(host, requested_ui + 1)
        except RuntimeError as exc:
            print(f"CouchHop: {exc}", file=sys.stderr)
            return 1

    if not _port_free(host, requested_proxy):
        try:
            requested_proxy = _next_free_port(host, requested_proxy + 1)
        except RuntimeError as exc:
            print(f"CouchHop: {exc}", file=sys.stderr)
            return 1

    app = CouchHopApp(paths=paths, ui_port=requested_ui, proxy_port=requested_proxy)
    server = WebServer(app, host=host, port=requested_ui)
    try:
        app.start()
        server.start()
    except Exception as exc:
        print(f"CouchHop could not start: {exc}", file=sys.stderr)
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
    print(f"CouchHop {__version__}")
    print(f"  UI:    {url}")
    print(f"  Proxy: http://{host}:{app.proxy.port}")
    print(f"  Data:  {paths.data_dir()}")
    print("Press Ctrl+C to stop. OpenCode is restored to its normal connection on exit.")
    if not args.no_browser and not os.environ.get("COUCHHOP_NO_BROWSER"):
        _open_browser(url)

    try:
        while not app.wait_for_shutdown(0.5):
            pass
    except KeyboardInterrupt:
        print("\nStopping CouchHop…")
        app.request_shutdown()
    finally:
        try:
            server.stop()
        except Exception:
            pass
        try:
            app.stop()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
