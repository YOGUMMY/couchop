# CouchHop v2.0.0

**CouchHop** is a local-only control center for keeping OpenCode 2.6.x sessions moving when a free-tier usage limit hits. It routes OpenCode through a local proxy, watches OpenCode's database and log for free-limit errors, rotates to a fresh egress IP, checks quota with a fresh archived probe chat, and resumes or forks blocked chats.

Version 2 is a ground-up rewrite of [openhop / couchhop v1.5](https://github.com/YOGUMMY/couchop/releases/tag/v1.5): a Python 3.14 standard-library backend, a vanilla HTML/CSS/JS local UI in the same warm dark-amber visual language, and a much safer relationship with OpenCode's configuration.

> **Coexistence first:** CouchHop starts with protection **off**, never edits `service.json` at startup, and uses different ports from old openhop. Old openhop can keep running on `127.0.0.1:41987` while CouchHop is on `localhost:42817` / `42828`. Nothing is taken over until you explicitly confirm it in the UI.

---

## What changed in v2

| Area | v1.5 (old openhop lineage) | v2.0.0 CouchHop |
| --- | --- | --- |
| Runtime | C++20 GUI/CLI + Python/PyInstaller copies | One Python package, standard library only, plus static web UI |
| UI | Native window | Local browser control center at `127.0.0.1:42817` |
| Proxy port | `127.0.0.1:41987` | `127.0.0.1:42828` (new default, no port collision) |
| Data folder | `%LOCALAPPDATA%\couchhop` | `%LOCALAPPDATA%\CouchHop`, override with `COUCHHOP_HOME` |
| Egress choices | WARP proxy + Tor bundled | WARP, Tor SOCKS5 + NEWNYM, Custom HTTP/SOCKS5, Direct (diagnostics) |
| Detection | Log tail | OpenCode SQLite (read-only) + log tail; uses `retryAfterMs` for accurate reset times |
| Probe | Shared test chat | Brand-new archived `CouchHop probe` chat per egress, cleaned up afterwards |
| Stale blocked chat | Retry / wait | Resume, then automatic `--fork` handoff after repeated stale limits |
| Config safety | Rewrites OpenCode wiring directly | Explicit confirmation, timestamped backups, redacted status, restore action |
| Web/API security | Local process | Token-authenticated, same-origin POST checks, strict CSP, no external assets or telemetry |
| Packaging | Prebuilt Windows binaries in repo | Source-only; run with Python 3.14 or install with `pip install .` |

Git history and tags `v1.1`–`v1.5` are preserved. The old `cpp/`, `python/`, and `assets/` trees were removed from `main` in v2 because the rewrite replaces them.

---

## Requirements

- **Windows 10/11** (primary target; filesystem discovery has POSIX fallbacks, but Windows is what is tested and supported).
- **Python 3.11 or newer** on `PATH` (developed and tested on **Python 3.14.6**). No third-party Python packages are needed to run CouchHop.
- **OpenCode Desktop / CLI 2.6.x** for detection, probe, resume, fork, and launch features. CouchHop reads `opencode.db` and `opencode.log`, and runs `opencode-cli` for recovery actions.
- **Cloudflare WARP** (`warp-cli.exe`) with a registered client for the **WARP** lane. CouchHop can switch WARP into proxy mode on `127.0.0.1:40000` when needed.
- Optional **Tor** with SOCKS5 on `127.0.0.1:9050` and control port on `127.0.0.1:9051` (control port must accept empty/null `AUTHENTICATE`).
- Optional **HTTP/HTTPS/SOCKS5 custom proxy** with optional username/password.
- A modern browser for the UI.

`curl.exe` is **not** required in v2; IP checks use Python's `urllib`.

---

## Quick start

From this folder:

```bat
couchhop.cmd
```

or, to run without a console window:

```bat
pyw -3 launch.pyw
```

The UI opens at **http://127.0.0.1:42817/**. You can also double-click `launch.pyw` on Windows if `.pyw` files are associated with `pythonw`.

Optional editable install:

```bat
py -3 -m pip install -e .
couchhop
```

### Command line

```text
couchhop [--ui-port PORT] [--proxy-port PORT] [--no-browser] [--home DIR] [--version]
```

Environment overrides:

| Variable | Purpose |
| --- | --- |
| `COUCHHOP_HOME` | Override CouchHop's data folder (default `%LOCALAPPDATA%\CouchHop`) |
| `COUCHHOP_UI_PORT` | Override UI port (default `42817`) |
| `COUCHHOP_PROXY_PORT` | Override local proxy port (default `42828`) |
| `COUCHHOP_NO_BROWSER` | Set to any value to skip opening the browser |
| `COUCHHOP_SERVICE_JSON` | Override OpenCode `service.json` path |
| `COUCHHOP_OPENCODE_DB` / `OPENCODE_DB` | Override OpenCode SQLite database path |
| `COUCHHOP_OPENCODE_LOG` / `OPENCODE_LOG` | Override OpenCode log path |
| `COUCHHOP_OPENCODE_CLI` | Override OpenCode CLI executable |
| `COUCHHOP_OPENCODE_DESKTOP` | Override OpenCode Desktop executable |
| `COUCHHOP_WARP_CLI` | Override `warp-cli.exe` path |
| `COUCHHOP_TOR_EXE` | Override `tor.exe` path |

If the requested UI port is already occupied by another CouchHop instance, the launcher simply opens that instance. Otherwise CouchHop picks nearby free ports, so a busy `42817`/`42828` does not crash startup.

---

## First run and taking over safely

1. Start CouchHop. It starts the local proxy, watcher, and guard, checks the current egress IP, and scans recent OpenCode history.
2. **Protection is off by default.** Startup never stops old openhop and never changes `service.json`.
3. If OpenCode still points at old openhop's proxy, the top bar shows **OTHER PROXY** and Diagnostics shows the redacted proxy URL (credentials are never displayed).
4. When you are ready, press **Fix everything**, **Turn protection on**, or **Wire to CouchHop**. The UI explains exactly what will happen and asks for confirmation.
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

`CouchHopWatcher` monitors OpenCode without modifying its database or log:

- Opens `opencode.db` in SQLite **read-only** mode (`mode=ro`).
- On startup, scans the last two hours of assistant messages for recovery context using `session_v2` and `session_message`, then tracks new rows by `seq`. History-scan findings are surfaced for manual action but never treated as a live limit and never burn the current IP.
- Polls new messages every ~2 seconds and detects `provider.free-limit` / free-limit errors, reading `retryAfterMs` (or `retry_after_ms`) to compute the accurate reset time. If no retry value exists, the fallback is the next **00:05 UTC** (conservative daily reset margin).
- Tails `opencode.log` from its current end for free-limit lines with a session ID, supplementing the database.
- Ignores archived sessions, CouchHop's own probe chats, old openhop probe chats (`IP test`, `openhop` IP-test folders), stale errors for already-resolved sessions, and errors from chats already handed off via fork.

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
5. **Resume or fork:** runs `opencode-cli run --format json --session <sid> [--fork] --model <model> continue` with proxy environment variables injected, and verifies delivery by looking for the new user message in SQLite. Output is kept in `resume/`.
   - If the egress probe worked, the IP is not burned when an old chat still reports a free limit. After two unsuccessful direct resume attempts, CouchHop automatically hands the chat off to a forked chat. A fork that still hits the limit on a working egress does not burn the IP; after two fork attempts the session cools down for 60 seconds instead of being retried forever.
   - If no working probe exists and resume reports a free limit, the current IP is burned until that session's reset time (or next 00:05 UTC) and the guard hops.
6. **Other errors:** schedules a retry and keeps watching.

Manual controls in the UI:

- **Hop now:** WARP/Tor only; a manual hop tries up to two rotations and rejects an unchanged or already-burned IP.
- **Test quota:** runs a fresh probe chat on demand and updates the probe/burn state.
- **Check IP:** forces an immediate egress check.
- **Resume now / Fork & resume / Dismiss:** per-session actions. Manual resume/fork still records results, stats, and handoffs.

---

## The UI

Warm dark amber (`#f2b318`), graphite (`#151619` / `#1d1f23`), cream (`#ecebe4`), Inter + Bahnschrift, chamfered panels, and status pills — all served locally with no CDN or external fonts.

- **Protection** — master switch, lane selector, current egress IP with WARP metadata, Hop now / Test quota / Check IP.
- **Guard** — blocked count, quick toggles (Auto-resume, Probe first, Auto-hop), current state, next action, last tick, spent-IP streak, last probe, Nudge guard / Settings.
- **Stat cards** — blocked sessions, resolved, handed off, egress hops, free probes.
- **Sessions** — recovery queue with status, model, attempt/fork counts, reset/next-try times, per-session actions, and Clear finished.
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
| `state.json` | Protection state, current IP cache, burn list, blocked sessions, handoffs, guard state, stats |
| `couchhop.log` | Redacted event log; rotates at 2 MB to `couchhop.log.1` |
| `backups/` | `service-<timestamp>-<ms>.json` copies of OpenCode `service.json` (12 newest; sensitive) |
| `probe/` | `last_probe.log` from the newest fresh quota probe |
| `resume/` | Per-attempt `opencode-cli run` output logs for resumes/forks |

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
| `resume_timeout` | `60` | Seconds for a resume/fork run (15–240) |
| `max_hops_without_success` | `3` | Spent IPs in a row before a 60s cooldown (1–10) |
| `restore_direct_on_exit` | `true` | Remove CouchHop proxy wiring and restart OpenCode when CouchHop quits while wired |
| `ip_refresh_seconds` | `90` | Egress IP cache lifetime (15–3600) |
| `probe_cleanup` | `true` | Delete the temporary probe chat after each test |
| `ui_port`, `proxy_port` | `42817`, `42828` | Default listener ports; override per launch |

State housekeeping: expired burn entries are pruned, finished sessions older than 24 hours are removed on startup, and hop/handoff history is capped at 50 entries each.

---

## Security and privacy

- **Local bind only:** UI/API listens on `127.0.0.1:42817`; proxy listens on `127.0.0.1:42828`.
- **Per-process UI token:** a random 32-character token is generated each start, embedded in the page's `couchhop-token` meta tag, and required as `X-CouchHop-Token` for every `/api/*` endpoint except `/api/health`. The token changes on restart, so stale tabs show a reload prompt.
- **POST protection:** rejects cross-origin `Origin` headers, requires the header token, limits POST bodies to 64 KiB, and requires a JSON object.
- **Strict headers:** `Content-Security-Policy` with no inline scripts/styles and no external resources, plus `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store`.
- **No telemetry** and no external UI assets/fonts. The only outbound requests are the egress IP checks and whatever OpenCode sends through the proxy.
- **Read-only OpenCode DB:** SQLite connections use URI `mode=ro`. CouchHop only writes `service.json` during explicit wiring/restore actions, and always backs it up first. `service.json` contents (password/env) are never exposed by the API; proxy URLs in status are credential-redacted.
- **Logging redaction:** URLs with embedded credentials and secret-like `password=`, `token=`, `secret=`, `api_key=`, `authorization=` values are redacted before events are stored or returned.
- **Local trust caveat:** the local proxy itself has no client authentication, so any process on the same machine can use `127.0.0.1:42828` while CouchHop runs. Do not expose these ports through port forwarding or bind them to a LAN interface. `settings.json` stores a custom proxy URL as entered (which may include credentials); protect your data folder accordingly.

---

## Tests

The suite covers URL parsing/redaction, settings persistence/validation, proxy tunneling and upstream SOCKS5/HTTP authentication, WARP/Tor/custom/direct lane logic, SQLite/log watchers, full guard state transitions, probe/resume/fork handoff, `service.json` wiring/backups/restoration, and server auth/CSP/endpoints using temporary environments and local fake servers — no real WARP, Tor, or OpenCode needed.

```bat
py -3 -m unittest discover -s tests -t .
```

Expected: **95 tests pass** (about 40 seconds on Windows).

---

## Project layout

```text
CouchHop/
  couchhop.cmd            Console launcher (py -3 or python)
  launch.pyw              Console-free launcher (pythonw / double-click)
  pyproject.toml          Optional packaging metadata, stdlib-only runtime
  README.md
  LICENSE                 MIT
  src/couchhop/
    __main__.py           CLI, port selection, existing-instance detection
    app.py                Orchestration, burn list, probe/resume, snapshot
    guard.py              Auto recovery state machine
    watcher.py            Read-only SQLite + log watcher
    opencode.py           Discovery, service.json wiring/backups, probe/resume/fork/launch
    egress.py             WARP, Tor NEWNYM, custom proxy, direct, IP checks
    proxy.py              Local HTTP/CONNECT proxy with HTTP/SOCKS5 upstreams
    server.py             Token-auth local JSON API + static UI server
    events.py             Event bus + rotating redacted log
    settings.py           Settings/state persistence and validation
    paths.py              Discovery of CouchHop/OpenCode/WARP/Tor paths
    util.py               JSON/atomic writes, command runner, redaction, HTTP proxy GET
    web/
      index.html          UI shell with CSP-compatible external assets
      app.css             Warm dark-amber theme
      app.js              Vanilla JS UI (polling, confirmations, actions)
      favicon.svg
  tests/
    support.py            Temp env, OpenCode SQLite fixtures, fake servers
    test_guard.py
    test_opencode.py
    test_proxy.py
    test_server.py
    test_util_egress.py
    test_watcher_app.py
```

---

## Troubleshooting

- **UI shows OTHER PROXY:** expected when OpenCode still points at old openhop (`http://127.0.0.1:41987`). CouchHop leaves it alone until you confirm **Fix everything** / **Turn protection on** / **Wire to CouchHop**.
- **WARP lane not ready:** check `warp-cli status` and `warp-cli settings`. CouchHop needs WARP connected in **WarpProxy** mode on the configured port (default 40000); **Repair WARP** in the UI tries to fix mode/protocol and reconnect.
- **Tor lane unavailable:** start Tor and confirm `127.0.0.1:9050` is listening. Hopping via Tor also needs control port `127.0.0.1:9051` with empty/null authentication enabled.
- **Custom lane rejected:** enter a valid `http://`, `https://`, or `socks5://` URL in Settings or the Custom dialog before selecting it. Custom proxies cannot be auto-rotated.
- **No model for a quota probe:** set **Probe model** in Settings (for example `opencode/deepseek-v4.1-flash-free#max`) or make sure OpenCode has recently run with `--model` so the CLI log contains one, or have a blocked session with a known model.
- **Service restart failed after wiring:** the save and backup still succeeded. Restart OpenCode Desktop or its service manually; the UI reports this as a warning.
- **OpenCode not detected:** use **Launch OpenCode** or verify the CLI/Desktop/DB/log paths in Diagnostics. Paths can be overridden with the environment variables listed above.
- **A stale tab says "Session token expired":** reload the page; each CouchHop start uses a new local token.

---

## Versioning and publishing

- Version: **2.0.0** in `src/couchhop/__init__.py` and `pyproject.toml`.
- Git tag: **`v2.0.0`**.
- The rewrite was published over the old v1.5 tree on `main` while preserving the repository's earlier commits and tags (`v1.1`–`v1.5`).
- Never commit `%LOCALAPPDATA%\CouchHop`, `service.json`, backups, probe/resume logs, or proxy credentials.

## License

MIT © 2026 YOGUMMY. See [LICENSE](LICENSE).
