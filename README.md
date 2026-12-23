# CouchHop v2.4.3

![CouchHop — OpenCode control center for Windows](assets/banner.png)

**CouchHop** is a native Windows control center for OpenCode 2.6.x. When a free-tier limit interrupts a chat, CouchHop rotates the egress path, verifies fresh quota with a temporary probe chat, and continues the work in a new session seeded with compact context. It can run quietly in the notification area, start with Windows, and announce every limit, hop, probe, and recovery with tray balloons and an in-app notification center.

The v2.4.3 interface opens on a calm **Overview** and keeps the full control room one click away under **Advanced**, wrapped in a deep purple theme and a rounded frameless Windows window.

Inspired by **openhop**. Made by **[YOGUMMY](https://github.com/YOGUMMY)**.

[![Download CouchHop.exe v2.4.3](https://img.shields.io/badge/download-CouchHop.exe%20v2.4.3-9b74ff?style=flat-square)](https://github.com/YOGUMMY/couchop/releases/tag/v2.4.3)
![Version](https://img.shields.io/badge/version-2.4.3-9b74ff?style=flat-square)
![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-21192f?style=flat-square)
[![License](https://img.shields.io/badge/license-MIT-21192f?style=flat-square)](LICENSE)

![CouchHop Simple view on Windows](assets/screenshot.png)

## Download

Download **`CouchHop.exe`** and the optional checksum from the [**v2.4.3 GitHub Release**](https://github.com/YOGUMMY/couchop/releases/tag/v2.4.3).

`CouchHop.exe` is a self-contained, single-file Windows app: Python, `pywebview`, the local UI, proxy, watcher, guard, tray, notifications, and OpenCode integration are all bundled. No Python install or repository download is required.

1. Download `CouchHop.exe` (and optionally `CouchHop.exe.sha256`).
2. Place it in any folder and run it.
3. The CouchHop desktop window opens, a tray icon appears, and the local API, proxy, watcher, and guard start.

> **SmartScreen:** the executable is not code-signed, so Windows may show a SmartScreen prompt on first launch. Choose **More info → Run anyway**.

Optional checksum verification in PowerShell:

```powershell
Get-FileHash .\CouchHop.exe -Algorithm SHA256
Get-Content .\CouchHop.exe.sha256
```

- **Already running?** Launching `CouchHop.exe` again opens another window attached to the existing backend. Launching with `--background` while an instance is already running exits quietly.
- **Close to tray:** closing the window hides CouchHop to the notification area when **Keep running in the background** is on. Click the tray icon to reopen, or right-click it for **Open**, **Settings**, and **Quit**.
- **No window:** run `CouchHop.exe --headless` to run only the API, proxy, watcher, and guard (no tray icon, no startup entry changes).
- **Build it yourself:** see [Build from source](#build-from-source).

## What's new

### v2.4.3

- **CouchHop logo now appears in Microsoft Edge downloads.** The 16–128px icon frames are stored as uncompressed 32-bit BMP/DIB entries while the 256px frame stays PNG, so Edge's fileicon service renders the purple CouchHop mark in the downloads page and flyout instead of the generic executable icon. Chrome and Explorer rendering are unchanged.
- **Smooth, genuinely transparent rounded corners.** The window no longer uses a `SetWindowRgn` cutout or an SVG outline stroke, which produced stair-stepped arcs and a visible rim. CouchHop now uses Windows 11's native DWM corner rounding (`DWMWCP_ROUND`) with the system border and Mica backdrop disabled, so all four corners are anti-aliased alpha cutouts with no edge line. The title bar stays square inside the DWM clip to avoid a second CSS arc, and the violet accent lines start clear of the curve.
- **Everything from v2.4.2 preserved.** No maximize, custom title bar, docked Overview controls, tray and background running, notifications, startup, recovery, and OpenCode wiring/state are untouched.
- **Quality:** 210 tests pass; rebuilt standalone `CouchHop.exe` with Windows version metadata (`2.4.3`).

### v2.4.2

- **Round corners are now truly transparent in the desktop app.** pywebview's dark-theme setup enables the Windows 11 Mica system backdrop, which painted the WinUI backdrop colour (`#202020` dark / `#F3F3F3` light) behind the window region cutout — the dark square patch outside each rounded corner. CouchHop now disables the system backdrop (`DWMWA_SYSTEMBACKDROP_TYPE = DWMSBT_NONE`), re-asserts its DWM chrome on resize and Windows theme changes, and keeps the native rounded region and violet SVG frame as the only silhouette.
- **Quality:** 210 tests pass; rebuilt standalone `CouchHop.exe` with Windows version metadata (`2.4.2`).

### v2.4.1

- **Rounded frameless desktop window.** The native window region and the in-app SVG frame now share matching 18px rounded corners, replacing the slanted chamfered outline. DWM's own corner rounding and 1px border are suppressed so no second dark rim appears outside the violet frame edge. The custom title bar carries the CouchHop mark, wordmark, rule, **OPENCODE CONTROL CENTER** subtitle, a version chip, and only **minimize** and **close** controls. Maximize, double-click-to-maximize, fullscreen, and Windows snap-to-top are disabled.
- **Docked overview controls.** In the desktop app the protection and wiring pills plus the **Overview / Advanced** switch dock into the top-right of the Overview hero card, and the notification bell moves to the bottom-right of the Overview panel. The empty top row is gone, the duplicated in-page brand is hidden while the title bar is active, the footer gap is tightened, and scrollbars are hidden app-wide while wheel, touch, and keyboard scrolling still work.
- **Browser fallback preserved.** Opening the local URL in a normal browser keeps the in-page brand, top-bar pills, view switch, and bell, with no window frame or resize handles.
- **Quality:** 210 tests pass; rebuilt standalone `CouchHop.exe` with Windows version metadata (`2.4.1`).

### v2.4.0

- **Simple by default, Advanced on demand.** The app now opens on a custom **Overview** built around what matters day to day: protection state in plain language, route / egress IP / auto-recovery / session facts, three primary actions (**Launch OpenCode**, **Hop now**, **Fix everything**), protection essentials switches, a recent-activity feed, and a single link into the full control room. The simplified / advanced split is inspired by openhop, with its own layout and styling.
- **Advanced view keeps everything.** Toggle **Overview / Advanced** in the top bar; the choice is remembered locally on the device. The Advanced control room brings back the live cockpit rail (guard, queue, proxy, lane) and every detailed panel: Protection with proxy telemetry, Guard, Stats, Sessions, Activity, Egress route, Diagnostics, Notifications, and Settings. A **Back to overview** link sits at the top.
- **Darker purple theme.** Deep aubergine surfaces (`#110d19`), violet accent (`#9b74ff`), and lavender-white text (`#f5f1fc`) replace the old orange/amber palette across the app UI, brand mark, icons, favicon, tray icon, window background, and the README and GitHub visuals. Former amber styles map to violet so nothing is left half-recoloured.
- **Fixes and polish.** Session and activity scroll lists keep full-height cards instead of compressing and clipping handoff content; long diagnostic paths wrap at separators; offline and shutdown states populate the Overview notice as well.
- **Quality:** 209 tests pass; rebuilt standalone `CouchHop.exe` with Windows version metadata (`2.4.0`).

### v2.3.2 highlights

- **Notification center + tray balloons.** A bell in the top bar shows unread alerts and opens a filterable feed of recent limits, recovery actions, probes, egress hops, protection changes, and system issues. Tray balloons and in-app toasts announce important events even while the window is hidden or closed.
- **Runs in the background and starts with Windows.** **Settings → Background & notifications** toggles control **Start with Windows**, **Keep running in the background**, and **Notifications**, with live tray/window/startup status chips.
- **Smarter automatic free-limit recovery.** Monotonic SQLite `rowid` cursor and complete-line log tailing; 120-second, egress-IP-scoped probe results; reopened handed-off chats; one old-chat retry on fresh egress before a fresh continuation; live CLI processes left running after a successful resume.
- **Coloring polish and quality.** Higher-contrast muted/dim text and clearer bell, badge, notification, chip, and settings-status styles; 209 tests.

### v2.3.1 highlights

- Added **"Inspired by openhop"** and **"Made by YOGUMMY"** credits to the app footer, README, and repository description.
- The **"Made by YOGUMMY"** footer link opens `https://github.com/YOGUMMY` in the default browser through the token-protected, allowlisted `POST /api/open-link` endpoint.
- Rewrote the README for direct, practical documentation and clarified the license section.

### v2.3.0 highlights

- **Cockpit rail** in the top bar: live guard state, blocked queue, proxy requests, and active lane.
- **Live proxy telemetry** in Protection: requests, in-flight count, bytes up/down, errors, and uptime.
- **Restart-safe state:** handed-off sessions, burned IPs, probe results, and handoff history survive restarts without re-queuing old chats.
- **Standalone release:** `CouchHop.exe` with a SHA-256 checksum and Windows version metadata.

## A look inside

All screenshots use demo data and documentation IP ranges.

**Simple by default.** The Overview shows whether OpenCode is protected, where traffic is going, and the switches that matter day to day — without the dashboard clutter.

![CouchHop Simple overview with protection status, primary actions, protection essentials, and recent activity](assets/screenshot.png)

**Advanced when you need it.** Switch to the full control room for the cockpit rail, proxy telemetry, guard details, live stats, recovery queue, activity log, egress lanes, and diagnostics.

![CouchHop Advanced view with the cockpit rail, Protection panel with live proxy telemetry, Guard panel, and stats cards](assets/shot-advanced.png)

**Notifications and background controls.** Tray balloons and toasts announce important events while the window is hidden; the bell keeps the latest alerts with category filters and read state.

![Notifications modal with recovery alerts beside the Background & notifications settings section](assets/shot-notifications.png)

**Recovery queue and activity feed.** Retired chats link to their fresh continuation, showing the carried context and latest unanswered request.

![Sessions panel with a handed-off chat and continuation details beside the live Activity feed](assets/shot-recovery.png)

**Egress route and recovery pipeline.** OpenCode uses one local proxy in front of four egress lanes; the guard runs the same detect → probe → hop → continue flow after every free limit.

![Egress route panel showing OpenCode, the CouchHop proxy, Cloudflare WARP, and Internet, beside the automated recovery card](assets/shot-routing.png)

**Diagnostics and privacy.** Live checks for WARP, Tor, OpenCode CLI/service/Desktop, desktop/tray/startup state, proxy wiring, backups, local proxy stats, and database/log discovery — backed by a local-only, token-authenticated design.

![Diagnostics panel with green checks beside a Private by design card](assets/shot-diagnostics.png)

## Requirements

| Component | Requirement |
| --- | --- |
| **OS** | Windows 10 or 11 |
| **Standalone exe** | None beyond Windows; Edge WebView2 Runtime is included with Windows 11 and current Windows 10 |
| **From source** | Python 3.11+ (tested on 3.14); `pywebview>=6.2,<7` for the native window |
| **OpenCode** | Desktop / CLI 2.6.x for detection, probes, continuation, and launching |
| **WARP lane** | Cloudflare WARP (`warp-cli.exe`) with a registered client |
| **Tor lane** | Tor SOCKS5 on `127.0.0.1:9050` and control port on `127.0.0.1:9051` (empty/null auth) |
| **Custom lane** | Optional HTTP, HTTPS, or SOCKS5 proxy with optional credentials |

If `pywebview` is unavailable, CouchHop falls back to a chromeless Edge or Chrome `--app` window. If neither browser is available, use `--headless`.

## How it works

CouchHop operates locally on ports **42817** (UI/API) and **42828** (proxy), using **`%LOCALAPPDATA%\CouchHop`** for data.

### Recovery pipeline

1. **Detect.** The watcher reads OpenCode's SQLite database in read-only mode using a monotonic `rowid` cursor and tails `opencode.log` line by line (keeping partial lines until a newline arrives). At startup it scans the last two hours of free-limit rows. It recognizes `provider.free-limit` errors and reads `retryAfterMs` to schedule the reset time; without a retry value it uses the next 00:05 UTC.
2. **Probe.** When enabled, CouchHop opens a temporary archived chat titled `CouchHop probe` through the selected egress lane and asks for `OK`. The chat is deleted afterward by default. A passing probe resets the spent-IP streak; a refused probe marks the egress IP as spent. A cached probe is only trusted for 120 seconds, for the same egress IP, and with a valid `works` / `spent` / `unknown` verdict.
3. **Hop.** On WARP or Tor, a spent IP triggers rotation to a fresh egress IP. After 3 spent IPs in a row (configurable), CouchHop pauses hopping for 60 seconds. Custom and Direct lanes are not rotatable.
4. **Retry, then continue fresh.** CouchHop tries the old chat once on fresh egress. If that retry also reports a free limit even though the probe just passed, CouchHop burns the egress IP, hops again, and retries the same chat once more. If the old chat is still refused, it is marked **stale** and a new top-level session is created with compact context: the latest compaction summary, post-compaction messages, and the latest unanswered user request. Legacy fork children from v2.1.0 are superseded, never duplicated. A previously handed-off or resolved chat reopens automatically when OpenCode records a newer free-limit error for it.
5. **Fallback.** If the fresh continuation is also refused, it is deleted, remembered as transient for one hour, and the IP is burned until its reset time. The guard then hops or cools down.
6. **Keep the resumed run alive.** When a resume or continuation succeeds, CouchHop leaves the working OpenCode CLI process running so generation continues. Spent, unknown, or timed-out runs are cleaned up.

Manual controls: **Hop now**, **Test quota**, **Check IP**, **Continue fresh**, **Retry old chat**, and **Dismiss**.

### Background, tray, and notifications

- **Tray icon.** The native Windows notification-area icon stays available while the window is hidden. Left-click opens the control center; right-click offers **Open CouchHop**, **Settings**, and **Quit**.
- **Close to tray.** With **Keep running in the background** enabled, closing the window hides it while the proxy, watcher, guard, and tray keep working. Turn the setting off and closing the window exits normally.
- **Start with Windows.** When **Start with Windows** is on, CouchHop keeps a `CouchHop` value in `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` that launches the app with `--background`. If the entry cannot be updated, the setting change is rolled back and a warning is logged and shown in notifications. Headless runs and `--home` test runs do not touch the startup entry.
- **Notifications.** The notification center captures meaningful events into a bounded in-memory feed (newest 80), assigns unread state, applies per-rule dedupe cooldowns, and forwards selected alerts to the tray as balloons. Native trays are burst-limited to 4 balloons per 10 seconds; every matching event still lands in the in-app feed. The bell shows an unread badge (and an unread count in the tab title), opens the feed with category filters, and supports marking read or clearing history. Notification history is session-only and is not written to disk.
- **What is announced.** Free limits, fresh probe results, egress hops and IP checks, old-chat resumes, fresh continuations, recovery failures, OpenCode wiring/restore, protection changes, startup/IP warnings, WARP readiness, and guard/proxy errors. Routine progress lines and noisy loopback messages are filtered out.

### Egress lanes

OpenCode sends HTTP/HTTPS traffic to CouchHop's local proxy on `127.0.0.1:42828`. The proxy supports `CONNECT` tunnels and plain HTTP requests, resolving the active upstream per connection so lane changes apply immediately.

| Lane | Upstream | Rotation | Notes |
| --- | --- | --- | --- |
| **Cloudflare WARP** | `127.0.0.1:40000` WarpProxy (HTTP) | `warp-cli tunnel rotate-keys`, endpoint reset, reconnect | CouchHop verifies WarpProxy mode and configures it when needed |
| **Tor** | `127.0.0.1:9050` SOCKS5 | `SIGNAL NEWNYM` on `127.0.0.1:9051` | Requires an existing Tor process |
| **Custom** | `http://`, `https://`, or `socks5://` host:port | None | Optional credentials stored in local `settings.json` |
| **Direct** | No proxy | None | Normal connection; intended for diagnostics |

Egress IP checks go through the local proxy to `https://www.cloudflare.com/cdn-cgi/trace`, falling back to `https://api.ipify.org?format=json`. On the WARP lane, a result that does not confirm `warp=on` raises a leak warning.

### Safe coexistence

- CouchHop starts with protection **off** and does not edit `service.json` at startup.
- Old openhop can keep running on `127.0.0.1:41987`; CouchHop does not stop it or take over its ports.
- Wiring changes only happen after explicit confirmation in the app.

## Using CouchHop

1. Start CouchHop. It opens the desktop window on the **Overview**, adds the tray icon, starts the local proxy, watcher, and guard, checks the current egress IP, and scans the last two hours of OpenCode history. If launched with `--background` (or from the Windows startup entry) and background mode is enabled, the window starts hidden in the tray.
2. If OpenCode still points at old openhop, the top bar shows **OTHER PROXY** and the Advanced Diagnostics panel displays the redacted proxy URL. Nothing is changed automatically.
3. Press **Fix everything** (available in both views), **Turn protection on**, or **Wire to CouchHop** when ready.
4. On confirmation, CouchHop backs up `service.json`, sets `HTTPS_PROXY`, `HTTP_PROXY`, `https_proxy`, and `http_proxy` to `http://127.0.0.1:<proxy_port>`, sets `NO_PROXY` / `no_proxy` to `127.0.0.1,localhost,::1`, restarts the OpenCode service, and verifies the egress IP.
5. Pausing protection, restoring direct mode, restoring a backup, or quitting while wired also requires confirmation. With **Restore OpenCode on exit** enabled (default), quitting while wired removes CouchHop's proxy keys and restarts the OpenCode service. Closing the window to the tray does **not** quit or restore OpenCode.
6. To exit completely while the window is hidden, right-click the tray icon and choose **Quit** (or open the window and use **Quit** in the footer).

**Backups are sensitive.** `%LOCALAPPDATA%\CouchHop\backups` contains copies of `service.json`, including its service password and proxy environment. Keep it private and never commit it.

### Interface

The app has two views, switched with the **Overview / Advanced** control. CouchHop remembers your last choice locally (`localStorage`) and defaults to Overview on a fresh install.

| View / Panel | Purpose |
| --- | --- |
| **Title bar (desktop)** | CouchHop mark and wordmark, **OPENCODE CONTROL CENTER** subtitle, version chip, minimize and close only (no maximize/fullscreen) |
| **Overview dock** | In the desktop app, the protection and wiring pills and the Overview / Advanced switch sit in the top-right of the hero card; the notification bell with unread badge sits at the bottom-right of the Overview panel |
| **Top bar (Advanced / browser)** | In Advanced or in a browser tab: brand, protection and wiring pills, Overview / Advanced switch, notification bell; in Advanced also the guard / queue / proxy / lane rail |
| **Overview (Simple view)** | Plain-language protection hero, route / egress IP / auto-recovery / session facts, **Launch OpenCode** / **Hop now** / **Fix everything** actions, protection essentials switches (Protection, Auto recovery, Probe first, Auto-hop), recent activity with **Alerts**, and **Open sessions, routing, logs & diagnostics** |
| **Protection (Advanced)** | Master switch, lane selector, egress IP and WARP metadata, Hop now / Test quota / Check IP, live proxy telemetry |
| **Guard (Advanced)** | Queue count, Auto-resume / Probe first / Auto-hop toggles, current state, next action, spent-IP streak, Nudge guard, Settings |
| **Stats (Advanced)** | Blocked, resolved, continued fresh, egress hops, and probe counts |
| **Sessions (Advanced)** | Recovery queue with status, model, attempts, reset times, per-chat actions, continuation target, context chips, and seed preview |
| **Activity (Advanced)** | Live event feed, mirrored to `couchhop.log` |
| **Egress route (Advanced)** | OpenCode → local proxy → active lane → Internet, with lane readiness and repair actions |
| **Diagnostics (Advanced)** | Checks for WARP, Tor, OpenCode CLI/service/Desktop, desktop/tray/startup state, wiring, backups, proxy stats, database/log paths, and data-folder shortcuts |
| **Notifications (bell)** | Modal with category filters (All, Unread, Limits, Recovery, Probes, Egress, Protection, System), unread dots, mark-all-read, clear, and per-item read |
| **Settings** | Probe model, custom proxy, recovery toggles, **Background & notifications** toggles with live status chips, timing and limits |

Sensitive actions open a confirmation dialog first.

## Configuration

### Command line

```text
couchhop [--ui-port PORT] [--proxy-port PORT] [--headless | --no-window | --no-browser] [--background] [--home DIR] [--version]
```

- `--background` starts minimized to the notification area when **Keep running in the background** is enabled and the tray is available; otherwise it opens visibly. It is the flag written to the Windows startup entry.
- `--headless` runs the API, proxy, watcher, and guard without a window, tray icon, or startup entry changes.

For source runs, use `couchhop.cmd`, `pyw -3 launch.pyw`, or install with `py -3 -m pip install -e .` and run `couchhop-app`.

### Environment overrides

| Variable | Purpose |
| --- | --- |
| `COUCHHOP_HOME` | Data folder (default `%LOCALAPPDATA%\CouchHop`) |
| `COUCHHOP_UI_PORT` / `COUCHHOP_PROXY_PORT` | Override default ports `42817` / `42828` |
| `COUCHHOP_NO_BROWSER` | Legacy alias for headless mode |
| `COUCHHOP_ICON` | Override window icon path (`.ico`) |
| `COUCHHOP_SERVICE_JSON` | Override OpenCode `service.json` path |
| `COUCHHOP_OPENCODE_DB` / `OPENCODE_DB` | Override OpenCode SQLite database path |
| `COUCHHOP_OPENCODE_LOG` / `OPENCODE_LOG` | Override OpenCode log path |
| `COUCHHOP_OPENCODE_CLI` / `COUCHHOP_OPENCODE_DESKTOP` | Override OpenCode executables |
| `COUCHHOP_WARP_CLI` / `COUCHHOP_TOR_EXE` | Override `warp-cli.exe` / `tor.exe` paths |

If the requested UI port belongs to another CouchHop instance, the launcher attaches to it (or exits quietly in headless/background mode). Otherwise nearby free ports are chosen automatically.

### Runtime data

Default folder: `%LOCALAPPDATA%\CouchHop`

| Path | Contents |
| --- | --- |
| `settings.json` | Validated settings; may contain a custom proxy URL with credentials |
| `state.json` | Protection state, IP cache, burn list, sessions, continuations, guard state, stats |
| `couchhop.log` | Redacted event log; rotates at 2 MB to `couchhop.log.1` |
| `backups/` | Timestamped `service.json` copies (12 newest; sensitive) |
| `probe/` | `last_probe.log` from the latest quota probe |
| `resume/` | Output logs from resume and continuation runs |
| `window-profile/` | Isolated profile for the chromeless Edge/Chrome fallback window |

### Settings

| Key | Default | Meaning |
| --- | --- | --- |
| `lane` | `warp` | `warp`, `tor`, `custom`, or `direct` |
| `custom_proxy` | `""` | Custom proxy URL; required before selecting Custom |
| `warp_proxy_port` | `40000` | Local WARP WarpProxy port |
| `tor_socks_port` | `9050` | Tor SOCKS5 port |
| `tor_control_port` | `9051` | Tor control port for NEWNYM |
| `auto_resume` | `true` | Automatically recover blocked chats |
| `probe_before_resume` | `true` | Test fresh quota before touching real chats |
| `auto_hop_idle` | `true` | Rotate WARP/Tor when the current IP is spent |
| `probe_model` | `""` | Probe model override; blank auto-detects |
| `probe_timeout` | `45` | Probe timeout in seconds (10–180) |
| `resume_timeout` | `60` | Resume/continuation timeout in seconds (15–240) |
| `max_hops_without_success` | `3` | Spent IPs in a row before a 60s cooldown (1–10) |
| `restore_direct_on_exit` | `true` | Remove CouchHop proxy wiring and restart OpenCode on quit while wired |
| `start_on_login` | `true` | Keep the Windows `Run` entry so CouchHop starts in the background at sign-in |
| `run_in_background` | `true` | Closing the window hides to the tray and keeps proxy, watcher, guard, and notifications running |
| `notifications_enabled` | `true` | Capture events into the bell feed and send tray balloons / in-app toasts |
| `ip_refresh_seconds` | `90` | Egress IP cache lifetime (15–3600) |
| `probe_cleanup` | `true` | Delete the temporary probe chat after each test |
| `ui_port`, `proxy_port` | `42817`, `42828` | Default listener ports |

Expired burn entries are pruned; finished sessions older than 24 hours are removed at startup; transient failed continuations are forgotten after one hour; hop and handoff history are capped at 50 entries each. Cached probe results are valid for 120 seconds. Notifications live in memory only (newest 80) and reset when CouchHop exits.

## Security and privacy

- **Local only:** the UI/API listens on `127.0.0.1:42817` and the proxy on `127.0.0.1:42828`. There is no remote content, telemetry, CDN, or external font.
- **Token-authenticated API:** each run generates a random token embedded in the page and required as `X-CouchHop-Token` on every `/api/*` endpoint except `/api/health`.
- **POST protection:** rejects cross-origin `Origin` headers, requires the token, caps bodies at 64 KiB, and accepts JSON objects only. `/api/notifications/read` and `/api/notifications/clear` use the same protections.
- **Strict browser policy:** `Content-Security-Policy` allows only same-origin assets; responses include `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store`.
- **Allowlisted external link:** `/api/open-link` only accepts the named `github` target and opens `https://github.com/YOGUMMY` in the system browser.
- **Bounded registry footprint:** the only registry change is the `CouchHop` value under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, written only from the explicit **Start with Windows** setting or startup sync, never elevated.
- **Read-only OpenCode database:** SQLite connections use `mode=ro`. `service.json` is modified only during confirmed wiring/restore actions, always after a backup. API responses redact proxy credentials.
- **Redacted logging:** URLs with embedded credentials and secret-like `password=`, `token=`, `secret=`, `api_key=`, and `authorization=` values are redacted before events are stored.
- **No machine-specific data in releases:** source, tests, screenshots, and the executable contain no local usernames, machine paths, or live egress IPs. Test fixtures and demo screenshots use documentation ranges (`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`) and loopback addresses.
- **Local trust caveat:** the local proxy has no client authentication. Do not expose either port to a LAN or the internet. Protect `settings.json` if it contains custom proxy credentials.

## Build from source

Run from the project folder:

```bat
build-app.cmd
```

The script installs `pywebview` and `pyinstaller` into the active Python if missing, builds the single-file windowed executable, and copies it to `CouchHop.exe` in the project folder. Equivalent PyInstaller command:

```bat
py -3 -m PyInstaller --noconfirm --clean --onefile --windowed --name CouchHop ^
  --icon "assets\couchhop.ico" --version-file "version_info.txt" --paths src ^
  --add-data "assets\couchhop.ico;assets" --add-data "src\couchhop\web;couchhop\web" ^
  --collect-all webview launch.pyw
copy /y dist\CouchHop.exe CouchHop.exe
```

Only runtime files are bundled. Build outputs (`CouchHop.exe`, `dist/`, `build/`, `*.spec`) are gitignored.

### Tests

```bat
py -3 -m unittest discover -s tests -t .
```

Expected: **210 tests pass** in about a minute on Windows. The suite uses temporary environments, fake startup-registry objects, fake tray controllers, and local fake servers; WARP, Tor, OpenCode, the real Run key, and the real tray are not required.

### Project layout

```text
CouchHop/
  build-app.cmd          Build script for CouchHop.exe
  couchhop.cmd           Console launcher
  launch.pyw             Console-free desktop launcher
  version_info.txt       Windows version resource
  pyproject.toml         Package metadata
  assets/                Brand icons and README images
  src/couchhop/
    __main__.py          Entry point: desktop window, background start, attach, or headless
    desktop.py           pywebview / WebView2 host, tray/window controller, app-window fallback
    tray.py              Native Win32 tray icon, menu, and balloon queue
    startup.py           Windows Run-key registration and launch command sync
    notifications.py     Notification rules, dedupe, bounded history, native dispatch
    app.py               Orchestration, state, snapshot, open-folder/open-link
    guard.py             Recovery state machine and cooldown scheduling
    watcher.py           Read-only SQLite rowid watcher and log tailer
    opencode.py          Discovery, service.json wiring, probe/resume/continuation
    egress.py            WARP, Tor, custom, Direct, and IP checks
    proxy.py             Local HTTP/CONNECT proxy with HTTP/SOCKS5 upstreams
    server.py            Token-auth local API and static UI server
    events.py            Event bus and rotating redacted log
    settings.py          Settings/state persistence and validation
    paths.py             Path discovery
    util.py              JSON, atomic writes, commands, redaction, HTTP helpers
    web/                 index.html, app.css, app.js, favicon, icon
  tests/                 Unit and integration tests
```

## Troubleshooting

- **Window opens as a browser tab:** install `pywebview` (`py -3 -m pip install "pywebview>=6.2,<7"`) and confirm Edge WebView2 Runtime is installed, or run `--headless` and open `http://127.0.0.1:42817/`.
- **App shows OTHER PROXY:** OpenCode still points at another proxy, usually old openhop on `127.0.0.1:41987`. Confirm **Fix everything** or **Wire to CouchHop** to switch it.
- **Closing the window did not quit:** that is background mode. Right-click the tray icon and choose **Quit**, or turn off **Keep running in the background** in Settings. Without a working tray, CouchHop lets the window close instead of hiding with no way back.
- **No notifications or tray balloons:** check **Settings → Background & notifications**. The background status chip shows whether the tray is active; when the tray is unavailable, alerts still appear in the bell and as in-app toasts while a window is open. Native balloons are capped at 4 per 10 seconds and per-rule dedupe cooldowns apply.
- **Start with Windows did not apply:** enabling the toggle requires writing `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`. If the write fails, the toggle rolls back to its previous value and CouchHop logs a warning. Headless sessions and `--home` test runs skip startup sync.
- **WARP lane not ready:** check `warp-cli status` and `warp-cli settings`; **Repair WARP** in the app configures WarpProxy mode on port `40000` and reconnects.
- **Tor lane unavailable:** start Tor and confirm `127.0.0.1:9050` is listening with control port `127.0.0.1:9051` allowing empty/null authentication.
- **Custom lane rejected:** enter a valid `http://`, `https://`, or `socks5://` URL in Settings or the Custom dialog first.
- **No model for a probe:** set **Probe model** in Settings, or run OpenCode with `--model` so the CLI log contains one.
- **Service restart failed after wiring:** the save and backup succeeded; restart OpenCode manually. The app reports a warning and adds a notification.
- **OpenCode not detected:** use **Launch OpenCode** or check CLI/Desktop/DB/log paths in Diagnostics; override them with the environment variables above.
- **A chat keeps hitting the limit:** run **Test quota** or **Hop now**. CouchHop already retries the old chat on fresh egress once more before creating a fresh continuation; use **Continue fresh** to skip the retry.
- **Can't find a detailed panel:** switch from **Overview** to **Advanced** (the switch is docked in the hero in the desktop app, or in the top bar in a browser). The choice is remembered next time.
- **"Session token expired" in a window:** reload or reopen the window. Each CouchHop start uses a new local token.

## Credits

- **Inspired by openhop.**
- **Made by [YOGUMMY](https://github.com/YOGUMMY).**
- Built with the Python standard library, [pywebview](https://pywebview.flowrl.com/), and [PyInstaller](https://pyinstaller.org/).

CouchHop is an independent project and is not affiliated with OpenCode, Cloudflare, or the Tor Project.

## License

CouchHop is released under the **MIT License**. Copyright © 2026 YOGUMMY.

In plain terms:

- **You may** use, copy, modify, merge, publish, distribute, sublicense, and sell copies of CouchHop.
- **You must** include the copyright notice and the permission notice in all copies or substantial portions of the software.
- **No warranty:** the software is provided "as is", without warranty of any kind. The author is not liable for any claim, damage, or other liability arising from its use.

The full, binding terms are in [LICENSE](LICENSE). Third-party components remain under their respective licenses.

---

Made by [YOGUMMY](https://github.com/YOGUMMY) · Inspired by openhop
