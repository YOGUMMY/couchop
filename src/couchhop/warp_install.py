"""Automatic Cloudflare WARP installation from Cloudflare's signed MSI.

CouchHop's WARP lane needs ``warp-cli.exe`` and its WarpProxy listener. When
WARP is missing on a Windows machine, this module downloads Cloudflare's
official installer, verifies its Authenticode signature and publisher before
running it, and lets the egress layer configure registration/proxy mode.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

from .util import atomic_write_json, read_json

WARP_MSI_URL = "https://downloads.cloudflareclient.com/v1/download/windows/ga"
WARP_PUBLISHER = "Cloudflare, Inc."
MSI_FILENAME = "Cloudflare_WARP_Setup.msi"
MAX_MSI_BYTES = 120 * 1024 * 1024
DOWNLOAD_CHUNK = 64 * 1024
DOWNLOAD_TIMEOUT = 30.0
DOWNLOAD_DEADLINE = 600.0
INSTALL_TIMEOUT = 420.0
RETRY_SECONDS = 6 * 3600
INSTALL_VERIFY_SECONDS = 20.0
MSI_SUCCESS_CODES = (0, 3010, 1641)

_LOCK = threading.Lock()


class _Guid(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


_WINTRUST_ACTION_GENERIC_VERIFY_V2 = _Guid(
    0x00AAC56B,
    0xCD44,
    0x11D0,
    (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE),
)


class _WinTrustFileInfo(ctypes.Structure):
    _fields_ = [
        ("cbStruct", ctypes.c_uint32),
        ("pcwszFilePath", ctypes.c_wchar_p),
        ("hFile", ctypes.c_void_p),
        ("pgKnownSubject", ctypes.c_void_p),
    ]


class _WinTrustData(ctypes.Structure):
    _fields_ = [
        ("cbStruct", ctypes.c_uint32),
        ("pPolicyCallbackData", ctypes.c_void_p),
        ("pSIPClientData", ctypes.c_void_p),
        ("dwUIChoice", ctypes.c_uint32),
        ("fdwRevocationChecks", ctypes.c_uint32),
        ("dwUnionChoice", ctypes.c_uint32),
        ("pFile", ctypes.POINTER(_WinTrustFileInfo)),
        ("dwStateAction", ctypes.c_uint32),
        ("hWVTStateData", ctypes.c_void_p),
        ("pwszURLReference", ctypes.c_wchar_p),
        ("dwProvFlags", ctypes.c_uint32),
        ("dwUIContext", ctypes.c_uint32),
        ("pSignatureSettings", ctypes.c_void_p),
    ]


class _ShellExecuteInfoW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("fMask", ctypes.c_ulong),
        ("hwnd", ctypes.c_void_p),
        ("lpVerb", ctypes.c_wchar_p),
        ("lpFile", ctypes.c_wchar_p),
        ("lpParameters", ctypes.c_wchar_p),
        ("lpDirectory", ctypes.c_wchar_p),
        ("nShow", ctypes.c_int),
        ("hInstApp", ctypes.c_void_p),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", ctypes.c_wchar_p),
        ("hkeyClass", ctypes.c_void_p),
        ("dwHotKey", ctypes.c_ulong),
        ("hIcon", ctypes.c_void_p),
        ("hProcess", ctypes.c_void_p),
    ]


# --------------------------------------------------------------------------- platform
def _is_windows() -> bool:
    return sys.platform == "win32"


def _is_admin() -> bool:
    if not _is_windows():
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:
        return False


# --------------------------------------------------------------------------- signature
def _win_verify_trust(path: Path) -> int:
    """Return 0 when Windows trusts the file's Authenticode signature."""
    if not _is_windows():
        return 0x800B0100
    try:
        wintrust = ctypes.WinDLL("wintrust", use_last_error=True)
    except Exception:
        return 0x800B0100
    wfi = _WinTrustFileInfo()
    wfi.cbStruct = ctypes.sizeof(_WinTrustFileInfo)
    wfi.pcwszFilePath = str(path)
    wfi.hFile = None
    wfi.pgKnownSubject = None
    wtd = _WinTrustData()
    wtd.cbStruct = ctypes.sizeof(_WinTrustData)
    wtd.dwUIChoice = 2  # WTD_UI_NONE
    wtd.fdwRevocationChecks = 0  # WTD_REVOKE_NONE (offline-friendly)
    wtd.dwUnionChoice = 1  # WTD_CHOICE_FILE
    wtd.pFile = ctypes.pointer(wfi)
    wtd.dwStateAction = 1  # WTD_STATEACTION_VERIFY
    wtd.dwProvFlags = 0x1000  # WTD_CACHE_ONLY_URL_RETRIEVAL
    func = wintrust.WinVerifyTrust
    func.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Guid), ctypes.c_void_p]
    func.restype = ctypes.c_long
    try:
        result = func(None, ctypes.byref(_WINTRUST_ACTION_GENERIC_VERIFY_V2), ctypes.byref(wtd))
    except Exception:
        return 0x800B0100
    if wtd.hWVTStateData:
        wtd.dwStateAction = 2  # WTD_STATEACTION_CLOSE
        try:
            func(None, ctypes.byref(_WINTRUST_ACTION_GENERIC_VERIFY_V2), ctypes.byref(wtd))
        except Exception:
            pass
    return int(result) & 0xFFFFFFFF


def _win_signer_name(path: Path) -> str:
    """Return the Authenticode signer's simple display name for a PE/MSI file."""
    if not _is_windows():
        return ""
    try:
        msi = ctypes.WinDLL("msi", use_last_error=True)
        crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    except Exception:
        return ""
    ctx = ctypes.c_void_p()
    hash_buf = ctypes.create_unicode_buffer(1024)
    hash_len = ctypes.c_uint32(1024)
    try:
        msi.MsiGetFileSignatureInformationW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        msi.MsiGetFileSignatureInformationW.restype = ctypes.c_uint32
        rc = msi.MsiGetFileSignatureInformationW(str(path), 0, ctypes.byref(ctx), hash_buf, ctypes.byref(hash_len))
        if rc != 0 or not ctx.value:
            return ""
        crypt.CertGetNameStringW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_uint32,
        ]
        crypt.CertGetNameStringW.restype = ctypes.c_uint32
        size = int(crypt.CertGetNameStringW(ctx, 4, 0, None, None, 0))  # CERT_NAME_SIMPLE_DISPLAY_TYPE
        if size <= 0:
            return ""
        out = ctypes.create_unicode_buffer(size)
        crypt.CertGetNameStringW(ctx, 4, 0, None, out, size)
        return str(out.value)
    except Exception:
        return ""
    finally:
        if ctx.value:
            try:
                crypt.CertFreeCertificateContext.argtypes = [ctypes.c_void_p]
                crypt.CertFreeCertificateContext(ctx)
            except Exception:
                pass


def verify_msi(path: str | os.PathLike[str]) -> tuple[bool, str]:
    """Verify the cached installer is intact and signed by Cloudflare, Inc."""
    msi = Path(path)
    if not _is_windows():
        return False, "Cloudflare WARP installation is only supported on Windows."
    try:
        if not msi.is_file() or msi.stat().st_size < 1024:
            return False, "The WARP installer is missing or empty."
    except OSError as exc:
        return False, f"Could not read the WARP installer: {exc}"
    trust = _win_verify_trust(msi)
    if trust != 0:
        return False, f"WARP installer signature verification failed (0x{trust:08X})."
    signer = _win_signer_name(msi).strip()
    if signer.lower() != WARP_PUBLISHER.lower():
        return False, f"WARP installer signer is not {WARP_PUBLISHER}."
    return True, "Cloudflare signature verified."


# --------------------------------------------------------------------------- download
def download_msi(
    dest: str | os.PathLike[str],
    *,
    url: str = WARP_MSI_URL,
    timeout: float = DOWNLOAD_TIMEOUT,
    deadline: float = DOWNLOAD_DEADLINE,
    max_bytes: int = MAX_MSI_BYTES,
    progress: Callable[[int], None] | None = None,
) -> tuple[bool, str]:
    """Stream Cloudflare's WARP installer to ``dest`` with a hard size cap."""
    target = Path(dest)
    part = target.with_name(target.name + ".part")
    started = time.monotonic()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "CouchHop-WARP-Installer", "Accept": "application/octet-stream"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            if status != 200:
                return False, f"Cloudflare's WARP download returned HTTP {status}."
            headers = getattr(resp, "headers", None)
            length_raw = headers.get("Content-Length") if headers is not None else None
            if length_raw:
                try:
                    if int(length_raw) > max_bytes:
                        return False, "The WARP installer is larger than the allowed download limit."
                except (TypeError, ValueError):
                    pass
            total = 0
            with open(part, "wb") as fh:
                while True:
                    if time.monotonic() - started > deadline:
                        raise TimeoutError(f"download exceeded {deadline:g}s")
                    chunk = resp.read(DOWNLOAD_CHUNK)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError("installer exceeded the allowed download limit")
                    fh.write(chunk)
                    if progress is not None:
                        try:
                            progress(total)
                        except Exception:
                            pass
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
        if total < 1024:
            raise ValueError("download was empty")
        os.replace(part, target)
        return True, f"Downloaded the Cloudflare WARP installer ({total} bytes)."
    except Exception as exc:
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass
        return False, f"Could not download the Cloudflare WARP installer: {exc}"


# --------------------------------------------------------------------------- install
def _msi_error_message(code: int) -> str:
    known = {
        1603: "fatal error 1603",
        1612: "installation source unavailable (1612)",
        1618: "another installation is in progress (1618)",
        1619: "install package could not be opened (1619)",
        1625: "blocked by system policy (1625)",
        1638: "another version is already installed (1638)",
        1641: "reboot required (1641)",
        3010: "reboot required (3010)",
    }
    return known.get(code, f"exit code {code}")


def _run_msiexec_direct(msi: Path, timeout: float) -> tuple[int | None, str]:
    try:
        proc = subprocess.Popen(
            ["msiexec.exe", "/i", str(msi), "/qn", "/norestart", "REBOOT=ReallySuppress"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        return None, f"Could not start msiexec: {exc}"
    try:
        return int(proc.wait(timeout=timeout)), ""
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except Exception:
            pass
        return None, f"The WARP installer timed out after {timeout:g}s."


def _shell_execute_runas(exe: str, args: list[str], timeout: float) -> int | None:
    if not _is_windows():
        return None
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except Exception:
        return None
    info = _ShellExecuteInfoW()
    info.cbSize = ctypes.sizeof(_ShellExecuteInfoW)
    info.fMask = 0x00000040 | 0x00000100  # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.lpVerb = "runas"
    info.lpFile = exe
    info.lpParameters = subprocess.list2cmdline(args)
    info.nShow = 1  # SW_SHOWNORMAL
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfoW)]
    shell32.ShellExecuteExW.restype = ctypes.c_int
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        return None
    handle = info.hProcess
    if not handle:
        return None
    try:
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        waited = int(kernel32.WaitForSingleObject(ctypes.c_void_p(handle), int(timeout * 1000)))
        if waited != 0:  # WAIT_OBJECT_0
            return None
        exit_code = ctypes.c_ulong(0)
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        if not kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(exit_code)):
            return None
        return int(exit_code.value)
    finally:
        try:
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle(ctypes.c_void_p(handle))
        except Exception:
            pass


def _run_msiexec_elevated(msi: Path, timeout: float) -> tuple[int | None, str]:
    try:
        code = _shell_execute_runas(
            "msiexec.exe",
            ["/i", str(msi), "/qn", "/norestart", "REBOOT=ReallySuppress"],
            timeout,
        )
    except Exception as exc:
        return None, f"Could not start the elevated WARP installer: {exc}"
    if code is None:
        return None, "The elevated WARP installer was cancelled or timed out."
    return int(code), ""


def run_msi_install(msi_path: str | os.PathLike[str], *, timeout: float = INSTALL_TIMEOUT) -> tuple[bool, str]:
    """Run msiexec silently, elevating through UAC when the user is not admin."""
    if not _is_windows():
        return False, "Cloudflare WARP installation is only supported on Windows."
    msi = Path(msi_path)
    if not msi.is_file():
        return False, "The WARP installer file is missing."
    if _is_admin():
        code, detail = _run_msiexec_direct(msi, timeout)
    else:
        code, detail = _run_msiexec_elevated(msi, timeout)
    if code is None:
        return False, detail or "The WARP installer did not run."
    if int(code) in MSI_SUCCESS_CODES:
        return True, "The Cloudflare WARP installer finished."
    return False, f"The Cloudflare WARP installer failed ({_msi_error_message(int(code))})."


def install_warp(paths: Any) -> tuple[bool, str]:
    """Ensure WARP is installed. Returns (ok, detail) without touching settings."""
    if not _LOCK.acquire(blocking=False):
        return False, "A WARP installation is already running."
    try:
        try:
            if paths.warp_cli() is not None:
                return True, "Cloudflare WARP is already installed."
        except Exception:
            pass
        if not _is_windows():
            return False, "Cloudflare WARP installation is only supported on Windows."
        cache_dir = paths.warp_cache_dir()
        msi = cache_dir / MSI_FILENAME
        cached_ok = False
        try:
            if msi.is_file():
                cached_ok, _cached_detail = verify_msi(msi)
                if not cached_ok:
                    msi.unlink()
        except OSError:
            cached_ok = False
        if not cached_ok:
            ok, detail = download_msi(msi)
            if not ok:
                return False, detail
            ok, detail = verify_msi(msi)
            if not ok:
                try:
                    msi.unlink()
                except OSError:
                    pass
                return False, detail
        ok, detail = run_msi_install(msi)
        if not ok:
            return False, detail
        found = None
        deadline = time.monotonic() + INSTALL_VERIFY_SECONDS
        while time.monotonic() < deadline:
            try:
                found = paths.warp_cli()
            except Exception:
                found = None
            if found is not None:
                break
            time.sleep(0.5)
        if found is None:
            return False, "The installer finished, but warp-cli.exe was not found."
        try:
            msi.unlink()
        except OSError:
            pass
        return True, "Cloudflare WARP installed."
    finally:
        _LOCK.release()


# --------------------------------------------------------------------------- throttle state
def load_state(paths: Any) -> dict[str, Any]:
    try:
        raw = read_json(paths.warp_install_state_file(), {})
    except Exception:
        raw = {}
    return raw if isinstance(raw, dict) else {}


def note_attempt(paths: Any, ok: bool, message: str, *, manual: bool = False, now: float | None = None) -> dict[str, Any]:
    state = load_state(paths)
    stamp = time.time() if now is None else float(now)
    state["attempted_at"] = stamp
    state["ok"] = bool(ok)
    state["manual"] = bool(manual)
    state["message"] = str(message or "")[:300]
    if ok:
        state["installed_at"] = stamp
    try:
        atomic_write_json(paths.warp_install_state_file(), state)
    except Exception:
        pass
    return state


def auto_install_due(paths: Any, *, now: float | None = None) -> bool:
    """Return False while a recent failed automatic attempt is cooling down."""
    state = load_state(paths)
    if state.get("ok") is False:
        try:
            last = float(state.get("attempted_at") or 0.0)
        except (TypeError, ValueError):
            last = 0.0
        current = time.time() if now is None else float(now)
        if current - last < RETRY_SECONDS:
            return False
    return True
