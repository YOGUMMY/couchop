# CouchHop v2.3.0

![CouchHop — OpenCode control center for Windows](assets/banner.png)

**CouchHop** is a native Windows desktop app that keeps OpenCode 2.6.x sessions moving when a free-tier usage limit hits. It runs a local proxy, watches OpenCode's database and log for free-limit errors, rotates to a fresh egress IP, checks quota with a fresh archived probe chat, and recovers blocked chats by continuing them in a brand-new session seeded with compact context — all from a chamfered amber-and-graphite control center with its own app window and icon.

[![Download CouchHop.exe](https://img.shields.io/badge/download-CouchHop.exe%20v2.3.0-f2b318?style=flat-square)](https://github.com/YOGUMMY/couchop/releases/latest)
![Version](https://img.shields.io/badge/version-2.3.0-f2b318?style=flat-square)
![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-151619?style=flat-square)
[![License](https://img.shields.io/badge/license-MIT-151619?style=flat-square)](LICENSE)

![CouchHop desktop app on Windows](assets/screenshot.png)

> **Coexistence first:** CouchHop starts with protection **off**, never edits `service.json` at startup, and uses different ports from old openhop. Old openhop can keep running on `127.0.0.1:41987` while CouchHop uses `127.0.0.1:42817` / `42828`. Nothing is taken over until you explicitly confirm it in the app.

## A look inside

The hero shot above shows the topbar cockpit rail, Protection with live proxy telemetry, Guard, and the stat cards. These three close-ups cover the rest of the app (all screenshots use demo data and documentation IP ranges).

**Recovery queue and live feed.** Old chats retire cleanly while the fresh continuation inherits compact context — including the latest summary, recent messages, and the unanswered request — and superseded legacy forks stay out of the queue.

![Sessions panel with a handed-off chat, fresh continuation details and context chips, next to the live Activity feed](assets/shot-recovery.png)

**Traffic path and automated recovery.** OpenCode talks to one local proxy in front of four egress lanes (WARP, Tor, Custom, Direct), and the guard runs the same detect → probe → hop → continue pipeline after every free limit.

![Egress route panel showing OpenCode, the CouchHop proxy, Cloudflare WARP, and Internet, beside the four-step automated recovery card](assets/shot-routing.png)

**System diagnostics.** Live checks for WARP, Tor, OpenCode CLI/service/Desktop, proxy wiring, timestamped `service.json` backups, local proxy stats, and database/log discovery — all in one panel.

![Diagnostics panel with green checks for WARP, Tor, OpenCode CLI, service, Desktop, wiring, backups, local proxy, database and log](assets/shot-diagnostics.png)

---

## Download and run

Grab **`CouchHop.exe`** from the [**v2.3.0 GitHub Release**](https://github.com/YOGUMMY/couchop/releases/tag/v2.3.0). That single file is the whole app — no Python install, no repo download, no dependencies to fetch.

1. Download `CouchHop.exe` (and optionally `CouchHop.exe.sha256` to verify it).
2. Put it in any folder you like and double-click it.
3. The **CouchHop** desktop window opens with the chamfer couch-and-arrow icon; the local API and proxy run in the background behind it.

The executable is a self-contained PyInstaller one-file bundle: Python runtime, `pywebview`, the local UI (`app.css` / `app.js` / icons), the local proxy, OpenCode integration, and the native window host are all inside `CouchHop.exe`. It only reads OpenCode's database/log and never touches `service.json` until you confirm an action in the app.

- **Already running?** Launching `CouchHop.exe` again opens another desktop window attached to the existing backend instead of starting a second proxy.
- **No window?** Run `CouchHop.exe --headless` (or `--no-window` / `--no-browser`) to run only the local API, proxy, watcher, and guard.
- **SmartScreen note:** the exe is not code-signed, so Windows SmartScreen may ask for confirmation on first launch (`More info` → `Run anyway`).
- **Build it yourself:** double-click **`build-app.cmd`** (or run it from a terminal). It checks for `pywebview` + `pyinstaller`, installs them into the active Python if missing, builds with PyInstaller, and copies the finished executable to `CouchHop.exe` in the project folder.

`CouchHop.exe`, `dist/`, `build/`, and `*.spec` are build outputs and are not committed to git; the release asset is built from a clean source tree and verified standalone from an empty folder.

### Run from source

From this folder:

```bat
couchhop.cmd
```

or, without a console window:

```bat
pyw -3 launch.pyw
```

Both open the native desktop window. Optional editable install:

```bat
py -3 -m pip install -e .
couchhop-app
```

`pip install -e .` installs `pywebview>=6.2,<7` for the native window. If `pywebview` is not installed, CouchHop falls back to a chromeless Microsoft Edge / Google Chrome `--app` window so it still behaves like a desktop app rather than a browser tab. If neither is available, use `--headless` and open the local URL yourself.

### Command line

```text
couchhop [--ui-port PORT] [--proxy-port PORT] [--headless | --no-window | --no-browser] [--home DIR] [--version]
```

Environment overrides:

| Variable | Purpose |
| --- | --- |
| `COUCHHOP_HOME` | Override CouchHop's data folder (default `%LOCALAPPDATA%\CouchHop`) |
| `COUCHHOP_UI_PORT` | Override UI port (default `42817`) |
| `COUCHHOP_PROXY_PORT` | Override local proxy port (default `42828`) |
| `COUCHHOP_NO_BROWSER` | Legacy alias for headless mode (no desktop window) |
| `COUCHHOP_ICON` | Override the window icon path (`.ico`) |
| `COUCHHOP_SERVICE_JSON` | Override OpenCode `service.json` path |
| `COUCHHOP_OPENCODE_DB` / `OPENCODE_DB` | Override OpenCode SQLite database path |
| `COUCHHOP_OPENCODE_LOG` / `OPENCODE_LOG` | Override OpenCode log path |
| `COUCHHOP_OPENCODE_CLI` | Override OpenCode CLI executable |
| `COUCHHOP_OPENCODE_DESKTOP` | Override OpenCode Desktop executable |
| `COUCHHOP_WARP_CLI` | Override `warp-cli.exe` path |
| `COUCHHOP_TOR_EXE` | Override `tor.exe` path |

If the requested UI port is already occupied by another CouchHop instance, the launcher attaches a new desktop window to that instance (or exits quietly in headless mode). Otherwise CouchHop picks nearby free ports, so a busy `42817`/`42828` does not crash startup.

---

## What changed in v2.3.0

| Area | v2.2.0 | v2.3.0 |
| --- | --- | --- |
| Topbar | Brand, two status pills, Fix everything / Launch OpenCode | Adds a **cockpit rail**: live guard state with pulsing beacon, blocked-queue count, proxy request count, and active lane — collapses below 1220px and wraps under the brand below 980px |
| Protection panel | Egress IP + actions with unused vertical space | Adds **local proxy telemetry**: live requests / in-flight, data moved with separate ↑/↓ totals, proxy errors with last-error tooltip, and proxy uptime, plus a pulsing LIVE tag |
| Stats | Icon cards | Adds faint **ghost icons** and a tone-colored accent foot to each card |
| Activity | Event feed | Adds a live event-count badge with beacon |
| Backdrop & motion | Layered radial/dot/grid backdrop | Adds a slow **animated aurora** layer, gradient sheen on primary/amber buttons, hover lift and tile icons on route nodes, brighter text hierarchy |
| Restart safety | State reload dropped free-form maps (`sessions`, `burned`, `transient_sessions`, `last_probe`, `current_ip_info`, `handoffs`) because their defaults are `{}`, so old handed-off chats were re-detected as new after every restart | State reload keeps every stored map entry while still merging defaults into structured sections (`guard`, `stats`); regression tests reload state and confirm a restarted watcher does not re-detect or re-queue handed-off chats |
| Publishing | Source + tag only | **Standalone `CouchHop.exe` published as a GitHub Release asset** with SHA-256 checksum, Windows version metadata (file/product version `2.3.0`), and a clean-folder standalone verification |
| Tests | 132 | 134 (restart state-persistence and re-detection regressions added; desktop version assertion updated to `2.3.0`) |

### What changed in v2.2.0

| Area | v2.1.0 | v2.2.0 |
| --- | --- | --- |
| Recovery | Resumed the old chat, then handed it off with `--fork` | **Fresh continuation:** resumes the old chat once, then starts a brand-new top-level chat seeded with compact context — because the gateway can keep refusing old/forked sessions even when new chats work |
| Context handoff | Fork cloned the full ~3,000-message history | Seed prompt built from the latest completed compaction summary, post-compaction user/assistant messages, and the latest unanswered user request (so updates like "now add LEAGUES" are not lost) |
| Stale chats & forks | Forked children could still hit the limit | Old chats are marked **stale**; legacy v2.1.0 fork children are **superseded** instead of duplicated; failed continuation chats are deleted and ignored for 1 hour |
| Guard | Two resumed attempts → fork | Resume old chat once → on free-limit immediately continue fresh; if the fresh chat is also refused, burn the IP and hop/cooldown as before |
| Session actions | Resume now / Fork & resume | **Continue fresh** (new chat with compact context) and **Retry old chat**; each session shows the continuation target, context chips, latest unanswered request excerpt, and expandable recent-message seed |
| Stats | Handed off counted forks | **Continued fresh** counts real continuation chats; old chats retired/closed shown separately |
| Visuals | Flat graphite panels | Richer layered backdrop, floating glass topbar, chamfered gradient buttons/inputs, tone-coded stat cards with icons, status-tinted session cards, dedicated handoff details panel, upgraded diagnostics/footer/modal and responsive layout |
| Tests | 109 | 132 (fresh-continuation, stale/supersede, transient ignore, API and UI regressions) |

### What changed in v2.1.0

| Area | v2.0.0 | v2.1.0 |
| --- | --- | --- |
| Interface | Browser tab at `http://127.0.0.1:42817` | Native desktop app window (`CouchHop.exe`, pywebview / Edge WebView2, chromeless app-window fallback) |
| Branding | Generic feather icon in the web UI | Chamfered amber couch-and-arrow badge in the executable icon, window/taskbar icon, header brand, and page favicon |
| Guard forks | A fork that hit the limit again could fork its own child repeatedly | One-generation fork handoff only: forks never fork again; stuck sessions are paused ~15 minutes so other chats recover; 60s guard cooldown |
| Recovery queue | Legacy records had no fork lineage | Fork lineage backfilled from OpenCode's `session_v2.fork_session_id` on the first guard tick |
| Packaging | Source-only web app | Single-file Windows desktop executable via `build-app.cmd`; `--headless` still available for server/proxy-only use |
| Tests | 95 | 109 (fork-lineage/cooldown regressions + desktop/icon/CLI tests) |

### What changed in v2.0.0

| Area | v1.5 (old openhop lineage) | v2.x CouchHop |
| --- | --- | --- |
| Runtime | C++20 GUI/CLI + Python/PyInstaller copies | One Python package plus static local UI hosted in a desktop window |
| Proxy port | `127.0.0.1:41987` | `127.0.0.1:42828` (new default, no port collision) |
| Data folder | `%LOCALAPPDATA%\couchhop` | `%LOCALAPPDATA%\CouchHop`, override with `COUCHHOP_HOME` |
| Egress choices | WARP proxy + Tor bundled | WARP, Tor SOCKS5 + NEWNYM, Custom HTTP/SOCKS5, Direct (diagnostics) |
| Detection | Log tail | OpenCode SQLite (read-only) + log tail; uses `retryAfterMs` for accurate reset times |
| Probe | Shared test chat | Brand-new archived `CouchHop probe` chat per egress, cleaned up afterwards |
| Stale blocked chat | Retry / wait | Resume once, then continue in a fresh session with compact context |
| Config safety | Rewrites OpenCode wiring directly | Explicit confirmation, timestamped backups, redacted status, restore action |
| API security | Local process | Token-authenticated, same-origin POST checks, strict CSP, no external assets or telemetry |

Git history and tags `v1.1`–`v1.5` are preserved. The old v1.5 `cpp/`, `python/`, and `assets/` trees were removed from `main` in v2.0.0; v2.1.0 added fresh brand assets under `assets/` (logo, icons, README banner, and screenshot), v2.2.0 added the fresh-continuation recovery flow and polished UI, and v2.3.0 adds the animated cockpit/telemetry pass, the restart state-persistence fix, refreshed README visuals, and the standalone `CouchHop.exe` release.

---

## Requirements

- **Windows 10/11** (primary target; filesystem discovery has POSIX fallbacks, but Windows is what is tested and supported).
- **`CouchHop.exe`** needs nothing else. Running from source needs **Python 3.11 or newer** on `PATH` (developed and tested on **Python 3.14.6**). The backend uses the standard library; the native window uses **`pywebview>=6.2,<7`** with the **Microsoft Edge WebView2 Runtime** (included with Windows 11 and current Windows 10; without `pywebview`, CouchHop falls back to a chromeless Edge/Chrome `--app` window).
- **OpenCode Desktop / CLI 2.6.x** for detection, probe, resume, continuation, and launch features. CouchHop reads `opencode.db` and `opencode.log`, and runs `opencode-cli` for recovery actions.
- **Cloudflare WARP** (`warp-cli.exe`) with a registered client for the **WARP** lane. CouchHop can switch WARP into proxy mode on `127.0.0.1:40000` when needed.
- Optional **Tor** with SOCKS5 on `127.0.0.1:9050` and control port on `127.0.0.1:9051` (control port must accept empty/null `AUTHENTICATE`).
- Optional **HTTP/HTTPS/SOCKS5 custom proxy** with optional username/password.

`curl.exe` is **not** required in v2; IP checks use Python's `urllib`.

---

## First run and taking over safely

1. Start CouchHop (`CouchHop.exe` or `couchhop.cmd`). It opens the desktop window and starts the local proxy, watcher, and guard in the background, checks the current egress IP, and scans recent OpenCode history.
2. **Protection is off by default.** Startup never stops old openhop and never changes `service.json`.
3. If OpenCode still points at old openhop's proxy, the top bar shows **OTHER PROXY** and Diagnostics shows the redacted proxy URL (credentials are never displayed).
4. When you are ready, press **Fix everything**, **Turn protection on**, or **Wire to CouchHop**. The app explains exactly what will happen and asks for confirmation.
5. On confirmation CouchHop:
   - backs up `service.json` to `%LOCALAPPDATA%\CouchHop\backups\service-<timestamp>-<ms>.json` (12 newest kept);
   - sets `HTTPS_PROXY`, `HTTP_PROXY`, `https_proxy`, `http_proxy` to `http://127.0.0.1:<proxy_port>` and `NO_PROXY`/`no_proxy` to `127.0.0.1,localhost,::1`, preserving all other keys and the service password;
   - restarts OpenCode's background service with `opencode-cli service restart` (falls back to `service start`);
   - verifies the egress IP and, for **Fix everything**, enables protection and wakes the guard.

Pressing **Pause protection**, **Remove proxy**, **Restore direct**, **Restore backup**, or **Quit** also restores or changes OpenCode wiring only after confirmation. Pausing — or quitting with **Restore OpenCode on exit** enabled (the default) — while wired removes CouchHop's proxy keys from `service.json`, restarts the OpenCode service, and leaves a backup. This returns OpenCode to a direct connection; it does not restart old openhop. Use **Restore backup** if you want the exact prior proxy configuration back. (The restore itself backs up the current file first.)

> **Backups are sensitive.** They contain the OpenCode service password and proxy environment values from `service.json`. Treat `%LOCALAPPDATA%\CouchHop\backups` as private and never commit it. CouchHop redacts proxy credentials and secret-looking values in its events/log, and never prints `service.json` contents.

---

## How CouchHop works

### Local proxy and egress lanes

OpenCode sends HTTP/HTTPS traffic to CouchHop's local proxy on `127.0.0.1:42828`. The proxy supports `CONNECT` tunnels and plain HTTP proxy requests. It resolves the active upstream per connection, so switching lanes applies immediately without restarting OpenCode.

| Lane | Upstream | Rotation | Notes |
| --- | --- | --- | --- |
| **Cloudflare WARP** | `127.0.0.1:40000` WarpProxy (HTTP) | `warp-cli tunnel rotate-keys`, `endpoint reset`, reconnect | CouchHop verifies WARP is connected in WarpProxy mode; if not, it configures `proxy port 40000`, `mode proxy` (switching tunnel protocol to MASQUE if required), and reconnects. All traffic on this lane goes through WarpProxy. |
| **Tor** | `127.0.0.1:9050` SOCKS5 | `SIGNAL NEWNYM` on control port `127.0.0.1:9051` | Requires Tor already running. CouchHop detects it (including a bundled Tor already installed by old openhop) and uses it. |
| **Custom proxy** | `http://`, `https://`, or `socks5://` host:port | None | Optional username/password. Stored in CouchHop's local `settings.json`; credentials are redacted in UI diagnostics. |
| **Direct** | No proxy | None | Uses your normal connection. Intended for diagnostics only; selecting it asks for confirmation. |

Egress IP checks go through the local proxy to `https://www.cloudflare.com/cdn-cgi/trace`, falling back to `https://api.ipify.org?format=json`. The Cloudflare result provides `warp`, `colo`, and `loc` metadata. On the WARP lane, a trace that does not confirm `warp=on` raises a leak warning in the UI.

### Detection: SQLite + log

`OpenCodeWatcher` monitors OpenCode without modifying its database or log:

- Opens `opencode.db` in SQLite **read-only** mode (`mode=ro`).
- On startup, scans the last two hours of assistant messages for recovery context using `session_v2` and `session_message`, then tracks new rows by `seq`. History-scan findings are surfaced as blocked history but never treated as a live limit and never burn the current IP.
- Polls new messages every ~2 seconds and detects `provider.free-limit` / free-limit errors, reading `retryAfterMs` (or `retry_after_ms`) to compute the accurate reset time. If no retry value exists, the fallback is the next **00:05 UTC** (conservative daily reset margin).
- Tails `opencode.log` from its current end for free-limit lines with a session ID, supplementing the database.
- Ignores archived sessions, CouchHop's own probe chats, old openhop probe chats (`IP test`, `openhop` IP-test folders), stale errors for already-resolved sessions, chats already superseded by a continuation, and transient continuation sessions that failed and were deleted.

### Guard loop

The guard wakes when the watcher sees a live free-limit error, on a 2-second tick, or when nudged. With **Protection** on:

1. **Egress health:** verifies the selected lane is available and refreshes the IP (cached for `ip_refresh_seconds`, default 90s). If WARP is selected and unavailable, it tries to prepare WARP.
2. **Burn list first:** if the current IP is marked spent, it does not touch real chats. With **Auto-hop** on and a rotatable lane (WARP/Tor), it rotates immediately. If the spent-IP streak reaches **Spent IPs before a 60s cooldown** (default 3), it pauses hops for 60 seconds and resets the streak. On non-rotatable lanes it backs off and waits.
3. **Blocked sessions:** picks the earliest-due blocked session. If **Auto-resume** is off, it just watches.
4. **Fresh quota probe (once per egress IP):** when **Probe first** is on, CouchHop chooses a model (Settings → loaded model, otherwise the latest `--model` in the OpenCode CLI log, otherwise the blocked session's model) and runs a brand-new archived chat titled `CouchHop probe` asking for `OK`, through the local proxy.
   - **Works:** resets the spent-IP streak and stores the probe verdict.
   - **Spent:** burns the current IP until its reset time, then auto-hops or cools down.
   - **Inconclusive:** logs a warning and tries the real session directly.
   - Probe chats are excluded from recovery and deleted after the test by default (`probe_cleanup`). Probe output is kept in `probe/last_probe.log`.
5. **Resume, then continue fresh:** runs `opencode-cli run --format json --session <sid> --model <model> continue` with proxy environment variables injected, and verifies delivery by looking for the new user message in SQLite. Output is kept in `resume/`.
   - **Why not fork:** `--fork` clones the entire old history, but the free-tier gateway can keep refusing old/imported/forked sessions even while a brand-new session on the same IP works. So CouchHop does not fork as its recovery path.
   - **One resume try:** if the egress probe worked, the IP is not burned when the old chat still reports a free limit; the old chat is marked **stale** and CouchHop immediately creates a **fresh continuation chat**.
   - **Compact context seed:** the new top-level session is created with `opencode-cli run --format json --title "<title> · continued" --model <model> <seed prompt>` in the original directory. The seed combines the latest completed `compaction.summary`, the post-compaction user/assistant messages, and the latest non-`continue` unanswered user request. The fresh chat is asked to acknowledge the context and restate the pending request without using tools or starting work yet.
   - **Legacy forks:** fork children created by v2.1.0 are superseded (never duplicated): they are hidden from the active queue, marked with the continuation target, and ignored by the guard.
   - **Failed continuations:** if the fresh chat also hits the free limit, that temporary session is deleted and remembered as transient for 1 hour so it never re-enters the queue; the IP is burned until the session's reset time (or next 00:05 UTC) and the guard hops or cools down. The stale old chat is reset if neither a working probe nor a prior stale state proved the old chat itself is refused.
6. **Other errors:** schedules a retry and keeps watching.

Manual controls in the app:

- **Hop now:** WARP/Tor only; a manual hop tries up to two rotations and rejects an unchanged or already-burned IP.
- **Test quota:** runs a fresh probe chat on demand and updates the probe/burn state.
- **Check IP:** forces an immediate egress check.
- **Continue fresh / Retry old chat / Dismiss:** per-session actions. **Continue fresh** builds compact context and starts a new continuation chat immediately; **Retry old chat** tries resuming the original chat once more. Manual actions still record results, stats, and handoffs.

---

## The desktop app and UI

Warm dark amber (`#f2b318`), graphite (`#151619` / `#1d1f23`), cream (`#ecebe4`), Inter + Bahnschrift, chamfered panels, and status pills — all served locally with no CDN or external fonts, inside a **1320×900** native app window (minimum 1020×680, dark `#151619` background, resizable, no browser chrome). The header and window/taskbar icon use the chamfered couch-and-arrow badge; the footer reads **Local only · Desktop app**.

The v2.2.0 visual pass kept the same brand but added depth and clearer hierarchy: a layered radial/dot/grid backdrop, a floating glass topbar with amber accent lines, chamfered gradient buttons and inputs, tone-coded stat cards with icons and top accent strips, status-tinted session cards with a dedicated stale state, a structured handoff details box (continuation target, context chips, unanswered request excerpt, expandable message seed), and upgraded diagnostics, modal, toast, footer, route map, and responsive layouts. The topbar un-sticks below 980px.

The v2.3.0 pass builds on it without changing the brand: a slow drifting aurora glow behind the grid, a **cockpit rail** in the topbar (guard beacon + state, blocked queue, proxy request count, active lane), a **live local-proxy telemetry** block inside Protection (requests/in-flight, data moved up/down, proxy errors, uptime), faint ghost icons and accent feet on stat cards, a live event badge in Activity, tile-backed route-node icons with hover lift, sheen on primary/amber buttons, and higher-contrast text labels.

- **Protection** — master switch, lane selector, current egress IP with WARP metadata, Hop now / Test quota / Check IP, and live local-proxy telemetry.
- **Guard** — blocked count, quick toggles (Auto-resume, Probe first, Auto-hop), current state, next action, last tick, spent-IP streak, last probe, Nudge guard / Settings.
- **Stat cards** — blocked sessions, resolved, **Continued fresh** (actual continuations with old chats retired/closed), egress hops, free probes.
- **Sessions** — recovery queue with status badges (`Blocked`, `Stale chat`, `Resumed`, `Continued`), model, attempt/continuation counts, reset/next-try times, per-session **Continue fresh** and **Retry old chat** actions, and handoff details. Stale chats show the continuation target and the compact context that was carried over; superseded legacy forks are shown in a muted info state.
- **Activity** — live event feed, newest first, mirrored to `couchhop.log`.
- **Egress route** — visual path from OpenCode → local proxy → selected lane → Internet, plus lane readiness and Configure/Repair actions.
- **Diagnostics** — WARP, Tor, OpenCode CLI/service/Desktop, wiring status, backups, local proxy stats, database/log discovery, and folder shortcuts.
- **Settings** — probe model, custom proxy URL, recovery toggles, timeouts, max spent IPs before cooldown, IP refresh interval.

Sensitive actions (turning protection on when rewiring, disabling protection, switching to Direct, removing/restoring proxy config, quitting) open a confirmation dialog first.

---

## Runtime data and settings

Default folder: **`%LOCALAPPDATA%\CouchHop`** (override `COUCHHOP_HOME`).

| Path | Contents |
| --- | --- |
| `settings.json` | Validated settings (including custom proxy URL; may contain credentials) |
| `state.json` | Protection state, current IP cache, burn list, blocked/stale sessions, continuation handoffs, transient failed sessions (ignored for 1h), guard state, stats |
| `couchhop.log` | Redacted event log; rotates at 2 MB to `couchhop.log.1` |
| `backups/` | `service-<timestamp>-<ms>.json` copies of OpenCode `service.json` (12 newest; sensitive) |
| `probe/` | `last_probe.log` from the newest fresh quota probe |
| `resume/` | Per-attempt `opencode-cli run` output logs for resumes and fresh continuations |
| `window-profile/` | Isolated profile used only by the chromeless Edge/Chrome fallback window |

Settings keys and defaults:

| Key | Default | Meaning |
| --- | --- | --- |
| `lane` | `warp` | `warp`, `tor`, `custom`, or `direct` |
| `custom_proxy` | `""` | Custom proxy URL; required before selecting Custom |
| `warp_proxy_port` | `40000` | Local WARP WarpProxy port |
| `tor_socks_port` | `9050` | Tor SOCKS5 port |
| `tor_control_port` | `9051` | Tor control port for NEWNYM |
| `auto_resume` | `true` | Deliver `continue` to blocked chats automatically |
| `probe_before_resume` | `true` | Test fresh quota with a probe chat before touching real chats |
| `auto_hop_idle` | `true` | Rotate WARP/Tor when the current IP is spent |
| `probe_model` | `""` | Optional model override for probes; blank auto-detects |
| `probe_timeout` | `45` | Seconds for a probe run (10–180) |
| `resume_timeout` | `60` | Seconds for a resume/continuation run (15–240) |
| `max_hops_without_success` | `3` | Spent IPs in a row before a 60s cooldown (1–10) |
| `restore_direct_on_exit` | `true` | Remove CouchHop proxy wiring and restart OpenCode when CouchHop quits while wired |
| `ip_refresh_seconds` | `90` | Egress IP cache lifetime (15–3600) |
| `probe_cleanup` | `true` | Delete the temporary probe chat after each test |
| `ui_port`, `proxy_port` | `42817`, `42828` | Default listener ports; override per launch |

State housekeeping: expired burn entries are pruned, finished sessions older than 24 hours are removed on startup, transient failed continuation sessions are forgotten after 1 hour, and hop/handoff history is capped at 50 entries each.

---

## Security and privacy

- **Local bind only:** UI/API listens on `127.0.0.1:42817`; proxy listens on `127.0.0.1:42828`. The desktop window is just a local WebView2/app-window view onto that same token-authenticated API — there is no remote content.
- **Per-process UI token:** a random 32-character token is generated each start, embedded in the page's `couchhop-token` meta tag, and required as `X-CouchHop-Token` for every `/api/*` endpoint except `/api/health`. The token changes on restart, so stale windows/tabs show a reload prompt.
- **POST protection:** rejects cross-origin `Origin` headers, requires the header token, limits POST bodies to 64 KiB, and requires a JSON object.
- **Strict headers:** `Content-Security-Policy` with no inline scripts/styles and no external resources, plus `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store`.
- **No telemetry** and no external UI assets/fonts. The only outbound requests are the egress IP checks and whatever OpenCode sends through the proxy.
- **Read-only OpenCode DB:** SQLite connections use URI `mode=ro`. CouchHop only writes `service.json` during explicit wiring/restore actions, and always backs it up first. `service.json` contents (password/env) are never exposed by the API; proxy URLs in status are credential-redacted.
- **Logging redaction:** URLs with embedded credentials and secret-like `password=`, `token=`, `secret=`, `api_key=`, `authorization=` values are redacted before events are stored or returned.
- **Local trust caveat:** the local proxy itself has no client authentication, so any process on the same machine can use `127.0.0.1:42828` while CouchHop runs. Do not expose these ports through port forwarding or bind them to a LAN interface. `settings.json` stores a custom proxy URL as entered (which may include credentials); protect your data folder accordingly.

---

## Tests

The suite covers URL parsing/redaction, settings persistence/validation (including state reload of sessions/burned/transient maps), proxy tunneling and upstream SOCKS5/HTTP authentication, WARP/Tor/custom/direct lane logic, SQLite/log watchers, full guard state transitions (including fresh-continuation, stale/supersede, transient-ignore, cooldown, and restart re-detection regressions), compact-context seed building, probe/resume/continuation handoff, `service.json` wiring/backups/restoration, server auth/CSP/endpoints, and the desktop host/icon/CLI defaults — using temporary environments and local fake servers; no real WARP, Tor, or OpenCode needed.

```bat
py -3 -m unittest discover -s tests -t .
```

Expected: **134 tests pass** (about 55 seconds on Windows).

---

## Project layout

```text
CouchHop/
  CouchHop.exe            Built desktop executable (gitignored)
  build-app.cmd           One-step PyInstaller build for CouchHop.exe
  couchhop.cmd            Console launcher (py -3 or python)
  launch.pyw              Console-free desktop launcher (pythonw / double-click)
  version_info.txt        Windows version resource (file/product version 2.3.0) for PyInstaller
  pyproject.toml          Packaging metadata; pywebview>=6.2,<7 for the native window
  README.md
  LICENSE                 MIT
  assets/
    couchhop.svg          Chamfer couch-and-arrow vector mark
    couchhop.ico          Multi-size Windows icon (16–256)
    couchhop.png          App icon raster
    couchhop-512.png / couchhop-1024.png
    screenshot.png        Framed README hero (demo data, documentation IPs)
    banner.png            README promo banner
    shot-recovery.png     README composite: sessions queue + live feed
    shot-routing.png      README composite: egress route + recovery pipeline
    shot-diagnostics.png  README composite: system diagnostics
  src/couchhop/
    __main__.py           Entry point: desktop window by default, attach-to-existing, headless mode
    desktop.py            Native pywebview / Edge WebView2 window host + app-window fallback, icon lookup
    app.py                Orchestration, burn list, probe/resume, fresh continuation, legacy-fork supersede, snapshot
    guard.py              Auto recovery state machine, resume-once-then-continue, cooldown scheduling
    watcher.py            Read-only SQLite + log watcher
    opencode.py           Discovery, service.json wiring/backups, probe/resume, compact-context continuation seed, launch
    egress.py             WARP, Tor NEWNYM, custom proxy, direct, IP checks
    proxy.py              Local HTTP/CONNECT proxy with HTTP/SOCKS5 upstreams
    server.py             Token-auth local JSON API + static UI server
    events.py             Event bus + rotating redacted log
    settings.py           Settings/state persistence and validation
    paths.py              Discovery of CouchHop/OpenCode/WARP/Tor paths
    util.py               JSON/atomic writes, command runner, redaction, HTTP proxy GET
    web/
      index.html          UI shell with CSP-compatible external assets + inline brand mark
      app.css             Warm dark-amber theme
      app.js              Vanilla JS UI (polling, confirmations, actions)
      favicon.svg         Chamfer couch-and-arrow favicon
      couchhop.ico        Window/header icon bundled in the package
  tests/
    support.py            Temp env, OpenCode SQLite fixtures, fake servers
    test_desktop.py       Desktop host, icon assets, CLI defaults, attach/headless behavior
    test_guard.py
    test_opencode.py
    test_proxy.py
    test_server.py
    test_util_egress.py
    test_watcher_app.py
```

---

## Building the Windows executable

Use the helper:

```bat
build-app.cmd
```

It runs the equivalent of:

```bat
py -3 -m pip install "pywebview>=6.2,<7" pyinstaller
py -3 -m PyInstaller --noconfirm --clean --onefile --windowed --name CouchHop ^
  --icon "assets\couchhop.ico" --version-file "version_info.txt" --paths src ^
  --add-data "assets\couchhop.ico;assets" --add-data "src\couchhop\web;couchhop\web" ^
  --collect-all webview launch.pyw
copy /y dist\CouchHop.exe CouchHop.exe
```

The result is a windowed, single-file `CouchHop.exe` with the chamfer icon embedded as its executable, taskbar, and window icon, plus Windows version metadata (`FileVersion` / `ProductVersion` `2.3.0`). Only runtime files are bundled — the README banner and screenshots stay out of the executable.

---

## Troubleshooting

- **Window shows a browser tab instead of an app window:** install `pywebview` (`py -3 -m pip install "pywebview>=6.2,<7"`) and make sure Microsoft Edge WebView2 Runtime is installed. `CouchHop.exe` already bundles both pywebview and its WebView2 loader; without WebView2 it falls back to a chromeless Edge/Chrome `--app` window.
- **Desktop window does not open:** check that Edge WebView2 Runtime or Edge/Chrome is installed, or run with `--headless` and open `http://127.0.0.1:42817/` manually. Startup errors are printed to the console when launched with `couchhop.cmd` / `python -m couchhop`.
- **App shows OTHER PROXY:** expected when OpenCode still points at old openhop (`http://127.0.0.1:41987`). CouchHop leaves it alone until you confirm **Fix everything** / **Turn protection on** / **Wire to CouchHop**.
- **WARP lane not ready:** check `warp-cli status` and `warp-cli settings`. CouchHop needs WARP connected in **WarpProxy** mode on the configured port (default 40000); **Repair WARP** in the app tries to fix mode/protocol and reconnect.
- **Tor lane unavailable:** start Tor and confirm `127.0.0.1:9050` is listening. Hopping via Tor also needs control port `127.0.0.1:9051` with empty/null authentication enabled.
- **Custom lane rejected:** enter a valid `http://`, `https://`, or `socks5://` URL in Settings or the Custom dialog before selecting it. Custom proxies cannot be auto-rotated.
- **No model for a quota probe:** set **Probe model** in Settings (for example `opencode/deepseek-v4.1-flash-free#max`) or make sure OpenCode has recently run with `--model` so the CLI log contains one, or have a blocked session with a known model.
- **Service restart failed after wiring:** the save and backup still succeeded. Restart OpenCode Desktop or its service manually; the app reports this as a warning.
- **OpenCode not detected:** use **Launch OpenCode** or verify the CLI/Desktop/DB/log paths in Diagnostics. Paths can be overridden with the environment variables listed above.
- **A chat keeps hitting the free limit:** that usually means the current egress is spent, or the old chat itself is being refused while fresh sessions work. Check **Test quota** / **Hop now**; if a probe succeeds but the old chat still reports a limit, press **Continue fresh** (the guard does this automatically after one failed resume) to start a new chat with compact context. Legacy fork children are superseded rather than duplicated.
- **A stale window says "Session token expired":** reload/close and reopen the window (or launch `CouchHop.exe` again); each CouchHop start uses a new local token.

---

## Versioning and publishing

- Version: **2.3.0** in `src/couchhop/__init__.py`, `pyproject.toml`, and `version_info.txt`.
- Git tag: **`v2.3.0`**.
- GitHub Release **`v2.3.0`** attaches the standalone `CouchHop.exe` and `CouchHop.exe.sha256`.
- The desktop app, branding, and v2.1.0 fork-lineage fix were published over the v2.0.0 tree on `main`; v2.2.0 added fresh-continuation recovery and the polished UI, and v2.3.0 adds the animated cockpit/telemetry visual pass and standalone exe release while preserving all earlier commits and tags (`v1.1`–`v1.5`, `v2.0.0`, `v2.1.0`, `v2.2.0`).
- Never commit `%LOCALAPPDATA%\CouchHop`, `service.json`, backups, probe/resume logs, proxy credentials, or local build outputs (`CouchHop.exe`, `dist/`, `build/`, `*.spec`).

## License

MIT © 2026 YOGUMMY. See [LICENSE](LICENSE).
