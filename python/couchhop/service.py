"""Service lifecycle: run/stop, OpenCode wiring, autostart, manual hop and status snapshots."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config, guard, keeper, proxy, resume, util, warp

PROXY_ENV_KEYS = ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "NO_PROXY", "no_proxy")
NO_PROXY_VALUE = "127.0.0.1,localhost,::1"
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _log(message: str) -> None:
    util.append_log(config.LOG_FILE, message)


# --- run / stop --------------------------------------------------------------------

def run(port: int) -> int:
    """Run proxy, keeper and guard until stopped (Ctrl+C, `couchhop stop`, or the UI's Quit)."""
    config.PROXY_PORT = port
    util.ensure_dirs()
    for leftover in (config.QUIT_FILE, config.PAUSE_FILE):
        try:
            leftover.unlink(missing_ok=True)
        except OSError:
            pass
    if not util.acquire_single_instance():
        _log("already running — second start ignored")
        print("couchhop is already running")
        return 1
    try:
        server = proxy.start_proxy(port)
    except OSError as exc:
        _log(f"cannot listen on 127.0.0.1:{port}: {exc}")
        print(f"couchhop: cannot listen on 127.0.0.1:{port}: {exc}")
        return 2

    stop = threading.Event()
    _log(f"couchhop {config.VERSION} up: proxy on 127.0.0.1:{port}, state in {config.HOME_DIR}")
    print(f"couchhop up: proxy on 127.0.0.1:{port} (Ctrl+C to stop)")
    threads = [
        threading.Thread(target=keeper.keeper_loop, args=(stop,), name="keeper", daemon=True),
        threading.Thread(target=guard.guard_loop, args=(stop, port), name="guard", daemon=True),
    ]
    for thread in threads:
        thread.start()
    try:
        while not stop.is_set():
            util.write_heartbeat()
            if config.QUIT_FILE.exists():
                _log("stop requested")
                break
            stop.wait(1.0)
    except KeyboardInterrupt:
        _log("interrupted")
    finally:
        stop.set()
        try:
            config.QUIT_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        server.shutdown()
        server.server_close()
        _log("stopped")
    return 0


def stop(wait: float = 6.0) -> bool:
    """Ask the running service to exit and wait for it. True when it is not running any more."""
    util.ensure_dirs()
    if not util.is_running():
        try:
            config.QUIT_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        return True
    try:
        config.QUIT_FILE.write_text("stop", encoding="utf-8")
    except OSError:
        return False
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and util.is_running():
        time.sleep(0.2)
    try:
        config.QUIT_FILE.unlink(missing_ok=True)
    except OSError:
        pass
    return not util.is_running()


def _python_windowless() -> str:
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    return str(pythonw if pythonw.is_file() else exe)


def _frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _service_command() -> list[str]:
    """Command that starts the windowless service/UI part of this app, frozen exe or source checkout."""
    if _frozen():
        exe = Path(sys.executable)
        gui = exe.with_name("couchhop.exe")
        return [str(gui if gui.is_file() else exe)]
    return [_python_windowless(), str(config.ROOT_DIR / "launch.pyw")]


def spawn_background() -> bool:
    """Start the service detached (no console) and wait until it owns the instance mutex."""
    if util.is_running():
        return True
    argv = [*_service_command(), "--port", str(config.PROXY_PORT), "run"]
    kwargs: dict = {
        "cwd": str(config.ROOT_DIR if not _frozen() else Path(sys.executable).resolve().parent),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if config.IS_WINDOWS:
        kwargs["creationflags"] = config.CREATE_NO_WINDOW | 0x00000008  # DETACHED_PROCESS
    try:
        subprocess.Popen(argv, **kwargs)
    except OSError as exc:
        _log(f"could not start background service: {exc}")
        return False
    for _ in range(20):
        time.sleep(0.2)
        if util.is_running():
            return True
    return False


# --- OpenCode wiring ---------------------------------------------------------------

def service_json_path() -> Path:
    return config.OPENCODE_CONFIG_DIR / "service.json"


def wired_to() -> str:
    cfg = util.read_json(service_json_path(), {})
    env = cfg.get("env") if isinstance(cfg, dict) else None
    value = env.get("HTTPS_PROXY") if isinstance(env, dict) else None
    return str(value or "")


def _restart_opencode() -> str:
    cli = resume.find_opencode_cli()
    if not cli:
        return " (opencode CLI not found — restart OpenCode yourself)"
    try:
        rc, _ = util.run_hidden([cli, "service", "restart"], timeout=10.0)
    except Exception:
        rc = 1
    return " (OpenCode service restarted)" if rc == 0 else " (restart OpenCode to apply)"


def _write_service_env(mutate) -> tuple[bool, str]:
    path = service_json_path()
    cfg = util.read_json(path, {})
    if not isinstance(cfg, dict):
        cfg = {}
    env = cfg.get("env")
    if not isinstance(env, dict):
        env = {}
    mutate(env)
    if env:
        cfg["env"] = env
    else:
        cfg.pop("env", None)
    if not util.write_json(path, cfg):
        return False, f"could not write {path}"
    return True, ""


def wire(port: int | None = None) -> tuple[bool, str]:
    """Point OpenCode's background service at couchhop's local proxy."""
    port = config.PROXY_PORT if port is None else port
    proxy_url = f"http://127.0.0.1:{port}"

    def mutate(env: dict) -> None:
        for key in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
            env[key] = proxy_url
        for key in ("NO_PROXY", "no_proxy"):
            env[key] = NO_PROXY_VALUE

    ok, error = _write_service_env(mutate)
    if not ok:
        return False, error
    return True, f"OpenCode background service now uses {proxy_url}{_restart_opencode()}"


def unwire() -> tuple[bool, str]:
    """Remove couchhop's proxy settings from OpenCode's background service (back to direct)."""

    def mutate(env: dict) -> None:
        for key in PROXY_ENV_KEYS:
            env.pop(key, None)

    ok, error = _write_service_env(mutate)
    if not ok:
        return False, error
    return True, f"OpenCode background service is back on its normal connection{_restart_opencode()}"


# --- autostart (HKCU Run, no admin needed) -----------------------------------------

def autostart(enable: bool) -> tuple[bool, str]:
    if not config.IS_WINDOWS:
        return False, "autostart is Windows-only"
    import winreg

    try:
        if enable:
            command = subprocess.list2cmdline([*_service_command(), "run"])
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, config.AUTOSTART_NAME, 0, winreg.REG_SZ, command)
            return True, f"autostart on: {command}"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            try:
                winreg.DeleteValue(key, config.AUTOSTART_NAME)
            except FileNotFoundError:
                pass
        return True, "autostart off"
    except OSError as exc:
        return False, f"could not update autostart: {exc}"


def autostart_status() -> str:
    if not config.IS_WINDOWS:
        return ""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, config.AUTOSTART_NAME)
            return str(value)
    except OSError:
        return ""


# --- manual hop --------------------------------------------------------------------

def manual_hop(attempts: int = 8) -> tuple[str, str]:
    """Rotate WARP right now, no wall needed. Returns (old_ip, new_ip); new_ip is '' on failure."""
    if util.is_paused():
        _log("hop: another rotation is already in progress")
        return "", ""
    old = ""
    try:
        old = warp.egress_ip(timeout=8.0) or ""
    except Exception:
        pass
    if not old:
        old = warp.get_warp_local_v6() or ""
    old_prefix = warp.normalize_prefix(old)
    if not util.is_running():
        # No service owns the keeper loop, so make sure WARP is actually up before rotating.
        warp.ensure_connected()
    state = util.read_json(config.GUARD_STATE_FILE, {})
    if not isinstance(state, dict):
        state = {}
    burnt = {
        str(k) for k, v in (state.get("burnt_until") or {}).items()
        if float(v or 0) > time.time()
    }
    with util.warp_pause(300.0, "manual"):
        for _ in range(max(1, attempts)):
            try:
                candidate = warp.hop_once()
            except Exception as exc:
                _log(f"hop: error: {exc}")
                candidate = ""
            prefix = warp.normalize_prefix(candidate)
            if not candidate or not prefix:
                continue
            if old_prefix and prefix == old_prefix:
                _log(f"hop: got the same /64 again ({candidate}) — trying again")
                continue
            if prefix in burnt:
                _log(f"hop: {prefix} was already used up today — trying again")
                continue
            resume.clear_client_locks()
            _log(f"hop: manual rotation {old or '?'} -> {candidate}")
            return old, candidate
    _log("hop: manual rotation failed (no fresh address)")
    return old, ""


# --- status snapshot ---------------------------------------------------------------

def snapshot() -> dict:
    """Collect a consistent picture of the current state for status/doctor/UI."""
    port = config.PROXY_PORT
    running = util.is_running()
    heartbeat = util.read_json(config.HEARTBEAT_FILE, {})
    pid = heartbeat.get("pid") if isinstance(heartbeat, dict) else None
    connected, raw = warp.status()
    cur = warp.settings()
    info = warp.trace(timeout=5.0) if connected else {}
    state = util.read_json(config.GUARD_STATE_FILE, {})
    if not isinstance(state, dict):
        state = {}
    now = time.time()
    last_hop = float(state.get("last_hop") or 0)
    last_ok = float(state.get("last_ok_hop") or 0)
    backoff_until = float(state.get("backoff_until") or 0)
    backoff_remaining = max(0.0, backoff_until - now) if backoff_until else 0.0
    wait_back_until = float(state.get("wait_back_until") or 0)
    wait_back_remaining = max(0.0, wait_back_until - now) if wait_back_until else 0.0
    return {
        "version": config.VERSION,
        "port": port,
        "home": str(config.HOME_DIR),
        "running": running,
        "pid": pid,
        "heartbeat_age": util.heartbeat_age(),
        "proxy_up": util.port_open(port),
        "warp_bin": bool(warp.find_warp_cli()),
        "warp_connected": connected,
        "warp_status": raw or "unavailable",
        "warp_config_ok": warp.config_ok(cur) if cur else False,
        "operation_mode": str(cur.get("operation_mode", "?")),
        "tunnel_protocol": str(cur.get("warp_tunnel_protocol", "?")),
        "warp_proxy_port": cur.get("proxy_port", "?"),
        "exit_ip": str(info.get("ip", "")),
        "warp_flag": str(info.get("warp", "")),
        "colo": str(info.get("colo", "")),
        "hops": int(state.get("hops", 0) or 0),
        "day_hops": int(state.get("day_hops", 0) or 0),
        "pending": len(state.get("pending") or {}),
        "current": str(state.get("current", "")),
        "last_hop": last_hop,
        "last_hop_age": (now - last_hop) if last_hop else None,
        "last_ok_hop": last_ok,
        "last_ok_hop_age": (now - last_ok) if last_ok else None,
        "failed_hops": int(state.get("failed_hops", 0) or 0),
        "hops_max": int(state.get("hops_max", guard.FAILED_HOPS_MAX) or guard.FAILED_HOPS_MAX),
        "backoff_until": backoff_until,
        "backoff_remaining": backoff_remaining,
        "guard_paused": backoff_remaining > 0,
        "wait_back_until": wait_back_until,
        "wait_back_remaining": wait_back_remaining,
        "waiting_for_back": wait_back_remaining > 0,
        "probe_spent": float(state.get("probe_spent", 0) or 0) > 0,
        "wired_to": wired_to(),
        "expected_proxy": f"http://127.0.0.1:{port}",
        "opencode_cli": resume.find_opencode_cli() or "",
        "opencode_log_exists": config.OPENCODE_LOG.is_file(),
        "log_file": str(config.LOG_FILE),
    }


def protection_state(snap: dict) -> tuple[str, str]:
    """(color, label) for the UI dot. Colors: green / amber / red."""
    if not snap.get("running"):
        if snap.get("proxy_up"):
            return "red", f"port {snap.get('port')} is in use - stop OpenHop"
        return "red", "service stopped"
    if not snap.get("proxy_up"):
        return "red", "proxy is not listening"
    if not snap.get("warp_connected"):
        return "amber", "reconnecting WARP"
    if snap.get("warp_flag") in ("on", "plus"):
        if snap.get("backoff_remaining", 0) > 0:
            minutes = max(1, int(float(snap["backoff_remaining"]) // 60) + 1)
            return "amber", f"paused {minutes}m — addresses used up"
        if snap.get("waiting_for_back") or snap.get("wait_back_remaining", 0) > 0:
            return "amber", "waiting for free messages"
        if snap.get("pending"):
            return "amber", "limit seen — hopping"
        return "green", "protected"
    if snap.get("warp_flag") == "off":
        return "red", "WARP is leaking — repairing"
    return "amber", "checking WARP"
