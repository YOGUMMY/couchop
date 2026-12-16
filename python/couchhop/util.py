"""Small shared helpers: logging, JSON files, the single-instance mutex, WARP pause and epoch."""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, Iterator

from . import config

_MUTEX_HANDLE: Any = None
_MUTEX_KEEPER: Any = None  # keeps the kernel32 DLL alive


def ensure_dirs() -> None:
    for folder in (config.HOME_DIR, config.STATE_DIR, config.GUARD_DIR, config.LOG_DIR, config.CONTINUE_DIR):
        folder.mkdir(parents=True, exist_ok=True)


def append_log(path: Path, message: str, max_bytes: int = 1_000_000) -> None:
    """Append a timestamped line; rotate to <name>.1 once the file gets too big."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and path.stat().st_size > max_bytes:
            backup = path.with_suffix(path.suffix + ".1")
            backup.unlink(missing_ok=True)
            path.replace(backup)
        stamp = time.strftime("%m-%d %H:%M:%S")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {message}\n")
    except OSError:
        pass


def read_json(path: Path, default: Any = None) -> Any:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return default if data is None else data


def write_json(path: Path, data: Any) -> bool:
    """Write JSON atomically so a crash never leaves a half-written state file."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def run_hidden(args: list[str], timeout: float = 15.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout,
        creationflags=config.CREATE_NO_WINDOW,
        stdin=subprocess.DEVNULL,
    )


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# --- single instance ---------------------------------------------------------------

def acquire_single_instance(name: str = config.MUTEX_NAME) -> bool:
    """Become the one running couchhop service. Returns False if another process owns it."""
    global _MUTEX_HANDLE, _MUTEX_KEEPER
    if not config.IS_WINDOWS:
        import fcntl

        config.STATE_DIR.mkdir(parents=True, exist_ok=True)
        handle = open(config.STATE_DIR / "run.lock", "w", encoding="utf-8")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        _MUTEX_HANDLE = handle
        return True

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p)
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    ctypes.set_last_error(0)
    handle = kernel32.CreateMutexW(None, False, f"Local\\{name}")
    if not handle:
        return False
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return False
    _MUTEX_KEEPER = kernel32
    _MUTEX_HANDLE = handle
    return True


def is_running(name: str = config.MUTEX_NAME) -> bool:
    """True while a couchhop service process holds the instance mutex."""
    if not config.IS_WINDOWS:
        age = heartbeat_age()
        return age is not None and age < 6.0
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.restype = ctypes.c_void_p
    kernel32.OpenMutexW.argtypes = (ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p)
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel32.OpenMutexW(0x00100000, False, f"Local\\{name}")  # SYNCHRONIZE
    if handle:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return True
    return False


# --- heartbeat ---------------------------------------------------------------------

def write_heartbeat(proxy_up: bool | None = None, port: int | None = None, proxy_error: str = "") -> None:
    data: dict = {"pid": os.getpid(), "at": time.time()}
    if proxy_up is not None and port:
        data["proxy_up"] = bool(proxy_up)
        data["port"] = int(port)
        data["proxy_error"] = proxy_error
    write_json(config.HEARTBEAT_FILE, data)


def heartbeat_age() -> float | None:
    data = read_json(config.HEARTBEAT_FILE, None)
    if not isinstance(data, dict):
        return None
    try:
        return max(0.0, time.time() - float(data.get("at", 0)))
    except (TypeError, ValueError):
        return None


# --- WARP pause (guard hopping / manual hop) ---------------------------------------

def pause_remaining() -> float:
    data = read_json(config.PAUSE_FILE, None)
    if not isinstance(data, dict):
        return 0.0
    try:
        return max(0.0, float(data.get("until", 0)) - time.time())
    except (TypeError, ValueError):
        return 0.0


def is_paused() -> bool:
    return pause_remaining() > 0


@contextlib.contextmanager
def warp_pause(seconds: float, reason: str) -> Iterator[None]:
    """Tell the keeper (and the proxy) that WARP is being reconfigured right now."""
    write_json(config.PAUSE_FILE, {"until": time.time() + seconds, "reason": reason, "pid": os.getpid()})
    try:
        yield
    finally:
        try:
            config.PAUSE_FILE.unlink(missing_ok=True)
        except OSError:
            pass


# --- exit-address epoch ------------------------------------------------------------

def bump_epoch() -> None:
    """Signal the proxy that the exit address changed: close old OpenCode tunnels."""
    try:
        config.STATE_DIR.mkdir(parents=True, exist_ok=True)
        config.EPOCH_FILE.write_text(str(time.time_ns()), encoding="utf-8")
    except OSError:
        pass


def read_epoch() -> int:
    try:
        return int(config.EPOCH_FILE.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        return 0


# --- formatting --------------------------------------------------------------------

def fmt_age(seconds: float | None) -> str:
    if seconds is None:
        return "never"
    seconds = max(0.0, seconds)
    if seconds < 90:
        return f"{int(seconds)}s ago"
    if seconds < 5400:
        return f"{int(seconds // 60)}m ago"
    if seconds < 172800:
        return f"{int(seconds // 3600)}h ago"
    return f"{int(seconds // 86400)}d ago"


def today_key() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def next_free_reset(now: float | None = None) -> float:
    """When a used-up address is worth trying again: a bit after 01:00 UTC."""
    now = time.time() if now is None else now
    return (int(now // 86400) + 1) * 86400 + 3900
