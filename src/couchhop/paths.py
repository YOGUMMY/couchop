"""Filesystem discovery for CouchHop and OpenCode.

Everything here is read-only discovery except for CouchHop's own data directory.
Tests can override every location with environment variables or a custom home.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def _env_path(name: str) -> Path | None:
    raw = os.environ.get(name, "").strip().strip('"')
    return Path(raw).expanduser() if raw else None


class Paths:
    """Resolve CouchHop and OpenCode paths for the current user."""

    def __init__(self, home: str | os.PathLike[str] | None = None) -> None:
        self._home = Path(home).expanduser() if home else None

    # ------------------------------------------------------------------ basics
    @property
    def home(self) -> Path:
        return self._home or Path.home()

    @property
    def is_windows(self) -> bool:
        return sys.platform == "win32"

    @property
    def appdata(self) -> Path:
        raw = os.environ.get("APPDATA", "").strip()
        return Path(raw) if raw else self.home / "AppData" / "Roaming"

    @property
    def localappdata(self) -> Path:
        raw = os.environ.get("LOCALAPPDATA", "").strip()
        return Path(raw) if raw else self.home / "AppData" / "Local"

    # --------------------------------------------------------------- couchhop
    def data_dir(self) -> Path:
        override = _env_path("COUCHHOP_HOME")
        if override:
            return override
        if self.is_windows:
            return self.localappdata / "CouchHop"
        return self.home / ".local" / "share" / "couchhop"

    def ensure_data_dir(self) -> Path:
        d = self.data_dir()
        d.mkdir(parents=True, exist_ok=True)
        return d

    def settings_file(self) -> Path:
        return self.data_dir() / "settings.json"

    def state_file(self) -> Path:
        return self.data_dir() / "state.json"

    def log_file(self) -> Path:
        return self.data_dir() / "couchhop.log"

    def backups_dir(self) -> Path:
        return self.data_dir() / "backups"

    def probe_dir(self) -> Path:
        return self.data_dir() / "probe"

    def resume_dir(self) -> Path:
        return self.data_dir() / "resume"

    def web_dir(self) -> Path:
        return Path(__file__).resolve().parent / "web"

    def warp_cache_dir(self) -> Path:
        return self.data_dir() / "cache" / "warp"

    def warp_install_state_file(self) -> Path:
        return self.data_dir() / "warp-install.json"

    # --------------------------------------------------------------- opencode
    def service_json(self) -> Path:
        override = _env_path("COUCHHOP_SERVICE_JSON")
        if override:
            return override
        return self.home / ".config" / "opencode" / "service.json"

    def opencode_db(self) -> Path:
        override = _env_path("COUCHHOP_OPENCODE_DB") or _env_path("OPENCODE_DB")
        if override:
            return override
        return self.home / ".local" / "share" / "opencode" / "opencode.db"

    def opencode_log(self) -> Path:
        override = _env_path("COUCHHOP_OPENCODE_LOG") or _env_path("OPENCODE_LOG")
        if override:
            return override
        return self.home / ".local" / "share" / "opencode" / "log" / "opencode.log"

    def opencode_cli(self) -> Path | None:
        override = _env_path("COUCHHOP_OPENCODE_CLI")
        if override and override.is_file():
            return override

        candidates: list[Path] = []
        if self.is_windows:
            # OpenCode 2.6.x (Rune) keeps versioned CLI builds here.
            rune_root = self.appdata / "rune-opencode.stable" / "cli"
            if rune_root.is_dir():
                found = sorted(
                    rune_root.glob("*/opencode-cli.exe"),
                    key=lambda p: p.stat().st_mtime if p.exists() else 0,
                    reverse=True,
                )
                candidates.extend(found)
            candidates.extend(
                [
                    self.localappdata / "Programs" / "ai.opencode.desktop" / "opencode-cli.exe",
                    self.localappdata / "Programs" / "opencode" / "opencode-cli.exe",
                    self.localappdata / "Programs" / "OpenCode" / "opencode-cli.exe",
                    self.appdata / "npm" / "opencode-cli.cmd",
                    self.appdata / "npm" / "opencode.cmd",
                ]
            )
        else:
            candidates.extend(
                [
                    self.home / ".opencode" / "bin" / "opencode",
                    Path("/usr/local/bin/opencode"),
                    Path("/usr/bin/opencode"),
                ]
            )

        for c in candidates:
            if c.is_file():
                return c

        for name in ("opencode-cli", "opencode-cli.exe", "opencode", "opencode.exe", "opencode.cmd"):
            hit = shutil.which(name)
            if hit:
                return Path(hit)
        return None

    def opencode_desktop(self) -> Path | None:
        override = _env_path("COUCHHOP_OPENCODE_DESKTOP")
        if override and override.is_file():
            return override

        candidates: list[Path] = []
        if self.is_windows:
            candidates.extend(
                [
                    self.localappdata / "Programs" / "ai.opencode.desktop" / "opencode-desktop.exe",
                    self.localappdata / "Programs" / "OpenCode" / "OpenCode.exe",
                    self.localappdata / "Programs" / "opencode" / "OpenCode.exe",
                    self.localappdata / "Programs" / "ai.opencode.desktop" / "OpenCode.exe",
                ]
            )
        else:
            candidates.extend(
                [
                    Path("/usr/bin/opencode-desktop"),
                    Path("/opt/OpenCode/opencode-desktop"),
                    Path("/Applications/OpenCode.app/Contents/MacOS/OpenCode"),
                ]
            )
        for c in candidates:
            if c.is_file():
                return c
        for name in ("opencode-desktop", "opencode-desktop.exe"):
            hit = shutil.which(name)
            if hit:
                return Path(hit)
        return None

    # --------------------------------------------------------------- egress
    def warp_cli(self) -> Path | None:
        override = _env_path("COUCHHOP_WARP_CLI")
        if override and override.is_file():
            return override

        candidates: list[Path] = []
        if self.is_windows:
            candidates.extend(
                [
                    Path(r"C:\Program Files\Cloudflare\Cloudflare WARP\warp-cli.exe"),
                    Path(r"C:\Program Files (x86)\Cloudflare\Cloudflare WARP\warp-cli.exe"),
                    self.localappdata / "Cloudflare" / "Cloudflare WARP" / "warp-cli.exe",
                ]
            )
        else:
            candidates.extend([Path("/usr/bin/warp-cli"), Path("/usr/local/bin/warp-cli"), Path("/bin/warp-cli")])
        for c in candidates:
            if c.is_file():
                return c
        hit = shutil.which("warp-cli")
        return Path(hit) if hit else None

    def tor_exe(self) -> Path | None:
        override = _env_path("COUCHHOP_TOR_EXE")
        if override and override.is_file():
            return override
        hit = shutil.which("tor") or shutil.which("tor.exe")
        if hit:
            return Path(hit)
        # Do not depend on openhop, but detect its bundled Tor if it is already installed.
        legacy = self.localappdata / "openhop" / "tor" / "tor" / "tor.exe"
        return legacy if legacy.is_file() else None
