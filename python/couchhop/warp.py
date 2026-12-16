"""Cloudflare WARP control through warp-cli: proxy mode, health, trace, leak state and rotation."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import socket
import time
from pathlib import Path

from . import config, util

# opencode.ai first: it's the exact host whose free limit matters here.
TRACE_URLS = (
    "https://opencode.ai/cdn-cgi/trace",
    "https://cloudflare.com/cdn-cgi/trace",
    "https://1.1.1.1/cdn-cgi/trace",
)
_IPV6_RE = re.compile(r"\b([0-9a-fA-F:]+:[0-9a-fA-F:]+)\b")
_CF_V4_NETS = tuple(ipaddress.IPv4Network(n) for n in (
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18",
    "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17",
    "162.158.0.0/15", "104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
))


def _log(message: str) -> None:
    util.append_log(config.LOG_FILE, f"warp: {message}")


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
    attempts = ([exe, "--accept-tos", *args], [exe, *args]) if "--accept-tos" not in args else ([exe, *args],)
    for argv in attempts:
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


def _wait_for_registration(max_reg_tries: int = 3) -> bool:
    for attempt in range(max_reg_tries):
        rc, _ = run_warp(["registration", "new"])
        if rc == 0:
            return True
        if attempt + 1 < max_reg_tries:
            time.sleep(4.0)
    return False


def ensure_connected(wait: float = 12.0) -> bool:
    """Make WARP connected in proxy mode; rotate keys and reset the tunnel if a plain reconnect fails."""
    connected, raw = status()
    if connected and config_ok():
        return True
    if "connecting" in (raw or "").lower():
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            time.sleep(1.0)
            connected, raw = status()
            if connected:
                if config_ok():
                    return True
                break
            if "connecting" not in (raw or "").lower():
                break
    if util.is_paused():
        return False  # the guard or a manual hop is changing the IP right now
    if not config_ok():
        apply_proxy_mode()
        time.sleep(0.5)
    run_warp(["connect"])
    if wait_connected(wait):
        return True
    if util.is_paused():
        return False
    run_warp(["disconnect"])
    time.sleep(0.5)
    run_warp(["tunnel", "endpoint", "reset"])
    run_warp(["tunnel", "rotate-keys"])
    apply_proxy_mode()
    run_warp(["connect"])
    if wait_connected(wait):
        return True
    _, raw_now = status()
    low = (raw_now or "").lower()
    if "registration missing" in low or "not registered" in low:
        if util.is_paused():
            return False
        if _wait_for_registration(3):
            if util.is_paused():
                return False
            apply_proxy_mode()
            run_warp(["connect"])
            return wait_connected(wait)
    return False


# --- exit address checks & leak state ----------------------------------------------

def _parse_trace(text: str) -> dict:
    info: dict[str, str] = {}
    for line in (text or "").splitlines():
        key, sep, value = line.partition("=")
        if sep and key in ("ip", "warp", "colo"):
            info[key] = value.strip()
    return info


def record_warp_path(info: dict) -> None:
    """Remember the last WARP path check (the guard/keeper read this leak state)."""
    util.write_json(config.WARP_LEAK_FILE, {
        "checked": time.time(),
        "warp": info.get("warp", ""),
        "leak": info.get("warp") == "off",
    })


def warp_path_leaking(max_age: float = 120.0) -> bool:
    """True when the last check (no older than max_age) saw WARP sending traffic with the real IP."""
    data = util.read_json(config.WARP_LEAK_FILE, None)
    if not isinstance(data, dict):
        return False
    try:
        return bool(data.get("leak")) and time.time() - float(data.get("checked", 0) or 0) <= max_age
    except (TypeError, ValueError):
        return False


def trace(timeout: float = 6.0) -> dict:
    """Ask Cloudflare what traffic through WARP's local proxy looks like from outside.

    Returns {"ip", "warp", "colo", "path"} or {} when nothing answered. "warp" is on/plus when
    the traffic really went through WARP and "off" when it left with the user's own address.
    Every answered trace records the leak state (warp_path_leaking reads it).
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
            info["path"] = "warp-proxy"
            record_warp_path(info)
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


def is_cloudflare_v6(addr: str) -> bool:
    """True if the address belongs to Cloudflare/WARP ranges (IPv6 or IPv4 WARP exits)."""
    try:
        ip = ipaddress.ip_address((addr or "").split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 4:
        return any(ip in net for net in _CF_V4_NETS)
    if ip.is_link_local or ip.is_loopback or ip.is_multicast or ip.is_private:
        return False
    return ip.exploded.lower().startswith(("2606:", "2a09:"))


def get_warp_local_v6() -> str | None:
    """Return the active CloudflareWARP adapter global IPv6 address, or None."""
    if not config.IS_WINDOWS:
        try:
            import psutil
            import socket

            for ifname, addrs in psutil.net_if_addrs().items():
                for addr in addrs:
                    if addr.family != socket.AF_INET6:
                        continue
                    cand = addr.address.split("%", 1)[0]
                    if (ifname == "CloudflareWARP" or ifname.lower().startswith("cloudflare")) and cand and not cand.startswith("fe80"):
                        return cand
                    if is_cloudflare_v6(cand):
                        return cand
        except Exception:
            pass
        return None
    try:
        res = util.run_hidden(["netsh", "interface", "ipv6", "show", "addresses", "CloudflareWARP"], timeout=5.0)
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                match = _IPV6_RE.search(line)
                if not match:
                    continue
                cand = match.group(1).split("%", 1)[0]
                try:
                    ip = ipaddress.IPv6Address(cand)
                except ValueError:
                    continue
                if ip.is_link_local or ip.is_loopback or ip.is_multicast:
                    continue
                if is_cloudflare_v6(str(ip)) or ip.is_global:
                    return str(ip)
    except Exception:
        pass
    try:
        res_all = util.run_hidden(["netsh", "interface", "ipv6", "show", "addresses"], timeout=5.0)
        if res_all.returncode == 0:
            for line in res_all.stdout.splitlines():
                match = _IPV6_RE.search(line)
                if not match:
                    continue
                cand = match.group(1).split("%", 1)[0]
                try:
                    ip = ipaddress.IPv6Address(cand)
                except ValueError:
                    continue
                if ip.is_link_local or ip.is_loopback or ip.is_multicast:
                    continue
                if is_cloudflare_v6(str(ip)):
                    return str(ip)
    except Exception:
        pass
    return None


# --- rotation ----------------------------------------------------------------------

def hop_once(max_reg_tries: int = 3) -> str:
    """One WARP rotation: fresh keys/endpoint, reconnect, verify egress; '' on failure.

    Mirrors OpenHop's _hop_once_inner: gentle rotation first, leak reconnects, registration
    repair only when missing, and a longer wait while MASQUE is still connecting. Bumps the
    egress epoch when a new address is returned.
    """
    run_warp(["tunnel", "rotate-keys"])
    run_warp(["tunnel", "endpoint", "reset"])
    run_warp(["disconnect"])
    time.sleep(1.0)
    run_warp(["connect"])

    leaks = 0
    for _ in range(8):
        time.sleep(1.5)
        connected, _ = status()
        if connected:
            v6 = egress_ip(timeout=5.0)
            if v6:
                util.bump_epoch()
                return v6
            if warp_path_leaking(max_age=30):
                leaks += 1
                if leaks in (2, 5):
                    run_warp(["disconnect"])
                    time.sleep(1.0)
                    run_warp(["connect"])
                continue
            local_v6 = get_warp_local_v6()
            if local_v6 and is_cloudflare_v6(local_v6):
                util.bump_epoch()
                return local_v6

    connected, raw_status = status()
    raw_lower = (raw_status or "").lower()
    if not connected and ("registration missing" in raw_lower or "not registered" in raw_lower):
        if not _wait_for_registration(max_reg_tries):
            return ""

    apply_proxy_mode()
    run_warp(["connect"])

    # MASQUE in proxy mode can sit in "Connecting" for a while; giving up early restarts the handshake.
    started = time.time()
    while True:
        time.sleep(2.0)
        connected, raw = status()
        if connected:
            v6 = egress_ip(timeout=5.0)
            if v6:
                util.bump_epoch()
                return v6
            local_v6 = get_warp_local_v6()
            if local_v6 and is_cloudflare_v6(local_v6):
                util.bump_epoch()
                return local_v6
        waited = time.time() - started
        still_connecting = "connecting" in (raw or "").lower()
        if waited >= 45 or (waited >= 16 and not still_connecting):
            return ""


def hop(old_prefix: str = "", timeout: float = 28.0) -> str:
    """Backward-compatible single rotation entry point (old_prefix/timeout ignored)."""
    return hop_once()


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
