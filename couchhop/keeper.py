"""Keep WARP connected in proxy mode and catch its silent leaks."""

from __future__ import annotations

import threading
import time

from . import config, util, warp

KEEPER_TICK = 15.0
LEAK_CHECK_SECONDS = 60.0


def _log(message: str) -> None:
    util.append_log(config.LOG_FILE, f"keeper: {message}")


def keeper_loop(stop: threading.Event) -> None:
    last_leak_check = 0.0
    leaks = 0
    while not stop.is_set():
        try:
            if not util.is_paused():
                connected, raw = warp.status()
                if connected and not warp.config_ok():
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
                        if info and info.get("warp") not in ("on", "plus"):
                            leaks += 1
                            _log(f"leak check: traffic left with your own IP (warp={info.get('warp')}) [{leaks}/2]")
                            if leaks >= 2:
                                leaks = 0
                                if warp.repair_leak():
                                    _log("WARP leak repaired")
                                else:
                                    _log("WARP still leaking; OpenCode stays blocked instead of using your own IP")
                        elif info:
                            leaks = 0
        except Exception as exc:
            _log(f"error: {exc}")
        stop.wait(KEEPER_TICK)
