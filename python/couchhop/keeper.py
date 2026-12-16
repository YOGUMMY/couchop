"""Keep WARP connected in proxy mode and catch its silent leaks."""

from __future__ import annotations

import threading
import time

from . import config, util, warp

KEEPER_TICK = 15.0
LEAK_CHECK_SECONDS = 20.0
REPAIR_GAP_SECONDS = 120.0


def _log(message: str) -> None:
    util.append_log(config.LOG_FILE, f"keeper: {message}")


class LeakWatch:
    """Leak state machine matching OpenHop's path watch: report once, repair at most every 2 min."""

    def __init__(self) -> None:
        self.leaks = 0
        self.reported = False
        self.last_repair = 0.0

    def observe(self, info: dict, now: float | None = None) -> None:
        if not info:
            return
        now = time.time() if now is None else now
        flag = str(info.get("warp") or "").lower()
        if flag == "off":
            self.leaks += 1
            if not self.reported:
                self.reported = True
                _log(
                    "WARP says Connected, but traffic is leaving with your own IP (warp=off) — "
                    "blocking OpenCode traffic and repairing WARP"
                )
            if (
                self.leaks >= 2
                and now - self.last_repair >= REPAIR_GAP_SECONDS
                and not util.is_paused()
            ):
                self.last_repair = now
                if warp.repair_leak():
                    self.leaks = 0
                    self.reported = False
                    _log("traffic goes through WARP again (leak repaired)")
                else:
                    _log("WARP still leaking; OpenCode stays blocked instead of using your own IP")
        elif flag in ("on", "plus"):
            if self.reported:
                _log("traffic goes through WARP again")
            self.leaks = 0
            self.reported = False


def keeper_loop(stop: threading.Event) -> None:
    last_leak_check = 0.0
    watch = LeakWatch()
    while not stop.is_set():
        wait = KEEPER_TICK
        try:
            if not util.is_paused():
                connected, raw = warp.status()
                if connected and not warp.config_ok():
                    if not util.is_paused():
                        _log("WARP was switched out of proxy mode — putting it back")
                        warp.apply_proxy_mode()
                        time.sleep(0.5)
                        warp.run_warp(["connect"])
                        if not warp.wait_connected(12.0):
                            _log("WARP did not reconnect after re-applying proxy mode")
                elif not connected:
                    _log(f"WARP is not connected ({raw or 'unknown'}) — reconnecting")
                    if warp.ensure_connected():
                        _log("WARP connected")
                    else:
                        _log("could not bring WARP up; OpenCode stays blocked until it is back")
                else:
                    now = time.time()
                    if now - last_leak_check >= LEAK_CHECK_SECONDS:
                        last_leak_check = now
                        info = warp.trace(timeout=5.0)
                        watch.observe(info, now)
                    if not util.is_paused():
                        remaining = (last_leak_check + LEAK_CHECK_SECONDS) - time.time()
                        wait = max(1.0, min(wait, remaining))
        except Exception as exc:
            _log(f"error: {exc}")
        if stop.wait(max(1.0, wait)):
            break
