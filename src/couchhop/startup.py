"""Windows startup (Run key) integration for CouchHop.

The Run entry launches CouchHop with ``--background`` so a login starts the
backend minimized to the notification area. Every operation is best-effort and
returns generic errors without exposing local paths or the registry layout.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

APP_NAME = "CouchHop"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = APP_NAME

UPDATE_FAILED = "Could not update the Windows startup entry."
READ_FAILED = "Could not read the Windows startup entry."


def _load_winreg() -> Any:
    if sys.platform != "win32":
        return None
    try:
        import winreg  # type: ignore[import-not-found]
    except Exception:
        return None
    return winreg


class RunRegistry:
    """Thin wrapper around HKCU\\...\\Run with generic, path-free errors."""

    def __init__(self, *, platform: str | None = None, winreg_module: Any = None) -> None:
        self._platform = sys.platform if platform is None else platform
        self._winreg = winreg_module
        self._loaded = winreg_module is not None

    def _module(self) -> Any:
        if not self._loaded:
            self._winreg = _load_winreg() if self._platform == "win32" else None
            self._loaded = True
        return self._winreg

    @property
    def supported(self) -> bool:
        return self._module() is not None

    @staticmethod
    def _close(wr: Any, key: Any) -> None:
        if key is None:
            return
        try:
            wr.CloseKey(key)
        except Exception:
            pass

    def read(self) -> tuple[bool, str]:
        wr = self._module()
        if wr is None:
            return False, READ_FAILED
        key = None
        try:
            key = wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_KEY, 0, wr.KEY_READ)
            try:
                value, _kind = wr.QueryValueEx(key, VALUE_NAME)
            except FileNotFoundError:
                return True, ""
            return True, str(value or "")
        except OSError:
            return False, READ_FAILED
        except Exception:
            return False, READ_FAILED
        finally:
            self._close(wr, key)

    def write(self, command: str) -> tuple[bool, str]:
        wr = self._module()
        if wr is None:
            return False, UPDATE_FAILED
        key = None
        try:
            key = wr.CreateKeyEx(wr.HKEY_CURRENT_USER, RUN_KEY, 0, wr.KEY_SET_VALUE)
            wr.SetValueEx(key, VALUE_NAME, 0, wr.REG_SZ, str(command))
            return True, ""
        except Exception:
            return False, UPDATE_FAILED
        finally:
            self._close(wr, key)

    def delete(self) -> tuple[bool, str]:
        wr = self._module()
        if wr is None:
            return False, UPDATE_FAILED
        key = None
        try:
            try:
                key = wr.OpenKey(wr.HKEY_CURRENT_USER, RUN_KEY, 0, wr.KEY_SET_VALUE)
            except FileNotFoundError:
                return True, ""
            try:
                wr.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                return True, ""
            return True, ""
        except OSError:
            return False, UPDATE_FAILED
        except Exception:
            return False, UPDATE_FAILED
        finally:
            self._close(wr, key)


def build_launch_command(
    *,
    frozen: bool | None = None,
    executable: str | os.PathLike[str] | None = None,
    script: str | os.PathLike[str] | None = None,
    python: str | os.PathLike[str] | None = None,
) -> str:
    """Return the Run-key command line that launches CouchHop in the background."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    if is_frozen:
        exe = str(executable if executable is not None else sys.executable)
        return subprocess.list2cmdline([exe, "--background"])

    py_exe = Path(python if python is not None else sys.executable)
    pyw = py_exe.with_name("pythonw.exe")
    try:
        if py_exe.name.lower() != "pythonw.exe" and pyw.is_file():
            py_exe = pyw
    except OSError:
        pass

    if script is None:
        try:
            default_script = Path(__file__).resolve().parents[2] / "launch.pyw"
        except (IndexError, OSError):
            default_script = None
        if default_script is not None:
            try:
                if default_script.is_file():
                    script = default_script
            except OSError:
                script = None
    elif script is not None:
        try:
            if not Path(script).is_file():
                script = None
        except OSError:
            script = None

    if script is not None:
        args = [str(py_exe), str(script), "--background"]
    else:
        args = [str(py_exe), "-m", "couchhop", "--background"]
    return subprocess.list2cmdline(args)


def sync(enabled: bool, registry: Any = None, command: str | None = None) -> tuple[bool, str]:
    """Create or remove the Windows startup entry. Returns (ok, generic message)."""
    reg = registry if registry is not None else RunRegistry()
    try:
        if not bool(getattr(reg, "supported", False)):
            return True, ""
        if enabled:
            cmd = command if command is not None else build_launch_command()
            ok, _msg = reg.write(cmd)
        else:
            ok, _msg = reg.delete()
    except Exception:
        return False, UPDATE_FAILED
    if ok:
        return True, ""
    return False, UPDATE_FAILED


def status(enabled: bool, registry: Any = None) -> dict[str, bool]:
    """Describe the startup entry without changing anything."""
    reg = registry if registry is not None else RunRegistry()
    if not bool(getattr(reg, "supported", False)):
        return {"supported": False, "registered": False, "enabled": False}
    ok = False
    value = ""
    try:
        ok, value = reg.read()
    except Exception:
        ok, value = False, ""
    return {"supported": True, "registered": bool(ok and value), "enabled": bool(enabled)}
