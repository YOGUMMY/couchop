# couchhop v1.3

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
    couchhop\             Python package (config, util, warp, proxy, guard, keeper, resume, service, ui, cli)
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
- **Guard** — tails OpenCode's log. When a free-usage limit line appears, it remembers which chat hit the wall, rotates WARP to a fresh exit address, bumps the epoch (the proxy closes old tunnels so OpenCode reconnects on the new address) and tells that chat to `continue`.
- **Keeper** — keeps WARP connected in App-Only proxy mode (MASQUE, port 40000), notices silent leaks and repairs them.
- **Resume** — clears OpenCode Desktop's client-side `free-limit` / `go-upsell` locks in `drafts.sqlite` and sends `opencode run --session <id> continue` for every waiting chat, verifying the message arrived.

Nothing else: no telemetry, no ranking, no bundled Tor, no asar patching, no auto-update.

## Versioning

Releases are `1.1`, `1.2`, `1.3`, ... — bump `VERSION` in `python/couchhop/config.py`, `__version__` in `python/couchhop/__init__.py`, `version` in `python/pyproject.toml`, and `kVersion` in `cpp/src/common.h`, then tag `v1.x`. Regenerate the icon with `python assets/make_icon.py` after editing it.

## Troubleshooting

**The window says "port 41987 is in use - stop OpenHop".** Something else is holding the proxy port — usually the original OpenHop is still running in the tray/background. Quit OpenHop first (its window/tray menu or Task Manager), then open `couchhop.exe` again. Check `%LOCALAPPDATA%\couchhop\logs\couchhop.log` for the exact error; a bind failure logs `cannot listen on 127.0.0.1:41987 ... (10048)`. OpenCode's `service.json` already points at `http://127.0.0.1:41987`, so once couchhop owns the port it is wired automatically.

## Runtime state

Lives in `%LOCALAPPDATA%\couchhop` (override with `COUCHHOP_HOME`):

- `logs/couchhop.log` — everything couchhop does
- `state/guard.json` — log offset, pending chats, hops, burnt prefixes
- `state/epoch` — bumps when the exit address changes
- `state/pause.json` — present while WARP is being rotated
- `state/heartbeat.json` — service liveness
- `state/quit` — stop signal
- `continue/<session>.log` — output of each `continue` run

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

1. Guard sees a line matching one of the wall patterns (e.g. `provider.free-limit`, `free usage limit`, `quota exceeded`) in `~/.local/share/opencode/log/opencode.log`. If the line contains `sessionID=ses_...`, that chat is remembered (up to 12 pending chats, 30 minutes).
2. After the cooldown (75 s normally; 12 s if the new address gets walled again within 180 s), WARP is rotated: `tunnel rotate-keys`, `tunnel endpoint reset`, `disconnect`, `connect`, then poll for a connected status and a trace with `warp=on` and a new prefix. Up to 8 attempts.
3. An address is accepted only if its IPv6 `/64` (or IPv4 address) differs from the previous one and is not in today's burnt list. Burnt prefixes are skipped; each old prefix is added to the burnt list.
4. On success: epoch bumps (old OpenCode tunnels closed), `drafts.sqlite` locks are cleared, `continue` is sent to each waiting chat and arrival is verified in `opencode.db`. Chats that hit the same old wall within 20 s after a hop just get `continue` without another hop.
5. Rotation failure keeps chats pending and retries after the cooldown.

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

Tunables live in `python/couchhop/` (`guard.py`: `COOLDOWN_SECONDS`, `REWALL_SECONDS`, `HUNT_GAP_SECONDS`, `MAX_HOPS`, `STRAGGLER_SECONDS`; `keeper.py`: `KEEPER_TICK`, `LEAK_CHECK_SECONDS`; `warp.py`: `TRACE_URLS`; `config.py`: `WALL_PATTERNS`, pinned hosts). The C++ port mirrors them as `kGuard*`/`kKeeper*` constants in `cpp/src/common.h`, `warp.cpp` and `guard.cpp`.

## Build

Native C++ exes (needs a C++20 MinGW-target toolchain; `cpp\build.cmd` uses `zig c++` from `PATH` or `%TEMP%\opencode\zigpkg\ziglang\zig.exe`, or set `ZIG` to your `zig.exe`; the icon is compiled with `zig rc` from `cpp\app.rc` and embedded as resource 1):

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
