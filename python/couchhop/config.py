"""Paths, ports and tunables. Everything can be overridden with environment variables."""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "couchhop"
VERSION = "1.3"

ROOT_DIR = Path(__file__).resolve().parent.parent
IS_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0


def asset_path(name: str) -> Path:
    """Find a shared asset (e.g. couchhop.ico) in a source checkout or a frozen bundle."""
    for base in (ROOT_DIR / "assets", ROOT_DIR.parent / "assets"):
        candidate = base / name
        if candidate.is_file():
            return candidate
    return ROOT_DIR / "assets" / name


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default
    return value if 1 <= value <= 65535 else default


def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name, "").strip()
    return Path(raw).expanduser() if raw else default


LOCAL_APP_DATA = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
ROAMING_APP_DATA = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))

# All runtime state lives here; nothing is written into the project folder.
HOME_DIR = _env_path("COUCHHOP_HOME", LOCAL_APP_DATA / APP_NAME)
STATE_DIR = HOME_DIR / "state"
LOG_DIR = HOME_DIR / "logs"
CONTINUE_DIR = HOME_DIR / "continue"

LOG_FILE = LOG_DIR / "couchhop.log"
HEARTBEAT_FILE = STATE_DIR / "heartbeat.json"
GUARD_STATE_FILE = STATE_DIR / "guard.json"
EPOCH_FILE = STATE_DIR / "epoch"
PAUSE_FILE = STATE_DIR / "pause.json"
QUIT_FILE = STATE_DIR / "quit"

PROXY_PORT = _env_int("COUCHHOP_PORT", 41987)
WARP_PROXY_HOST = "127.0.0.1"
WARP_PROXY_PORT = 40000
WARP_PROTOCOL = "masque"
WARP_MODE = "proxy"

# OpenCode locations (the CLI stores everything under ~/.local/share/opencode and ~/.config/opencode).
OPENCODE_DIR = _env_path("COUCHHOP_OPENCODE_DIR", Path.home() / ".local" / "share" / "opencode")
OPENCODE_LOG = _env_path("COUCHHOP_OPENCODE_LOG", OPENCODE_DIR / "log" / "opencode.log")
OPENCODE_CONFIG_DIR = _env_path("COUCHHOP_OPENCODE_CONFIG", Path.home() / ".config" / "opencode")

WARP_CLI_CANDIDATES = (
    Path(r"C:\Program Files\Cloudflare\Cloudflare WARP\warp-cli.exe"),
    Path(r"C:\Program Files (x86)\Cloudflare\Cloudflare WARP\warp-cli.exe"),
    LOCAL_APP_DATA / "Cloudflare" / "Cloudflare WARP" / "warp-cli.exe",
)
OPENCODE_CLI_CANDIDATES = (
    LOCAL_APP_DATA / "Programs" / "ai.opencode.desktop" / "resources" / "opencode-cli.exe",
    Path.home() / ".opencode" / "bin" / "opencode.exe",
    ROAMING_APP_DATA / "npm" / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe",
    Path.home() / ".bun" / "bin" / "opencode.exe",
)

# Hosts whose traffic is the whole point: these never leave without WARP.
PINNED_HOSTS = frozenset({
    "opencode.ai",
    "www.opencode.ai",
    "api.opencode.ai",
    "opencode.com",
    "www.opencode.com",
    "api.opencode.com",
    "inference.opencode.ai",
})
PINNED_SUFFIXES = (".opencode.ai", ".opencode.com")


def is_pinned_host(host: str) -> bool:
    host = (host or "").strip("[]").lower().split("%", 1)[0]
    return host in PINNED_HOSTS or host.endswith(PINNED_SUFFIXES)


# Log phrases that mean OpenCode's free usage limit was hit.
WALL_PATTERNS = (
    "provider.free-limit",
    "free usage limit",
    "free usage exceeded",
    "free-tier usage limit",
    "usage limit reached",
    "quota exceeded",
    "quotaexceeded",
    "quota_exceeded",
    "exceeded your current quota",
    "credits exhausted",
    "resource_exhausted",
    "rate limit exceeded",
    "rate_limit_exceeded",
    "429 too many requests",
    "status=429",
    "status: 429",
    "code=429",
)

MUTEX_NAME = "couchhop-run"
AUTOSTART_NAME = "couchhop"
