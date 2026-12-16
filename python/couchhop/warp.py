"""Cloudflare WARP control through warp-cli: proxy mode, health, trace and rotation."""

from __future__ import annotations

import ipaddress
import json
import os
import shutil
import time
from pathlib import Path

from . import config, util

TRACE_URLS = (
    "https://opencode.ai/cdn-cgi/trace",
    "https://www.cloudflare.com/cdn-cgi/trace",
)


def find_warp_cli() -> str | None:
    env = os.environ.get("COUCHHOP_WARP_CLI", "").strip()
    if env and Path(env).is_file():
        return env
    found = shutil.which("warp-cli")
    if found and Path(found).is_file():
        return found
    for candidate in config.WARP_CLI_CANDIDATES:
        if candidate.is_file():
            return str(candidate)
    return None


def run_warp(args: list[str], timeout: float = 15.0) -> tuple[int, str]:
    """Run warp-cli, accepting the terms on the first try."""
    exe = find_warp_cli()
    if not exe:
        return 1, "warp-cli not found"
    out = ""
    for argv in ([exe, "--accept-tos", *args], [exe, *args]):
        try:
            res = util.run_hidden(argv, timeout)
        except Exception as exc:
            out = str(exc)
            continue
        out = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        if res.returncode == 0:
            return 0, out
    return 1, out


def _json_object(text: str) -> dict:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def status() -> tuple[bool, str]:
    """(connected, human status) from warp-cli."""
    rc, out = run_warp(["-j", "status"], timeout=8.0)
    data = _json_object(out) if rc == 0 else {}
    if data:
        raw = str(data.get("status", "")).strip()
        return raw.lower() == "connected", raw
    rc, out = run_warp(["status"], timeout=8.0)
    for line in (out or "").splitlines():
        low = line.lower()
        if "status" in low or "connected" in low:
            return ("connected" in low and "disconnected" not in low), line.strip()
    return False, (out.splitlines()[0].strip() if out else "unavailable")


def settings() -> dict:
    rc, out = run_warp(["-j", "settings", "list"], timeout=6.0)
    data = _json_object(out) if rc == 0 else {}
    got = data.get("settings", data)
    return got if isinstance(got, dict) else {}


def _mode_str(value: object) -> str:
    if isinstance(value, dict):
        return ",".join(str(k) for k in value.keys()).lower()
    return str(value or "").lower()


def config_ok(cur: dict | None = None) -> bool:
    """True when WARP is in App-Only proxy mode: MASQUE on port 40000."""
    cur = settings() if cur is None else cur
    return (
        _mode_str(cur.get("operation_mode")) == config.WARP_MODE
        and str(cur.get("proxy_port", "")) == str(config.WARP_PROXY_PORT)
        and str(cur.get("warp_tunnel_protocol", "")).lower() == config.WARP_PROTOCOL
    )


def apply_proxy_mode() -> None:
    """Put WARP in App-Only proxy mode. Writes only the settings that differ (each write drops the tunnel)."""
    cur = settings()
    if str(cur.get("warp_tunnel_protocol", "")).lower() != config.WARP_PROTOCOL:
        run_warp(["tunnel", "protocol", "set", "MASQUE"], timeout=10.0)
    if str(cur.get("proxy_port", "")) != str(config.WARP_PROXY_PORT):
        run_warp(["proxy", "port", str(config.WARP_PROXY_PORT)])
    if _mode_str(cur.get("operation_mode")) != config.WARP_MODE:
        run_warp(["mode", "proxy"])


def wait_connected(seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        connected, _ = status()
        if connected:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.8)


def ensure_connected(wait: float = 12.0) -> bool:
    """Make WARP connected in proxy mode; rotate keys and reset the tunnel if a plain reconnect fails."""
    connected, raw = status()
    if connected and config_ok():
        return True
    if "connecting" in raw.lower():
        if wait_connected(5.0) and config_ok():
            return True
    if not config_ok():
        apply_proxy_mode()
        time.sleep(0.5)
    run_warp(["connect"])
    if wait_connected(wait):
        return True
    run_warp(["disconnect"])
    time.sleep(0.5)
    run_warp(["tunnel", "endpoint", "reset"])
    run_warp(["tunnel", "rotate-keys"])
    apply_proxy_mode()
    run_warp(["connect"])
    if wait_connected(wait):
        return True
    _, raw_now = status()
    if "registration missing" in raw_now.lower() or "not registered" in raw_now.lower():
        if run_warp(["registration", "new"])[0] == 0:
            apply_proxy_mode()
            run_warp(["connect"])
            return wait_connected(wait)
    return False


# --- exit address checks -----------------------------------------------------------

def _parse_trace(text: str) -> dict:
    info: dict[str, str] = {}
    for line in (text or "").splitlines():
        key, sep, value = line.partition("=")
        if sep and key in ("ip", "warp", "colo"):
            info[key] = value.strip()
    return info


def trace(timeout: float = 6.0) -> dict:
    """Ask Cloudflare how traffic sent through WARP's local proxy looks from outside.

    Returns {"ip", "warp", "colo"} or {} when nothing answered. "warp" is on/plus when the
    traffic really went through WARP and "off" when it left with the user's own address.
    """
    curl = shutil.which("curl.exe") or shutil.which("curl")
    if not curl:
        return {}
    for url in TRACE_URLS:
        try:
            res = util.run_hidden(
                [curl, "-x", f"socks5h://{config.WARP_PROXY_HOST}:{config.WARP_PROXY_PORT}",
                 "-s", "-m", str(max(2, int(timeout))), url],
                timeout=timeout + 2.0,
            )
        except Exception:
            continue
        info = _parse_trace(res.stdout)
        if info.get("ip"):
            return info
    return {}


def egress_ip(timeout: float = 6.0) -> str:
    """The exit address OpenCode's traffic uses, or '' unless Cloudflare says warp=on/plus."""
    info = trace(timeout=timeout)
    if info.get("warp") in ("on", "plus"):
        return info.get("ip", "")
    return ""


def normalize_prefix(address: str) -> str:
    """The block the free limit is counted by: an IPv6 /64, or the IPv4 address itself."""
    clean = (address or "").strip().split("%", 1)[0]
    if not clean:
        return ""
    if ":" not in clean:
        try:
            return str(ipaddress.IPv4Address(clean))
        except ValueError:
            return ""
    try:
        return str(ipaddress.IPv6Network(f"{clean}/64", strict=False).network_address)
    except ValueError:
        return ""


# --- rotation ----------------------------------------------------------------------

def hop(old_prefix: str = "", timeout: float = 28.0) -> str:
    """One rotation attempt: fresh keys and endpoint, reconnect, return the new exit IP ('' on failure)."""
    run_warp(["tunnel", "rotate-keys"])
    run_warp(["tunnel", "endpoint", "reset"])
    run_warp(["disconnect"])
    time.sleep(1.0)
    run_warp(["connect"])
    started = time.monotonic()
    leaks = 0
    while time.monotonic() - started < timeout:
        time.sleep(1.5)
        connected, _ = status()
        if not connected:
            continue
        info = trace(timeout=5.0)
        if not info:
            continue
        if info.get("warp") not in ("on", "plus"):
            leaks += 1
            if leaks in (2, 4):
                run_warp(["disconnect"])
                time.sleep(1.0)
                run_warp(["connect"])
            continue
        ip = info.get("ip", "")
        if ip:
            return ip
    return ""


def repair_leak() -> bool:
    """WARP says connected but traffic leaves with the real IP: reconnect, then hard-reset the tunnel."""
    for hard in (False, True):
        run_warp(["disconnect"])
        time.sleep(0.8)
        if hard:
            run_warp(["tunnel", "endpoint", "reset"])
            run_warp(["tunnel", "rotate-keys"])
        apply_proxy_mode()
        run_warp(["connect"])
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            time.sleep(1.5)
            if not status()[0]:
                continue
            info = trace(timeout=5.0)
            if info.get("warp") in ("on", "plus"):
                return True
            if info.get("warp") == "off":
                break  # connected but still leaking: fall through to the hard reset
    return False
