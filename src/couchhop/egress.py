"""Egress lanes: Cloudflare WARP (local proxy), Tor SOCKS5, custom proxy, direct."""
from __future__ import annotations

import json
import re
import socket
import time
from typing import Any

from .util import (
    http_get_via_proxy,
    parse_proxy_url,
    port_open,
    redact_url,
    run_warp,
)

LANE_LABELS = {
    "warp": "Cloudflare WARP",
    "tor": "Tor",
    "custom": "Custom proxy",
    "direct": "Direct",
}


class EgressManager:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.paths = app.paths
        self.settings = app.settings
        self.events = app.events
        self._cache: dict[str, tuple[float, Any]] = {}

    # ------------------------------------------------------------------ cache
    def _cached(self, key: str, ttl: float, force: bool, fn: Any) -> Any:
        now = time.time()
        if not force:
            hit = self._cache.get(key)
            if hit and now - hit[0] < ttl:
                return hit[1]
        value = fn()
        self._cache[key] = (now, value)
        return value

    def invalidate(self) -> None:
        self._cache.clear()

    # ------------------------------------------------------------------ WARP
    def warp_status(self, force: bool = False) -> dict[str, Any]:
        return self._cached("warp", 2.5, force, self._warp_status_uncached)

    def _warp_status_uncached(self) -> dict[str, Any]:
        warp_bin = self.paths.warp_cli()
        port = int(self.settings.get("warp_proxy_port", 40000))
        out: dict[str, Any] = {
            "installed": bool(warp_bin),
            "path": str(warp_bin) if warp_bin else "",
            "connected": False,
            "state": "missing",
            "status_text": "warp-cli not found",
            "mode": "unknown",
            "mode_text": "",
            "proxy_port": port,
            "port_open": False,
            "available": False,
            "detail": "warp-cli not found",
        }
        if not warp_bin:
            return out

        rc, stdout, stderr = run_warp(warp_bin, ["status"], timeout=6.0)
        combined = f"{stdout}\n{stderr}".strip()
        status_text = ""
        m = re.search(r"Status(?:\s+update)?:\s*(.+)", combined, re.IGNORECASE)
        if m:
            status_text = m.group(1).strip()
        elif combined:
            status_text = combined.splitlines()[0].strip()
        low = status_text.lower()
        if low.startswith("connected") and "disconnected" not in low and "connecting" not in low:
            state = "connected"
        elif "connecting" in low or "reconnecting" in low:
            state = "connecting"
        elif low:
            state = "disconnected"
        else:
            state = "unknown"
        out["state"] = state
        out["connected"] = state == "connected"
        out["status_text"] = status_text or "unknown"

        rc2, settings_out, settings_err = run_warp(warp_bin, ["settings"], timeout=6.0)
        settings_text = f"{settings_out}\n{settings_err}"
        mode = "unknown"
        mode_text = ""
        proxy_port = port
        m_mode = re.search(r"Mode:\s*([^\r\n]+)", settings_text, re.IGNORECASE)
        if m_mode:
            mode_text = m_mode.group(1).strip()
            m_proxy = re.search(r"WarpProxy\s+on\s+port\s+(\d+)", mode_text, re.IGNORECASE)
            if m_proxy:
                mode = "proxy"
                proxy_port = int(m_proxy.group(1))
            elif "proxy" in mode_text.lower():
                mode = "proxy"
            elif "warp" in mode_text.lower():
                mode = "warp"
            elif "tunnel" in mode_text.lower() or "off" in mode_text.lower():
                mode = "tunnel"
        out["mode"] = mode
        out["mode_text"] = mode_text
        out["proxy_port"] = proxy_port
        out["port_open"] = port_open("127.0.0.1", proxy_port)
        out["available"] = bool(out["connected"] and mode == "proxy" and out["port_open"])
        if out["available"]:
            out["detail"] = f"Connected · WarpProxy on :{proxy_port}"
        elif out["connected"] and mode != "proxy":
            out["detail"] = f"Connected, but mode is {mode_text or mode} (needs WarpProxy)"
        elif out["connected"] and not out["port_open"]:
            out["detail"] = f"Connected, but local proxy port :{proxy_port} is not listening"
        elif out["connected"]:
            out["detail"] = "Connected"
        else:
            out["detail"] = status_text or "Disconnected"
        return out

    def prepare_warp(self) -> tuple[bool, str]:
        """Make WARP connected in WarpProxy mode on the configured local port."""
        warp_bin = self.paths.warp_cli()
        if not warp_bin:
            return False, "warp-cli was not found. Install Cloudflare WARP first."
        port = int(self.settings.get("warp_proxy_port", 40000))
        rc_reg, reg_out, reg_err = run_warp(warp_bin, ["registration", "show"], timeout=8.0)
        if rc_reg != 0:
            self.events.emit("info", "warp", "Registering Cloudflare WARP client…")
            rc_new, new_out, new_err = run_warp(warp_bin, ["--accept-tos", "registration", "new"], timeout=25.0)
            if rc_new != 0:
                detail = (new_err or new_out or reg_err or reg_out or "registration failed").strip().splitlines()[-1][:200]
                self.events.emit("warn", "warp", f"Could not register WARP: {detail}")
        st = self.warp_status(force=True)

        if st["mode"] != "proxy" or int(st["proxy_port"]) != port:
            self.events.emit("info", "warp", f"Configuring WARP proxy mode on 127.0.0.1:{port}…")
            run_warp(warp_bin, ["proxy", "port", str(port)], timeout=8.0)
            rc, out, err = run_warp(warp_bin, ["mode", "proxy"], timeout=10.0)
            combined = f"{out}\n{err}".lower()
            if rc != 0 and "masque" in combined:
                self.events.emit("info", "warp", "WARP proxy mode needs MASQUE; switching tunnel protocol…")
                run_warp(warp_bin, ["tunnel", "protocol", "set", "MASQUE"], timeout=10.0)
                rc, out, err = run_warp(warp_bin, ["mode", "proxy"], timeout=10.0)
            if rc != 0:
                detail = (err or out or "warp-cli mode proxy failed").strip().splitlines()[-1][:200]
                self.events.emit("warn", "warp", f"Could not enable WARP proxy mode: {detail}")
            time.sleep(1.0)
            st = self.warp_status(force=True)

        if not st["connected"]:
            self.events.emit("info", "warp", "Connecting Cloudflare WARP…")
            run_warp(warp_bin, ["connect"], timeout=10.0)
            if not self._wait_warp(warp_bin, port, 22.0):
                run_warp(warp_bin, ["connect"], timeout=10.0)
                if not self._wait_warp(warp_bin, port, 10.0):
                    st = self.warp_status(force=True)
                    return False, f"WARP did not connect ({st.get('detail') or 'unknown state'})."

        st = self.warp_status(force=True)
        if st["connected"] and not st["port_open"]:
            # A mode change can leave the local proxy listener stale; reconnect once.
            run_warp(warp_bin, ["disconnect"], timeout=8.0)
            time.sleep(1.0)
            run_warp(warp_bin, ["connect"], timeout=10.0)
            self._wait_warp(warp_bin, port, 15.0)
            st = self.warp_status(force=True)

        if st["available"]:
            return True, st["detail"]
        return False, st.get("detail") or "WARP is not ready"

    def _wait_warp(self, warp_bin: Any, port: int, timeout: float) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(1.0)
            st = self.warp_status(force=True)
            if st["connected"] and st["port_open"]:
                return True
        return False

    # ------------------------------------------------------------------ Tor
    def tor_status(self, force: bool = False) -> dict[str, Any]:
        return self._cached("tor", 2.5, force, self._tor_status_uncached)

    def _tor_status_uncached(self) -> dict[str, Any]:
        socks_port = int(self.settings.get("tor_socks_port", 9050))
        control_port = int(self.settings.get("tor_control_port", 9051))
        socks_open = port_open("127.0.0.1", socks_port)
        control_open = port_open("127.0.0.1", control_port)
        tor_exe = self.paths.tor_exe()
        out = {
            "installed": bool(tor_exe) or socks_open,
            "path": str(tor_exe) if tor_exe else "",
            "socks_port": socks_port,
            "control_port": control_port,
            "socks_open": socks_open,
            "control_open": control_open,
            "available": socks_open,
            "detail": (
                f"SOCKS5 127.0.0.1:{socks_port} · control {'ready' if control_open else 'closed'}"
                if socks_open
                else f"SOCKS5 port 127.0.0.1:{socks_port} is not listening"
            ),
        }
        return out

    def tor_newnym(self) -> tuple[bool, str]:
        control_port = int(self.settings.get("tor_control_port", 9051))
        if not port_open("127.0.0.1", control_port):
            return False, f"Tor control port 127.0.0.1:{control_port} is not listening."
        try:
            with socket.create_connection(("127.0.0.1", control_port), timeout=4.0) as sock:
                sock.settimeout(4.0)
                auth_ok = False
                for auth_cmd in ('AUTHENTICATE ""', "AUTHENTICATE"):
                    reply = self._tor_cmd(sock, auth_cmd)
                    if reply.startswith("250"):
                        auth_ok = True
                        break
                if not auth_ok:
                    return False, "Tor control port refused authentication."
                reply = self._tor_cmd(sock, "SIGNAL NEWNYM")
                if reply.startswith("250"):
                    return True, "Tor circuit rotated (NEWNYM)."
                return False, f"Tor control port rejected NEWNYM: {reply[:120]}"
        except OSError as exc:
            return False, f"Could not reach Tor control port: {exc}"

    @staticmethod
    def _tor_cmd(sock: socket.socket, cmd: str) -> str:
        sock.sendall((cmd + "\r\n").encode("ascii"))
        data = b""
        while b"\n" not in data and len(data) < 8192:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        text = data.decode("utf-8", errors="replace").strip()
        # Keep only the final status line (e.g. "250 OK").
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return lines[-1] if lines else ""

    # ------------------------------------------------------------------ custom
    def custom_status(self) -> dict[str, Any]:
        raw = str(self.settings.get("custom_proxy", "") or "").strip()
        out = {
            "configured": bool(raw),
            "valid": False,
            "url": redact_url(raw),
            "scheme": "",
            "host": "",
            "port": 0,
            "available": False,
            "detail": "No custom proxy configured",
        }
        if not raw:
            return out
        try:
            parsed = parse_proxy_url(raw)
        except ValueError as exc:
            out["detail"] = f"Invalid proxy URL: {exc}"
            return out
        out.update(
            valid=True,
            scheme=parsed["scheme"],
            host=parsed["host"],
            port=parsed["port"],
            available=True,
            detail=f"{parsed['scheme']}://{parsed['host']}:{parsed['port']}",
        )
        return out

    # ------------------------------------------------------------------ lanes
    def lane_status(self, lane: str) -> dict[str, Any]:
        if lane == "warp":
            st = self.warp_status()
            return {"id": "warp", "label": LANE_LABELS["warp"], "available": st["available"], "detail": st["detail"]}
        if lane == "tor":
            st = self.tor_status()
            return {"id": "tor", "label": LANE_LABELS["tor"], "available": st["available"], "detail": st["detail"]}
        if lane == "custom":
            st = self.custom_status()
            return {"id": "custom", "label": LANE_LABELS["custom"], "available": st["available"], "detail": st["detail"]}
        return {
            "id": "direct",
            "label": LANE_LABELS["direct"],
            "available": True,
            "detail": "No proxy — uses your normal connection (diagnostics only)",
        }

    def status(self, force: bool = False) -> dict[str, Any]:
        warp = self.warp_status(force=force)
        tor = self.tor_status(force=force)
        custom = self.custom_status()
        lanes = {
            "warp": {"id": "warp", "label": LANE_LABELS["warp"], "available": warp["available"], "detail": warp["detail"]},
            "tor": {"id": "tor", "label": LANE_LABELS["tor"], "available": tor["available"], "detail": tor["detail"]},
            "custom": {"id": "custom", "label": LANE_LABELS["custom"], "available": custom["available"], "detail": custom["detail"]},
            "direct": {
                "id": "direct",
                "label": LANE_LABELS["direct"],
                "available": True,
                "detail": "No proxy — uses your normal connection (diagnostics only)",
            },
        }
        active = str(self.settings.get("lane", "warp"))
        return {
            "active": active,
            "label": LANE_LABELS.get(active, active),
            "lanes": lanes,
            "warp": warp,
            "tor": tor,
            "custom": custom,
        }

    def ensure_lane_ready(self, lane: str) -> tuple[bool, str]:
        if lane == "warp":
            return self.prepare_warp()
        if lane == "tor":
            st = self.tor_status(force=True)
            if st["socks_open"]:
                return True, st["detail"]
            return False, f"Tor SOCKS port 127.0.0.1:{st['socks_port']} is not listening. Start Tor first, or use WARP."
        if lane == "custom":
            st = self.custom_status()
            if st["valid"]:
                return True, st["detail"]
            return False, st["detail"]
        if lane == "direct":
            return True, "Direct connection"
        return False, "Unknown egress lane"

    def rotate(self, lane: str) -> tuple[bool, str]:
        if lane == "warp":
            return self._rotate_warp()
        if lane == "tor":
            ok, detail = self.tor_newnym()
            if ok:
                time.sleep(1.5)
            return ok, detail
        if lane == "custom":
            return False, "Custom proxy has no rotation hook. Change the proxy URL or switch to WARP/Tor."
        if lane == "direct":
            return False, "Direct connection cannot be rotated. Switch to WARP or Tor."
        return False, "Unknown egress lane"

    def _rotate_warp(self) -> tuple[bool, str]:
        warp_bin = self.paths.warp_cli()
        if not warp_bin:
            return False, "warp-cli was not found."
        port = int(self.settings.get("warp_proxy_port", 40000))
        st = self.warp_status(force=True)
        if not st["available"]:
            ok, detail = self.prepare_warp()
            if not ok:
                return False, detail
        # Gentle rotation: new keys + endpoint reset, then reconnect. No registration wipe.
        run_warp(warp_bin, ["tunnel", "rotate-keys"], timeout=10.0)
        run_warp(warp_bin, ["tunnel", "endpoint", "reset"], timeout=10.0)
        run_warp(warp_bin, ["disconnect"], timeout=8.0)
        time.sleep(1.0)
        run_warp(warp_bin, ["connect"], timeout=10.0)
        if not self._wait_warp(warp_bin, port, 25.0):
            run_warp(warp_bin, ["connect"], timeout=10.0)
            if not self._wait_warp(warp_bin, port, 10.0):
                st = self.warp_status(force=True)
                return False, f"WARP did not come back after reconnect ({st.get('detail') or 'unknown state'})."
        return True, "WARP reconnected with fresh keys."

    # ------------------------------------------------------------------ upstream
    def upstream_for_lane(self, lane: str) -> dict[str, Any]:
        if lane == "warp":
            port = int(self.settings.get("warp_proxy_port", 40000))
            if not port_open("127.0.0.1", port):
                return {
                    "kind": "error",
                    "message": f"WARP proxy 127.0.0.1:{port} is not listening. Press Fix everything or switch lanes.",
                }
            return {"kind": "http", "host": "127.0.0.1", "port": port, "username": "", "password": "", "label": "WARP"}
        if lane == "tor":
            port = int(self.settings.get("tor_socks_port", 9050))
            if not port_open("127.0.0.1", port):
                return {
                    "kind": "error",
                    "message": f"Tor SOCKS5 127.0.0.1:{port} is not listening. Start Tor or switch lanes.",
                }
            return {"kind": "socks5", "host": "127.0.0.1", "port": port, "username": "", "password": "", "label": "Tor"}
        if lane == "custom":
            try:
                parsed = parse_proxy_url(str(self.settings.get("custom_proxy", "")))
            except ValueError as exc:
                return {"kind": "error", "message": f"Custom proxy is not configured correctly: {exc}"}
            kind = "socks5" if parsed["scheme"] == "socks5" else "http"
            return {
                "kind": kind,
                "host": parsed["host"],
                "port": parsed["port"],
                "username": parsed["username"],
                "password": parsed["password"],
                "label": "Custom",
            }
        if lane == "direct":
            return {"kind": "direct", "label": "Direct"}
        return {"kind": "error", "message": f"Unknown egress lane: {lane}"}

    # ------------------------------------------------------------------ IP check
    def check_ip(self, proxy_url: str, timeout: float = 12.0) -> dict[str, Any]:
        errors: list[str] = []
        try:
            status, body = http_get_via_proxy(proxy_url, "https://www.cloudflare.com/cdn-cgi/trace", timeout=timeout)
            if status == 200:
                info: dict[str, str] = {}
                for line in body.splitlines():
                    if "=" in line:
                        k, v = line.split("=", 1)
                        info[k.strip()] = v.strip()
                if info.get("ip"):
                    return {
                        "ok": True,
                        "ip": info["ip"],
                        "warp": info.get("warp", ""),
                        "loc": info.get("loc", ""),
                        "colo": info.get("colo", ""),
                        "source": "cloudflare-trace",
                        "error": "",
                    }
            errors.append(f"cloudflare trace HTTP {status}")
        except Exception as exc:
            errors.append(f"cloudflare trace: {exc}")

        try:
            status, body = http_get_via_proxy(proxy_url, "https://api.ipify.org?format=json", timeout=timeout)
            if status == 200:
                data = json.loads(body)
                if data.get("ip"):
                    return {
                        "ok": True,
                        "ip": str(data["ip"]),
                        "warp": "",
                        "loc": "",
                        "colo": "",
                        "source": "ipify",
                        "error": "",
                    }
            errors.append(f"ipify HTTP {status}")
        except Exception as exc:
            errors.append(f"ipify: {exc}")

        return {
            "ok": False,
            "ip": "",
            "warp": "",
            "loc": "",
            "colo": "",
            "source": "",
            "error": "; ".join(errors)[:300],
        }
