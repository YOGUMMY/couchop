# CouchHop v2.5.0

![CouchHop — OpenCode control center for Windows](assets/banner.png)

**CouchHop** is a native Windows control center for OpenCode 2.6.x. When a free-tier limit interrupts a chat, CouchHop rotates the egress path, verifies fresh quota with a temporary probe chat, and continues the work in a new session seeded with compact context. It can run quietly in the notification area, start with Windows, and announce every limit, hop, probe, and recovery with tray balloons and an in-app notification center.

CouchHop v2.5.0 installs **Cloudflare WARP** automatically when the WARP lane has no `warp-cli.exe`, repairs OpenCode **`ECONNREFUSED`** failures automatically, and opens on a calm **Overview** with the full control room one click away under **Advanced**. The interface is a warm graphite instrument panel with a single copper accent and system fonts.

Inspired by **openhop**. Made by **[YOGUMMY](https://github.com/YOGUMMY)**.

[![Download CouchHop v2.5.0](https://img.shields.io/badge/download-CouchHop%20v2.5.0-e2a05c?style=flat-square)](https://github.com/YOGUMMY/couchop/releases/tag/v2.5.0)
![Version](https://img.shields.io/badge/version-2.5.0-e2a05c?style=flat-square)
![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-2b2824?style=flat-square)
[![License](https://img.shields.io/badge/license-MIT-2b2824?style=flat-square)](LICENSE)

![CouchHop Overview on Windows](assets/screenshot.png)

## Download

Download **`CouchHop.zip`** and the optional **`CouchHop.zip.sha256`** from the [**v2.5.0 GitHub Release**](https://github.com/YOGUMMY/couchop/releases/tag/v2.5.0).

CouchHop ships as a self-contained **one-folder** app: Python, `pywebview`, the local UI, proxy, watcher, guard, tray, notifications, and OpenCode integration are all bundled. No Python install or repository download is required.

1. Extract `CouchHop.zip`.
2. Keep the `CouchHop` folder together (`CouchHop.exe` beside its `_internal` folder).
3. Run `CouchHop\CouchHop.exe`.

The folder opens the CouchHop desktop window, adds the tray icon, and starts the local API, proxy, watcher, and guard. Shipping one-folder in v2.5.0 avoids the per-launch DLL extraction of PyInstaller's one-file bootloader, which triggered antivirus and upload scanners, so the download is `CouchHop.zip` with `CouchHop.exe` inside it. Earlier single-file releases are unchanged and still work.

> **SmartScreen:** the executable is not code-signed, so Windows may show a SmartScreen prompt on first launch. Choose **More info → Run anyway**.

Optional checksum verification in PowerShell:

```powershell
Get-FileHash .\CouchHop.zip -Algorithm SHA256
Get-Content .\CouchHop.zip.sha256
```

- **Already running?** Launching `CouchHop.exe` again opens another window attached to the existing backend. Launching with `--background` while an instance is already running exits quietly.
- **Close to tray:** closing the window hides CouchHop to the notification area when **Keep running in the background** is on. Click the tray icon to reopen, or right-click it for **Open**, **Settings**, and **Quit**.
- **No window:** run `CouchHop.exe --headless` to run only the API, proxy, watcher, and guard (no tray icon, no startup entry changes).
- **Build it yourself:** see [Build from source](#build-from-source).

## What's new

### v2.5.0

- **Cloudflare WARP installs itself.** When the **WARP** lane is selected (the default) and `warp-cli.exe` is missing, CouchHop downloads Cloudflare's official Windows MSI from `downloads.cloudflareclient.com`, caps the download size and time, verifies the Authenticode signature and the `Cloudflare, Inc.` publisher with WinVerifyTrust, caches the installer under `%LOCALAPPDATA%\CouchHop\cache\warp`, runs `msiexec` silently (elevating through UAC when not running as admin), verifies `warp-cli.exe` appeared, then registers the client and configures WarpProxy mode on the configured port (`40000` by default). Failed automatic attempts cool down for 6 hours via `warp-install.json`. **Install WARP** / **Repair WARP** stay available in the app. Set `COUCHHOP_SKIP_WARP_INSTALL=1` to disable auto-install. OpenCode itself is never auto-installed.
- **`ECONNREFUSED` fixes itself.** The watcher reads OpenCode log lines as they arrive and scans the recent log tail at startup for `ECONNREFUSED`, `ERR_CONNECTION_REFUSED`, and `WinError 10061`. After a short settle it runs one bounded repair (30-second cooldown): it restarts the local proxy if it stopped; with protection **off** it removes stale CouchHop loopback wiring from `service.json` and restarts the OpenCode service; with protection **on** it makes the active egress lane ready, rewires OpenCode to CouchHop, restarts the OpenCode service, refreshes the egress IP, clears guard backoff, and wakes the guard. Counts land in `stats.connection_refused`, `connection_repairs`, and `connection_repairs_ok`, with the latest result in `last_connection_repair`.
- **Start with Windows is opt-in.** `start_on_login` now defaults to `false` and CouchHop no longer syncs the `HKCU\...\Run` value on every launch. The registry value is written or removed only when you explicitly toggle **Start with Windows** in Settings, and startup state is read from the registry for display.
- **Tray-only background starts.** `--background` and the Windows startup shortcut now start only the backend and tray icon. No WebView2/browser window or hidden Edge process is created until **Open** or **Settings** is selected from the tray menu.
- **One-folder desktop build.** `build-app.cmd` now produces `dist\CouchHop\CouchHop.exe` (`--onedir`) instead of extracting bundled DLLs into a temp folder on every run. The release zip is the `CouchHop` folder.
- **Graphite UI pass.** Deep purple gradients, glows, aurora blobs, nested cards, pill overload, tiny mono labels, decorative arrows, and mismatched switches are gone. The app uses warm graphite surfaces, one copper accent, system fonts, a single 40×24 switch, clear section headers, unified buttons, and one set of controls docked in the Overview hero. All v2.4.x features remain.
- **No dead space.** Overview now spans the window: the four status facts run full width, Protection essentials sits in a four-column strip, and Recent activity fills the remaining height with an internally scrolling feed. Advanced balances Sessions + Activity against Egress route + Diagnostics in two independent columns, so the route panel sizes to its content instead of stretching beside Diagnostics.
- **Quality:** 279 tests and 46 subtests pass; rebuilt one-folder `CouchHop.exe` with `2.5.0` Windows version metadata (including the Overview and Advanced dead-space fix).

### Earlier releases

- **v2.4.3:** uncompressed 32-bit BMP frames for the 16–128px icon entries so Edge downloads show the CouchHop logo; Windows 11 native DWM corner rounding with no window region or edge line.
- **v2.4.2:** disabled the Mica/WinUI system backdrop so no dark square showed behind the rounded corners.
- **v2.4.1:** rounded frameless window, docked Overview controls, custom title bar with only minimize and close, no maximize or fullscreen.
- **v2.4.0:** **Overview** (Simple) and **Advanced** control room split remembered locally; Overview hero, three primary actions, protection essentials, recent activity, and the full Advanced panels.
- **v2.3.2:** notification center and tray balloons; **Background & notifications** settings; monotonic SQLite `rowid` cursor, complete-line log tailing, 120-second per-IP probe caching, reopened handed-off chats, and one old-chat retry on fresh egress.
- **v2.3.1:** **Inspired by openhop** and **Made by YOGUMMY** credits; footer link opens GitHub through the allowlisted local endpoint; README rewrite.
- **v2.3.0:** cockpit rail, live proxy telemetry, restart-safe state, and the standalone release with SHA-256 checksum and Windows version metadata.

## A look inside

All screenshots use demo data and documentation IP ranges.

**Simple by default.** The Overview shows whether OpenCode is protected, where traffic is going, the switches that matter day to day, and recent activity, without the dashboard clutter.

![CouchHop Overview with protection status, primary actions, protection essentials, and recent activity](assets/screenshot.png)

**Advanced when you need it.** Switch to the full control room for protection telemetry, the guard, live stats, the recovery queue, the activity log, egress routes, and diagnostics.

![CouchHop Advanced view with Protection telemetry, Guard details, stats cards, Sessions, Activity, routing, and diagnostics](assets/shot-advanced.png)

**Notifications and background controls.** Tray balloons and toasts announce important events while the window is hidden; the bell keeps the latest alerts with category filters and read state.

![Notifications modal with recovery alerts beside the Background & notifications settings section](assets/shot-notifications.png)

**Recovery queue and activity feed.** Retired chats link to their fresh continuation, showing carried context and the latest unanswered request.

![Sessions panel with a handed-off chat and continuation details beside the live Activity feed](assets/shot-recovery.png)

**Egress route and recovery pipeline.** OpenCode uses one local proxy in front of four egress lanes; the guard runs the same detect → probe → hop → continue flow after every free limit.

![Egress route panel showing OpenCode, the CouchHop proxy, Cloudflare WARP, and Internet, beside the automated recovery card](assets/shot-routing.png)

**Diagnostics and privacy.** Live checks for WARP, Tor, OpenCode CLI/service/Desktop, desktop/tray/startup state, proxy wiring, backups, local proxy stats, and database/log discovery, backed by a local-only, token-authenticated design.

![Diagnostics panel with green checks beside a Private by design card](assets/shot-diagnostics.png)

## Requirements

| Component | Requirement |
| --- | --- |
| **OS** | Windows 10 or 11 |
| **Standalone app** | None beyond Windows; Edge WebView2 Runtime is included with Windows 11 and current Windows 10 |
| **From source** | Python 3.11+ (tested on 3.14); `pywebview>=6.2,<7` for the native window |
| **OpenCode** | Desktop / CLI 2.6.x for detection, probes, continuation, and launching (never auto-installed) |
| **WARP lane** | Cloudflare WARP (`warp-cli.exe`); CouchHop auto-installs it from Cloudflare's signed MSI on Windows when missing, with a UAC prompt if not elevated |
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

### ECONNREFUSED auto-fix

OpenCode reports `ECONNREFUSED` when its configured local proxy is not accepting connections: CouchHop was quit without restoring OpenCode, the proxy failed to start, or a stale `service.json` still points at a closed loopback port.

- The watcher checks each complete log line for `ECONNREFUSED`, `ERR_CONNECTION_REFUSED`, or `WinError 10061`. At startup it scans the last 512 KiB of `opencode.log` for a matching line timestamped within the last 30 minutes, so an error from a previous run is repaired on launch.
- Matches increment `stats.connection_refused`, emit a throttled `fix` event, and schedule a background repair after 0.6 seconds so a burst of retries becomes one repair.
- Repairs are serialized, run under the app's action lock, and respect a 30-second cooldown measured from `state.json`'s `last_connection_repair.at`.
- **If the local proxy is stopped**, it is started first.
- **If protection is off** and `service.json` still points at CouchHop (`wired_to_couchhop`, stale loopback wiring, or loopback proxy keys), CouchHop restores OpenCode to direct, restarts its service, and stops there.
- **If protection is on**, CouchHop makes the selected lane ready (WARP registration/WarpProxy, Tor, custom, or direct), rewires OpenCode to `http://127.0.0.1:<proxy_port>`, restarts the OpenCode service, refreshes the egress IP, clears guard backoff, and wakes the guard.
- Failures never loop: the result is written to `last_connection_repair` (`at`, `ok`, `message`, `trigger`), counted in `stats.connection_repairs` / `connection_repairs_ok`, and surfaced through a throttled toast/event. Each repair step is bounded by its own command timeout. Set `COUCHHOP_DISABLE_SERVICE_RESTART=1` to skip the OpenCode service restart during automated runs.

### Cloudflare WARP auto-install

When CouchHop starts with lane **warp** and `warp-cli.exe` is not found, a background worker performs one installation attempt:

1. **Download:** streams `https://downloads.cloudflareclient.com/v1/download/windows/ga` into `%LOCALAPPDATA%\CouchHop\cache\warp\Cloudflare_WARP_Setup.msi` through a `.part` file, with a 120 MiB cap, 30-second socket timeout, 10-minute deadline, and 64 KiB chunks. A cached MSI is reused only if it still verifies.
2. **Verify:** calls WinVerifyTrust on the MSI and checks the signer's simple display name is exactly `Cloudflare, Inc.`. An unsigned, tampered, revoked, or differently signed file is deleted and never executed.
3. **Install:** runs `msiexec /i <msi> /qn /norestart REBOOT=ReallySuppress`. An elevated CouchHop runs it directly; a non-elevated CouchHop starts it through `ShellExecuteEx` with the `runas` verb, so Windows shows its normal UAC prompt. Exit codes `0`, `3010`, and `1641` count as success; `1603`, `1612`, `1618`, `1619`, `1625`, and `1638` are reported by name. The installer has a 420-second timeout.
4. **Confirm and configure:** `warp-cli.exe` is re-discovered for up to 20 seconds; then the MSI is removed from the cache. `prepare_warp` registers the WARP client when needed (`warp-cli --accept-tos registration new`), switches it to **WarpProxy** mode if required, and waits for the local proxy port to open.

State lives in `%LOCALAPPDATA%\CouchHop\warp-install.json` (`attempted_at`, `ok`, `manual`, `message`, `installed_at`). After a failed **automatic** attempt, auto-install waits 6 hours before trying again; manual **Install WARP** / **Repair WARP** is never throttled. Set `COUCHHOP_SKIP_WARP_INSTALL=1` to skip auto-install entirely. Diagnostics shows an **Install WARP** button when `warp-cli.exe` is absent and **Repair WARP** when it is present, and the route panel shows the same control.

### Background, tray, and notifications

- **Tray icon.** The native Windows notification-area icon stays available while the window is hidden. Left-click opens the control center; right-click offers **Open CouchHop**, **Settings**, and **Quit**.
- **Close to tray.** With **Keep running in the background** enabled, closing the window hides it while the proxy, watcher, guard, and tray keep working. Turn the setting off and closing the window exits normally.
- **Start with Windows.** Off by default. When you turn **Start with Windows** on in Settings, CouchHop writes a `CouchHop` value in `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` that launches the app with `--background`; turning it off removes the value. If the write fails, the toggle rolls back and a warning is logged and shown. Startup is never modified automatically on launch, and `--headless` / `--home` runs never touch it.
- **Tray-only background start.** When launched with `--background` (or from the startup entry) and **Keep running in the background** is on, CouchHop starts the backend and tray only. The window process is created on demand the first time **Open CouchHop** or **Settings** is chosen from the tray menu.
- **Notifications.** The notification center captures meaningful events into a bounded in-memory feed (newest 80), assigns unread state, applies per-rule dedupe cooldowns, and forwards selected alerts to the tray as balloons. Native trays are burst-limited to 4 balloons per 10 seconds; every matching event still lands in the in-app feed. The bell shows an unread badge (and an unread count in the tab title), opens the feed with category filters, and supports marking read or clearing history. Notification history is session-only and is not written to disk.
- **What is announced.** Free limits, fresh probe results, egress hops and IP checks, old-chat resumes, fresh continuations, recovery failures, OpenCode wiring/restore, protection changes, startup/IP warnings, WARP install/readiness, automatic connection repairs, and guard/proxy errors. Routine progress lines and noisy loopback messages are filtered out.

### Egress lanes

OpenCode sends HTTP/HTTPS traffic to CouchHop's local proxy on `127.0.0.1:42828`. The proxy supports `CONNECT` tunnels and plain HTTP requests, resolving the active upstream per connection so lane changes apply immediately.

| Lane | Upstream | Rotation | Notes |
| --- | --- | --- | --- |
| **Cloudflare WARP** | `127.0.0.1:40000` WarpProxy (HTTP) | `warp-cli tunnel rotate-keys`, endpoint reset, reconnect | Auto-installs WARP when missing; verifies WarpProxy mode and configures it when needed |
| **Tor** | `127.0.0.1:9050` SOCKS5 | `SIGNAL NEWNYM` on `127.0.0.1:9051` | Requires an existing Tor process |
| **Custom** | `http://`, `https://`, or `socks5://` host:port | None | Optional credentials stored in local `settings.json` |
| **Direct** | No proxy | None | Normal connection; intended for diagnostics |

Egress IP checks go through the local proxy to `https://www.cloudflare.com/cdn-cgi/trace`, falling back to `https://api.ipify.org?format=json`. On the WARP lane, a result that does not confirm `warp=on` raises a leak warning.

### Safe coexistence

- CouchHop starts with protection **off** and does not edit `service.json` at startup.
- Automatic WARP installation may run at startup when the WARP lane is selected and `warp-cli.exe` is missing; it only modifies the machine by installing Cloudflare's signed WARP client, and `COUCHHOP_SKIP_WARP_INSTALL=1` turns it off.
- Old openhop can keep running on `127.0.0.1:41987`; CouchHop does not stop it or take over its ports.
- Wiring changes only happen after explicit confirmation in the app, or as the bounded `ECONNREFUSED` auto-repair described above.

## Using CouchHop

1. Extract the release zip and start `CouchHop\CouchHop.exe`. It opens the desktop window on the **Overview**, adds the tray icon, starts the local proxy, watcher, and guard, checks the current egress IP, and scans the last two hours of OpenCode history. If launched with `--background` (or from the startup entry) and background mode is enabled, it starts tray-only and waits for you to open the window from the tray.
2. If the WARP lane is selected and WARP is not installed, CouchHop downloads and verifies Cloudflare's MSI and runs the installer. Approve the UAC prompt if Windows asks. The installer, verification, and readiness state appear in notifications and Diagnostics.
3. If OpenCode still points at old openhop, the top bar shows **OTHER PROXY** and Diagnostics displays the redacted proxy URL. Nothing is changed automatically.
4. Press **Fix everything** (available in both views), turn protection on in the Overview hero, or use **Wire to CouchHop** in Advanced when ready.
5. On confirmation, CouchHop backs up `service.json`, sets `HTTPS_PROXY`, `HTTP_PROXY`, `https_proxy`, and `http_proxy` to `http://127.0.0.1:<proxy_port>`, sets `NO_PROXY` / `no_proxy` to `127.0.0.1,localhost,::1`, restarts the OpenCode service, and verifies the egress IP.
6. If OpenCode later reports `ECONNREFUSED`, CouchHop repairs the proxy, lane, and wiring on its own and records the result in Activity, notifications, and `last_connection_repair`.
7. Pausing protection, restoring direct mode, restoring a backup, or quitting while wired also requires confirmation. With **Restore OpenCode on exit** enabled (default), quitting while wired removes CouchHop's proxy keys and restarts the OpenCode service. Closing the window to the tray does **not** quit or restore OpenCode.
8. To exit completely while the window is hidden, right-click the tray icon and choose **Quit** (or open the window and use **Quit** in the footer).

**Backups are sensitive.** `%LOCALAPPDATA%\CouchHop\backups` contains copies of `service.json`, including its service password and proxy environment. Keep it private and never commit it.

### Interface

The app has two views, switched with the **Overview / Advanced** control. CouchHop remembers your last choice locally (`localStorage`) and defaults to Overview on a fresh install.

| View / Panel | Purpose |
| --- | --- |
| **Title bar (desktop)** | CouchHop mark and wordmark, **OPENCODE CONTROL CENTER** subtitle, minimize and close only (no maximize/fullscreen) |
| **Overview dock (desktop, Overview)** | Protection and wiring status pills, **Overview / Advanced** switch, **Settings**, and the notification bell sit in the top-right of the Overview hero |
| **Top bar (Advanced / browser)** | Brand, protection and wiring pills, **Overview / Advanced** switch, **Settings**, notification bell; in Advanced also the guard / queue / proxy / lane rail |
| **Overview (Simple view)** | Plain-language protection hero (OpenCode protection), route / egress IP / auto-recovery / session facts, **Launch OpenCode** / **Hop now** / **Fix everything** actions, **Protection essentials** switches (Protection, Auto recovery, Probe first, Auto-hop), and **Recent activity** |
| **Protection (Advanced)** | Master switch, lane selector, egress IP and WARP metadata, Hop now / Test quota / Check IP, live proxy telemetry |
| **Guard (Advanced)** | Queue count, Auto-resume / Probe first / Auto-hop toggles, current state, next action, spent-IP streak, Nudge guard |
| **Stats (Advanced)** | Blocked, resolved, continued fresh, egress hops, and probe counts |
| **Sessions (Advanced)** | Recovery queue with status, model, attempts, reset times, per-chat actions, continuation target, context chips, and seed preview |
| **Activity (Advanced)** | Live event feed with limits, probes, hops, repairs, and errors, mirrored to `couchhop.log` |
| **Egress route (Advanced)** | OpenCode → local proxy → active lane → Internet, WARP install/repair, lane readiness, and repair actions |
| **Diagnostics (Advanced)** | Checks for WARP (with Install/Repair WARP), Tor, OpenCode CLI/service/Desktop, desktop/tray/startup state, wiring, backups, proxy stats, database/log paths, and data-folder shortcuts |
| **Notifications (bell)** | Modal with category filters (All, Unread, Limits, Recovery, Probes, Egress, Protection, System), unread dots, mark-all-read, clear, and per-item read |
| **Settings** | Probe model, custom proxy, recovery toggles, **Background & notifications** toggles with live status chips, timing and limits |

Sensitive actions open a confirmation dialog first. The Advanced heading carries a **Back to overview** link, and **Settings** is reachable from the Overview dock, the Advanced top bar, and the tray menu.

## Configuration

### Command line

```text
couchhop [--ui-port PORT] [--proxy-port PORT] [--headless | --no-window | --no-browser] [--background] [--home DIR] [--version]
```

- `--background` starts tray-only when **Keep running in the background** is enabled and the tray is available; opening the window from the tray creates the WebView on demand. It is the flag written to the Windows startup entry.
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
| `COUCHHOP_SKIP_WARP_INSTALL` | Truthy (`1`, `true`, `yes`, `on`) disables automatic WARP installation |
| `COUCHHOP_DISABLE_SERVICE_RESTART` | Truthy value makes `restart_service` return `(False, "OpenCode service restart is disabled.")`; useful for tests and automation |

If the requested UI port belongs to another CouchHop instance, the launcher attaches to it (or exits quietly in headless/background mode). Otherwise nearby free ports are chosen automatically.

### Runtime data

Default folder: `%LOCALAPPDATA%\CouchHop`

| Path | Contents |
| --- | --- |
| `settings.json` | Validated settings; may contain a custom proxy URL with credentials |
| `state.json` | Protection state, IP cache, burn list, sessions, continuations, guard state, stats (including connection-repair counts), and `last_connection_repair` |
| `couchhop.log` | Redacted event log; rotates at 2 MB to `couchhop.log.1` |
| `warp-install.json` | Last automatic/manual WARP install attempt, result, message, and timestamps |
| `cache/warp/` | Verified MSI cache while a WARP install is in progress; removed after success |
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
| `start_on_login` | `false` | Keep the Windows `Run` entry so CouchHop starts in the background at sign-in; only changed from Settings |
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
- **Bounded registry footprint:** the only registry change is the `CouchHop` value under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, written or removed only when **Start with Windows** is explicitly toggled in Settings, never elevated.
- **Verified WARP installer:** automatic and manual WARP installation only downloads from `downloads.cloudflareclient.com`, caps size and duration, verifies the Authenticode signature and `Cloudflare, Inc.` signer with WinVerifyTrust before executing, and re-verifies any cached MSI. No other software is downloaded or installed, and OpenCode is never auto-installed.
- **Bounded automatic actions:** `ECONNREFUSED` repair and WARP install are serialized, time-limited, rate-limited (30-second repair cooldown, 6-hour failed-install cooldown), and log every outcome.
- **Read-only OpenCode database:** SQLite connections use `mode=ro`. `service.json` is modified only during confirmed wiring/restore actions, the bounded `ECONNREFUSED` repair, or exit restore, always after a backup. API responses redact proxy credentials.
- **Redacted logging:** URLs with embedded credentials and secret-like `password=`, `token=`, `secret=`, `api_key=`, and `authorization=` values are redacted before events are stored.
- **No machine-specific data in releases:** source, tests, screenshots, and the executable contain no local usernames, machine paths, or live egress IPs. Test fixtures and demo screenshots use documentation ranges (`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`) and loopback addresses.
- **Local trust caveat:** the local proxy has no client authentication. Do not expose either port to a LAN or the internet. Protect `settings.json` if it contains custom proxy credentials.

## Build from source

Run from the project folder:

```bat
build-app.cmd
```

The script installs `pywebview` and `pyinstaller` into the active Python if missing, then builds the one-folder windowed app to `dist\CouchHop\` (`CouchHop.exe` plus `_internal\`). The `.spec` file is regenerated by PyInstaller; the equivalent command is:

```bat
py -3 -m PyInstaller --noconfirm --clean --onedir --windowed --name CouchHop ^
  --icon "assets\couchhop.ico" --version-file "version_info.txt" --paths src ^
  --add-data "assets\couchhop.ico;assets" --add-data "src\couchhop\web;couchhop\web" ^
  --collect-all webview launch.pyw
```

Ship the whole `dist\CouchHop` folder; do not copy `CouchHop.exe` out by itself, because it loads Python, pywebview, and the web UI from `_internal\`. Only runtime files are bundled. Build outputs (`dist/`, `build/`, `*.spec`) are gitignored.

### Tests

```bat
set PYTHONPATH=%CD%\src
py -3 -m pytest -q
```

Expected: **279 tests and 46 subtests pass** in about a minute on Windows. The suite uses temporary environments, fake startup-registry objects, fake tray controllers, local fake servers, and a mocked demo backend; WARP, Tor, OpenCode, the real Run key, and the real tray are not required. Tests set `COUCHHOP_SKIP_WARP_INSTALL=1` and `COUCHHOP_DISABLE_SERVICE_RESTART=1` where needed.

### Project layout

```text
CouchHop/
  build-app.cmd          Build script for dist\CouchHop\CouchHop.exe
  couchhop.cmd           Console launcher
  launch.pyw             Console-free desktop launcher
  version_info.txt       Windows version resource
  pyproject.toml         Package metadata
  assets/                Brand icons and README images
  src/couchhop/
    __main__.py          Entry point: desktop window, tray-only background, attach, or headless
    desktop.py           pywebview / WebView2 host, tray/window controller, app-window fallback
    tray.py              Native Win32 tray icon, menu, and balloon queue
    startup.py           Windows Run-key registration and launch command sync
    notifications.py     Notification rules, dedupe, bounded history, native dispatch
    app.py               Orchestration, state, snapshot, ECONNREFUSED repair, WARP install triggers
    warp_install.py      WARP MSI download, Authenticode verification, install, and retry state
    guard.py             Recovery state machine and cooldown scheduling
    watcher.py           Read-only SQLite rowid watcher and log tailer (free limits, ECONNREFUSED)
    opencode.py          Discovery, service.json wiring, service restart, probe/resume/continuation
    egress.py            WARP, Tor, custom, Direct, lane readiness, and IP checks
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
- **WARP install did not run:** the WARP lane must be selected, `warp-cli.exe` must be missing, and `COUCHHOP_SKIP_WARP_INSTALL` must not be truthy. Approve the UAC prompt if shown. Check `warp-install.json` and Activity for the failure message; automatic retries wait 6 hours, while **Install WARP** / **Repair WARP** in the route or Diagnostics panel run immediately.
- **WARP install verification failed:** only the official MSI from `downloads.cloudflareclient.com` signed by `Cloudflare, Inc.` is accepted. A failed verification deletes the cached file; retry from Diagnostics.
- **WARP lane not ready:** run **Repair WARP** in the route or Diagnostics panel. It registers the client if needed, configures WarpProxy mode on the configured port (`40000` by default), and reconnects. `warp-cli status` and `warp-cli settings` show the raw state.
- **OpenCode keeps reporting ECONNREFUSED:** CouchHop should repair it automatically; check Activity for the `fix` entry and `last_connection_repair` in `state.json`. If protection is off and OpenCode is not wired to CouchHop, nothing else is changed. If a warning says the OpenCode service did not restart, run `opencode service restart` (or restart OpenCode Desktop) manually.
- **Closing the window did not quit:** that is background mode. Right-click the tray icon and choose **Quit**, or turn off **Keep running in the background** in Settings. Without a working tray, CouchHop lets the window close instead of hiding with no way back.
- **No notifications or tray balloons:** check **Settings → Background & notifications**. The background status chip shows whether the tray is active; when the tray is unavailable, alerts still appear in the bell and as in-app toasts while a window is open. Native balloons are capped at 4 per 10 seconds and per-rule dedupe cooldowns apply.
- **Start with Windows did not apply:** enabling the toggle requires writing `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`. If the write fails, the toggle rolls back to its previous value and CouchHop logs a warning. Startup is not synced automatically at launch; toggle it in Settings.
- **Tor lane unavailable:** start Tor and confirm `127.0.0.1:9050` is listening with control port `127.0.0.1:9051` allowing empty/null authentication.
- **Custom lane rejected:** enter a valid `http://`, `https://`, or `socks5://` URL in Settings or the Custom dialog first.
- **No model for a probe:** set **Probe model** in Settings, or run OpenCode with `--model` so the CLI log contains one.
- **Service restart failed after wiring:** the save and backup succeeded; restart OpenCode manually. The app reports a warning and adds a notification.
- **OpenCode not detected:** use **Launch OpenCode** or check CLI/Desktop/DB/log paths in Diagnostics; override them with the environment variables above.
- **A chat keeps hitting the limit:** run **Test quota** or **Hop now**. CouchHop already retries the old chat on fresh egress once more before creating a fresh continuation; use **Continue fresh** to skip the retry.
- **Can't find a detailed panel:** switch from **Overview** to **Advanced** using the switch docked in the hero in the desktop app, or in the top bar in a browser. The choice is remembered next time.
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
