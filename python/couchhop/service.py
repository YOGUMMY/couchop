"""Service lifecycle: run/stop, OpenCode wiring, autostart, manual hop and status snapshots."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import config, guard, keeper, proxy, resume, util, warp

PROXY_ENV_KEYS = ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "NO_PROXY", "no_proxy")
PROXY_URL_KEYS = ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy")
NO_PROXY_VALUE = "127.0.0.1,localhost,::1"
BIND_RETRY_SECONDS = 2.5
RUN_WAIT_SECONDS = 1.0
STALE_WIRE_RETRY_SECONDS = 30.0
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _log(message: str) -> None:
    util.append_log(config.LOG_FILE, message)


# --- proxy supervision -------------------------------------------------------------

class ProxySupervisor:
    """Keep couchhop's local proxy bound, retrying whenever the port is temporarily unavailable."""

    def __init__(self, port: int, bind=None, now=None, retry_seconds: float = BIND_RETRY_SECONDS) -> None:
        self.port = port
        self._bind = bind or proxy.start_proxy
        self._now = now or time.monotonic
        self.retry_seconds = max(0.05, float(retry_seconds))
        self.server = None
        self.error = ""
        self._next_attempt = 0.0
        self._logged_error = ""

    @property
    def bound(self) -> bool:
        return bool(self.server is not None and self.server.is_alive())

    def _drop_server(self) -> None:
        server, self.server = self.server, None
        if server is None:
            return
        if server.is_alive():
            try:
                server.shutdown()
            except Exception:
                pass
        try:
            server.server_close()
        except Exception:
            pass

    def ensure(self) -> bool:
        now = self._now()
        if self.server is not None and not self.server.is_alive():
            _log(f"proxy listener on 127.0.0.1:{self.port} stopped — restarting")
            self._drop_server()
            self._next_attempt = 0.0
        if self.bound:
            return True
        if now < self._next_attempt:
            return False
        self._next_attempt = now + self.retry_seconds
        try:
            server = self._bind(self.port)
        except OSError as exc:
            self.server = None
            self.error = str(exc)
            if self.error != self._logged_error:
                self._logged_error = self.error
                _log(
                    f"cannot listen on 127.0.0.1:{self.port}: {exc} — "
                    f"retrying every {self.retry_seconds:g}s"
                )
            return False
        self.server = server
        self.error = ""
        self._logged_error = ""
        _log(f"proxy listening on 127.0.0.1:{self.port}")
        return True

    def close(self) -> None:
        self._drop_server()


# --- run / stop --------------------------------------------------------------------

def _prepare_shutdown() -> bool:
    """Unwire OpenCode if it still points at couchhop; keep the service alive on failure."""
    if not (_needs_unwire_for_stop(running=True) or _has_stale_dead_local_wire()):
        return True
    ok, message = unwire()
    _log(("stop: " if ok else "stop failed: ") + message)
    return ok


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

    stop = threading.Event()
    supervisor = ProxySupervisor(port, retry_seconds=BIND_RETRY_SECONDS)
    bound = supervisor.ensure()
    _log(
        f"couchhop {config.VERSION} starting: proxy target 127.0.0.1:{port}, "
        f"state in {config.HOME_DIR}"
    )
    if bound:
        print(f"couchhop up: proxy on 127.0.0.1:{port} (Ctrl+C to stop)")
    else:
        print(
            f"couchhop: cannot listen on 127.0.0.1:{port}: {supervisor.error} — "
            f"retrying every {BIND_RETRY_SECONDS:g}s"
        )

    util.write_heartbeat(proxy_up=bound, port=port, proxy_error=supervisor.error)
    guard_thread: threading.Thread | None = None
    if bound:
        guard_thread = threading.Thread(
            target=guard.guard_loop, args=(stop, port), name="guard", daemon=True
        )
        guard_thread.start()
    threading.Thread(target=keeper.keeper_loop, args=(stop,), name="keeper", daemon=True).start()

    def ensure_guard(up: bool) -> None:
        nonlocal guard_thread
        if up and guard_thread is None:
            guard_thread = threading.Thread(
                target=guard.guard_loop, args=(stop, port), name="guard", daemon=True
            )
            guard_thread.start()

    stale_pending = not _recover_stale_wire()
    next_stale_retry = time.monotonic() + STALE_WIRE_RETRY_SECONDS
    try:
        while not stop.is_set():
            try:
                bound = supervisor.ensure()
                ensure_guard(bound)
                if stale_pending and time.monotonic() >= next_stale_retry:
                    if _recover_stale_wire():
                        stale_pending = False
                    else:
                        next_stale_retry = time.monotonic() + STALE_WIRE_RETRY_SECONDS
                util.write_heartbeat(proxy_up=bound, port=port, proxy_error=supervisor.error)
                if config.QUIT_FILE.exists():
                    _log("stop requested")
                    if _prepare_shutdown():
                        break
                    _log("keeping service up: could not unwire OpenCode before stop")
                    try:
                        config.QUIT_FILE.unlink(missing_ok=True)
                    except OSError:
                        pass
                stop.wait(RUN_WAIT_SECONDS)
            except KeyboardInterrupt:
                _log("interrupted")
                if _prepare_shutdown():
                    break
                _log("keeping service up: could not unwire OpenCode before stop")
            except Exception as exc:
                _log(f"service loop error: {exc}")
                stop.wait(RUN_WAIT_SECONDS)
    finally:
        stop.set()
        try:
            config.QUIT_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        supervisor.close()
        _log("stopped")
    return 0


def stop(wait: float = 6.0) -> bool:
    """Unwire OpenCode, ask the service to exit and wait for it. False keeps the service alive."""
    util.ensure_dirs()
    if not util.is_running():
        try:
            config.QUIT_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        if _has_stale_dead_local_wire():
            ok, message = unwire()
            _log(("stop: " if ok else "stop failed: ") + message)
            return ok
        return True

    if _needs_unwire_for_stop(running=True) or _has_stale_dead_local_wire():
        ok, message = unwire()
        _log(("stop: " if ok else "stop failed: ") + message)
        if not ok:
            return False
    try:
        config.QUIT_FILE.write_text("stop", encoding="utf-8")
    except OSError:
        return False
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and util.is_running():
        time.sleep(0.2)
    stopped = not util.is_running()
    if stopped:
        try:
            config.QUIT_FILE.unlink(missing_ok=True)
        except OSError:
            pass
    return stopped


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


def _load_service_cfg() -> tuple[bool, dict | None, str]:
    path = service_json_path()
    if not path.exists():
        return False, {}, ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return True, None, f"could not read {path}: {exc}"
    if not isinstance(data, dict):
        return True, None, f"{path} is not a JSON object"
    return True, data, ""


def _proxy_env_values(cfg: dict | None) -> list[str]:
    if not isinstance(cfg, dict):
        return []
    env = cfg.get("env")
    if not isinstance(env, dict):
        return []
    values: list[str] = []
    for key in PROXY_URL_KEYS:
        value = env.get(key)
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    return values


def _loopback_proxy_port(url: str) -> int | None:
    raw = str(url or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = "http://" + raw
    try:
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return None
    if host not in ("127.0.0.1", "localhost", "::1"):
        return None
    if port is None or not 1 <= port <= 65535:
        return None
    return port


def _needs_unwire_for_stop(running: bool) -> bool:
    exists, cfg, error = _load_service_cfg()
    if error or not exists or cfg is None:
        return False
    values = _proxy_env_values(cfg)
    if running:
        own_port = int(config.PROXY_PORT)
        return any(_loopback_proxy_port(value) == own_port for value in values)
    return any(
        port is not None and not util.port_open(port)
        for port in (_loopback_proxy_port(value) for value in values)
    )


def _has_stale_dead_local_wire() -> bool:
    exists, cfg, error = _load_service_cfg()
    if error or not exists or cfg is None:
        return False
    for value in _proxy_env_values(cfg):
        port = _loopback_proxy_port(value)
        if port is not None and not util.port_open(port):
            return True
    return False


def _recover_stale_wire() -> bool:
    if not _has_stale_dead_local_wire():
        return True
    _log("OpenCode service.json points at a dead local proxy — clearing stale wiring")
    ok, message = unwire()
    _log(("stale OpenCode wiring cleared: " if ok else "could not clear stale OpenCode wiring: ") + message)
    return ok


def _restart_opencode() -> tuple[bool, str]:
    cli = resume.find_opencode_cli()
    if not cli:
        return False, " (opencode CLI not found — restart OpenCode yourself)"
    try:
        res = util.run_hidden([cli, "service", "restart"], timeout=10.0)
        rc = res.returncode
    except Exception as exc:
        return False, f" (opencode service restart failed: {exc})"
    if rc == 0:
        return True, " (OpenCode service restarted)"
    return False, " (opencode service restart failed — restart OpenCode yourself)"


def wire(port: int | None = None) -> tuple[bool, str]:
    """Point OpenCode's background service at couchhop's local proxy."""
    port = config.PROXY_PORT if port is None else port
    proxy_url = f"http://127.0.0.1:{port}"
    exists, cfg, error = _load_service_cfg()
    if error or cfg is None:
        return False, error or f"could not read {service_json_path()}"
    env = cfg.get("env")
    if not isinstance(env, dict):
        env = {}
    changed = False
    for key in PROXY_URL_KEYS:
        if env.get(key) != proxy_url:
            env[key] = proxy_url
            changed = True
    for key in ("NO_PROXY", "no_proxy"):
        if env.get(key) != NO_PROXY_VALUE:
            env[key] = NO_PROXY_VALUE
            changed = True
    if env:
        cfg["env"] = env
    else:
        cfg.pop("env", None)
    if not changed and exists:
        return True, f"OpenCode background service already uses {proxy_url}"
    if not util.write_json(service_json_path(), cfg):
        return False, f"could not write {service_json_path()}"
    restarted, restart_message = _restart_opencode()
    if not restarted:
        return False, f"wrote {proxy_url} to OpenCode service.json{restart_message}"
    return True, f"OpenCode background service now uses {proxy_url}{restart_message}"


def unwire() -> tuple[bool, str]:
    """Remove couchhop's proxy settings from OpenCode's background service (back to direct)."""
    path = service_json_path()
    if not path.exists():
        return True, "OpenCode background service is not wired (no service.json)"
    try:
        original_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return False, f"could not read {path}: {exc}"
    exists, cfg, error = _load_service_cfg()
    if error or cfg is None:
        return False, error or f"could not read {path}"
    if not exists:
        return True, "OpenCode background service is not wired (no service.json)"
    env = cfg.get("env")
    if not isinstance(env, dict):
        return True, "OpenCode background service is not wired"
    changed = False
    for key in PROXY_ENV_KEYS:
        if key in env:
            env.pop(key)
            changed = True
    if not changed:
        return True, "OpenCode background service is not wired"
    if env:
        cfg["env"] = env
    else:
        cfg.pop("env", None)
    if not util.write_json(path, cfg):
        return False, f"could not write {path}"
    restarted, restart_message = _restart_opencode()
    if not restarted:
        try:
            path.write_text(original_text, encoding="utf-8")
        except OSError:
            pass
        return False, f"removed couchhop proxy settings from OpenCode service.json{restart_message}"
    return True, f"OpenCode background service is back on its normal connection{restart_message}"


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

def _looks_like_port_in_use(error: str) -> bool:
    low = (error or "").lower()
    return "10048" in low or "in use" in low or "already in use" in low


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
    port_listening = util.port_open(port)
    proxy_up = port_listening
    proxy_error = ""
    if running and isinstance(heartbeat, dict) and "proxy_up" in heartbeat:
        hb_port = 0
        try:
            hb_port = int(heartbeat.get("port") or 0)
        except (TypeError, ValueError):
            hb_port = 0
        proxy_up = bool(heartbeat.get("proxy_up")) and port_listening and hb_port in (0, port)
        proxy_error = str(heartbeat.get("proxy_error") or "")
    return {
        "version": config.VERSION,
        "port": port,
        "home": str(config.HOME_DIR),
        "running": running,
        "pid": pid,
        "heartbeat_age": util.heartbeat_age(),
        "proxy_up": proxy_up,
        "proxy_error": proxy_error,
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
        if _looks_like_port_in_use(str(snap.get("proxy_error") or "")):
            return "red", f"port {snap.get('port')} is in use - stop OpenHop"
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
