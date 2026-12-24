"""CouchHop application core: orchestrates proxy, watcher, guard, and OpenCode wiring."""
from __future__ import annotations

import copy
import os
import subprocess
import sys
import threading
import time
from typing import Any

from . import __version__, startup, warp_install
from .egress import EgressManager, LANE_LABELS
from .events import EventBus
from .guard import Guard
from .notifications import NotificationCenter
from .opencode import OpenCodeClient
from .paths import Paths
from .proxy import LocalProxy
from .settings import LANES, SettingsStore, StateStore
from .util import (
    DETACHED_PROCESS,
    format_clock,
    next_utc_midnight,
    now_ms,
    parse_proxy_url,
    proxy_url_for_port,
)
from .watcher import OpenCodeWatcher

EXTERNAL_LINKS: dict[str, tuple[str, str]] = {
    "github": ("https://github.com/YOGUMMY", "Opened github.com/YOGUMMY."),
}

CONNECTION_REPAIR_COOLDOWN = 30.0
CONNECTION_REPAIR_SETTLE_SECONDS = 0.6


def _open_external(target: str) -> None:
    """Open a folder or URL with the platform's default handler."""
    if sys.platform == "win32" and hasattr(os, "startfile"):
        os.startfile(target)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target])


class CouchHopApp:
    def __init__(
        self,
        paths: Paths | None = None,
        *,
        ui_port: int | None = None,
        proxy_port: int | None = None,
        startup_registry: Any = None,
    ) -> None:
        self.paths = paths or Paths()
        self.paths.ensure_data_dir()
        self.events = EventBus(self.paths.log_file())
        self.settings = SettingsStore(self.paths.settings_file())
        self.startup_registry = startup_registry
        if ui_port is not None or proxy_port is not None:
            patch: dict[str, Any] = {}
            if ui_port is not None:
                patch["ui_port"] = int(ui_port)
            if proxy_port is not None:
                patch["proxy_port"] = int(proxy_port)
            self.settings.update(patch)
        self.state = StateStore(self.paths.state_file())
        self.state_lock = threading.RLock()
        self.action_lock = threading.Lock()
        self._warp_install_lock = threading.Lock()
        self._warp_install_busy = False
        self._warp_auto_thread: threading.Thread | None = None
        self._conn_repair_lock = threading.Lock()
        self._conn_repair_pending = False
        self._conn_repair_thread: threading.Thread | None = None
        self.egress = EgressManager(self)
        self.opencode = OpenCodeClient(self)
        self.proxy = LocalProxy("127.0.0.1", int(self.settings.get("proxy_port", 42828)), self._upstream_provider, self.events)
        self.watcher = OpenCodeWatcher(self)
        self.guard = Guard(self)
        self.notifications = NotificationCenter(self.events, self.settings)
        self._popup: Any = None
        self._desktop_controller: Any = None
        self._desktop_mode = "headless"
        self.started_at = time.time()
        self._shutdown_event = threading.Event()
        self._stop_done = False
        self._probe_ids: dict[str, float] = {}
        self._probe_lock = threading.Lock()
        self._emit_cache: dict[str, float] = {}
        self._last_leak_ip = ""
        self._prune_state()

    # ------------------------------------------------------------------ helpers
    def _emit_throttled(self, level: str, kind: str, msg: str, seconds: float = 30.0) -> None:
        now = time.time()
        last = self._emit_cache.get(msg, 0.0)
        if now - last >= seconds:
            self._emit_cache[msg] = now
            self.events.emit(level, kind, msg)

    def _upstream_provider(self) -> dict[str, Any]:
        return self.egress.upstream_for_lane(str(self.settings.get("lane", "warp")))

    def wake_guard(self) -> None:
        self.guard.wake()

    def _prune_state(self) -> None:
        now = time.time()
        with self.state_lock:
            st = self.state.data
            burned = st.get("burned") or {}
            for ip in list(burned.keys()):
                try:
                    if float(burned[ip].get("until") or 0) <= now:
                        burned.pop(ip, None)
                except Exception:
                    burned.pop(ip, None)
            sessions = st.get("sessions") or {}
            for sid in list(sessions.keys()):
                rec = sessions[sid]
                if rec.get("status") in ("resolved", "handed_off") and now - float(rec.get("resolved_at") or 0) > 24 * 3600:
                    sessions.pop(sid, None)
            transient = st.get("transient_sessions") or {}
            for sid in list(transient.keys()):
                try:
                    if now - float(transient[sid] or 0) > 3600:
                        transient.pop(sid, None)
                except Exception:
                    transient.pop(sid, None)
            st["transient_sessions"] = transient
            st["hops"] = list(st.get("hops") or [])[-50:]
            st["handoffs"] = list(st.get("handoffs") or [])[-50:]
            self.state.save()

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self.events.emit("info", "app", f"CouchHop {__version__} starting…")
        try:
            self.proxy.start()
        except OSError as exc:
            self.events.emit("error", "proxy", f"Local proxy could not start on 127.0.0.1:{self.proxy.port}: {exc}")
        self.watcher.start()
        self.guard.start()
        if self.state.data.get("protection"):
            self.events.emit("info", "app", "Protection was on; resuming the guard.")
            wiring = self.opencode.wiring_status()
            if not wiring.get("wired_to_couchhop"):
                self.events.emit("warn", "app", "OpenCode is not wired to CouchHop yet. Press Fix everything.")
            self.guard.wake()
        threading.Thread(target=self._startup_refresh, name="couchhop-startup", daemon=True).start()
        try:
            self._warp_auto_thread = threading.Thread(
                target=self._warp_auto_worker, name="couchhop-warp-auto", daemon=True
            )
            self._warp_auto_thread.start()
        except Exception:
            self._warp_auto_thread = None

    def _startup_refresh(self) -> None:
        if not self.proxy.running:
            return
        if self.action_lock.acquire(timeout=5.0):
            try:
                self.refresh_ip(force=True)
            except Exception as exc:
                self._emit_throttled("warn", "app", f"Startup IP check failed: {exc}")
            finally:
                self.action_lock.release()

    # ------------------------------------------------------------------ ECONNREFUSED auto-repair
    def on_connection_refused(self, message: str = "", *, source: str = "log") -> None:
        """OpenCode hit ECONNREFUSED; schedule a bounded automatic repair."""
        with self.state_lock:
            stats = self.state.data.setdefault("stats", {})
            stats["connection_refused"] = int(stats.get("connection_refused") or 0) + 1
            self.state.save()
        self._emit_throttled(
            "warn",
            "fix",
            "OpenCode reported ECONNREFUSED; CouchHop is repairing the proxy, egress, and wiring automatically.",
            20.0,
        )
        self._schedule_connection_repair(source)

    def _schedule_connection_repair(self, source: str = "log") -> None:
        if self.wait_for_shutdown(0):
            return
        with self._conn_repair_lock:
            self._conn_repair_pending = True
            if self._conn_repair_thread is not None and self._conn_repair_thread.is_alive():
                return
            self._conn_repair_thread = threading.Thread(
                target=self._connection_repair_worker,
                args=(source,),
                name="couchhop-connection-repair",
                daemon=True,
            )
            self._conn_repair_thread.start()

    def _connection_repair_worker(self, source: str = "log") -> None:
        while not self.wait_for_shutdown(0):
            with self._conn_repair_lock:
                if not self._conn_repair_pending:
                    self._conn_repair_thread = None
                    return
                self._conn_repair_pending = False
            if self.wait_for_shutdown(CONNECTION_REPAIR_SETTLE_SECONDS):
                return
            with self.state_lock:
                last = float((self.state.data.get("last_connection_repair") or {}).get("at") or 0.0)
            delay = CONNECTION_REPAIR_COOLDOWN - (time.time() - last)
            if delay > 0 and self.wait_for_shutdown(delay):
                return
            try:
                res = self.auto_fix_connection_refused(trigger=source)
            except Exception as exc:
                msg = f"Automatic connection repair failed: {type(exc).__name__}: {exc}"
                self._record_connection_repair(False, msg, source)
                self._emit_throttled("error", "fix", msg, 15.0)
                continue
            if not res.get("ok"):
                self._emit_throttled(
                    "warn", "fix", f"Automatic connection repair is still needed: {res.get('message')}", 15.0
                )

    def _record_connection_repair(self, ok: bool, message: str, trigger: str) -> None:
        with self.state_lock:
            st = self.state.data
            stats = st.setdefault("stats", {})
            stats["connection_repairs"] = int(stats.get("connection_repairs") or 0) + 1
            stats["connection_repairs_ok"] = int(stats.get("connection_repairs_ok") or 0) + (1 if ok else 0)
            st["last_connection_repair"] = {
                "at": time.time(),
                "ok": bool(ok),
                "message": str(message or "")[:400],
                "trigger": str(trigger or "")[:80],
            }
            self.state.save()

    def auto_fix_connection_refused(self, *, trigger: str = "ECONNREFUSED") -> dict[str, Any]:
        """Recover from OpenCode ECONNREFUSED: restart proxy/lane and rewire OpenCode."""
        with self.action_lock:
            actions: list[str] = []
            warnings: list[str] = []
            proxy_restarted = False
            if not self.proxy.running:
                try:
                    self.proxy.start()
                    proxy_restarted = True
                    actions.append("restarted the local proxy")
                except OSError as exc:
                    msg = f"Could not start the local proxy: {exc}"
                    self._record_connection_repair(False, msg, trigger)
                    self.events.emit("error", "fix", f"Auto-fix failed: {msg}")
                    return {"ok": False, "message": msg, "warnings": []}
            settings = self.settings.all()
            lane = settings["lane"]
            with self.state_lock:
                protected = bool(self.state.data.get("protection"))
            wiring = self.opencode.wiring_status()
            stale_wiring = bool(
                wiring.get("wired_to_couchhop")
                or wiring.get("stale_couchhop")
                or wiring.get("loopback_proxy")
            )
            if not protected:
                if stale_wiring:
                    res = self.opencode.unwire_direct()
                    if not res.get("ok"):
                        msg = str(res.get("message") or "Could not restore OpenCode to direct.")
                        self._record_connection_repair(False, msg, trigger)
                        self.events.emit("warn", "fix", f"Auto-fix could not restore OpenCode: {msg}")
                        return {"ok": False, "message": msg, "warnings": []}
                    actions.append("restored OpenCode to direct")
                    if not res.get("restarted"):
                        warnings.append(
                            str(res.get("restart_detail") or "OpenCode service did not restart; restart it manually if needed.")
                        )
                if actions:
                    msg = "Auto-fix: " + ", ".join(actions)
                    if warnings:
                        msg += " Notes: " + "; ".join(warnings)
                    self._record_connection_repair(True, msg, trigger)
                    self.events.emit("warn" if warnings else "ok", "fix", msg)
                    return {"ok": True, "message": msg, "warnings": warnings}
                msg = "Protection is off and OpenCode is not pointed at CouchHop; nothing to repair."
                if proxy_restarted:
                    msg = "Auto-fix: restarted the local proxy; protection is off."
                self._record_connection_repair(True, msg, trigger)
                return {"ok": True, "message": msg, "warnings": []}

            ok, detail = self.egress.ensure_lane_ready(lane)
            if not ok:
                msg = f"Egress lane is not ready: {detail}"
                self._record_connection_repair(False, msg, trigger)
                self.events.emit("error", "fix", f"Auto-fix failed: {msg}")
                return {"ok": False, "message": msg, "warnings": []}
            actions.append(f"{LANE_LABELS.get(lane, lane)} ready")
            # Rewiring is idempotent and restarts OpenCode's service, clearing
            # refused sockets and picking up the current proxy port again.
            res = self.opencode.wire_to_couchhop(self.proxy.port)
            if not res.get("ok"):
                msg = str(res.get("message") or "Could not wire OpenCode to CouchHop.")
                self._record_connection_repair(False, msg, trigger)
                self.events.emit("error", "fix", f"Auto-fix failed: {msg}")
                return {"ok": False, "message": msg, "warnings": []}
            actions.append("rewired OpenCode to CouchHop")
            if not res.get("restarted"):
                warnings.append(
                    str(res.get("restart_detail") or "OpenCode service did not restart; restart it manually if needed.")
                )
            info = self.refresh_ip(force=True)
            if info.get("ok"):
                actions.append("verified the egress IP")
            else:
                warnings.append(f"IP check failed: {info.get('error') or 'unknown error'}")
            with self.state_lock:
                st = self.state.data
                guard = st.setdefault("guard", {})
                guard["backoff_until"] = 0.0
                guard["consecutive_burned"] = 0
                guard["state"] = "watching"
                guard["next_action_at"] = 0.0
                self.state.save()
            self.wake_guard()
            msg = "Auto-fix: " + ", ".join(actions)
            if warnings:
                msg += " Notes: " + "; ".join(warnings)
            self._record_connection_repair(True, msg, trigger)
            self.events.emit("warn" if warnings else "ok", "fix", msg)
            return {"ok": True, "message": msg, "warnings": warnings, "ip": info.get("ip", "")}

    # ------------------------------------------------------------------ WARP auto-install
    def _warp_auto_allowed(self) -> bool:
        raw = os.environ.get("COUCHHOP_SKIP_WARP_INSTALL", "").strip().lower()
        if raw in ("1", "true", "yes", "on"):
            return False
        try:
            return str(self.settings.get("lane", "warp")) == "warp"
        except Exception:
            return False

    def _warp_auto_worker(self) -> None:
        try:
            if not self._warp_auto_allowed() or self.wait_for_shutdown(0):
                return
            if self.paths.warp_cli() is not None:
                return
            if not warp_install.auto_install_due(self.paths):
                return
            self.auto_install_warp()
        except Exception:
            pass

    def auto_install_warp(self) -> dict[str, Any]:
        """Install WARP once when the WARP lane is selected and warp-cli is missing."""
        if not self._warp_auto_allowed():
            return {"ok": True, "skipped": True, "message": "WARP auto-install is not enabled."}
        try:
            if self.paths.warp_cli() is not None:
                return {"ok": True, "skipped": True, "message": "Cloudflare WARP is already installed."}
        except Exception:
            pass
        if not warp_install.auto_install_due(self.paths):
            return {"ok": True, "skipped": True, "message": "WARP auto-install already failed recently."}
        res = self.install_warp(manual=False)
        if res.get("ok") and not res.get("skipped") and not self.wait_for_shutdown(0):
            self.egress.invalidate()
            if self.action_lock.acquire(timeout=5.0):
                try:
                    ok, detail = self.egress.prepare_warp()
                finally:
                    self.action_lock.release()
            else:
                ok, detail = False, "Could not prepare WARP because another action is running."
            if ok:
                self.events.emit("ok", "warp", f"WARP is ready: {detail}")
            else:
                self.events.emit("warn", "warp", f"WARP installed, but not ready yet: {detail}")
            res["ready"] = bool(ok)
            res["detail"] = detail
        return res

    def install_warp(self, *, manual: bool = False) -> dict[str, Any]:
        """Download, verify, and install Cloudflare WARP when it is missing."""
        if not self._warp_install_lock.acquire(blocking=manual):
            return {"ok": False, "skipped": True, "message": "A WARP installation is already running."}
        try:
            self._warp_install_busy = True
            self.events.emit("info", "warp", "Installing Cloudflare WARP…")
            ok, detail = warp_install.install_warp(self.paths)
            warp_install.note_attempt(self.paths, ok, detail, manual=manual)
            if ok:
                self.events.emit("ok", "warp", detail)
            else:
                self.events.emit("warn", "warp", f"Cloudflare WARP install failed: {detail}")
            return {"ok": bool(ok), "message": detail}
        finally:
            self._warp_install_busy = False
            self._warp_install_lock.release()

    def warp_install_status(self) -> dict[str, Any]:
        state = warp_install.load_state(self.paths)
        try:
            installed = self.paths.warp_cli() is not None
        except Exception:
            installed = False
        try:
            attempted = float(state.get("attempted_at") or 0.0)
        except (TypeError, ValueError):
            attempted = 0.0
        return {
            "installed": installed,
            "busy": bool(self._warp_install_busy),
            "attempted_at": attempted,
            "ok": state.get("ok"),
            "manual": bool(state.get("manual", False)),
            "message": str(state.get("message") or ""),
        }

    def stop(self) -> None:
        if self._stop_done:
            return
        self._stop_done = True
        self.guard.stop()
        self.watcher.stop()
        try:
            if self.settings.get("restore_direct_on_exit", True):
                wiring = self.opencode.wiring_status()
                if wiring.get("wired_to_couchhop"):
                    if self.action_lock.acquire(timeout=6.0):
                        try:
                            res = self.opencode.unwire_direct()
                            if res.get("ok"):
                                self.events.emit("ok", "opencode", "Restored OpenCode to its normal connection on exit.")
                            else:
                                self.events.emit("warn", "opencode", res.get("message") or "Could not restore OpenCode on exit.")
                        finally:
                            self.action_lock.release()
        except Exception as exc:
            self.events.emit("warn", "opencode", f"Could not restore OpenCode on exit: {exc}")
        self.proxy.stop()
        with self.state_lock:
            self.state.save()
        self.events.emit("info", "app", "CouchHop stopped.")
        self.notifications.close()
        self._shutdown_event.set()

    def request_shutdown(self) -> None:
        self._shutdown_event.set()

    def wait_for_shutdown(self, timeout: float | None = None) -> bool:
        return self._shutdown_event.wait(timeout)

    # ------------------------------------------------------------------ desktop / startup / notifications
    def set_notifier(self, fn: Any) -> None:
        self.notifications.set_notifier(fn if callable(fn) else None)

    def set_popup(self, popup: Any) -> None:
        self._popup = popup if popup is not None else None

    def desktop_popups_enabled(self) -> bool:
        try:
            return bool(self.settings.get("notifications_enabled", True))
        except Exception:
            return True

    def notify_desktop(self, message: str, tone: str = "info") -> dict[str, Any]:
        """Show a one-off desktop popup for a client action result."""
        text = str(message or "").strip()
        if not text:
            return {"ok": False, "message": "Message is required."}
        if not self.desktop_popups_enabled():
            return {"ok": False, "message": "Desktop popups are disabled."}
        clean = str(tone or "info").strip().lower()
        if clean not in ("info", "ok", "warn", "error"):
            clean = "info"
        popup = self._popup
        if popup is None:
            return {"ok": False, "message": "Desktop popups are not running."}
        titles = {"ok": "Done", "warn": "Heads up", "error": "Something went wrong", "info": "CouchHop"}
        try:
            shown = bool(popup.notify(titles[clean], text, clean))
        except Exception:
            shown = False
        if not shown:
            return {"ok": False, "message": "Desktop popup could not be queued."}
        return {"ok": True, "message": "Popup queued."}

    def _popup_begin(self, lane: str) -> None:
        popup = self._popup
        if popup is None or not self.desktop_popups_enabled():
            return
        try:
            popup.hop_begin(lane)
        except Exception:
            pass

    def _popup_progress(self, fraction: float) -> None:
        popup = self._popup
        if popup is None or not self.desktop_popups_enabled():
            return
        try:
            popup.hop_progress(fraction)
        except Exception:
            pass

    def _popup_finish(self, ok: bool, lane: str, ip: str = "", detail: str = "") -> None:
        popup = self._popup
        if popup is None or not self.desktop_popups_enabled():
            return
        try:
            popup.hop_finish(ok, lane=lane, ip=ip, detail=detail)
        except Exception:
            pass

    def set_desktop(self, controller: Any, mode: str | None = None) -> None:
        self._desktop_controller = controller
        if controller is None:
            self._desktop_mode = str(mode or "headless")
        else:
            self._desktop_mode = str(mode or getattr(controller, "mode", None) or "headless")

    def desktop_status(self) -> dict[str, Any]:
        controller = self._desktop_controller
        if controller is not None:
            try:
                status = controller.status()
                if isinstance(status, dict):
                    return status
            except Exception:
                pass
        return {
            "mode": self._desktop_mode,
            "tray": False,
            "window": False,
            "background": False,
            "quitting": False,
        }

    def startup_status(self) -> dict[str, bool]:
        try:
            enabled = bool(self.settings.get("start_on_login", False))
            return startup.status(enabled, self.startup_registry)
        except Exception:
            return {"supported": False, "registered": False, "enabled": False}

    def mark_notifications_read(self, mark_all: bool = False, ids: Any = None) -> dict[str, Any]:
        count = self.notifications.mark_read(mark_all=mark_all, ids=ids)
        return {
            "ok": True,
            "count": count,
            "message": "",
            "notifications": self.notifications.snapshot(),
        }

    def clear_notifications(self) -> dict[str, Any]:
        count = self.notifications.clear()
        return {
            "ok": True,
            "count": count,
            "message": "",
            "notifications": self.notifications.snapshot(),
        }

    # ------------------------------------------------------------------ probe IDs / ignored sessions
    def note_probe_session(self, sid: str) -> None:
        if not sid:
            return
        now = time.time()
        with self._probe_lock:
            self._probe_ids[sid] = now
            for key in [k for k, v in self._probe_ids.items() if now - v > 3600]:
                self._probe_ids.pop(key, None)

    def _is_probe_id(self, sid: str) -> bool:
        with self._probe_lock:
            return sid in self._probe_ids

    # ------------------------------------------------------------------ transient handoff sessions
    def note_transient_session(self, sid: str) -> None:
        """Ignore a chat that is still being created/verified by a handoff."""
        if not sid:
            return
        now = time.time()
        with self.state_lock:
            transient = self.state.data.setdefault("transient_sessions", {})
            transient[sid] = now
            for key in [k for k, v in transient.items() if now - float(v or 0) > 3600]:
                transient.pop(key, None)
            self.state.save()

    def forget_transient_session(self, sid: str) -> None:
        if not sid:
            return
        with self.state_lock:
            transient = self.state.data.setdefault("transient_sessions", {})
            if sid in transient:
                transient.pop(sid, None)
                self.state.save()

    def _is_transient_session(self, sid: str) -> bool:
        if not sid:
            return False
        now = time.time()
        with self.state_lock:
            transient = self.state.data.get("transient_sessions") or {}
            stamp = transient.get(sid)
            if stamp is None:
                return False
            try:
                if now - float(stamp or 0) > 3600:
                    transient.pop(sid, None)
                    self.state.save()
                    return False
            except (TypeError, ValueError):
                transient.pop(sid, None)
                return False
            return True

    def is_ignored_session(self, sid: str, info: dict[str, Any] | None = None) -> bool:
        if not sid:
            return True
        if self._is_probe_id(sid):
            return True
        if self._is_transient_session(sid):
            return True
        if info is None:
            info = self.opencode.session_info(sid)
        if not info:
            return True
        if info.get("time_archived"):
            return True
        title = str(info.get("title") or "").strip().lower()
        directory = str(info.get("directory") or "").replace("\\", "/").lower()
        if "couchhop probe" in title:
            return True
        if "openhop" in title and "ip test" in title:
            return True
        if title in ("ip test", "ip probe"):
            return True
        if "couchhop" in directory and "probe" in directory:
            return True
        if "openhop" in directory and "ip-test" in directory:
            return True
        return False

    # ------------------------------------------------------------------ burn list
    def burned_entry(self, ip: str) -> dict[str, Any] | None:
        if not ip:
            return None
        now = time.time()
        with self.state_lock:
            entry = (self.state.data.get("burned") or {}).get(ip)
            if not entry:
                return None
            try:
                until = float(entry.get("until") or 0)
            except (TypeError, ValueError):
                until = 0.0
            if until <= now:
                return None
            out = copy.deepcopy(entry)
            out["until"] = until
            return out

    def is_burned(self, ip: str) -> bool:
        return self.burned_entry(ip) is not None

    def burn_ip(self, ip: str, until: float, reason: str, session: str = "") -> None:
        if not ip:
            return
        now = time.time()
        until = float(until or 0.0)
        if until <= now:
            until = next_utc_midnight(now)
        with self.state_lock:
            burned = self.state.data.setdefault("burned", {})
            existing = burned.get(ip)
            if existing and float(existing.get("until") or 0) >= until:
                return
            burned[ip] = {"at": now, "until": until, "reason": reason, "session": session}
            lp = self.state.data.get("last_probe") or {}
            if lp and str(lp.get("ip") or "") == ip:
                self.state.data["last_probe"] = {}
            self.state.save()

    # ------------------------------------------------------------------ IP refresh
    def refresh_ip(self, force: bool = False) -> dict[str, Any]:
        settings = self.settings.all()
        lane = settings["lane"]
        with self.state_lock:
            st = self.state.data
            current_ip = str(st.get("current_ip") or "")
            current_at = float(st.get("current_ip_at") or 0.0)
            current_lane = str(st.get("current_lane") or "")
            current_info = dict(st.get("current_ip_info") or {})
        if (
            not force
            and current_ip
            and current_at
            and current_lane == lane
            and time.time() - current_at < float(settings.get("ip_refresh_seconds", 90))
        ):
            return {"ok": True, "ip": current_ip, **current_info, "cached": True}

        if not self.proxy.running:
            return {"ok": False, "ip": "", "error": "Local proxy is not running"}
        proxy_url = proxy_url_for_port(self.proxy.port)
        info = self.egress.check_ip(proxy_url, timeout=12.0)
        now = time.time()
        if info.get("ok"):
            new_ip = str(info.get("ip") or "")
            with self.state_lock:
                st = self.state.data
                old_ip = str(st.get("current_ip") or "")
                st["current_ip"] = new_ip
                st["current_ip_at"] = now
                st["current_lane"] = lane
                st["current_ip_info"] = {
                    "warp": info.get("warp", ""),
                    "loc": info.get("loc", ""),
                    "colo": info.get("colo", ""),
                    "source": info.get("source", ""),
                }
                self.state.save()
            if old_ip != new_ip:
                extra = []
                if info.get("warp"):
                    extra.append(f"WARP {info['warp']}")
                if info.get("colo"):
                    extra.append(str(info["colo"]))
                if info.get("loc"):
                    extra.append(str(info["loc"]))
                suffix = f" ({' · '.join(extra)})" if extra else ""
                self.events.emit("ok", "egress", f"Egress IP: {new_ip}{suffix}")
            if lane == "warp" and info.get("warp") != "on":
                if self._last_leak_ip != new_ip:
                    self._last_leak_ip = new_ip
                    self.events.emit(
                        "warn",
                        "egress",
                        "WARP says connected, but traffic is leaving outside WARP (warp=off). Press Fix everything or Repair WARP.",
                    )
            return {"ok": True, **info, "cached": False}
        with self.state_lock:
            self.state.data["last_error"] = str(info.get("error") or "IP check failed")
            self.state.save()
        self._emit_throttled("warn", "egress", f"Could not check egress IP: {info.get('error') or 'unknown error'}", 20.0)
        return {"ok": False, **info}

    # ------------------------------------------------------------------ hop
    def hop_now(self, reason: str = "manual", manual: bool = True) -> dict[str, Any]:
        if not self.proxy.running:
            return {"ok": False, "message": "Local proxy is not running."}
        settings = self.settings.all()
        lane = settings["lane"]
        if lane not in ("warp", "tor"):
            msg = "This egress lane has no rotation hook. Switch to WARP or Tor to hop."
            return {"ok": False, "message": msg}
        with self.state_lock:
            old_ip = str(self.state.data.get("current_ip") or "")
        attempts = 2 if manual else 1
        last_hop: dict[str, Any] | None = None
        self._popup_begin(lane)
        for attempt in range(attempts):
            self._popup_progress(0.12 + attempt * 0.42)
            self.events.emit("info", "egress", f"Hopping egress via {LANE_LABELS.get(lane, lane)}" + (" (retry)…" if attempt else "…"))
            ok, detail = self.egress.rotate(lane)
            if not ok:
                with self.state_lock:
                    self.state.data.setdefault("stats", {})["hops_failed"] = int(self.state.data["stats"].get("hops_failed") or 0) + 1
                    self.state.data["last_error"] = detail
                    self.state.save()
                self.events.emit("error", "egress", f"Hop failed: {detail}")
                self._popup_finish(False, lane, detail=detail)
                return {"ok": False, "message": detail}
            self._popup_progress(0.55 + attempt * 0.3)
            info = self.refresh_ip(force=True)
            if not info.get("ok"):
                detail2 = f"Egress rotated, but the new IP could not be verified: {info.get('error') or 'unknown error'}"
                with self.state_lock:
                    self.state.data.setdefault("stats", {})["hops_failed"] = int(self.state.data["stats"].get("hops_failed") or 0) + 1
                    self.state.data["last_error"] = detail2
                    self.state.save()
                self.events.emit("warn", "egress", detail2)
                self._popup_finish(False, lane, detail=detail2)
                return {"ok": False, "message": detail2}
            new_ip = str(info.get("ip") or "")
            same = bool(old_ip and new_ip == old_ip)
            burned = self.is_burned(new_ip)
            good = not same and not burned
            now = time.time()
            hop = {
                "at": now,
                "lane": lane,
                "from_ip": old_ip,
                "to_ip": new_ip,
                "ok": good,
                "same_ip": same,
                "burned": burned,
                "note": detail,
                "manual": manual,
                "reason": reason,
            }
            with self.state_lock:
                st = self.state.data
                hops = list(st.get("hops") or [])
                hops.append(hop)
                st["hops"] = hops[-50:]
                st["hop_count"] = int(st.get("hop_count") or 0) + 1
                st["last_hop_at"] = now
                stats = st.setdefault("stats", {})
                stats["hops_ok" if good else "hops_failed"] = int(stats.get("hops_ok" if good else "hops_failed") or 0) + 1
                guard = st.setdefault("guard", {})
                if good:
                    # Keep consecutive_burned intact: the fresh IP still has to
                    # pass a quota probe or resume before the streak is cleared.
                    guard["backoff_until"] = 0.0
                    st["last_probe"] = {}
                else:
                    guard["consecutive_burned"] = int(guard.get("consecutive_burned") or 0) + 1
                self.state.save()
            last_hop = hop
            if good:
                extra = []
                if info.get("warp"):
                    extra.append(f"WARP {info['warp']}")
                if info.get("colo"):
                    extra.append(str(info["colo"]))
                if info.get("loc"):
                    extra.append(str(info["loc"]))
                suffix = f" ({' · '.join(extra)})" if extra else ""
                self.events.emit("ok", "egress", f"Egress hopped: {old_ip or '—'} → {new_ip}{suffix}")
                self._popup_finish(True, lane, ip=new_ip)
                self.wake_guard()
                return {"ok": True, "message": f"New egress IP: {new_ip}", "from_ip": old_ip, "to_ip": new_ip, "hop": hop}
            if same:
                self.events.emit("warn", "egress", f"Hop returned the same IP ({new_ip}).")
            else:
                self.events.emit("warn", "egress", f"New egress IP {new_ip} is already on the rate-limit burn list.")
            if attempt + 1 < attempts:
                time.sleep(1.0)
        msg = "Hop produced a spent or unchanged IP. Try again, or switch lanes."
        self._popup_finish(False, lane, detail=msg)
        return {"ok": False, "message": msg, "from_ip": old_ip, "to_ip": (last_hop or {}).get("to_ip", ""), "hop": last_hop}

    # ------------------------------------------------------------------ quota probe
    def run_probe(self, model: str = "", reason: str = "manual") -> dict[str, Any]:
        if not self.proxy.running:
            return {"ok": False, "verdict": "unknown", "note": "Local proxy is not running."}
        settings = self.settings.all()
        if not self.state.data.get("current_ip"):
            self.refresh_ip(force=True)
        with self.state_lock:
            current_ip = str(self.state.data.get("current_ip") or "")
        if not model:
            model = str(settings.get("probe_model") or "").strip()
        if not model:
            model = self.opencode.detect_model_from_log()
        if not model:
            blocked = self.get_blocked_sessions(due_only=False)
            if blocked:
                model = str(blocked[0].get("model") or "") or self.opencode.model_for_session(blocked[0]["id"])
        if not model:
            return {"ok": False, "verdict": "unknown", "note": "No model available for a quota probe. Set one in Settings."}
        self.events.emit("info", "probe", f"Testing free-tier quota with a fresh probe chat ({model})…")
        result = self.opencode.probe_quota(
            model,
            self.proxy.port,
            timeout=float(settings.get("probe_timeout", 45)),
            cleanup=bool(settings.get("probe_cleanup", True)),
        )
        verdict = str(result.get("verdict") or "unknown")
        now = time.time()
        back_at = float(result.get("back_at") or 0.0)
        with self.state_lock:
            st = self.state.data
            stats = st.setdefault("stats", {})
            stats["probes"] = int(stats.get("probes") or 0) + 1
            if verdict == "spent":
                if not back_at:
                    back_at = next_utc_midnight(now)
                if current_ip:
                    self.burn_ip(current_ip, back_at, "fresh probe hit the free limit")
                self.events.emit("warn", "probe", f"Fresh probe hit the free limit (back around {format_clock(back_at)}).")
            elif verdict == "works":
                st.setdefault("guard", {})["consecutive_burned"] = 0
                self.events.emit("ok", "probe", "Fresh probe answered — this egress has free quota.")
            else:
                self.events.emit("warn", "probe", f"Quota probe inconclusive: {result.get('note') or 'no answer'}")
            st["last_probe"] = {
                "ip": current_ip,
                "verdict": verdict,
                "at": now,
                "model": model,
                "session_id": result.get("session_id", ""),
                "note": result.get("note", ""),
                "back_at": back_at,
            }
            self.state.save()
        if verdict == "spent" and reason == "manual" and self.state.data.get("protection"):
            self.wake_guard()
        return {
            "ok": verdict == "works",
            "verdict": verdict,
            "ip": current_ip,
            "model": model,
            "back_at": back_at,
            "note": result.get("note", ""),
            "elapsed": result.get("elapsed", 0),
            "session_id": result.get("session_id", ""),
        }

    # ------------------------------------------------------------------ sessions
    def get_blocked_sessions(self, due_only: bool = False) -> list[dict[str, Any]]:
        now = time.time()
        with self.state_lock:
            sessions = self.state.data.get("sessions") or {}
            out = []
            for rec in sessions.values():
                if rec.get("status") != "blocked":
                    continue
                if due_only and float(rec.get("next_attempt_at") or 0.0) > now:
                    continue
                out.append(copy.deepcopy(rec))
        # Original chats come before legacy fork children so one continuation
        # covers the whole old fork family.
        out.sort(
            key=lambda r: (
                1 if (r.get("is_fork") or r.get("fork_of")) else 0,
                float(r.get("next_attempt_at") or 0.0),
                float(r.get("last_seen") or 0.0),
            )
        )
        return out

    def on_free_limit(
        self,
        sid: str,
        retry_after_ms: int | None = None,
        *,
        source: str = "db",
        live: bool = True,
        model: str = "",
        created_ms: int = 0,
    ) -> None:
        if not sid:
            return
        if self._is_probe_id(sid):
            return
        info = self.opencode.session_info(sid)
        if not info:
            return
        if self.is_ignored_session(sid, info):
            return
        now = time.time()
        try:
            created_ms_int = int(created_ms or 0)
        except (TypeError, ValueError):
            created_ms_int = 0

        # Errors from a session already handed off to a fork are historical
        # noise (and old chats must never be re-queued). A DB error recorded
        # at or before a successful resume is stale for the same reason.
        with self.state_lock:
            existing_rec = (self.state.data.get("sessions") or {}).get(sid)
            if existing_rec:
                existing_copy = copy.deepcopy(existing_rec)
            else:
                existing_copy = None
        if existing_copy:
            status = existing_copy.get("status")
            if status in ("resolved", "handed_off") and created_ms_int > 0:
                resolved_at = float(existing_copy.get("resolved_at") or 0.0)
                if resolved_at and created_ms_int <= resolved_at * 1000.0:
                    return
        try:
            retry = int(retry_after_ms or 0)
        except (TypeError, ValueError):
            retry = 0
        base_ms = created_ms_int if created_ms_int > 0 else now_ms()
        back_at = (base_ms + retry) / 1000.0 if retry > 0 else next_utc_midnight(now)
        title = str(info.get("title") or "").strip() or sid
        model_str = model or str(info.get("model") or "") or self.opencode.model_for_session(sid)
        fork_parent = str(info.get("fork_session_id") or "").strip()
        is_fork = bool(fork_parent)
        new_session = False
        duplicate = False
        reopened = False
        with self.state_lock:
            st = self.state.data
            sessions = st.setdefault("sessions", {})
            rec = sessions.get(sid)
            # Legacy fork children of a chat that already continues in a fresh
            # top-level chat must never queue a second, duplicate continuation.
            lineage_parent = str(fork_parent or (rec or {}).get("fork_of") or "").strip()
            if lineage_parent:
                root = sessions.get(lineage_parent)
                if root and root.get("status") == "handed_off":
                    if rec is not None:
                        rec["status"] = "handed_off"
                        rec["handoff_to"] = str(root.get("handoff_to") or "")
                        rec["handoff_title"] = str(root.get("handoff_title") or "")
                        rec["note"] = "Superseded by the continuation of the original chat"
                        rec["resolved_at"] = rec.get("resolved_at") or now
                        rec["next_attempt_at"] = 0.0
                        if rec.get("is_fork") or fork_parent:
                            rec["is_fork"] = True
                            rec["fork_of"] = lineage_parent
                        self.state.save()
                    return
            if rec is None:
                new_session = True
                rec = {
                    "id": sid,
                    "title": title,
                    "directory": info.get("directory") or "",
                    "model": model_str,
                    "first_seen": now,
                    "last_seen": now,
                    "attempts": 0,
                    "handoff_attempts": 0,
                    "fork_attempts": 2 if is_fork else 0,
                    "is_fork": is_fork,
                    "fork_of": fork_parent,
                    "status": "blocked",
                    "stale": False,
                    "stale_at": 0.0,
                    "last_failure": "free-limit",
                    "note": "Free usage limit reached",
                    "retry_after_ms": retry,
                    "back_at": back_at,
                    "next_attempt_at": now,
                    "resolved_at": 0.0,
                    "handoff_to": "",
                    "handoff_title": "",
                    "handoff_context": {},
                    "resume_free_limits": 0,
                }
                sessions[sid] = rec
            else:
                prev_retry = int(rec.get("retry_after_ms") or 0)
                recent_duplicate = (
                    now - float(rec.get("last_seen") or 0.0) < 1.5
                    and rec.get("status") == "blocked"
                )
                # The watcher polls the DB (with retryAfterMs) and then the log
                # (without it) in the same cycle. Do not let a retry-less log
                # line overwrite the precise back_at from the DB row.
                if recent_duplicate and (retry == prev_retry or retry == 0 or prev_retry > 0):
                    duplicate = True
                else:
                    rec["title"] = title
                    rec["directory"] = info.get("directory") or rec.get("directory") or ""
                    if model_str:
                        rec["model"] = model_str
                    if fork_parent or rec.get("is_fork"):
                        # Legacy fork lineage is kept as a marker only; v2.2+
                        # never creates another fork generation.
                        rec["is_fork"] = True
                        rec["fork_of"] = fork_parent or rec.get("fork_of") or ""
                        rec["fork_attempts"] = max(int(rec.get("fork_attempts") or 0), 2)
                    rec["last_seen"] = now
                    rec["retry_after_ms"] = retry
                    rec["back_at"] = back_at
                    rec["last_failure"] = "free-limit"
                    rec["note"] = "Free usage limit reached"
                    if rec.get("status") in ("resolved", "handed_off"):
                        # A genuinely newer error (or a log-source error) means
                        # the chat was used again after finishing/handing off.
                        reopened = True
                        rec["status"] = "blocked"
                        rec["attempts"] = 0
                        rec["handoff_attempts"] = 0
                        rec["fork_attempts"] = 2 if rec.get("is_fork") else 0
                        rec["stale"] = False
                        rec["stale_at"] = 0.0
                        rec["resolved_at"] = 0.0
                        rec["handoff_to"] = ""
                        rec["handoff_title"] = ""
                        rec["handoff_context"] = {}
                        rec["resume_free_limits"] = 0
                        rec["next_attempt_at"] = now
                    elif rec.get("status") != "resuming":
                        rec["status"] = "blocked"
                        if not rec.get("next_attempt_at") or float(rec.get("next_attempt_at") or 0.0) < now:
                            rec["next_attempt_at"] = now
            # A new or reopened block invalidates a cached probe on this egress.
            if not duplicate and (new_session or reopened):
                lp = st.get("last_probe") or {}
                if lp and str(lp.get("ip") or "") == str(st.get("current_ip") or ""):
                    st["last_probe"] = {}
            # Never burn the current IP just because an old chat reports a
            # free limit: a live error may be stale or session-specific. The
            # guard decides via a fresh probe/continuation, or the outcome burns it.
            self.state.save()
        if duplicate:
            return
        if live:
            self.events.emit("warn", "opencode", f"Free limit hit in “{title}” (back around {format_clock(back_at)}).")
            if self.state.data.get("protection"):
                self.wake_guard()
        elif new_session:
            self.events.emit("info", "opencode", f"Found blocked session “{title}” from recent OpenCode history.")

    def _ensure_session_record_locked(self, sid: str) -> dict[str, Any] | None:
        """Return the state record for sid, creating one from OpenCode's DB if needed."""
        sessions = self.state.data.setdefault("sessions", {})
        rec = sessions.get(sid)
        if rec is not None:
            return rec
        info = self.opencode.session_info(sid)
        if not info:
            return None
        fork_parent = str(info.get("fork_session_id") or "").strip()
        now = time.time()
        rec = {
            "id": sid,
            "title": info.get("title") or sid,
            "directory": info.get("directory") or "",
            "model": info.get("model") or "",
            "first_seen": now,
            "last_seen": now,
            "attempts": 0,
            "handoff_attempts": 0,
            "fork_attempts": 2 if fork_parent else 0,
            "is_fork": bool(fork_parent),
            "fork_of": fork_parent,
            "status": "blocked",
            "stale": False,
            "stale_at": 0.0,
            "last_failure": "",
            "note": "",
            "retry_after_ms": 0,
            "back_at": 0.0,
            "resolved_at": 0.0,
            "handoff_to": "",
            "handoff_title": "",
            "handoff_context": {},
            "next_attempt_at": 0.0,
            "resume_free_limits": 0,
        }
        sessions[sid] = rec
        return rec

    def _model_for_record(self, rec: dict[str, Any], sid: str, settings: dict[str, Any]) -> str:
        return (
            str(rec.get("model") or "")
            or self.opencode.model_for_session(sid)
            or str(settings.get("probe_model") or "")
            or self.opencode.detect_model_from_log()
        )

    def mark_session_stale(self, sid: str, note: str = "Old chat still reports a free limit on a working egress") -> None:
        with self.state_lock:
            rec = (self.state.data.get("sessions") or {}).get(sid)
            if rec is None:
                return
            rec["stale"] = True
            rec["stale_at"] = time.time()
            rec["status"] = "blocked"
            if note:
                rec["note"] = note
            self.state.save()

    def _supersede_forks_locked(self, root_sid: str, target_sid: str, target_title: str = "") -> int:
        """Mark legacy v2.1 fork children as handed off to root's fresh continuation."""
        sessions = self.state.data.get("sessions") or {}
        now = time.time()
        count = 0
        for child_sid, crec in sessions.items():
            if child_sid == root_sid or not isinstance(crec, dict):
                continue
            if str(crec.get("fork_of") or "") != root_sid:
                continue
            if crec.get("status") not in ("blocked", "resuming"):
                continue
            crec["status"] = "handed_off"
            crec["handoff_to"] = target_sid
            crec["handoff_title"] = target_title
            crec["resolved_at"] = now
            crec["last_failure"] = ""
            crec["stale"] = False
            crec["stale_at"] = 0.0
            crec["note"] = "Superseded by the continuation of the original chat"
            crec["next_attempt_at"] = 0.0
            count += 1
        return count

    def supersede_legacy_forks(self) -> int:
        with self.state_lock:
            sessions = self.state.data.get("sessions") or {}
            total = 0
            for root_sid, root in list(sessions.items()):
                if not isinstance(root, dict) or root.get("status") != "handed_off":
                    continue
                target = str(root.get("handoff_to") or "")
                if not target:
                    continue
                total += self._supersede_forks_locked(root_sid, target, str(root.get("handoff_title") or ""))
            if total:
                self.state.save()
            return total

    def resume_session(self, sid: str, fork: bool = False, manual: bool = False) -> dict[str, Any]:
        if fork:
            # Backward compatibility: v2.1 "fork" is replaced by a fresh continuation.
            return self.continue_session(sid, manual=manual)
        if not self.proxy.running:
            return {"ok": False, "reason": "error", "note": "Local proxy is not running.", "session_id": sid, "forked": False}
        settings = self.settings.all()
        with self.state_lock:
            rec = self._ensure_session_record_locked(sid)
            if rec is None:
                return {"ok": False, "reason": "error", "note": "Session was not found in OpenCode's database.", "session_id": sid, "forked": False}
            rec = copy.deepcopy(rec)
        title = str(rec.get("title") or sid)
        model = self._model_for_record(rec, sid, settings)
        self.events.emit("info", "resume", f"Trying old chat “{title}”…")
        result = self.opencode.resume_session(sid, model, self.proxy.port, fork=False, timeout=float(settings.get("resume_timeout", 60)))
        now = time.time()
        resume_back_at = 0.0
        resume_retry_ms = 0
        with self.state_lock:
            st = self.state.data
            sessions = st.setdefault("sessions", {})
            cur = sessions.setdefault(sid, rec)
            cur["attempts"] = int(cur.get("attempts") or 0) + 1
            cur["last_attempt_at"] = now
            cur.setdefault("handoff_attempts", 0)
            if model:
                cur["model"] = model
            stats = st.setdefault("stats", {})
            guard = st.setdefault("guard", {})
            if result.get("ok"):
                guard["consecutive_burned"] = 0
                cur["status"] = "resolved"
                cur["resolved_at"] = now
                cur["last_failure"] = ""
                cur["stale"] = False
                cur["resume_free_limits"] = 0
                cur["note"] = result.get("note") or "continue delivered"
                cur["next_attempt_at"] = 0.0
                stats["resumes"] = int(stats.get("resumes") or 0) + 1
            else:
                reason = str(result.get("reason") or "error")
                cur["last_failure"] = reason
                cur["note"] = str(result.get("note") or "resume failed")
                cur["status"] = "blocked"
                if reason == "free-limit":
                    try:
                        resume_retry_ms = int(result.get("retry_after_ms") or 0)
                    except (TypeError, ValueError):
                        resume_retry_ms = 0
                    resume_back_at = float(result.get("back_at") or 0.0) or next_utc_midnight(now)
                    cur["retry_after_ms"] = resume_retry_ms
                    cur["back_at"] = resume_back_at
                    cur["resume_free_limits"] = int(cur.get("resume_free_limits") or 0) + 1
                    cur["next_attempt_at"] = now + 5.0
                else:
                    cur["next_attempt_at"] = now + 30.0
            self.state.save()
        if result.get("reason") == "free-limit":
            result["back_at"] = float(result.get("back_at") or resume_back_at)
            result["retry_after_ms"] = int(result.get("retry_after_ms") or resume_retry_ms)
        if result.get("ok"):
            self.events.emit("ok", "resume", f"Resumed “{title}”.")
            self.wake_guard()
        elif result.get("reason") == "free-limit":
            self.events.emit("warn", "resume", f"Old chat “{title}” still hit the free limit.")
            if self.state.data.get("protection"):
                self.wake_guard()
        else:
            self.events.emit("warn", "resume", f"Resume of “{title}” failed: {result.get('note') or 'unknown error'}")
        result["forked"] = False
        result["title"] = title
        return result

    def continue_session(self, sid: str, manual: bool = False) -> dict[str, Any]:
        """Hand a blocked/stale chat off to a brand-new top-level continuation chat."""
        if not self.proxy.running:
            return {
                "ok": False,
                "reason": "error",
                "note": "Local proxy is not running.",
                "session_id": sid,
                "handoff": True,
                "forked": False,
                "title": "",
            }
        settings = self.settings.all()
        with self.state_lock:
            rec = self._ensure_session_record_locked(sid)
            if rec is None:
                return {
                    "ok": False,
                    "reason": "error",
                    "note": "Session was not found in OpenCode's database.",
                    "session_id": sid,
                    "handoff": True,
                    "forked": False,
                    "title": "",
                }
            rec = copy.deepcopy(rec)
        title = str(rec.get("title") or sid)
        model = self._model_for_record(rec, sid, settings)
        self.events.emit("info", "handoff", f"Creating a fresh continuation chat for “{title}”…")
        result = self.opencode.handoff_session(
            sid, model, self.proxy.port, timeout=float(settings.get("resume_timeout", 60))
        )
        now = time.time()
        with self.state_lock:
            st = self.state.data
            sessions = st.setdefault("sessions", {})
            cur = sessions.setdefault(sid, rec)
            cur["attempts"] = int(cur.get("attempts") or 0) + 1
            cur["handoff_attempts"] = int(cur.get("handoff_attempts") or 0) + 1
            cur["last_attempt_at"] = now
            cur["last_handoff_at"] = now
            if model:
                cur["model"] = model
            stats = st.setdefault("stats", {})
            stats["handoff_attempts"] = int(stats.get("handoff_attempts") or 0) + 1
            guard = st.setdefault("guard", {})
            if result.get("ok"):
                new_sid = str(result.get("session_id") or "")
                ctx = copy.deepcopy(result.get("context") or {})
                new_title = str(result.get("title") or "")
                cur["status"] = "handed_off"
                cur["handoff_to"] = new_sid
                cur["handoff_title"] = new_title
                cur["handoff_context"] = ctx
                cur["resolved_at"] = now
                cur["last_failure"] = ""
                cur["stale"] = False
                cur["stale_at"] = 0.0
                cur["resume_free_limits"] = 0
                cur["note"] = "Continued in a fresh chat"
                cur["next_attempt_at"] = 0.0
                superseded = self._supersede_forks_locked(sid, new_sid, new_title)
                handoffs = list(st.get("handoffs") or [])
                handoffs.append(
                    {
                        "old": sid,
                        "new": new_sid,
                        "at": now,
                        "kind": "continuation",
                        "old_title": title,
                        "title": new_title,
                        "manual": bool(manual),
                        "elapsed": float(result.get("elapsed") or 0.0),
                        "legacy_forks_superseded": superseded,
                        "context": ctx,
                    }
                )
                st["handoffs"] = handoffs[-50:]
                stats["continuations"] = int(stats.get("continuations") or 0) + 1
                guard["consecutive_burned"] = 0
            else:
                reason = str(result.get("reason") or "error")
                cur["last_failure"] = reason
                cur["note"] = str(result.get("note") or "fresh continuation failed")
                cur["status"] = "blocked"
                stats["handoffs_failed"] = int(stats.get("handoffs_failed") or 0) + 1
                if reason == "free-limit":
                    cur["stale"] = True
                    cur["stale_at"] = now
                    cur["next_attempt_at"] = now + 5.0
                    back_at = float(result.get("back_at") or 0.0) or next_utc_midnight(now)
                    cur_ip = str(st.get("current_ip") or "")
                    guard["consecutive_burned"] = int(guard.get("consecutive_burned") or 0) + 1
                    if cur_ip:
                        # burn_ip takes the same RLock and saves state.
                        self.burn_ip(cur_ip, back_at, "fresh continuation hit the free limit", sid)
                else:
                    cur["next_attempt_at"] = now + 30.0
            self.state.save()
        old_title = title
        new_title = str(result.get("title") or "")
        if result.get("ok"):
            self.events.emit(
                "ok",
                "handoff",
                f"Continued “{old_title}” in fresh chat “{new_title}” ({result.get('session_id')}).",
            )
            self.wake_guard()
        elif result.get("reason") == "free-limit":
            self.events.emit("warn", "handoff", f"Fresh chat for “{old_title}” also hit the free limit.")
            if self.state.data.get("protection"):
                self.wake_guard()
        else:
            self.events.emit(
                "warn",
                "handoff",
                f"Fresh continuation of “{old_title}” failed: {result.get('note') or 'unknown error'}",
            )
        result["handoff"] = True
        result["forked"] = False
        result["old_title"] = old_title
        result.setdefault("title", new_title)
        return result

    def dismiss_session(self, sid: str) -> dict[str, Any]:
        with self.state_lock:
            rec = (self.state.data.get("sessions") or {}).pop(sid, None)
            self.state.save()
        if rec:
            self.events.emit("info", "sessions", f"Dismissed “{rec.get('title') or sid}”.")
            return {"ok": True, "message": "Session dismissed."}
        return {"ok": False, "message": "Session was not in the blocked list."}

    def clear_finished(self) -> dict[str, Any]:
        with self.state_lock:
            sessions = self.state.data.get("sessions") or {}
            remove = [sid for sid, rec in sessions.items() if rec.get("status") in ("resolved", "handed_off")]
            for sid in remove:
                sessions.pop(sid, None)
            self.state.save()
        if remove:
            self.events.emit("info", "sessions", f"Cleared {len(remove)} finished session(s).")
        return {"ok": True, "message": f"Cleared {len(remove)} finished session(s).", "count": len(remove)}

    # ------------------------------------------------------------------ protection / wiring
    def _enable_protection_locked(self) -> tuple[bool, str]:
        if not self.proxy.running:
            try:
                self.proxy.start()
            except OSError as exc:
                return False, f"Local proxy could not start: {exc}"
        settings = self.settings.all()
        lane = settings["lane"]
        ok, detail = self.egress.ensure_lane_ready(lane)
        if not ok:
            return False, f"Egress lane is not ready: {detail}"
        wiring = self.opencode.wiring_status()
        if not wiring.get("wired_to_couchhop"):
            res = self.opencode.wire_to_couchhop(self.proxy.port)
            if not res.get("ok"):
                return False, str(res.get("message") or "Could not wire OpenCode to CouchHop.")
            if res.get("restarted"):
                self.events.emit("ok", "opencode", str(res.get("message") or "OpenCode wired."))
            else:
                self.events.emit("warn", "opencode", str(res.get("message") or "OpenCode wired, but service restart failed."))
        with self.state_lock:
            st = self.state.data
            st["protection"] = True
            guard = st.setdefault("guard", {})
            guard["backoff_until"] = 0.0
            guard["consecutive_burned"] = 0
            guard["state"] = "watching"
            guard["next_action_at"] = 0.0
            self.state.save()
        self.events.emit("ok", "protection", "Protection is on. OpenCode is routed through CouchHop.")
        self.wake_guard()
        return True, "Protection is on."

    def _disable_protection_locked(self, unwire: bool = True) -> dict[str, Any]:
        with self.state_lock:
            st = self.state.data
            st["protection"] = False
            guard = st.setdefault("guard", {})
            guard["state"] = "off"
            guard["next_action_at"] = 0.0
            self.state.save()
        self.events.emit("info", "protection", "Protection paused.")
        msg = "Protection paused."
        if unwire:
            wiring = self.opencode.wiring_status()
            if wiring.get("wired_to_couchhop"):
                res = self.opencode.unwire_direct()
                if res.get("ok"):
                    self.events.emit("ok", "opencode", str(res.get("message") or "OpenCode restored to direct."))
                    msg = "Protection paused. OpenCode is back on its normal connection."
                else:
                    self.events.emit("warn", "opencode", str(res.get("message") or "Could not restore OpenCode to direct."))
                    msg = "Protection paused, but OpenCode could not be restored to direct."
        return {"ok": True, "message": msg}

    def set_protection(self, enabled: bool) -> dict[str, Any]:
        with self.action_lock:
            if enabled:
                ok, msg = self._enable_protection_locked()
                return {"ok": ok, "message": msg}
            return self._disable_protection_locked(unwire=True)

    def wire(self, mode: str) -> dict[str, Any]:
        with self.action_lock:
            if mode == "couchhop":
                if not self.proxy.running:
                    try:
                        self.proxy.start()
                    except OSError as exc:
                        return {"ok": False, "message": f"Local proxy could not start: {exc}"}
                res = self.opencode.wire_to_couchhop(self.proxy.port)
                if res.get("ok"):
                    self.events.emit("ok" if res.get("restarted") else "warn", "opencode", str(res.get("message") or "OpenCode wired."))
                return res
            if mode == "direct":
                res = self.opencode.unwire_direct()
                if res.get("ok"):
                    with self.state_lock:
                        self.state.data["protection"] = False
                        self.state.data.setdefault("guard", {})["state"] = "off"
                        self.state.save()
                    self.events.emit("ok", "opencode", str(res.get("message") or "OpenCode restored to direct."))
                return res
            if mode == "restore":
                res = self.opencode.restore_backup()
                if res.get("ok"):
                    with self.state_lock:
                        self.state.data["protection"] = False
                        self.state.data.setdefault("guard", {})["state"] = "off"
                        self.state.save()
                    self.events.emit("ok", "opencode", str(res.get("message") or "OpenCode service.json restored."))
                return res
            return {"ok": False, "message": "Unknown wiring mode."}

    def set_lane(self, lane: str, custom_proxy: str | None = None) -> dict[str, Any]:
        if lane not in LANES:
            return {"ok": False, "message": "Unknown egress lane."}
        with self.action_lock:
            current = self.settings.all()
            candidate_proxy = current.get("custom_proxy", "") if custom_proxy is None else str(custom_proxy).strip()
            if lane == "custom":
                try:
                    parse_proxy_url(candidate_proxy)
                except ValueError as exc:
                    return {"ok": False, "message": f"Custom proxy is not valid: {exc}"}
            if lane == "warp":
                ok, detail = self.egress.prepare_warp()
                if not ok:
                    return {"ok": False, "message": f"WARP is not ready: {detail}"}
            elif lane == "tor":
                ok, detail = self.egress.ensure_lane_ready("tor")
                if not ok:
                    return {"ok": False, "message": detail}
            patch: dict[str, Any] = {"lane": lane}
            if custom_proxy is not None:
                patch["custom_proxy"] = candidate_proxy
            try:
                self.settings.update(patch)
            except ValueError as exc:
                return {"ok": False, "message": str(exc)}
            with self.state_lock:
                self.state.data["last_probe"] = {}
                self.state.save()
            self.events.emit("ok", "egress", f"Egress lane set to {LANE_LABELS.get(lane, lane)}.")
            info = self.refresh_ip(force=True)
            self.wake_guard()
            msg = f"Egress lane set to {LANE_LABELS.get(lane, lane)}."
            if not info.get("ok"):
                msg += f" IP check failed: {info.get('error') or 'unknown error'}"
            return {"ok": True, "message": msg, "ip": info.get("ip", ""), "ip_ok": bool(info.get("ok"))}

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            return {"ok": False, "message": "Settings must be an object."}
        clean = {k: v for k, v in patch.items() if k != "lane"}
        with self.action_lock:
            before = self.settings.all()
            try:
                updated = self.settings.update(clean)
            except ValueError as exc:
                return {"ok": False, "message": str(exc)}
            if "start_on_login" in clean:
                before_enabled = bool(before.get("start_on_login", False))
                after_enabled = bool(updated.get("start_on_login", False))
                if before_enabled != after_enabled:
                    ok = False
                    try:
                        ok, _msg = startup.sync(after_enabled, registry=self.startup_registry)
                    except Exception:
                        ok = False
                    if not ok:
                        try:
                            self.settings.update({"start_on_login": before_enabled})
                        except Exception:
                            pass
                        try:
                            startup.sync(before_enabled, registry=self.startup_registry)
                        except Exception:
                            pass
                        return {
                            "ok": False,
                            "message": "Could not update the Windows startup entry. The setting was not changed.",
                            "settings": self.settings.all(),
                        }
            self.events.emit("info", "settings", "Settings updated.")
            self.wake_guard()
            return {"ok": True, "message": "Settings saved.", "settings": updated}

    # ------------------------------------------------------------------ fix everything
    def fix_everything(self) -> dict[str, Any]:
        with self.action_lock:
            warnings: list[str] = []
            if not self.proxy.running:
                try:
                    self.proxy.start()
                except OSError as exc:
                    return {"ok": False, "message": f"Local proxy could not start: {exc}", "warnings": []}
            settings = self.settings.all()
            lane = settings["lane"]
            ok, detail = self.egress.ensure_lane_ready(lane)
            if not ok:
                msg = f"Egress lane is not ready: {detail}"
                self.events.emit("error", "fix", msg)
                return {"ok": False, "message": msg, "warnings": []}
            self.events.emit("info", "fix", f"Egress lane ready: {LANE_LABELS.get(lane, lane)}.")
            wiring = self.opencode.wiring_status()
            wired_ok = True
            if not wiring.get("wired_to_couchhop"):
                res = self.opencode.wire_to_couchhop(self.proxy.port)
                if not res.get("ok"):
                    wired_ok = False
                    warnings.append(str(res.get("message") or "Could not wire OpenCode."))
                    self.events.emit("error", "fix", warnings[-1])
                else:
                    self.events.emit("ok" if res.get("restarted") else "warn", "fix", str(res.get("message") or "OpenCode wired."))
                    if not res.get("restarted"):
                        warnings.append("OpenCode service did not restart; restart OpenCode manually if needed.")
            else:
                self.events.emit("info", "fix", "OpenCode is already wired to CouchHop.")
            if not wired_ok:
                return {"ok": False, "message": "Could not wire OpenCode to CouchHop: " + "; ".join(warnings), "warnings": warnings}
            info = self.refresh_ip(force=True)
            if not info.get("ok"):
                warnings.append(f"IP check failed: {info.get('error') or 'unknown error'}")
            else:
                current_ip = str(info.get("ip") or "")
                if self.is_burned(current_ip) and lane in ("warp", "tor") and settings.get("auto_hop_idle", True):
                    hop = self.hop_now(reason="fix: current egress is spent", manual=True)
                    if not hop.get("ok"):
                        warnings.append(str(hop.get("message") or "Hop failed."))
            with self.state_lock:
                st = self.state.data
                st["protection"] = True
                guard = st.setdefault("guard", {})
                guard["backoff_until"] = 0.0
                guard["consecutive_burned"] = 0
                guard["state"] = "watching"
                guard["next_action_at"] = 0.0
                self.state.save()
            self.events.emit("ok", "fix", "Protection is on.")
            self.wake_guard()
            blocked = self.get_blocked_sessions(due_only=False)
            if blocked:
                msg = f"Protection is on. Guard is working on {len(blocked)} blocked session(s)."
            else:
                msg = "Protection is on. OpenCode is wired and ready."
            if warnings:
                msg += " Notes: " + "; ".join(warnings)
            return {"ok": True, "message": msg, "warnings": warnings, "ip": info.get("ip", ""), "blocked": len(blocked)}

    def repair_warp(self) -> dict[str, Any]:
        with self.action_lock:
            installed_now = False
            if self.paths.warp_cli() is None:
                res = self.install_warp(manual=True)
                if not res.get("ok"):
                    return {"ok": False, "message": str(res.get("message") or "Cloudflare WARP could not be installed.")}
                installed_now = True
                self.egress.invalidate()
            ok, detail = self.egress.prepare_warp()
            if ok:
                self.events.emit("ok", "warp", f"WARP is ready: {detail}")
                info = self.refresh_ip(force=True)
                prefix = "Cloudflare WARP installed. " if installed_now else ""
                return {"ok": True, "message": f"{prefix}WARP is ready: {detail}", "ip": info.get("ip", "")}
            message = f"Cloudflare WARP installed, but not ready: {detail}" if installed_now else detail
            self.events.emit("error", "warp", f"WARP repair failed: {detail}")
            return {"ok": False, "message": message}

    # ------------------------------------------------------------------ launching / folders
    def launch(self, target: str = "desktop") -> dict[str, Any]:
        with self.action_lock:
            if not self.state.data.get("protection"):
                ok, msg = self._enable_protection_locked()
                if not ok:
                    return {"ok": False, "message": msg}
            if target == "cli":
                res = self.opencode.launch_cli(self.proxy.port)
            else:
                res = self.opencode.launch_desktop(self.proxy.port)
            if res.get("ok"):
                self.events.emit("ok", "launch", str(res.get("message") or "OpenCode launched."))
            else:
                self.events.emit("warn", "launch", str(res.get("message") or "Could not launch OpenCode."))
            return res

    def open_folder(self, which: str = "data") -> dict[str, Any]:
        mapping = {
            "data": self.paths.data_dir(),
            "backups": self.paths.backups_dir(),
            "probe": self.paths.probe_dir(),
            "resume": self.paths.resume_dir(),
        }
        path = mapping.get(which)
        if path is None:
            return {"ok": False, "message": "Unknown folder."}
        try:
            path.mkdir(parents=True, exist_ok=True)
            _open_external(str(path))
            return {"ok": True, "message": f"Opened {path.name}."}
        except Exception as exc:
            return {"ok": False, "message": f"Could not open folder: {exc}"}

    def open_link(self, target: str = "github") -> dict[str, Any]:
        entry = EXTERNAL_LINKS.get(str(target or ""))
        if entry is None:
            return {"ok": False, "message": "Unknown link."}
        url, opened_message = entry
        try:
            _open_external(url)
            return {"ok": True, "message": opened_message}
        except Exception as exc:
            return {"ok": False, "message": f"Could not open link: {exc}"}

    # ------------------------------------------------------------------ snapshot
    def snapshot(self) -> dict[str, Any]:
        settings = self.settings.all()
        egress_status = self.egress.status()
        opencode_info = self.opencode.info()
        wiring = self.opencode.wiring_status()
        proxy_stats = self.proxy.stats()
        now = time.time()
        with self.state_lock:
            st = copy.deepcopy(self.state.data)
        current_ip = str(st.get("current_ip") or "")
        current_burned = self.burned_entry(current_ip) if current_ip else None
        active_burned = []
        for ip, entry in (st.get("burned") or {}).items():
            try:
                until = float(entry.get("until") or 0.0)
            except (TypeError, ValueError):
                until = 0.0
            if until > now:
                active_burned.append({"ip": ip, "until": until, "at": entry.get("at", 0), "reason": entry.get("reason", ""), "session": entry.get("session", "")})
        active_burned.sort(key=lambda x: x["until"], reverse=True)
        sessions = []
        for rec in (st.get("sessions") or {}).values():
            r = copy.deepcopy(rec)
            r.setdefault("status", "blocked")
            r.setdefault("attempts", 0)
            r.setdefault("handoff_attempts", 0)
            r.setdefault("fork_attempts", 0)
            r.setdefault("stale", False)
            r.setdefault("stale_at", 0.0)
            r.setdefault("handoff_to", "")
            r.setdefault("handoff_title", "")
            r.setdefault("handoff_context", {})
            r.setdefault("resume_free_limits", 0)
            sessions.append(r)
        order = {"blocked": 0, "resuming": 1, "handed_off": 2, "resolved": 3}
        sessions.sort(key=lambda r: (order.get(r.get("status"), 9), -float(r.get("last_seen") or 0.0)))
        guard = dict(st.get("guard") or {})
        guard["running"] = self.guard.running
        guard["backoff_remaining"] = max(0.0, float(guard.get("backoff_until") or 0.0) - now)
        guard["next_action_in"] = max(0.0, float(guard.get("next_action_at") or 0.0) - now)
        blocked_count = sum(1 for r in sessions if r.get("status") in ("blocked", "resuming"))
        resolved_count = sum(1 for r in sessions if r.get("status") == "resolved")
        handed_off_count = sum(1 for r in sessions if r.get("status") == "handed_off")
        stats = dict(st.get("stats") or {})
        stats.setdefault("continuations", 0)
        stats.setdefault("handoff_attempts", 0)
        stats.setdefault("handoffs_failed", 0)
        stats.setdefault("forks", 0)
        stats.setdefault("connection_refused", 0)
        stats.setdefault("connection_repairs", 0)
        stats.setdefault("connection_repairs_ok", 0)
        stats.update(
            blocked_count=blocked_count,
            resolved_count=resolved_count,
            handed_off_count=handed_off_count,
            active_sessions=len(sessions),
        )
        lane = settings["lane"]
        ip_info = dict(st.get("current_ip_info") or {})
        warp_leak = bool(lane == "warp" and current_ip and ip_info.get("warp") not in ("on", ""))
        hops = list(reversed(st.get("hops") or []))[:30]
        handoffs = list(reversed(st.get("handoffs") or []))[:20]
        events = self.events.recent(120)
        return {
            "busy": self.action_lock.locked(),
            "app": {
                "name": "CouchHop",
                "version": __version__,
                "pid": os.getpid(),
                "started_at": self.started_at,
                "ui_port": int(settings.get("ui_port", 42817)),
                "proxy_port": int(self.proxy.port),
                "data_dir": str(self.paths.data_dir()),
                "protection": bool(st.get("protection")),
                "settings": settings,
                "desktop": self.desktop_status(),
                "startup": self.startup_status(),
            },
            "egress": {
                **egress_status,
                "warp_install": self.warp_install_status(),
                "ip": current_ip,
                "ip_at": float(st.get("current_ip_at") or 0.0),
                "ip_info": ip_info,
                "ip_age": max(0.0, now - float(st.get("current_ip_at") or 0.0)) if current_ip else 0.0,
                "current_burned": current_burned,
                "burned_until": float(current_burned.get("until") or 0.0) if current_burned else 0.0,
                "burned_count": len(active_burned),
                "burned": active_burned[:20],
                "warp_leak": warp_leak,
            },
            "proxy": proxy_stats,
            "opencode": {**opencode_info, "wiring": wiring},
            "guard": guard,
            "sessions": sessions,
            "hops": hops,
            "handoffs": handoffs,
            "stats": stats,
            "events": events,
            "notifications": self.notifications.snapshot(),
            "last_probe": st.get("last_probe") or {},
            "last_error": st.get("last_error") or "",
            "last_connection_repair": st.get("last_connection_repair") or {},
            "hop_count": int(st.get("hop_count") or 0),
            "last_hop_at": float(st.get("last_hop_at") or 0.0),
        }
