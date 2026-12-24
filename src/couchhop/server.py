"""Local-only web UI and JSON API for CouchHop."""
from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import __version__

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".ico": "image/x-icon",
}

STATIC_FILES = {
    "/": "index.html",
    "/index.html": "index.html",
    "/app.css": "app.css",
    "/app.js": "app.js",
    "/favicon.svg": "favicon.svg",
}


class _HTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "CouchHop"
    sys_version = ""

    # ------------------------------------------------------------------ plumbing
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        return

    @property
    def app(self) -> Any:
        return self.server.app  # type: ignore[attr-defined]

    @property
    def token(self) -> str:
        return self.server.token  # type: ignore[attr-defined]

    @property
    def web_dir(self) -> Path:
        return self.server.web_dir  # type: ignore[attr-defined]

    def _send(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
            "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
        )
        self.send_header("Connection", "close")
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass
        self.close_connection = True

    def _json(self, status: int, data: Any) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"ok": False, "error": message, "message": message})

    def _authorized(self) -> bool:
        supplied = self.headers.get("X-CouchHop-Token", "")
        return bool(supplied) and hmac.compare_digest(supplied, self.token)

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin", "")
        if not origin:
            return True
        try:
            parsed = urllib.parse.urlsplit(origin)
        except Exception:
            return False
        port = self.server.server_address[1]  # type: ignore[attr-defined]
        return parsed.scheme in ("http", "https") and parsed.hostname in ("127.0.0.1", "localhost", "::1") and parsed.port == port

    def _require_auth(self) -> bool:
        if not self._authorized():
            self._error(403, "Missing or invalid CouchHop token. Reload the CouchHop page.")
            return False
        return True

    # ------------------------------------------------------------------ GET
    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path in STATIC_FILES:
            self._serve_static(STATIC_FILES[path])
            return
        if path == "/api/health":
            self._json(
                200,
                {
                    "ok": True,
                    "app": "CouchHop",
                    "version": __version__,
                    "pid": os.getpid(),
                    "ui_port": self.server.server_address[1],  # type: ignore[attr-defined]
                    "proxy_port": self.app.proxy.port,
                },
            )
            return
        if path.startswith("/api/"):
            if not self._require_auth():
                return
            if path == "/api/state":
                try:
                    self._json(200, self.app.snapshot())
                except Exception as exc:
                    self._error(500, f"Could not build state snapshot: {exc}")
                return
            if path == "/api/logs":
                qs = urllib.parse.parse_qs(parsed.query)
                try:
                    lines = int((qs.get("lines") or ["200"])[0])
                except ValueError:
                    lines = 200
                self._json(200, {"ok": True, "lines": self.app.events.tail(lines)})
                return
            if path == "/api/events":
                qs = urllib.parse.parse_qs(parsed.query)
                try:
                    after = int((qs.get("after") or ["0"])[0])
                    limit = int((qs.get("limit") or ["120"])[0])
                except ValueError:
                    after, limit = 0, 120
                self._json(200, {"ok": True, "events": self.app.events.recent(limit, after)})
                return
            self._error(404, "Unknown API endpoint.")
            return
        self._error(404, "Not found.")

    def _serve_static(self, name: str) -> None:
        path = self.web_dir / name
        try:
            data = path.read_bytes()
        except OSError:
            self._error(404, "Static file not found.")
            return
        if name == "index.html":
            text = data.decode("utf-8", errors="replace")
            text = text.replace("__COUCHHOP_TOKEN__", self.token).replace("__COUCHHOP_VERSION__", __version__)
            data = text.encode("utf-8")
        mime = MIME.get(path.suffix.lower(), "application/octet-stream")
        self._send(200, data, mime)

    # ------------------------------------------------------------------ POST
    def do_POST(self) -> None:  # noqa: N802
        if not self._origin_ok():
            self._error(403, "Cross-origin requests are not allowed.")
            return
        if not self._require_auth():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 65536:
            self._error(413, "Request body is too large.")
            return
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            self._error(400, "Request body must be valid JSON.")
            return
        if not isinstance(data, dict):
            self._error(400, "Request body must be a JSON object.")
            return
        try:
            result = self._dispatch(path, data)
        except Exception as exc:
            try:
                self.app.events.emit("error", "api", f"{path}: {type(exc).__name__}: {exc}")
            except Exception:
                pass
            self._error(500, f"Action failed: {exc}")
            return
        if not isinstance(result, dict):
            result = {"ok": True, "message": str(result)}
        result.setdefault("ok", True)
        self._json(200, result)

    def _dispatch(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        app = self.app
        if path == "/api/protection":
            return app.set_protection(bool(data.get("enabled")))
        if path == "/api/hop":
            with app.action_lock:
                return app.hop_now(reason=str(data.get("reason") or "manual"), manual=True)
        if path == "/api/fix":
            return app.fix_everything()
        if path == "/api/check-ip":
            with app.action_lock:
                info = app.refresh_ip(force=True)
            if info.get("ok"):
                return {"ok": True, "message": f"Egress IP: {info.get('ip')}", "ip": info.get("ip", ""), "info": info}
            return {"ok": False, "message": f"IP check failed: {info.get('error') or 'unknown error'}", "info": info}
        if path == "/api/lane":
            return app.set_lane(str(data.get("lane") or ""), data.get("custom_proxy"))
        if path == "/api/wire":
            return app.wire(str(data.get("mode") or "couchhop"))
        if path == "/api/probe":
            with app.action_lock:
                return app.run_probe(model=str(data.get("model") or ""), reason="manual")
        if path == "/api/continue":
            sid = str(data.get("session_id") or "")
            if not sid:
                return {"ok": False, "message": "session_id is required."}
            with app.action_lock:
                return app.continue_session(sid, manual=True)
        if path == "/api/resume":
            sid = str(data.get("session_id") or "")
            if not sid:
                return {"ok": False, "message": "session_id is required."}
            with app.action_lock:
                if bool(data.get("fork")):
                    # Legacy v2.1 clients asked for a fork; v2.2 hands off to a
                    # fresh top-level continuation chat instead.
                    return app.continue_session(sid, manual=True)
                return app.resume_session(sid, fork=False, manual=True)
        if path == "/api/sessions/dismiss":
            return app.dismiss_session(str(data.get("session_id") or ""))
        if path == "/api/sessions/clear":
            return app.clear_finished()
        if path == "/api/settings":
            return app.update_settings(data)
        if path == "/api/launch":
            return app.launch(str(data.get("target") or "desktop"))
        if path == "/api/warp/repair":
            return app.repair_warp()
        if path == "/api/guard/wake":
            app.wake_guard()
            return {"ok": True, "message": "Guard nudged."}
        if path == "/api/open-folder":
            return app.open_folder(str(data.get("which") or "data"))
        if path == "/api/open-link":
            return app.open_link(str(data.get("target") or "github"))
        if path == "/api/notify":
            message = str(data.get("message") or "").strip()
            if not message:
                return {"ok": False, "message": "Message is required."}
            if len(message) > 400:
                message = message[:398].rstrip() + "…"
            tone = str(data.get("tone") or "info").strip().lower()
            if tone not in ("info", "ok", "warn", "error"):
                tone = "info"
            return app.notify_desktop(message, tone)
        if path == "/api/notifications/read":
            return app.mark_notifications_read(mark_all=bool(data.get("all")), ids=data.get("ids"))
        if path == "/api/notifications/clear":
            return app.clear_notifications()
        if path == "/api/shutdown":
            threading.Timer(0.25, app.request_shutdown).start()
            return {"ok": True, "message": "CouchHop is shutting down."}
        return {"ok": False, "message": "Unknown API endpoint."}


class WebServer:
    def __init__(self, app: Any, host: str = "127.0.0.1", port: int = 42817, token: str | None = None) -> None:
        self.app = app
        self.host = host
        self.port = int(port)
        self.token = token or secrets.token_urlsafe(24)
        self._httpd: _HTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def start(self) -> None:
        if self._httpd is not None:
            return
        httpd = _HTTPServer((self.host, self.port), _Handler)
        httpd.app = self.app  # type: ignore[attr-defined]
        httpd.token = self.token  # type: ignore[attr-defined]
        httpd.web_dir = self.app.paths.web_dir()  # type: ignore[attr-defined]
        self.port = int(httpd.server_address[1])
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, name="couchhop-web", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"
