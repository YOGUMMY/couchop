# couchhop v1.5

A small, quiet IP hopper for OpenCode's free limit.

## Open the app

Double-click **`couchhop.exe`** in this folder (`C:\CouchHop\couchhop.exe`). That opens the control window; it starts the background service automatically. Use its **Quit** button to stop the service and close the window.

For the command line, use `couchhop-cli.exe` in the same folder:

```
couchhop-cli.exe status
couchhop-cli.exe doctor
couchhop-cli.exe run          # foreground: proxy + keeper + guard
couchhop-cli.exe hop          # rotate to a new address right now
couchhop-cli.exe wire         # point OpenCode's background service at the proxy
couchhop-cli.exe unwire       # remove couchhop's proxy settings from OpenCode
couchhop-cli.exe autostart on | off | status
couchhop-cli.exe stop
```

`couchhop.exe` with arguments behaves like the CLI too (`couchhop.exe --port 41990 run`). Closing the window leaves the service running; **Quit** stops it.

## Folder layout

```
C:\CouchHop\
  couchhop.exe            app - double-click to open (native C++ build, feather icon)
  couchhop-cli.exe        command-line companion (native C++ build)
  assets\                 app icon: couchhop.ico, couchhop.png, couchhop-*.png, make_icon.py (feather generator)
  README.md               this file
  python\                 Python implementation (source, tests, frozen exes)
    couchhop\             Python package (config, util, warp, proxy, guard, probe, keeper, resume, service, ui, cli)
    tests\                unit + integration tests (no real WARP needed)
    packaging\            PyInstaller entry points (GUI + CLI)
    launch.pyw, couchhop.cmd   run from Python source
    build.cmd, couchhop.spec   PyInstaller build -> python\dist\couchhop.exe, couchhop-cli.exe
    pyproject.toml
    dist\                 Python-frozen exes (after build)
  cpp\                    native C++20 port (same commands, state files and layout)
    src\                  sources
    build.cmd             builds couchhop.exe + couchhop-cli.exe into the project root
```

Only the exes in the project root and `python\dist\` are build products; everything else is source. Both implementations share the same directories, JSON state, mutex (`Local\couchhop-run`) and commands, so you can switch between them without rewiring.

## What it does

- **Proxy** — runs a local HTTP/CONNECT proxy on `127.0.0.1:41987`. Traffic to `opencode.ai` / `opencode.com` (and subdomains) only ever leaves through Cloudflare WARP's local SOCKS5 proxy (`127.0.0.1:40000`), never direct. Other hosts try WARP first, then direct. When WARP is not carrying traffic, OpenCode gets a `503` instead of leaking your real address.
- **Guard** — tails OpenCode's log for free-usage limit lines. It remembers which chats hit the wall, rotates WARP to a fresh exit, skips `/64`s already burnt today and backoff-pauses after repeated immediate limit hits. After a rotation it tests the new address in its own hidden chat (`couchhop · IP test`): if the probe answers, it sends `continue` to the waiting chats; if the new address is already spent, it moves on (or waits for the free messages to come back when they return within 2.5 minutes).
- **Keeper** — keeps WARP connected in App-Only proxy mode (MASQUE, port 40000), notices silent leaks and repairs them.
- **Resume** — clears OpenCode Desktop's client-side `free-limit` / `go-upsell` locks in `drafts.sqlite`, sends `opencode run --session <id> continue` for every waiting chat and verifies arrival in `opencode.db`. At startup it also rescues chats that were already stuck at the free limit.

Nothing else: no telemetry, no ranking, no bundled Tor, no asar patching, no auto-update.

## Versioning

Releases are `1.1`, `1.2`, `1.3`, ... — bump `VERSION` in `python/couchhop/config.py`, `__version__` in `python/couchhop/__init__.py`, `version` in `python/pyproject.toml`, and `kVersion` in `cpp/src/common.h`, then tag `v1.x`. Regenerate the icon with `python assets/make_icon.py` after editing it.

## Troubleshooting

**The window says "port 41987 is in use - stop OpenHop".** Something else is holding the proxy port — usually the original OpenHop is still running in the tray/background. Quit OpenHop first (its window/tray menu or Task Manager), then open `couchhop.exe` again. Check `%LOCALAPPDATA%\couchhop\logs\couchhop.log` for the exact error; a bind failure logs `cannot listen on 127.0.0.1:41987 ... (10048)`. OpenCode's `service.json` already points at `http://127.0.0.1:41987`, so once couchhop owns the port it is wired automatically.

## Runtime state

Lives in `%LOCALAPPDATA%\couchhop` (override with `COUCHHOP_HOME`):

- `logs/couchhop.log` — everything couchhop does
- `state/guard.json` — log offset, pending chats, hops, `burnt_until` prefixes, failure/backoff and wait-for-back fields
- `state/guard/ip_probe.json` — hidden probe chat id, model, count and daily history
- `state/guard/ip-test/` — archived probe sessions
- `state/guard/ip_probe.log` — probe run output
- `state/guard/continue/` — output of each `continue` run
- `state/guard/resume_result.json` — last auto-resume result
- `state/guard/kick`, `state/guard/rescue` — manual wake / rescue triggers
- `state/warp_leak.json` — WARP path leak tracking
- `state/epoch` — bumps when the exit address changes
- `state/pause.json` — present while WARP is being rotated
- `state/heartbeat.json` — service liveness
- `state/quit` — stop signal

## Turning it on

1. Stop any other process on port 41987 (the original OpenHop, if running: `openhop stop` or its tray menu). Nothing else should hold the port; the proxy uses `SO_EXCLUSIVEADDRUSE` and fails fast with a clear message if the port is taken.
2. `couchhop-cli.exe wire` — writes `HTTPS_PROXY`, `HTTP_PROXY` (and lowercase) = `http://127.0.0.1:41987`, plus `NO_PROXY=127.0.0.1,localhost,::1` into `~/.config/opencode/service.json`, then restarts OpenCode's background service. If `service.json` already points at `http://127.0.0.1:41987`, this is a no-op.
3. Double-click `couchhop.exe` (or run `couchhop-cli.exe run` in a terminal).
4. Optional: `couchhop-cli.exe autostart on` adds a `couchhop` value under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` (no admin needed).

### Run from Python source

From `C:\CouchHop\python`:

```
couchhop.cmd status
couchhop.cmd doctor
couchhop.cmd run
couchhop.cmd ui
couchhop.cmd hop
couchhop.cmd wire
couchhop.cmd unwire
couchhop.cmd autostart on | off | status
couchhop.cmd stop
```

Or `python python\launch.pyw status` from the project root, or `python -m couchhop status` from `python\`.

## Requirements

- Cloudflare WARP installed with `warp-cli.exe`. The keeper puts it into proxy mode (`mode proxy`, `tunnel protocol set MASQUE`, `proxy port 40000`). It needs a registered WARP client; `registration new` is only attempted when `warp-cli` reports registration missing.
- `curl.exe` (ships with Windows 11) for reading `https://opencode.ai/cdn-cgi/trace` through the SOCKS proxy. An exit is only accepted when the trace says `warp=on` or `warp=plus`.
- OpenCode CLI (`opencode.exe`) for auto-resume. Found via `COUCHHOP_OPENCODE_CLI`, known locations, a running-process scan, or `PATH` (`.cmd` shims are ignored).

## How a hop works

1. Guard tails `~/.local/share/opencode/log/opencode.log` for wall patterns (the hidden probe chat's lines are ignored). Every 10 s pass it also handles the kick/rescue trigger files, resumes after a backoff pause, tracks straggler chats hit within 180 s of the last hop, and checks pending wait-for-back state.
2. New limit line: the chat id is added to `pending` (30 min expiry). The old `/64` is added to `burnt_until` (kept until the next daily free reset, max 200). The guard counts recent failures: a limit coming back within 180 s of a fresh IP increments `failed_hops`; at 15 it logs the used-up line and pauses auto-rotation for 3 minutes (`backoff_until`), then tries one more address.
3. After cooldown (75 s normally, 12 s while hunting failed addresses) the guard rotates: pauses manual overlap, reconnects WARP with fresh keys (`warp::HopOnce`), retries up to 8 times rejecting failed, same-prefix and burnt addresses, recycles once if everything is blacklisted, and aborts when traffic is leaking outside WARP.
4. On a fresh address: saves state, bumps epoch, then probes it by running `opencode run --format json` in the hidden `couchhop · IP test` chat (title archived between probes, log parsed for `"sessionID":"ses_..."`).
   - Probe **works**: counts a verified good IP, clears client locks, sends `continue` to waiting chats and marks them resumed.
   - Probe **spent**: if free messages return within 150 s, sets `wait_back_until` (+5 s margin) and retries the probe when due instead of burning more addresses; otherwise marks `probe_spent` so the next tick hunts the next address.
   - Probe **unknown**: counts it as an unverified good IP and sends `continue` directly.
5. Same address returned twice: marks the failure and leaves the chat paused instead of looping. No address obtained: logs a failed rotation; chats stay pending and the keeper keeps the tunnel alive.
6. On startup, chats stuck at the free limit in the database (last 30 min) are rescued the same way; `state/guard/rescue` does the same on demand and overrides a backoff pause.

## Tuning / overrides

Environment variables:

| Variable | Meaning |
| --- | --- |
| `COUCHHOP_HOME` | state/log directory (default `%LOCALAPPDATA%\couchhop`) |
| `COUCHHOP_PORT` | proxy port (default `41987`) |
| `COUCHHOP_OPENCODE_DIR` | OpenCode data dir (default `~/.local/share/opencode`) |
| `COUCHHOP_OPENCODE_LOG` | OpenCode log file |
| `COUCHHOP_OPENCODE_CONFIG` | OpenCode config dir (default `~/.config/opencode`) |
| `COUCHHOP_WARP_CLI` | explicit `warp-cli.exe` |
| `COUCHHOP_OPENCODE_CLI` | explicit `opencode.exe` |

`COUCHHOP_PORT` and `--port` change where the proxy listens; run the same value when starting, wiring and checking (`couchhop-cli.exe --port 41990 run`). `wire` writes `http://127.0.0.1:<port>` for the active port.

Tunables live in `python/couchhop/` (`guard.py`: `COOLDOWN_SECONDS`, `REWALL_SECONDS`, `FAILED_HOPS_MAX`, `HUNT_GAP_SECONDS`, `BACKOFF_SECONDS`, `WAIT_FOR_BACK_SECONDS`; `probe.py`: `WAIT_SECONDS`; `keeper.py`: `KEEPER_TICK`, `LEAK_CHECK_SECONDS`; `warp.py`: `TRACE_URLS`; `config.py`: `WALL_PATTERNS`, pinned hosts). The C++ port mirrors them as `kGuard*`/`kKeeper*` constants in `cpp/src/guard.h`, `probe.h`, `keeper.cpp` and `common.h`.

## Build

Native C++ exes (needs a C++20 MinGW-target toolchain; `cpp\build.cmd` uses `zig c++` from `PATH` or `%TEMP%\opencode\zigpkg2\ziglang\zig.exe`, or set `ZIG` to your `zig.exe`; the icon is compiled with `zig rc` from `cpp\app.rc` and embedded as resource 1):

```
cpp\build.cmd
```

Outputs `couchhop.exe` and `couchhop-cli.exe` in the project root (~1.25 MB each, PE subsystem GUI/console, no external DLLs beyond system Win32/Winsock/`winsqlite3.dll` loaded dynamically for `drafts.sqlite` and `opencode.db`).

Python-frozen exes (needs Python + PyInstaller: `pip install pyinstaller`):

```
python\build.cmd
```

Outputs `python\dist\couchhop.exe` (windowed) and `python\dist\couchhop-cli.exe` (console). The CLI build excludes tkinter; the GUI build excludes unittest/pydoc.

## Tests

```
cd C:\CouchHop\python
python -m unittest discover -s tests -v
```

The tests point `COUCHHOP_HOME` and OpenCode paths at a temp folder, replace WARP's SOCKS port with a local fake SOCKS5 server and use an in-process echo server. No real WARP, OpenCode or network is touched.
