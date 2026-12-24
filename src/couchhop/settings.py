"""Persistent settings and runtime state for CouchHop."""
from __future__ import annotations

import copy
import threading
from pathlib import Path
from typing import Any

from .util import atomic_write_json, parse_proxy_url, read_json

LANES = ("warp", "tor", "custom", "direct")

DEFAULT_SETTINGS: dict[str, Any] = {
    "lane": "warp",
    "custom_proxy": "",
    "warp_proxy_port": 40000,
    "tor_socks_port": 9050,
    "tor_control_port": 9051,
    "auto_resume": True,
    "probe_before_resume": True,
    "auto_hop_idle": True,
    "probe_model": "",
    "probe_timeout": 45,
    "resume_timeout": 60,
    "max_hops_without_success": 3,
    "restore_direct_on_exit": True,
    "start_on_login": False,
    "run_in_background": True,
    "sound_enabled": True,
    "ui_port": 42817,
    "proxy_port": 42828,
    "ip_refresh_seconds": 90,
    "probe_cleanup": True,
}

DEFAULT_STATE: dict[str, Any] = {
    "protection": False,
    "current_ip": "",
    "current_ip_at": 0.0,
    "current_ip_info": {},
    "current_lane": "",
    "burned": {},
    "hops": [],
    "hop_count": 0,
    "sessions": {},
    "handoffs": [],
    "transient_sessions": {},
    "last_probe": {},
    "last_hop_at": 0.0,
    "last_error": "",
    "guard": {
        "state": "idle",
        "last_tick": 0.0,
        "backoff_until": 0.0,
        "consecutive_burned": 0,
        "next_action_at": 0.0,
        "last_note": "",
    },
    "stats": {
        "resumes": 0,
        "forks": 0,
        "continuations": 0,
        "handoff_attempts": 0,
        "handoffs_failed": 0,
        "probes": 0,
        "hops_ok": 0,
        "hops_failed": 0,
    },
}


def _merge_defaults(defaults: dict[str, Any], loaded: Any) -> dict[str, Any]:
    out = copy.deepcopy(defaults)
    if isinstance(loaded, dict):
        for k, v in loaded.items():
            if k in defaults and isinstance(defaults[k], dict) and isinstance(v, dict) and defaults[k]:
                # Merge known structured sections (guard, stats) while keeping
                # any extra keys already stored inside them.
                out[k] = _merge_defaults(defaults[k], v)
            else:
                # Empty-dict defaults mark free-form maps (sessions, burned,
                # transient_sessions, last_probe, handoffs). Keep every entry.
                out[k] = copy.deepcopy(v)
    return out


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    return default


def _as_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


class SettingsStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        loaded = read_json(self.path, {})
        # v2.6 and older stored notifications_enabled for desktop popups. The
        # popups are gone; carry the user's on/off choice to the fresh-IP chime.
        if isinstance(loaded, dict) and "sound_enabled" not in loaded and "notifications_enabled" in loaded:
            loaded = dict(loaded)
            loaded["sound_enabled"] = loaded.get("notifications_enabled")
        if isinstance(loaded, dict) and "notifications_enabled" in loaded:
            loaded = dict(loaded)
            loaded.pop("notifications_enabled", None)
        self._data = _merge_defaults(DEFAULT_SETTINGS, loaded)
        self._normalize()

    def _normalize(self) -> None:
        d = self._data
        if d.get("lane") not in LANES:
            d["lane"] = "warp"
        d["custom_proxy"] = str(d.get("custom_proxy") or "").strip()
        d["probe_model"] = str(d.get("probe_model") or "").strip()
        d["warp_proxy_port"] = _as_int(d.get("warp_proxy_port"), 40000, 1, 65535)
        d["tor_socks_port"] = _as_int(d.get("tor_socks_port"), 9050, 1, 65535)
        d["tor_control_port"] = _as_int(d.get("tor_control_port"), 9051, 1, 65535)
        d["probe_timeout"] = _as_int(d.get("probe_timeout"), 45, 10, 180)
        d["resume_timeout"] = _as_int(d.get("resume_timeout"), 60, 15, 240)
        d["max_hops_without_success"] = _as_int(d.get("max_hops_without_success"), 3, 1, 10)
        d["ui_port"] = _as_int(d.get("ui_port"), 42817, 1, 65535)
        d["proxy_port"] = _as_int(d.get("proxy_port"), 42828, 1, 65535)
        d["ip_refresh_seconds"] = _as_int(d.get("ip_refresh_seconds"), 90, 15, 3600)
        for key in (
            "auto_resume",
            "probe_before_resume",
            "auto_hop_idle",
            "restore_direct_on_exit",
            "probe_cleanup",
            "start_on_login",
            "run_in_background",
            "sound_enabled",
        ):
            d[key] = _as_bool(d.get(key), bool(DEFAULT_SETTINGS[key]))

    def all(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return copy.deepcopy(self._data.get(key, default))

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Validate and apply a settings patch. Raises ValueError on bad input."""
        if not isinstance(patch, dict):
            raise ValueError("settings patch must be an object")
        with self._lock:
            candidate = copy.deepcopy(self._data)
            for key, value in patch.items():
                if key not in DEFAULT_SETTINGS:
                    continue
                if key == "lane":
                    if value not in LANES:
                        raise ValueError("unknown egress lane")
                    candidate[key] = value
                elif key == "custom_proxy":
                    raw = str(value or "").strip()
                    if raw:
                        parse_proxy_url(raw)  # validate
                    candidate[key] = raw
                elif key == "probe_model":
                    raw = str(value or "").strip()
                    if len(raw) > 160:
                        raise ValueError("probe model is too long")
                    candidate[key] = raw
                elif key in ("warp_proxy_port", "tor_socks_port", "tor_control_port", "ui_port", "proxy_port"):
                    candidate[key] = _as_int(value, candidate[key], 1, 65535)
                elif key in ("probe_timeout", "resume_timeout", "max_hops_without_success", "ip_refresh_seconds"):
                    lo = 10 if key == "probe_timeout" else 15 if key == "resume_timeout" else 1 if key == "max_hops_without_success" else 15
                    hi = 180 if key == "probe_timeout" else 240 if key == "resume_timeout" else 10 if key == "max_hops_without_success" else 3600
                    candidate[key] = _as_int(value, candidate[key], lo, hi)
                else:
                    candidate[key] = _as_bool(value, bool(candidate[key]))
            if candidate["lane"] == "custom" and not candidate["custom_proxy"]:
                raise ValueError("enter a custom proxy URL before selecting the Custom lane")
            self._data = candidate
            self._normalize()
            self.save()
            return copy.deepcopy(self._data)

    def save(self) -> None:
        with self._lock:
            atomic_write_json(self.path, self._data)


class StateStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self.data = _merge_defaults(DEFAULT_STATE, read_json(self.path, {}))

    def save(self) -> None:
        with self._lock:
            atomic_write_json(self.path, self.data)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self.data)
