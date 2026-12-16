"""Command line for couchhop."""

from __future__ import annotations

import argparse
import platform
import sys

from . import config, resume, service, util, warp


def cmd_status() -> int:
    s = service.snapshot()
    _, label = service.protection_state(s)
    print(f"couchhop {s['version']} - {label}")
    running = "stopped"
    if s["running"]:
        running = "running" + (f" (pid {s['pid']})" if s["pid"] else "")
        if s["heartbeat_age"] is not None:
            running += f", heartbeat {util.fmt_age(s['heartbeat_age'])}"
    print(f"  service     {running}")
    if s["proxy_up"] and s["running"]:
        proxy_line = f"listening on 127.0.0.1:{s['port']}"
    elif s["proxy_up"]:
        proxy_line = f"127.0.0.1:{s['port']} is in use by another process (original OpenHop?)"
    elif s["running"] and s.get("proxy_error"):
        proxy_line = (
            f"not listening on 127.0.0.1:{s['port']} "
            f"(retrying: {s['proxy_error']})"
        )
    else:
        proxy_line = f"not listening on 127.0.0.1:{s['port']}"
    print(f"  proxy       {proxy_line}")
    warp_line = s["warp_status"]
    if s["warp_bin"] and s["warp_connected"]:
        cfg = f"{s['operation_mode']} / {s['tunnel_protocol']} / port {s['warp_proxy_port']}"
        warp_line += f" ({cfg}{'' if s['warp_config_ok'] else ' - expected proxy / masque / 40000'})"
    print(f"  warp        {warp_line}")
    if s["exit_ip"]:
        print(f"  exit ip     {s['exit_ip']}  /64 {warp.normalize_prefix(s['exit_ip'])}  "
              f"warp={s['warp_flag']}  colo={s['colo']}")
    elif s["warp_connected"]:
        print("  exit ip     (trace got no answer)")
    else:
        print("  exit ip     (WARP not connected)")
    last = util.fmt_age(s["last_hop_age"]) if s["last_hop_age"] is not None else "never"
    guard_extra = ""
    if s["backoff_remaining"] > 0:
        guard_extra = f", paused {max(1, int(s['backoff_remaining'] // 60) + 1)}m"
    elif s["waiting_for_back"]:
        guard_extra = f", waiting for free messages {int(s['wait_back_remaining'])}s"
    print(f"  guard       hops today {s['day_hops']}, total {s['hops']}, last hop {last}, "
          f"waiting {s['pending']}, failed {s['failed_hops']}/{s['hops_max']}{guard_extra}")
    print(f"  opencode    cli {'found' if s['opencode_cli'] else 'not found'}; "
          f"log {'found' if s['opencode_log_exists'] else 'missing'}; "
          f"service.json -> {s['wired_to'] or 'not wired'}")
    print(f"  logs        {s['log_file']}")
    return 0


def cmd_doctor() -> int:
    checks: list[tuple[bool, str]] = []
    checks.append((sys.version_info >= (3, 10), f"python {platform.python_version()}"))
    warp_bin = warp.find_warp_cli()
    checks.append((bool(warp_bin), f"warp-cli: {warp_bin or 'not found'}"))
    if warp_bin:
        connected, raw = warp.status()
        checks.append((connected, f"WARP status: {raw}"))
        cur = warp.settings()
        checks.append((
            warp.config_ok(cur),
            f"WARP config: {cur.get('operation_mode', '?')} / {cur.get('warp_tunnel_protocol', '?')} / "
            f"port {cur.get('proxy_port', '?')} (want proxy / masque / 40000)",
        ))
        if connected:
            info = warp.trace(timeout=6.0)
            good = bool(info) and info.get("warp") in ("on", "plus")
            checks.append((good, f"WARP path: ip={info.get('ip', 'no answer')} "
                                 f"warp={info.get('warp', '?')} colo={info.get('colo', '?')}"))
    cli = resume.find_opencode_cli()
    checks.append((bool(cli), f"OpenCode CLI: {cli or 'not found'}"))
    log_ok = config.OPENCODE_LOG.is_file()
    checks.append((log_ok, f"OpenCode log: {config.OPENCODE_LOG}{'' if log_ok else ' (missing)'}"))
    expected = f"http://127.0.0.1:{config.PROXY_PORT}"
    wired = service.wired_to()
    checks.append((wired == expected, f"OpenCode service.json: {wired or 'not wired'} (want {expected})"))
    running = util.is_running()
    checks.append((running, f"couchhop service: {'running' if running else 'stopped - run: couchhop run'}"))
    listening = util.port_open(config.PROXY_PORT)
    if running:
        checks.append((listening, f"proxy port {config.PROXY_PORT}: {'listening' if listening else 'NOT listening'}"))
    elif listening:
        checks.append((False, f"proxy port {config.PROXY_PORT}: held by another process"))
    else:
        checks.append((True, f"proxy port {config.PROXY_PORT}: free"))
    for ok, text in checks:
        print(("  [ok] " if ok else "  [!!] ") + text)
    bad = sum(1 for ok, _ in checks if not ok)
    print("all good" if bad == 0 else f"{bad} check(s) need attention")
    return 0 if bad == 0 else 1


def cmd_hop() -> int:
    old, new = service.manual_hop()
    if new:
        print(f"{old or '?'} -> {new}  (/64 {warp.normalize_prefix(new)})")
        return 0
    print(f"could not get a fresh address - see {config.LOG_FILE}")
    return 1


def cmd_wire() -> int:
    ok, message = service.wire(config.PROXY_PORT)
    print(message)
    return 0 if ok else 1


def cmd_unwire() -> int:
    ok, message = service.unwire()
    print(message)
    return 0 if ok else 1


def cmd_autostart(action: str) -> int:
    if action == "status":
        value = service.autostart_status()
        print(f"autostart: on - {value}" if value else "autostart: off")
        return 0
    ok, message = service.autostart(action == "on")
    print(message)
    return 0 if ok else 1


def cmd_stop() -> int:
    ok = service.stop()
    print("couchhop stopped" if ok else "could not stop the service - see the logs")
    return 0 if ok else 1


def cmd_ui() -> int:
    try:
        from . import ui
    except ImportError as exc:
        print(f"couchhop: this build has no window support ({exc}); use couchhop.exe")
        return 1

    return ui.main()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="couchhop",
        description="A small, quiet IP hopper for OpenCode's free limit.",
    )
    parser.add_argument(
        "--port", type=int, default=None,
        help=f"local proxy port (default {config.PROXY_PORT}, or COUCHHOP_PORT)",
    )
    parser.add_argument("--version", action="version", version=f"couchhop {config.VERSION}")
    sub = parser.add_subparsers(dest="command", metavar="command")

    sub.add_parser("run", help="run proxy, keeper and guard in the foreground")
    sub.add_parser("ui", help="open the control window")
    sub.add_parser("status", help="show live status")
    sub.add_parser("doctor", help="run health checks")
    sub.add_parser("hop", help="rotate to a new WARP address right now")
    sub.add_parser("wire", help="point OpenCode's background service at couchhop")
    sub.add_parser("unwire", help="remove couchhop's proxy settings from OpenCode")
    auto = sub.add_parser("autostart", help="start couchhop when you sign in (HKCU Run)")
    auto.add_argument("action", choices=("on", "off", "status"))
    sub.add_parser("stop", help="stop the running service")
    sub.add_parser("version", help="print the version")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.port is not None:
        if not 1 <= args.port <= 65535:
            parser.error("--port must be between 1 and 65535")
        config.PROXY_PORT = args.port
    command = args.command
    if command == "run":
        return service.run(config.PROXY_PORT)
    if command == "ui":
        return cmd_ui()
    if command == "status":
        return cmd_status()
    if command == "doctor":
        return cmd_doctor()
    if command == "hop":
        return cmd_hop()
    if command == "wire":
        return cmd_wire()
    if command == "unwire":
        return cmd_unwire()
    if command == "autostart":
        return cmd_autostart(args.action)
    if command == "stop":
        return cmd_stop()
    if command == "version":
        print(f"couchhop {config.VERSION}")
        return 0
    parser.print_help()
    return 0
