/* CouchHop — local control center UI. Vanilla JS, no external dependencies. */
(() => {
  "use strict";

  const TOKEN = document.querySelector('meta[name="couchhop-token"]')?.content || "";
  const $ = (sel, root = document) => root.querySelector(sel);

  const state = {
    data: null,
    connected: false,
    everConnected: false,
    polling: false,
    busy: false,
    serverBusy: false,
    shuttingDown: false,
    authBlocked: false,
    view: "simple",
  };
  const modal = { kind: "", onConfirm: null };
  const VIEW_STORAGE_KEY = "couchhop.view.v1";

  const BASE_TITLE = "CouchHop — OpenCode Control Center";
  const NOTIFY_FILTERS = [
    ["all", "All"],
    ["unread", "Unread"],
    ["limit", "Limits"],
    ["recovery", "Recovery"],
    ["probe", "Probes"],
    ["egress", "Egress"],
    ["protection", "Protection"],
    ["system", "System"],
  ];
  const notify = {
    ready: false,
    seen: new Set(),
    maxId: 0,
    fingerprint: "",
    filter: "all",
  };
  let pendingSettings = location.hash === "#settings";

  function readSavedView() {
    try {
      return localStorage.getItem(VIEW_STORAGE_KEY) === "advanced" ? "advanced" : "simple";
    } catch (_err) {
      return "simple";
    }
  }

  function applyView(view, opts = {}) {
    const next = view === "advanced" ? "advanced" : "simple";
    state.view = next;
    if (document.body) document.body.dataset.view = next;
    document.querySelectorAll('[data-action="set-view"]').forEach((btn) => {
      const active = btn.dataset.view === next;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    });
    if (opts.persist) {
      try { localStorage.setItem(VIEW_STORAGE_KEY, next); } catch (_err) { /* ignore */ }
    }
    if (opts.scroll) {
      try { window.scrollTo({ top: 0, behavior: "smooth" }); } catch (_err) { /* ignore */ }
    }
    syncOverviewLayout();
  }

  function syncOverviewLayout() {
    const topbarRight = document.querySelector(".topbar-right");
    const dock = $("#overview-hero-dock");
    const bellSlot = $("#overview-bell-slot");
    const bell = document.querySelector(".bell-wrap");
    if (!topbarRight || !bell) return;
    const desktopSimple = document.body.classList.contains("has-titlebar") && document.body.dataset.view === "simple";
    const dockItems = [$("#pill-protection"), $("#pill-wiring"), document.querySelector(".view-switch")].filter(Boolean);
    if (desktopSimple) {
      if (dock) {
        for (const el of dockItems) {
          if (el.parentElement !== dock) dock.appendChild(el);
        }
      }
      if (bellSlot && bell.parentElement !== bellSlot) bellSlot.appendChild(bell);
      return;
    }
    // Advanced view or browser fallback: controls live back in the top bar,
    // with the bell last so the original order is preserved.
    if (bell.parentElement !== topbarRight) topbarRight.appendChild(bell);
    const anchor = bell;
    for (const el of dockItems) {
      if (el.parentElement !== topbarRight || el.nextElementSibling !== anchor) {
        topbarRight.insertBefore(el, anchor);
      }
    }
  }

  /* ------------------------------------------------------------------ icons */
  const ICONS = {
    shield: '<path d="M12 3 5 6v5c0 4.4 2.9 8.3 7 9.5 4.1-1.2 7-5.1 7-9.5V6l-7-3z"/><path d="m9 12 2.2 2.2L15.2 10"/>',
    layers: '<path d="m12 3 9 5-9 5-9-5 9-5z"/><path d="m3 12 9 5 9-5"/><path d="m3 16 9 5 9-5"/>',
    link: '<path d="M10 13a5 5 0 0 0 7.5.5l2-2a5 5 0 0 0-7-7l-1.2 1.2"/><path d="M14 11a5 5 0 0 0-7.5-.5l-2 2a5 5 0 0 0 7 7l1.2-1.2"/>',
    arrowRight: '<path d="M4 12h15"/><path d="m13 6 6 6-6 6"/>',
    refresh: '<path d="M20 11a8 8 0 0 0-14.3-4.9L4 8"/><path d="M4 4v4h4"/><path d="M4 13a8 8 0 0 0 14.3 4.9L20 16"/><path d="M20 20v-4h-4"/>',
    hop: '<path d="M16 3h5v5"/><path d="M4 20 21 3"/><path d="M21 16v5h-5"/><path d="m15 15 6 6"/><path d="m4 4 5 5"/>',
    activity: '<path d="M3 12h4l2.5-7 4.5 14 2.5-7H21"/>',
    check: '<path d="m5 12 4.5 4.5L19 7"/>',
    alert: '<path d="M12 4 3 20h18L12 4z"/><path d="M12 10v4"/><path d="M12 16.5h.01"/>',
    x: '<path d="m6 6 12 12"/><path d="M18 6 6 18"/>',
    play: '<path d="M8 5.5v13l11-6.5-11-6.5z"/>',
    terminal: '<path d="m4 7 5 5-5 5"/><path d="M12 17h8"/>',
    desktop: '<rect x="3" y="4" width="18" height="12" rx="1.5"/><path d="M8 20h8"/><path d="M12 16v4"/>',
    folder: '<path d="M3 6.5A1.5 1.5 0 0 1 4.5 5h4l2 2.5h9A1.5 1.5 0 0 1 21 9v8.5a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5v-11z"/>',
    sliders: '<path d="M4 6h9"/><path d="M17 6h3"/><path d="M4 12h3"/><path d="M11 12h9"/><path d="M4 18h11"/><path d="M20 18h0"/><circle cx="15" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="17" cy="18" r="2"/>',
    copy: '<rect x="8" y="8" width="12" height="12" rx="1.5"/><path d="M16 8V5.5A1.5 1.5 0 0 0 14.5 4h-9A1.5 1.5 0 0 0 4 5.5v9A1.5 1.5 0 0 0 5.5 16H8"/>',
    globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3c2.8 3 2.8 15 0 18"/><path d="M12 3c-2.8 3-2.8 15 0 18"/>',
    zap: '<path d="M13 2 4 14h7l-1 8 9-12h-7l1-8z"/>',
    sparkles: '<path d="M12 3.5 13.7 8l4.5 1.7-4.5 1.7L12 16l-1.7-4.6L5.8 9.7 10.3 8 12 3.5z"/><path d="m18.5 14 .8 2.2 2.2.8-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.8.8-2.2z"/><path d="M5 16.5v3"/><path d="M3.5 18h3"/>',
    trash: '<path d="M4 7h16"/><path d="M9 7V4h6v3"/><path d="M6 7l1 13h10l1-13"/><path d="M10 11v6"/><path d="M14 11v6"/>',
    chevronRight: '<path d="m9 5 7 7-7 7"/>',
    wrench: '<path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L4 17l3 3 5.3-5.3a4 4 0 0 0 5.4-5.4l-2.5 2.5-2.4-.6-.6-2.4 2.5-2.5z"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5"/><path d="M12 8h.01"/>',
    power: '<path d="M12 3v9"/><path d="M6.3 6.8a8 8 0 1 0 11.4 0"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    server: '<rect x="3" y="4" width="18" height="7" rx="1.5"/><rect x="3" y="13" width="18" height="7" rx="1.5"/><path d="M7 7.5h.01"/><path d="M7 16.5h.01"/><path d="M11 7.5h6"/><path d="M11 16.5h6"/>',
    database: '<ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v6c0 1.7 3.6 3 8 3s8-1.3 8-3V6"/><path d="M4 12v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/>',
    file: '<path d="M6 3h8l4 4v14H6V3z"/><path d="M14 3v4h4"/>',
    wifi: '<path d="M4 9a13 13 0 0 1 16 0"/><path d="M7 12.5a8 8 0 0 1 10 0"/><path d="M10 16a3 3 0 0 1 4 0"/><path d="M12 19h.01"/>',
    lock: '<rect x="5" y="10" width="14" height="10" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>',
    arrowUp: '<path d="M12 19V5"/><path d="m6 11 6-6 6 6"/>',
    arrowDown: '<path d="M12 5v14"/><path d="m18 13-6 6-6-6"/>',
    pulse: '<path d="M3 12h4l2.5-7 4.5 14 2.5-7H21"/>',
    bell: '<path d="M6 9a6 6 0 0 1 12 0c0 5 2 6.5 2 6.5H4S6 14 6 9z"/><path d="M10 19a2.2 2.2 0 0 0 4 0"/>',
  };

  function icon(name) {
    const body = ICONS[name] || ICONS.info;
    return `<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
  }

  /* ------------------------------------------------------------------ text */
  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch]));
  }

  function fmtDuration(seconds) {
    let s = Math.max(0, Math.floor(Number(seconds) || 0));
    if (s < 60) return `${s}s`;
    let m = Math.floor(s / 60);
    s %= 60;
    if (m < 60) return s ? `${m}m ${String(s).padStart(2, "0")}s` : `${m}m`;
    let h = Math.floor(m / 60);
    m %= 60;
    if (h < 24) return m ? `${h}h ${String(m).padStart(2, "0")}m` : `${h}h`;
    const d = Math.floor(h / 24);
    h %= 24;
    return h ? `${d}d ${String(h).padStart(2, "0")}h` : `${d}d`;
  }

  function fmtClock(ts) {
    if (!ts) return "—";
    const d = new Date(Number(ts) * 1000);
    if (Number.isNaN(d.getTime())) return "—";
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function fmtTime(ts) {
    if (!ts) return "—";
    const d = new Date(Number(ts) * 1000);
    if (Number.isNaN(d.getTime())) return "—";
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function fmtDateTime(ts) {
    if (!ts) return "—";
    const d = new Date(Number(ts) * 1000);
    if (Number.isNaN(d.getTime())) return "—";
    return `${d.toLocaleDateString()} ${d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
  }

  function fmtAgo(ts) {
    if (!ts) return "never";
    const d = Math.max(0, Date.now() / 1000 - Number(ts));
    if (d < 5) return "just now";
    return `${fmtDuration(d)} ago`;
  }

  function fmtUntil(ts) {
    if (!ts) return "—";
    const d = Number(ts) - Date.now() / 1000;
    if (d <= 0) return "now";
    return `in ${fmtDuration(d)}`;
  }

  function fmtBytes(bytes) {
    const n = Number(bytes) || 0;
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
    return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  }

  /* ------------------------------------------------------------------ API */
  async function api(path, body) {
    const headers = { "X-CouchHop-Token": TOKEN };
    const init = { method: "GET", headers, cache: "no-store" };
    if (body !== undefined) {
      init.method = "POST";
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    let res;
    try {
      res = await fetch(path, init);
    } catch (_err) {
      const err = new Error("Cannot reach CouchHop. Is it still running?");
      err.network = true;
      throw err;
    }
    let data = null;
    try {
      const text = await res.text();
      data = text ? JSON.parse(text) : null;
    } catch (_err) {
      data = null;
    }
    if (!res.ok) {
      const err = new Error((data && (data.message || data.error)) || `Request failed (HTTP ${res.status})`);
      err.status = res.status;
      throw err;
    }
    return data || { ok: false, message: "Empty response from CouchHop." };
  }

  /* ------------------------------------------------------------------ toasts */
  const TOAST_ICON = { info: "info", ok: "check", warn: "alert", error: "alert" };

  function toast(message, tone = "info", timeout) {
    const stack = $("#toast-stack");
    if (!stack || !message) return;
    const kind = ["info", "ok", "warn", "error"].includes(tone) ? tone : "info";
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.setAttribute("role", kind === "error" || kind === "warn" ? "alert" : "status");
    const iconEl = document.createElement("span");
    iconEl.className = "toast-icon";
    iconEl.innerHTML = icon(TOAST_ICON[kind]);
    const text = document.createElement("span");
    text.textContent = String(message);
    el.append(iconEl, text);
    stack.appendChild(el);
    while (stack.children.length > 5) stack.firstElementChild.remove();
    const ms = timeout || (kind === "error" ? 8000 : kind === "warn" ? 6500 : 4500);
    setTimeout(() => {
      el.classList.add("leaving");
      setTimeout(() => el.remove(), 220);
    }, ms);
  }

  function syncBusyClass() {
    document.body.classList.toggle("busy", Boolean(state.busy || state.serverBusy));
  }

  function setBusy(busy) {
    state.busy = Boolean(busy);
    syncBusyClass();
  }

  async function runTask(fn) {
    if (state.busy) return;
    if (state.shuttingDown) {
      toast("CouchHop is shutting down.", "warn");
      return;
    }
    if (state.authBlocked) {
      toast("Reload the CouchHop page to get a fresh session token.", "warn");
      return;
    }
    setBusy(true);
    try {
      const out = await fn();
      if (out && out.message && !out.silent) {
        toast(out.message, out.tone || "info", out.timeout);
      }
    } catch (err) {
      toast(err.message || String(err), "error");
    } finally {
      setBusy(false);
      if (!state.shuttingDown && !state.authBlocked) await refreshState();
    }
  }

  /* ------------------------------------------------------------------ modal */
  function modalShell({ title, sub = "", body }) {
    return `<div class="modal" role="dialog" aria-modal="true" aria-label="${esc(title)}">
      <div class="modal-head">
        <div><h2 class="modal-title">${esc(title)}</h2>${sub ? `<div class="modal-sub">${sub}</div>` : ""}</div>
        <button class="modal-close" type="button" data-action="close-modal" aria-label="Close">${icon("x")}</button>
      </div>
      ${body}
    </div>`;
  }

  function openModal(html, opts = {}) {
    const root = $("#modal-root");
    if (!root) return;
    root.innerHTML = html;
    root.classList.remove("hidden");
    root.setAttribute("aria-hidden", "false");
    modal.kind = opts.kind || "generic";
    modal.onConfirm = opts.onConfirm || null;
    const sel = opts.focus || ".modal-close";
    setTimeout(() => {
      const el = root.querySelector(sel);
      if (el && typeof el.focus === "function") el.focus();
    }, 30);
  }

  function closeModal() {
    const root = $("#modal-root");
    if (!root) return;
    root.classList.add("hidden");
    root.setAttribute("aria-hidden", "true");
    root.innerHTML = "";
    modal.kind = "";
    modal.onConfirm = null;
  }

  function askConfirm({ title, sub = "", body = "", confirmLabel = "Confirm", tone = "primary", onConfirm }) {
    const cls = tone === "danger" ? "btn-danger" : "btn-primary";
    openModal(modalShell({
      title,
      sub,
      body: `<div class="modal-body">${body}</div>
        <div class="modal-actions">
          <button class="btn btn-ghost" type="button" data-action="close-modal">Cancel</button>
          <button class="btn ${cls}" type="button" data-action="modal-confirm">${esc(confirmLabel)}</button>
        </div>`,
    }), { kind: "confirm", onConfirm, focus: ".modal-close" });
  }

  /* ------------------------------------------------------------------ derived helpers */
  function setPill(el, tone, text) {
    if (!el) return;
    el.className = `pill pill-${tone}`;
    const label = el.querySelector(".pill-text");
    if (label) label.textContent = text;
  }

  function wiringInfo(wiring) {
    if (wiring?.wired_to_couchhop) return { tone: "ok", text: "COUCHHOP WIRED" };
    if (wiring?.foreign_proxy) return { tone: "warn", text: "OTHER PROXY" };
    if (wiring?.error) return { tone: "bad", text: "CONFIG ERROR" };
    if (wiring?.exists) return { tone: "info", text: "DIRECT" };
    return { tone: "bad", text: "NO CONFIG" };
  }

  function guardInfo(guard) {
    if (!guard?.running) return { label: "STOPPED", tone: "bad" };
    const map = {
      off: ["PAUSED", "dim"],
      idle: ["IDLE", "dim"],
      watching: ["WATCHING", "ok"],
      probing: ["PROBING", "info"],
      resuming: ["RECOVERING", "info"],
      hopping: ["HOPPING", "info"],
      backoff: ["COOLING DOWN", "warn"],
    };
    const [label, tone] = map[guard.state] || ["IDLE", "dim"];
    return { label, tone };
  }

  function guardBusy(data) {
    return Boolean(data.app.protection && ["probing", "resuming", "hopping"].includes(data.guard.state));
  }

  function laneShort(id) {
    return { warp: "WARP", tor: "Tor", custom: "Custom", direct: "Direct" }[id] || id;
  }

  function titleCase(text) {
    const s = String(text || "").trim().toLowerCase();
    return s ? s.charAt(0).toUpperCase() + s.slice(1) : "";
  }

  function laneIcon(id) {
    return { warp: "shield", tor: "layers", custom: "link", direct: "arrowRight" }[id] || "globe";
  }

  function probeSummary(lp) {
    if (!lp || !lp.verdict) return "No quota probe yet";
    const v = lp.verdict === "works" ? "works" : lp.verdict === "spent" ? "spent" : "inconclusive";
    return `Last probe: ${v} · ${fmtAgo(lp.at)}`;
  }

  function notificationCategory(category) {
    const map = {
      limit: { label: "Limit", icon: "alert" },
      recovery: { label: "Recovery", icon: "sparkles" },
      probe: { label: "Probe", icon: "activity" },
      egress: { label: "Egress", icon: "hop" },
      protection: { label: "Protection", icon: "shield" },
      system: { label: "System", icon: "server" },
    };
    return map[category] || { label: category ? String(category) : "Notice", icon: "info" };
  }

  function notificationFingerprint(items) {
    return `${notify.filter}|` + items.map((i) => `${i.id}:${i.read ? 1 : 0}`).join(",");
  }

  function syncBell(data) {
    const n = data?.notifications || {};
    const unread = Number(n.unread) || 0;
    const total = Number(n.total) || 0;
    const enabled = n.enabled !== false;
    const bell = $("#btn-notifications");
    const badge = $("#bell-badge");
    if (badge) {
      badge.textContent = unread > 99 ? "99+" : String(unread);
      badge.classList.toggle("hidden", unread <= 0);
    }
    if (bell) {
      bell.classList.toggle("has-unread", unread > 0);
      bell.classList.toggle("is-muted", !enabled);
      bell.setAttribute("aria-label", unread > 0 ? `Notifications, ${unread} unread` : "Notifications");
      bell.title = !enabled
        ? "Notifications are turned off in Settings"
        : unread > 0
          ? `${unread} unread notification${unread === 1 ? "" : "s"} · ${total} total`
          : total
            ? `Notifications · ${total} recent`
            : "Notifications";
    }
    document.title = unread > 0 ? `(${unread > 99 ? "99+" : unread}) ${BASE_TITLE}` : BASE_TITLE;
  }

  function syncNotifications(data) {
    const n = data?.notifications || {};
    const items = Array.isArray(n.items) ? n.items : [];
    const ids = items.map((i) => String(i.id));
    const maxId = items.reduce((m, i) => Math.max(m, Number(i.id) || 0), 0);
    if (!notify.ready) {
      notify.ready = true;
      notify.seen = new Set(ids);
      notify.maxId = maxId;
      return;
    }
    if (maxId < notify.maxId) {
      // The backend restarted and notification ids start over; re-seed quietly.
      notify.seen = new Set(ids);
      notify.maxId = maxId;
      if (modal.kind === "notifications") renderNotificationsModal();
      return;
    }
    const fresh = items.filter((i) => !notify.seen.has(String(i.id)));
    if (!fresh.length) return;
    for (const item of fresh) notify.seen.add(String(item.id));
    notify.maxId = Math.max(notify.maxId, maxId);
    const toToast = fresh.filter((i) => !i.read).slice(0, 3);
    for (const item of toToast) {
      const tone = ["info", "ok", "warn", "error"].includes(item.tone) ? item.tone : "info";
      toast(String(item.message || item.title || "CouchHop notification"), tone, tone === "error" ? 8000 : 6000);
    }
    if (fresh.length > toToast.length) {
      const extra = fresh.length - toToast.length;
      toast(`+${extra} more notification${extra === 1 ? "" : "s"} in the bell menu.`, "info", 4500);
    }
    if (modal.kind === "notifications") renderNotificationsModal();
  }

  /* ------------------------------------------------------------------ render */
  function showPanels() {
    $("#overview-panel")?.classList.remove("hidden");
    $("#overview-actions")?.classList.remove("hidden");
    $("#overview-extra")?.classList.remove("hidden");
    $("#overview-hint")?.classList.remove("hidden");
    $("#guard-panel")?.classList.remove("hidden");
    $("#stats-grid")?.classList.remove("hidden");
    $(".main-grid")?.classList.remove("hidden");
    $(".hero-grid")?.classList.remove("single");
  }

  function render() {
    const data = state.data;
    if (!data) return;
    showPanels();
    const scrolls = {};
    document.querySelectorAll(".session-list, .activity-list").forEach((el) => {
      const key = el.classList.contains("session-list") ? "sessions" : "activity";
      scrolls[key] = el.scrollTop;
    });
    renderTopbar(data);
    syncNotifications(data);
    renderOverview(data);
    renderProtection(data);
    renderGuard(data);
    renderStats(data);
    renderSessions(data);
    renderActivity(data);
    renderRoute(data);
    renderDiagnostics(data);
    document.querySelectorAll(".session-list, .activity-list").forEach((el) => {
      const key = el.classList.contains("session-list") ? "sessions" : "activity";
      if (scrolls[key] !== undefined) el.scrollTop = scrolls[key];
    });
    maybeOpenPendingSettings();
  }

  function renderOverview(data) {
    const hero = $("#overview-hero");
    const heroBody = $("#overview-hero-body");
    const actions = $("#overview-actions");
    const controls = $("#overview-controls");
    const recent = $("#overview-recent");
    if (!hero || !heroBody) return;

    const on = Boolean(data.app.protection);
    const wiring = data.opencode?.wiring || {};
    const wired = Boolean(wiring.wired_to_couchhop);
    const foreign = Boolean(wiring.foreign_proxy);
    const egress = data.egress || {};
    const active = egress.active || "";
    const lane = egress.label || laneShort(active) || "No lane";
    const ip = egress.ip || "";
    const info = egress.ip_info || {};
    const settings = data.app.settings || {};
    const g = data.guard || {};
    const gi = guardInfo(g);
    const blocked = Number(data.stats?.blocked_count) || 0;
    const resolved = Number(data.stats?.resolved_count) || 0;
    const tracked = Number(data.stats?.active_sessions) || 0;
    const proxyRunning = Boolean(data.proxy?.running);
    const proxyPort = data.proxy?.port || data.app.proxy_port || "";
    const busy = guardBusy(data) || Boolean(data.busy);
    const laneAvailable = Boolean(egress.lanes?.[active]?.available);

    let tone = "ok";
    let title = "You’re protected";
    let sub = `OpenCode is routed through ${lane} and auto-recovery is watching for free limits.`;
    if (!state.connected) {
      tone = "warn";
      title = "Reconnecting to CouchHop";
      sub = "Showing the last known state while CouchHop retries the local connection.";
    } else if (!on) {
      tone = "idle";
      title = "Protection is paused";
      sub = foreign
        ? "OpenCode is using another proxy right now. Turn protection on to route it through CouchHop."
        : "OpenCode is on its normal connection. Turn protection on to use a fresh egress and automatic limit recovery.";
    } else if (!wired) {
      tone = "warn";
      title = "OpenCode needs wiring";
      sub = "Protection is on, but OpenCode is not routed through CouchHop yet. Run Fix everything to connect it.";
    } else if (blocked > 0) {
      tone = "warn";
      title = `${blocked} blocked session${blocked === 1 ? " waiting" : "s waiting"}`;
      sub = `CouchHop is recovering blocked chats through ${lane}. Review or continue them whenever you’re ready.`;
    } else if (!proxyRunning || !laneAvailable) {
      tone = "warn";
      title = "The egress route needs a check";
      sub = !proxyRunning
        ? "The local proxy is not running. Run Fix everything to bring the route back."
        : `${lane} is not ready right now. Run Fix everything or choose another lane in Advanced.`;
    }

    const statusLabel = !state.connected
      ? "Reconnecting"
      : on
        ? (wired ? (blocked > 0 ? "Recovering" : "Active") : "Needs wiring")
        : "Paused";
    const heroIcon = tone === "ok" ? "shield" : tone === "idle" ? "power" : "alert";
    const egressFacts = [];
    if (ip) {
      if (info.warp) egressFacts.push(`WARP ${info.warp}`);
      if (info.colo) egressFacts.push(info.colo);
      if (info.loc) egressFacts.push(info.loc);
      egressFacts.push(egress.ip_at ? `Checked ${fmtAgo(egress.ip_at)}` : "Not checked yet");
    } else {
      egressFacts.push("Not checked yet");
    }

    const alerts = [];
    if (egress.warp_leak) {
      alerts.push(`<div class="burn-banner">${icon("alert")}<div><strong>WARP is not carrying OpenCode traffic.</strong> Cloudflare reports warp=${esc(info.warp || "off")}. Run Fix everything or Repair WARP in Advanced.</div></div>`);
    }
    if (egress.current_burned) {
      const b = egress.current_burned;
      alerts.push(`<div class="burn-banner">${icon("alert")}<div><strong>Current IP is on the burn list${b.reason ? ` (${esc(b.reason)})` : ""}.</strong> Free quota should return around ${esc(fmtClock(b.until))} (${esc(fmtUntil(b.until))}). The guard will hop when it runs.</div></div>`);
    }
    if (on && wired && egress.ip_at && Date.now() / 1000 - Number(egress.ip_at) > 120) {
      alerts.push(`<div class="burn-banner">${icon("alert")}<div><strong>IP check is stale.</strong> Last verified ${esc(fmtAgo(egress.ip_at))}. Open Advanced → Protection and press Check IP.</div></div>`);
    }

    const guardLabel = titleCase(gi.label || "Idle");
    const guardSub = !on ? "Paused with protection" : blocked ? "Recovery in progress" : titleCase(String(g.last_note || "Watching for blocked sessions"));
    const guardTone = gi.tone === "ok" ? "ok" : gi.tone === "warn" ? "warn" : gi.tone === "bad" ? "bad" : "";
    const wireSub = wired
      ? `Proxy 127.0.0.1:${proxyPort} · wired`
      : foreign
        ? "Another proxy is configured"
        : wiring.exists ? "Service config has no proxy" : "No service config yet";
    const routeTone = on && wired ? "ok" : "warn";
    const sessionsTone = blocked > 0 ? "warn" : "ok";

    hero.className = `overview-hero ov-hero-${tone}`;
    heroBody.innerHTML = `
      <div class="ov-hero-main">
        <div class="ov-hero-icon">${icon(heroIcon)}</div>
        <div class="ov-hero-copy">
          <div class="ov-kicker">OpenCode protection</div>
          <h1 class="ov-hero-title">${esc(title)}</h1>
          <p class="ov-hero-sub">${esc(sub)}</p>
        </div>
      </div>
      ${alerts.length ? `<div class="ov-alerts">${alerts.join("")}</div>` : ""}
      <div class="ov-facts">
        <div class="ov-fact">
          <div class="ov-fact-k">Route</div>
          <div class="ov-fact-v ${routeTone}">${esc(lane)}</div>
          <div class="ov-fact-s">${esc(wireSub)}</div>
        </div>
        <div class="ov-fact">
          <div class="ov-fact-k">Egress IP</div>
          <div class="ov-fact-v mono ${ip ? "" : "empty"}">${ip ? esc(ip) : "Not checked"}</div>
          <div class="ov-fact-s">${esc(egressFacts.join(" · "))}</div>
        </div>
        <div class="ov-fact">
          <div class="ov-fact-k">Auto recovery</div>
          <div class="ov-fact-v ${guardTone}">${esc(guardLabel)}</div>
          <div class="ov-fact-s">${esc(guardSub)}</div>
        </div>
        <div class="ov-fact">
          <div class="ov-fact-k">Sessions</div>
          <div class="ov-fact-v ${sessionsTone}">${blocked} blocked</div>
          <div class="ov-fact-s">${resolved} resolved · ${tracked} tracked</div>
        </div>
      </div>`;

    if (actions) {
      const laneRotates = active === "warp" || active === "tor";
      const canHop = laneRotates && !busy && state.connected;
      const hopSub = active === "warp"
        ? "Rotate WARP and keep your chats"
        : active === "tor"
          ? "Get a fresh Tor exit address"
          : "Not available on this lane";
      const fixSub = wired
        ? "Recheck route, wiring and guard"
        : "Wire OpenCode and restore protection";
      const launchSub = state.connected
        ? (on && wired ? "Open the app, already protected" : "Open OpenCode with CouchHop ready")
        : "Open OpenCode";
      actions.innerHTML = `
        <button class="ov-action ov-action-primary" id="btn-launch" type="button" data-action="launch">
          <span class="ov-action-icon">${icon("play")}</span>
          <span class="ov-action-copy"><span class="ov-action-title">Launch OpenCode</span><span class="ov-action-sub">${esc(launchSub)}</span></span>
          <span class="ov-action-arrow">${icon("arrowRight")}</span>
        </button>
        <button class="ov-action" id="btn-hop" type="button" data-action="hop" ${canHop ? "" : "disabled"} title="${esc(canHop ? "Rotate the egress IP now" : laneRotates ? "Wait for CouchHop to finish its current task" : "This egress lane has no rotation hook")}">
          <span class="ov-action-icon">${icon("hop")}</span>
          <span class="ov-action-copy"><span class="ov-action-title">Hop now</span><span class="ov-action-sub">${esc(hopSub)}</span></span>
          <span class="ov-action-arrow">${icon("arrowRight")}</span>
        </button>
        <button class="ov-action" id="btn-fix" type="button" data-action="fix" ${state.connected && !busy ? "" : "disabled"}>
          <span class="ov-action-icon">${icon("wrench")}</span>
          <span class="ov-action-copy"><span class="ov-action-title">Fix everything</span><span class="ov-action-sub">${esc(fixSub)}</span></span>
          <span class="ov-action-arrow">${icon("arrowRight")}</span>
        </button>`;
    }

    if (controls) {
      controls.innerHTML = `
        <div class="ov-card-head">
          <div>
            <div class="ov-card-title">Protection essentials</div>
            <div class="ov-card-sub">The switches that matter day to day — nothing extra.</div>
          </div>
          <button class="btn btn-ghost btn-sm" type="button" data-action="settings">${icon("sliders")} Settings</button>
        </div>
        <div class="setting-row setting-row-main">
          <div class="setting-copy">
            <div class="setting-title">Protection<span class="setting-tag ${on ? "on" : ""}">${on ? "ON" : "OFF"}</span></div>
            <div class="setting-desc">${esc(on ? (wired ? `Routing OpenCode through ${lane}.` : "Protection is on, but OpenCode still needs wiring.") : "Paused — OpenCode uses its normal connection.")}</div>
          </div>
          <button class="switch big" type="button" role="switch" aria-checked="${on}" aria-label="Toggle protection" data-action="toggle-protection"></button>
        </div>
        ${settingRow("auto_resume", "Auto recovery", "Retry the old chat, then continue fresh automatically.", settings.auto_resume)}
        ${settingRow("probe_before_resume", "Probe first", "Test a throwaway probe chat before touching real chats.", settings.probe_before_resume)}
        ${settingRow("auto_hop_idle", "Auto-hop", "Rotate WARP or Tor when the current IP is spent.", settings.auto_hop_idle)}`;
    }

    if (recent) {
      const events = Array.isArray(data.events) ? [...data.events].reverse() : [];
      const n = data.notifications || {};
      const unread = Number(n.unread) || 0;
      const slice = events.slice(0, 4);
      const rows = slice.map((ev) => {
        const level = ["info", "ok", "warn", "error", "debug"].includes(ev.level) ? ev.level : "info";
        return `<div class="ov-feed-row event-${level}">
          <span class="event-dot"></span>
          <div class="ov-feed-msg"><span class="kind">${esc(ev.kind || "app")}</span>${esc(ev.message || "")}</div>
          <span class="ov-feed-time">${esc(fmtTime(ev.ts))}</span>
        </div>`;
      }).join("");
      recent.innerHTML = `
        <div class="ov-card-head">
          <div>
            <div class="ov-card-title">Recent activity</div>
            <div class="ov-card-sub">${events.length} event${events.length === 1 ? "" : "s"} kept locally · ${unread} unread alert${unread === 1 ? "" : "s"}</div>
          </div>
          <button class="btn btn-ghost btn-sm ov-alert-btn" type="button" data-action="notifications" aria-label="Open notifications">
            ${icon("bell")}<span>Alerts</span>${unread ? `<span class="ov-unread">${unread > 99 ? "99+" : unread}</span>` : ""}
          </button>
        </div>
        ${slice.length
          ? `<div class="ov-feed">${rows}</div>`
          : `<div class="ov-empty">${icon("activity")}<span>No activity yet. Hops, probes and recoveries will appear here as CouchHop works.</span></div>`}
        <div class="ov-recent-foot">
          <span class="ov-recent-note">${esc(probeSummary(data.last_probe))}</span>
          <button class="link-inline" type="button" data-action="set-view" data-view="advanced">View all activity ${icon("arrowRight")}</button>
        </div>`;
    }
  }

  function renderTopbar(data) {
    const protPill = $("#pill-protection");
    const wirePill = $("#pill-wiring");
    const rail = $("#topbar-rail");
    if (!state.connected) {
      setPill(protPill, "bad", "OFFLINE");
      setPill(wirePill, "dim", "NO LINK");
      if (rail) {
        rail.innerHTML = `<div class="rail-item rail-offline"><span class="live-beacon bad"></span><span class="rail-v">Backend unreachable</span></div>`;
        rail.classList.add("is-offline");
      }
      return;
    }
    if (rail) rail.classList.remove("is-offline");
    syncBell(data);
    const on = Boolean(data.app.protection);
    setPill(protPill, on ? "ok" : "dim", on ? "PROTECTED" : "PAUSED");
    if (protPill) protPill.title = on ? "Protection is on" : "Protection is paused";
    const wi = wiringInfo(data.opencode.wiring);
    setPill(wirePill, wi.tone, wi.text);
    if (wirePill) {
      wirePill.title = data.opencode.wiring.wired_to_couchhop
        ? `OpenCode is routed through ${data.opencode.wiring.proxy_url || "CouchHop"}`
        : data.opencode.wiring.foreign_proxy
          ? `OpenCode is using another proxy: ${data.opencode.wiring.proxy_url || "unknown"}`
          : data.opencode.wiring.exists
            ? "OpenCode service.json has no proxy configuration"
            : "OpenCode service.json was not found";
    }
    if (rail) {
      const gi = guardInfo(data.guard || {});
      const blocked = Number(data.stats?.blocked_count) || 0;
      const requests = Number(data.proxy?.total) || 0;
      const lane = data.egress?.label || laneShort(data.egress?.active || "");
      const guardBeacon = gi.tone === "ok" ? "" : gi.tone === "warn" ? "warn" : gi.tone === "bad" ? "bad" : "dim";
      rail.innerHTML = `
        <div class="rail-item" title="Guard state">
          <span class="rail-k"><span class="live-beacon ${guardBeacon}"></span>Guard</span>
          <span class="rail-v ${gi.tone === "ok" ? "ok" : gi.tone === "warn" ? "warn" : ""}">${esc(gi.label)}</span>
        </div>
        <span class="rail-div" aria-hidden="true"></span>
        <div class="rail-item" title="Blocked session queue">
          <span class="rail-k">Queue</span>
          <span class="rail-v ${blocked ? "warn" : "ok"}">${blocked} blocked</span>
        </div>
        <span class="rail-div" aria-hidden="true"></span>
        <div class="rail-item" title="Local proxy traffic">
          <span class="rail-k">Proxy</span>
          <span class="rail-v mono">${esc(requests)} req</span>
        </div>
        <span class="rail-div" aria-hidden="true"></span>
        <div class="rail-item rail-lane" title="Active egress lane">
          <span class="rail-k">Lane</span>
          <span class="rail-v">${esc(lane)}</span>
        </div>`;
    }
  }

  function renderProtection(data) {
    const panel = $("#protection-panel");
    if (!panel) return;
    const egress = data.egress;
    const settings = data.app.settings;
    const active = egress.active;
    const ip = egress.ip || "";
    const info = egress.ip_info || {};
    const on = Boolean(data.app.protection);
    const wired = Boolean(data.opencode.wiring.wired_to_couchhop);
    const busy = guardBusy(data) || Boolean(data.busy);
    const laneAvailable = Boolean(egress.lanes?.[active]?.available);
    const probeRunning = on && data.guard.state === "probing";

    let desc;
    if (on) {
      desc = wired
        ? `OpenCode is routed through 127.0.0.1:${data.proxy.port} via ${egress.label || laneShort(active)}.`
        : "Protection is marked on, but OpenCode is not wired to CouchHop. Press Fix everything.";
    } else if (data.opencode.wiring.foreign_proxy) {
      desc = "OpenCode is using another proxy. Turning protection on backs up service.json and rewires it to CouchHop.";
    } else {
      desc = "Turn on to route OpenCode through a clean egress and recover blocked sessions automatically.";
    }

    const laneButtons = ["warp", "tor", "custom", "direct"].map((id) => {
      const lane = egress.lanes?.[id] || { available: false, label: id, detail: "" };
      const isActive = id === active;
      const stateText = isActive ? "ACTIVE" : lane.available ? "READY" : "OFFLINE";
      const stateClass = isActive ? "" : lane.available ? "ok" : "warn";
      return `<button class="lane-btn ${isActive ? "active" : ""} ${lane.available ? "" : "unavailable"}" type="button" data-action="lane" data-lane="${id}" title="${esc(lane.detail || lane.label || id)}">
        <span class="lane-icon">${icon(laneIcon(id))}</span>
        <span class="lane-copy">
          <span class="lane-name">${esc(laneShort(id))}</span>
          <span class="lane-state ${stateClass}">${stateText}</span>
        </span>
      </button>`;
    }).join("");

    const meta = [];
    if (info.warp) meta.push(`<span>WARP ${esc(info.warp)}</span>`);
    if (info.colo) meta.push(`<span>Colo ${esc(info.colo)}</span>`);
    if (info.loc) meta.push(`<span>Loc ${esc(info.loc)}</span>`);
    meta.push(`<span>${egress.ip_at ? `Checked ${esc(fmtAgo(egress.ip_at))}` : "Not checked yet"}</span>`);
    if (egress.burned_count) meta.push(`<span>${egress.burned_count} burned IP${egress.burned_count === 1 ? "" : "s"}</span>`);

    const banners = [];
    if (!state.connected) {
      banners.push(`<div class="burn-banner">${icon("alert")}<div><strong>Connection lost.</strong> Showing the last known state while CouchHop retries.</div></div>`);
    }
    if (egress.warp_leak) {
      banners.push(`<div class="burn-banner">${icon("alert")}<div><strong>WARP is not carrying OpenCode traffic.</strong> Cloudflare reports warp=${esc(info.warp || "off")}. Press Fix everything or Repair WARP.</div></div>`);
    }
    if (egress.current_burned) {
      const b = egress.current_burned;
      banners.push(`<div class="burn-banner">${icon("alert")}<div><strong>Current IP is on the burn list${b.reason ? ` (${esc(b.reason)})` : ""}.</strong> Free quota should return around ${esc(fmtClock(b.until))} (${esc(fmtUntil(b.until))}). The guard will hop when it runs.</div></div>`);
    }
    if (on && wired && egress.ip_at && Date.now() / 1000 - Number(egress.ip_at) > 120) {
      banners.push(`<div class="burn-banner">${icon("alert")}<div><strong>IP check is stale.</strong> Last verified ${esc(fmtAgo(egress.ip_at))}. Press Check IP to verify the current egress.</div></div>`);
    }

    const ipDisabled = !state.connected || !ip;

    const px = data.proxy || {};
    const totalReq = Number(px.total) || 0;
    const activeReq = Number(px.active) || 0;
    const proxyErrors = Number(px.errors) || 0;
    const bytesUp = Number(px.bytes_up) || 0;
    const bytesDown = Number(px.bytes_down) || 0;
    const uptime = px.started_at ? Math.max(0, Date.now() / 1000 - Number(px.started_at)) : 0;
    const proxyRunning = Boolean(px.running);
    const telemetry = `<div class="telemetry">
      <div class="telemetry-head">
        <div class="telemetry-title"><span class="live-beacon ${proxyRunning ? "" : "bad"}"></span>Local proxy telemetry<span class="telemetry-sub">127.0.0.1:${esc(px.port || data.proxy.port || "")}</span></div>
        <span class="live-tag ${proxyRunning ? "" : "bad"}">${proxyRunning ? "Live" : "Stopped"}</span>
      </div>
      <div class="telemetry-grid">
        <div class="telemetry-tile">
          <div class="telemetry-icon">${icon("server")}</div>
          <div class="telemetry-copy">
            <div class="telemetry-value">${esc(totalReq.toLocaleString())}</div>
            <div class="telemetry-label">Requests</div>
            <div class="telemetry-meta" title="${esc(activeReq)} connection${activeReq === 1 ? "" : "s"} in flight">${esc(activeReq)} in flight</div>
          </div>
        </div>
        <div class="telemetry-tile tone-ok">
          <div class="telemetry-icon">${icon("pulse")}</div>
          <div class="telemetry-copy">
            <div class="telemetry-value">${esc(fmtBytes(bytesUp + bytesDown))}</div>
            <div class="telemetry-label">Data moved</div>
            <div class="telemetry-meta telemetry-split" title="↑ ${esc(fmtBytes(bytesUp))} sent · ↓ ${esc(fmtBytes(bytesDown))} received"><span class="tx-up">${icon("arrowUp")}${esc(fmtBytes(bytesUp))}</span><span class="tx-down">${icon("arrowDown")}${esc(fmtBytes(bytesDown))}</span></div>
          </div>
        </div>
        <div class="telemetry-tile ${proxyErrors ? "tone-bad" : "tone-ok"}">
          <div class="telemetry-icon">${icon(proxyErrors ? "alert" : "shield")}</div>
          <div class="telemetry-copy">
            <div class="telemetry-value">${esc(proxyErrors.toLocaleString())}</div>
            <div class="telemetry-label">Proxy errors</div>
            <div class="telemetry-meta" title="${esc(px.last_error || "No proxy errors")}">${proxyErrors ? esc(px.last_error || "See diagnostics") : "Clean tunnel"}</div>
          </div>
        </div>
        <div class="telemetry-tile">
          <div class="telemetry-icon">${icon("clock")}</div>
          <div class="telemetry-copy">
            <div class="telemetry-value">${esc(fmtDuration(uptime))}</div>
            <div class="telemetry-label">Uptime</div>
            <div class="telemetry-meta">since startup</div>
          </div>
        </div>
      </div>
    </div>`;

    panel.innerHTML = `
      <div class="panel-head">
        <div class="panel-head-copy">
          <div class="eyebrow">Egress control</div>
          <h2 class="panel-title">Protection</h2>
          <div class="panel-sub">Route OpenCode through a fresh egress and recover blocked sessions automatically.</div>
        </div>
        <div class="panel-actions">
          <span class="badge ${laneAvailable ? "badge-resolved" : "badge-blocked"}">${esc(egress.label || laneShort(active))}</span>
        </div>
      </div>
      <div class="protection-layout">
        <div class="toggle-row ${on ? "is-on" : ""}">
          <div class="toggle-copy">
            <div class="toggle-title">${on ? "Protection is on" : "Protection is paused"}</div>
            <div class="toggle-desc">${esc(desc)}</div>
          </div>
          <button class="switch big" type="button" role="switch" aria-checked="${on}" aria-label="Toggle protection" data-action="toggle-protection"></button>
        </div>
        ${banners.join("")}
        <div class="lane-grid" role="group" aria-label="Egress lane">${laneButtons}</div>
        <div class="ip-card">
          <div class="ip-main">
            <div class="ip-label">Current egress IP</div>
            <div class="ip-value ${ip ? "" : "empty"}">${ip ? esc(ip) : "No IP checked yet"}</div>
            <div class="ip-meta">${meta.join('<span class="sep">·</span>')}</div>
          </div>
          <div class="ip-actions">
            <button class="btn btn-ghost btn-sm btn-icon" type="button" data-action="copy-ip" aria-label="Copy IP address" title="Copy IP address" ${ipDisabled ? "disabled" : ""}>${icon("copy")}</button>
            <button class="btn btn-sm" type="button" data-action="check-ip" ${busy || !state.connected ? "disabled" : ""}>${icon("refresh")} Check IP</button>
          </div>
        </div>
        <div class="action-row">
          <button class="btn btn-amber" type="button" data-action="hop" ${(active !== "warp" && active !== "tor") || busy || !state.connected ? "disabled" : ""} title="${active === "warp" || active === "tor" ? "Rotate the egress IP now" : "This lane has no rotation hook"}">${icon("hop")} Hop now</button>
          <button class="btn" type="button" data-action="probe" ${busy || probeRunning || !state.connected ? "disabled" : ""} title="Open a fresh archived probe chat to test free quota">${icon("activity")} ${probeRunning ? "Probing…" : "Test quota"}</button>
          <span class="spacer"></span>
          <span class="badge badge-dim">${esc(probeSummary(data.last_probe))}</span>
        </div>
        ${telemetry}
      </div>`;
  }

  function settingRow(key, title, desc, value) {
    const on = Boolean(value);
    return `<div class="setting-row">
      <div class="setting-copy">
        <div class="setting-title">${esc(title)}<span class="setting-tag ${on ? "on" : ""}">${on ? "ON" : "OFF"}</span></div>
        <div class="setting-desc">${esc(desc)}</div>
      </div>
      <button class="switch" type="button" role="switch" aria-checked="${on}" aria-label="${esc(title)}" data-action="quick-setting" data-setting="${esc(key)}"></button>
    </div>`;
  }

  function renderGuard(data) {
    const panel = $("#guard-panel");
    if (!panel) return;
    const g = data.guard || {};
    const s = data.app.settings;
    const gi = guardInfo(g);
    const blocked = Number(data.stats.blocked_count) || 0;
    const maxHops = Number(s.max_hops_without_success) || 3;
    const consecutive = Number(g.consecutive_burned) || 0;
    let nextText = "Watching for blocked sessions";
    let nextTone = "";
    if (!data.app.protection) {
      nextText = "Paused";
    } else if (Number(g.backoff_remaining) > 0) {
      nextText = `Cooling down · ${fmtDuration(g.backoff_remaining)}`;
      nextTone = "warn";
    } else if (Number(g.next_action_in) > 0) {
      nextText = `Next attempt ${fmtUntil(g.next_action_at)}`;
      nextTone = "warn";
    } else if (g.state === "probing" || g.state === "resuming" || g.state === "hopping") {
      nextText = gi.label;
      nextTone = "warn";
    }
    const note = String(g.last_note || "").trim();
    panel.innerHTML = `
      <div class="panel-head">
        <div class="panel-head-copy">
          <div class="eyebrow">Auto recovery</div>
          <h2 class="panel-title">Guard</h2>
          <div class="panel-sub">Retries blocked chats once, then continues them in a brand-new chat seeded with compact context.</div>
        </div>
        <div class="panel-actions"><span class="pill pill-${gi.tone}"><span class="dot"></span><span class="pill-text">${esc(gi.label)}</span></span></div>
      </div>
      <div class="guard-metric">
        <div class="metric-number ${blocked === 0 ? "zero" : ""}">${blocked}</div>
        <div class="metric-label"><strong>Blocked session${blocked === 1 ? "" : "s"}</strong>${blocked ? "waiting for recovery" : "nothing waiting"}</div>
      </div>
      ${settingRow("auto_resume", "Auto recovery", "Retry the old chat, then continue fresh automatically.", s.auto_resume)}
      ${settingRow("probe_before_resume", "Probe first", "Test a throwaway probe chat before touching real chats.", s.probe_before_resume)}
      ${settingRow("auto_hop_idle", "Auto-hop", "Rotate WARP or Tor when the current IP is spent.", s.auto_hop_idle)}
      <div class="guard-info">
        <div class="info-row"><span class="info-label">State</span><span class="info-value ${gi.tone === "bad" ? "bad" : gi.tone === "warn" ? "warn" : gi.tone === "ok" ? "ok" : ""}">${esc(note || gi.label)}</span></div>
        <div class="info-row"><span class="info-label">Next</span><span class="info-value ${nextTone}">${esc(nextText)}</span></div>
        <div class="info-row"><span class="info-label">Last tick</span><span class="info-value mono">${g.last_tick ? esc(fmtTime(g.last_tick)) : "—"}</span></div>
        <div class="info-row"><span class="info-label">Spent in a row</span><span class="info-value ${consecutive > 0 ? "warn" : ""}">${consecutive} / ${maxHops}</span></div>
        <div class="info-row"><span class="info-label">Last probe</span><span class="info-value">${esc(probeSummary(data.last_probe))}</span></div>
      </div>
      <div class="guard-footer">
        <button class="btn btn-sm" type="button" data-action="wake">${icon("zap")} Nudge guard</button>
        <button class="btn btn-sm btn-ghost" type="button" data-action="settings">${icon("sliders")} Settings</button>
      </div>`;
  }

  function renderStats(data) {
    const grid = $("#stats-grid");
    if (!grid) return;
    const s = data.stats || {};
    const blocked = Number(s.blocked_count) || 0;
    const active = Number(s.active_sessions) || 0;
    const resolved = Number(s.resolved_count) || 0;
    const resumes = Number(s.resumes) || 0;
    const continuations = Number(s.continuations) || 0;
    const handedOff = Number(s.handed_off_count) || 0;
    const handoffsFailed = Number(s.handoffs_failed) || 0;
    const probes = Number(s.probes) || 0;
    const hopsOk = Number(s.hops_ok) || 0;
    const hopsFailed = Number(s.hops_failed) || 0;
    let handoffSub = "none yet";
    if (handoffsFailed && handedOff) handoffSub = `${handoffsFailed} failed · ${handedOff} old chat${handedOff === 1 ? "" : "s"} closed`;
    else if (handoffsFailed) handoffSub = `${handoffsFailed} failed attempt${handoffsFailed === 1 ? "" : "s"}`;
    else if (handedOff) handoffSub = `${handedOff} old chat${handedOff === 1 ? "" : "s"} retired`;
    else if (continuations) handoffSub = "compact context carried over";
    const cards = [
      {
        label: "Blocked sessions",
        value: blocked,
        cls: blocked > 0 ? "warn" : "ok",
        tone: blocked > 0 ? "warn" : "ok",
        icon: "shield",
        sub: `${active} session${active === 1 ? "" : "s"} tracked`,
      },
      {
        label: "Resolved",
        value: resolved,
        cls: resolved > 0 ? "ok" : "",
        tone: resolved > 0 ? "ok" : "neutral",
        icon: "check",
        sub: `${resumes} old-chat resume${resumes === 1 ? "" : "s"} delivered`,
      },
      {
        label: "Continued fresh",
        value: continuations,
        cls: continuations > 0 ? "amber" : "",
        tone: continuations > 0 ? "amber" : "neutral",
        icon: "sparkles",
        sub: handoffSub,
      },
      {
        label: "Egress hops",
        value: hopsOk,
        cls: hopsOk > 0 ? "amber" : "",
        tone: hopsOk > 0 ? "amber" : "neutral",
        icon: "hop",
        sub: `${hopsFailed} failed · ${data.last_hop_at ? `last ${fmtAgo(data.last_hop_at)}` : "none yet"}`,
      },
      {
        label: "Free probes",
        value: probes,
        cls: "",
        tone: data.last_probe?.verdict === "works" ? "ok" : data.last_probe?.verdict === "spent" ? "warn" : "neutral",
        icon: "activity",
        sub: data.last_probe?.verdict ? `${data.last_probe.verdict} · ${fmtAgo(data.last_probe.at)}` : "none yet",
      },
    ];
    grid.innerHTML = cards.map((c) => `<div class="stat-card tone-${esc(c.tone || "neutral")}">
      <div class="stat-ghost" aria-hidden="true">${icon(c.icon || "info")}</div>
      <div class="stat-top">
        <div class="stat-label">${esc(c.label)}</div>
        <div class="stat-icon">${icon(c.icon || "info")}</div>
      </div>
      <div class="stat-value ${c.cls}">${esc(c.value)}</div>
      <div class="stat-sub">${esc(c.sub)}</div>
      <div class="stat-foot" aria-hidden="true"></div>
    </div>`).join("");
  }

  function handoffContextHtml(ctx) {
    if (!ctx || typeof ctx !== "object") return "";
    const usedCompaction = Boolean(ctx.used_compaction);
    const summaryChars = Number(ctx.summary_chars) || 0;
    const messageCount = Number(ctx.message_count) || 0;
    const promptChars = Number(ctx.prompt_chars) || 0;
    const request = String(ctx.latest_request_excerpt || "").trim();
    const recent = Array.isArray(ctx.recent_excerpt)
      ? ctx.recent_excerpt.filter((m) => m && String(m.text || "").trim())
      : [];
    if (!usedCompaction && !summaryChars && !messageCount && !promptChars && !request && !recent.length) return "";
    const chips = [];
    chips.push(usedCompaction
      ? `<span class="ctx-chip amber">${icon("layers")} Latest compaction summary</span>`
      : `<span class="ctx-chip">${icon("activity")} Recent messages only</span>`);
    if (summaryChars) chips.push(`<span class="ctx-chip">${esc(summaryChars.toLocaleString())} char summary${ctx.summary_truncated ? " · trimmed" : ""}</span>`);
    if (messageCount) chips.push(`<span class="ctx-chip">${esc(messageCount)} recent message${messageCount === 1 ? "" : "s"}</span>`);
    if (promptChars) chips.push(`<span class="ctx-chip">${esc(promptChars.toLocaleString())} char seed prompt</span>`);
    const recentHtml = recent.length ? `<details class="handoff-recent">
      <summary>${icon("chevronRight")}<span>Inspect ${recent.length} recent message${recent.length === 1 ? "" : "s"} in the seed</span></summary>
      <div class="handoff-recent-list">${recent.map((m) => `<div class="handoff-msg">
        <span class="handoff-role ${m.role === "assistant" ? "assistant" : "user"}">${m.role === "assistant" ? "Assistant" : "User"}</span>
        <span class="handoff-text">${esc(m.text || "")}</span>
      </div>`).join("")}</div>
    </details>` : "";
    return `<div class="handoff-context">
      <div class="handoff-context-head"><span class="handoff-context-icon">${icon("layers")}</span><span>Context carried into the fresh chat</span></div>
      <div class="handoff-chips">${chips.join("")}</div>
      ${request ? `<div class="handoff-request">
        <div class="handoff-request-label">Latest unanswered request</div>
        <div class="handoff-request-text">${esc(request)}</div>
      </div>` : ""}
      ${recentHtml}
    </div>`;
  }

  function renderSessions(data) {
    const panel = $("#sessions-panel");
    if (!panel) return;
    const sessions = Array.isArray(data.sessions) ? data.sessions : [];
    const now = Date.now() / 1000;
    const busy = guardBusy(data) || data.busy;
    const finished = sessions.filter((s) => ["resolved", "handed_off"].includes(s.status)).length;
    const blocked = sessions.filter((s) => ["blocked", "resuming"].includes(s.status)).length;
    const canClick = state.connected && !data.busy;

    const cards = sessions.map((rec) => {
      const sid = String(rec.id || "");
      const status = String(rec.status || "blocked");
      const isStale = Boolean(rec.stale) && (status === "blocked" || status === "resuming");
      let statusLabel = { blocked: "Blocked", resuming: "Recovering", resolved: "Resolved", handed_off: "Handed off" }[status] || status;
      let statusClass = { blocked: "badge-blocked", resuming: "badge-dim", resolved: "badge-resolved", handed_off: "badge-handed" }[status] || "badge-dim";
      if (isStale) {
        statusLabel = "Stale chat";
        statusClass = "badge-stale";
      }
      const statusTitle = isStale ? "The old chat is refused even on working quota. Continue fresh to carry on in a new chat." : "";
      const attempts = Number(rec.attempts) || 0;
      const handoffAttempts = Number(rec.handoff_attempts) || 0;
      const legacyForks = Number(rec.fork_attempts) || 0;
      const superseded = status === "handed_off" && /superseded/i.test(String(rec.note || ""));
      const meta = [];
      if (rec.model) meta.push(`<span class="meta-item"><span class="k">Model</span><span class="v mono">${esc(rec.model)}</span></span>`);
      const attemptParts = [String(attempts)];
      if (handoffAttempts) attemptParts.push(`${handoffAttempts} continuation${handoffAttempts === 1 ? "" : "s"}`);
      if (legacyForks) attemptParts.push(`${legacyForks} legacy fork${legacyForks === 1 ? "" : "s"}`);
      meta.push(`<span class="meta-item"><span class="k">Attempts</span><span class="v">${esc(attemptParts.join(" · "))}</span></span>`);
      if (status === "blocked" || status === "resuming") {
        if (rec.back_at) meta.push(`<span class="meta-item"><span class="k">Resets</span><span class="v">${esc(fmtClock(rec.back_at))}</span></span>`);
        const nextAt = Number(rec.next_attempt_at) || 0;
        if (nextAt > now) meta.push(`<span class="meta-item"><span class="k">Next try</span><span class="v">${esc(fmtUntil(nextAt))}</span></span>`);
        else meta.push(`<span class="meta-item"><span class="k">Next try</span><span class="v">due now</span></span>`);
      } else if (status === "handed_off" && rec.resolved_at) {
        meta.push(`<span class="meta-item"><span class="k">${superseded ? "Closed" : "Continued"}</span><span class="v">${esc(fmtAgo(rec.resolved_at))}</span></span>`);
      }
      meta.push(`<span class="meta-item"><span class="k">Seen</span><span class="v">${rec.last_seen ? esc(fmtAgo(rec.last_seen)) : "—"}</span></span>`);

      let note = "";
      if (status === "blocked" || status === "resuming") {
        note = rec.note || "Free usage limit reached. Waiting for a fresh egress or reset.";
      } else if (status === "handed_off") {
        note = superseded
          ? "Superseded — the original chat already continues in a fresh chat. No duplicate handoff needed."
          : `Old chat retired. Continue in “${rec.handoff_title || "the fresh chat"}”.`;
      } else {
        note = rec.note || "Continue delivered.";
      }
      let noteClass = "";
      if (status === "resolved") noteClass = "ok";
      else if (status === "handed_off") noteClass = superseded ? "muted" : "handoff";
      else if (isStale) noteClass = "stale";

      let handoffHtml = "";
      if (status === "handed_off" && (rec.handoff_to || rec.handoff_title)) {
        const targetId = String(rec.handoff_to || "");
        const targetTitle = String(rec.handoff_title || "Fresh continuation chat");
        handoffHtml = `<div class="handoff-box ${superseded ? "is-superseded" : ""}">
          <div class="handoff-head">
            <div class="handoff-kicker">${icon(superseded ? "link" : "sparkles")}<span>${superseded ? "Covered by the original chat's continuation" : "Fresh continuation chat"}</span></div>
            <span class="badge badge-handed">${superseded ? "Superseded" : "New chat"}</span>
          </div>
          <div class="handoff-target">
            <div class="handoff-target-title">${esc(targetTitle)}</div>
            ${targetId ? `<div class="handoff-target-id">${esc(targetId)}</div>` : ""}
          </div>
          ${superseded ? "" : handoffContextHtml(rec.handoff_context)}
        </div>`;
      }

      let actions = "";
      if (status === "blocked" || status === "resuming") {
        const disabled = !canClick || busy ? "disabled" : "";
        const continueTitle = isStale
          ? "The old chat was already refused on working quota. Open a fresh chat seeded with its compacted context."
          : "Open a brand-new chat seeded with this chat's compacted context and latest unanswered request.";
        actions = `<button class="btn btn-amber btn-sm btn-continue" type="button" data-action="continue" data-sid="${esc(sid)}" ${disabled} title="${esc(continueTitle)}">${icon("sparkles")} Continue fresh</button>
          <button class="btn btn-sm" type="button" data-action="resume" data-sid="${esc(sid)}" ${disabled} title="Retry the old chat once. If it still reports the free limit, CouchHop continues it in a fresh chat.">${icon("play")} Retry old chat</button>
          <button class="btn btn-ghost btn-sm" type="button" data-action="dismiss" data-sid="${esc(sid)}" ${canClick ? "" : "disabled"}>${icon("trash")} Dismiss</button>`;
      } else {
        actions = `<button class="btn btn-ghost btn-sm" type="button" data-action="dismiss" data-sid="${esc(sid)}" ${canClick ? "" : "disabled"}>${icon("trash")} Dismiss</button>`;
      }

      return `<div class="session-card status-${esc(status)}${isStale ? " is-stale" : ""}">
        <div class="session-top">
          <div class="session-title-wrap">
            <div class="session-title">${esc(rec.title || sid)}</div>
            <div class="session-id">${esc(sid)}</div>
          </div>
          <span class="badge ${statusClass}"${statusTitle ? ` title="${esc(statusTitle)}"` : ""}>${esc(statusLabel)}</span>
        </div>
        <div class="session-meta">${meta.join("")}</div>
        <div class="session-note ${noteClass}">${esc(note)}</div>
        ${handoffHtml}
        <div class="session-actions">${actions}</div>
      </div>`;
    }).join("");

    panel.innerHTML = `
      <div class="panel-head">
        <div class="panel-head-copy">
          <div class="eyebrow">Recovery queue</div>
          <h2 class="panel-title">Sessions</h2>
          <div class="panel-sub">Free-limit hits from OpenCode's database and log. Old chats get one retry on clean quota; if they still fail, CouchHop continues them in a fresh top-level chat with compact context.</div>
        </div>
        <div class="panel-actions">
          <span class="badge ${blocked ? "badge-blocked" : "badge-dim"}">${blocked} blocked</span>
          ${finished ? `<button class="btn btn-ghost btn-sm" type="button" data-action="clear-finished" ${canClick ? "" : "disabled"}>${icon("trash")} Clear finished</button>` : ""}
        </div>
      </div>
      ${sessions.length
        ? `<div class="session-list">${cards}</div>`
        : `<div class="empty-state">${icon("shield")}<div class="empty-title">No blocked sessions</div><div class="empty-desc">CouchHop is watching OpenCode in the background. Free-limit errors will appear here with one-click fresh continuation that preserves the latest request.</div></div>`}`;
  }

  function renderActivity(data) {
    const panel = $("#activity-panel");
    if (!panel) return;
    const events = Array.isArray(data.events) ? [...data.events].reverse() : [];
    const rows = events.map((ev) => {
      const level = ["info", "ok", "warn", "error", "debug"].includes(ev.level) ? ev.level : "info";
      return `<div class="event event-${level}">
        <div class="event-time">${esc(fmtTime(ev.ts))}</div>
        <div class="event-dot"></div>
        <div class="event-msg"><span class="kind">${esc(ev.kind || "app")}</span>${esc(ev.message || "")}</div>
      </div>`;
    }).join("");
    panel.innerHTML = `
      <div class="panel-head">
        <div class="panel-head-copy">
          <div class="eyebrow">Live feed</div>
          <h2 class="panel-title">Activity</h2>
          <div class="panel-sub">Newest first. Kept in CouchHop's local log.</div>
        </div>
        <div class="panel-actions">
          <span class="badge badge-dim activity-count"><span class="live-beacon"></span>${events.length} event${events.length === 1 ? "" : "s"}</span>
          <button class="btn btn-ghost btn-sm" type="button" data-action="open-folder" data-which="data">${icon("folder")} Data folder</button>
        </div>
      </div>
      ${events.length
        ? `<div class="activity-list">${rows}</div>`
        : `<div class="empty-state">${icon("activity")}<div class="empty-title">No activity yet</div><div class="empty-desc">Proxy, guard, and egress events will appear here as CouchHop works.</div></div>`}`;
  }

  function renderRoute(data) {
    const panel = $("#route-panel");
    if (!panel) return;
    const egress = data.egress;
    const active = egress.active;
    const wiring = data.opencode.wiring || {};
    const lanes = egress.lanes || {};
    const busy = data.busy;
    const canClick = state.connected && !busy;

    let ocTone = "";
    let ocDetail = "no config";
    if (wiring.wired_to_couchhop) {
      ocTone = "ok";
      ocDetail = "via CouchHop";
    } else if (wiring.foreign_proxy) {
      ocTone = "warn";
      ocDetail = "other proxy";
    } else if (wiring.exists) {
      ocTone = "info";
      ocDetail = "direct";
    } else {
      ocTone = "bad";
    }

    const proxyTone = data.proxy.running ? "ok" : "bad";
    const activeLane = lanes[active] || { available: false, label: laneShort(active) };
    const egressTone = activeLane.available ? "ok" : "bad";
    const internetTone = egress.ip ? (egress.warp_leak ? "warn" : "ok") : "warn";
    const internetDetail = egress.ip ? "IP verified" : "unknown";

    const node = (tone, iconName, name, detail) => `<div class="route-node ${tone}">
      <div class="rn-icon">${icon(iconName)}</div>
      <div class="rn-name">${esc(name)}</div>
      <div class="rn-detail">${esc(detail)}</div>
    </div>`;
    const arrow = `<div class="route-arrow">${icon("chevronRight")}</div>`;

    const laneRows = ["warp", "tor", "custom", "direct"].map((id) => {
      const lane = lanes[id] || { available: false, label: id, detail: "" };
      const isActive = id === active;
      const detail = lane.detail || (lane.available ? "Ready" : "Not available");
      let extra = "";
      if (id === "warp") {
        extra = `<button class="btn btn-ghost btn-sm" type="button" data-action="warp-repair" ${(!egress.warp?.installed || !canClick) ? "disabled" : ""}>${icon("wrench")} Repair</button>`;
      } else if (id === "custom") {
        extra = `<button class="btn btn-ghost btn-sm" type="button" data-action="edit-custom" ${canClick ? "" : "disabled"}>${icon("sliders")} Configure</button>`;
      }
      const use = isActive
        ? `<span class="badge badge-resolved">Active</span>`
        : `<button class="btn btn-sm" type="button" data-action="lane" data-lane="${id}" ${canClick ? "" : "disabled"}>Use</button>`;
      return `<div class="lane-row ${isActive ? "active" : ""}">
        <div class="lane-main">
          <span class="lane-dot ${lane.available ? "ok" : "bad"}"></span>
          <div class="lane-copy">
            <div class="lane-name">${esc(lane.label || laneShort(id))}${isActive ? ' <span class="badge badge-dim">selected</span>' : ""}</div>
            <div class="lane-detail">${esc(detail)}</div>
          </div>
        </div>
        <div class="lane-actions">${extra}${use}</div>
      </div>`;
    }).join("");

    panel.innerHTML = `
      <div class="panel-head">
        <div class="panel-head-copy">
          <div class="eyebrow">Traffic path</div>
          <h2 class="panel-title">Egress route</h2>
          <div class="panel-sub">OpenCode → CouchHop local proxy → selected egress lane → internet.</div>
        </div>
        <div class="panel-actions">
          <span class="badge ${data.proxy.running ? "badge-resolved" : "badge-blocked"}">${data.proxy.running ? "Proxy up" : "Proxy down"}</span>
        </div>
      </div>
      <div class="route-flow">
        ${node(ocTone, "terminal", "OpenCode", ocDetail)}
        ${arrow}
        ${node(proxyTone, "server", "CouchHop proxy", `:${data.proxy.port}`)}
        ${arrow}
        ${node(egressTone, laneIcon(active), activeLane.label || laneShort(active), activeLane.available ? "ready" : "not ready")}
        ${arrow}
        ${node(internetTone, "globe", "Internet", internetDetail)}
      </div>
      <div class="lane-list">${laneRows}</div>`;
  }

  function diagRow(label, tone, valueHtml, path, actionsHtml) {
    return `<div class="diag-row">
      <div class="diag-label"><span class="diag-dot ${tone}"></span>${esc(label)}</div>
      <div class="diag-value">${valueHtml}${path ? `<div class="diag-path">${esc(path)}</div>` : ""}</div>
      <div class="diag-actions">${actionsHtml || ""}</div>
    </div>`;
  }

  function renderDiagnostics(data) {
    const panel = $("#diagnostics-panel");
    if (!panel) return;
    const oc = data.opencode || {};
    const cli = oc.cli || {};
    const desktop = oc.desktop || {};
    const db = oc.db || {};
    const log = oc.log || {};
    const wiring = oc.wiring || {};
    const backups = wiring.backups || {};
    const proxy = data.proxy || {};
    const egress = data.egress || {};
    const warp = egress.warp || {};
    const tor = egress.tor || {};
    const canClick = state.connected && !data.busy;
    const rowList = [];

    const warpTone = warp.available ? "ok" : warp.installed ? (warp.connected ? "warn" : "bad") : "bad";
    rowList.push(diagRow(
      "Cloudflare WARP",
      warpTone,
      esc(warp.installed ? (warp.detail || warp.status_text || "Installed") : "Not installed"),
      warp.path || "",
      `<button class="btn btn-ghost btn-sm" type="button" data-action="warp-repair" ${(!warp.installed || !canClick) ? "disabled" : ""}>${icon("wrench")} Repair WARP</button>`,
    ));

    const torTone = tor.available ? "ok" : tor.installed ? "warn" : "bad";
    rowList.push(diagRow("Tor", torTone, esc(tor.detail || "Not detected"), tor.path || "", ""));

    const cliTone = cli.found ? "ok" : "bad";
    const cliVal = cli.found ? `${esc(cli.version || "OpenCode CLI")} · found` : "Not found";
    rowList.push(diagRow("OpenCode CLI", cliTone, cliVal, cli.path || "", ""));

    const svc = String(oc.service?.status || "").trim();
    const svcTone = svc.startsWith("http") ? "ok" : cli.found ? "warn" : "bad";
    rowList.push(diagRow("OpenCode service", svcTone, esc(svc || "No status available"), "", ""));

    rowList.push(diagRow(
      "OpenCode Desktop",
      desktop.found ? "ok" : "warn",
      esc(desktop.found ? "Installed" : "Not found"),
      desktop.path || "",
      `<button class="btn btn-ghost btn-sm" type="button" data-action="launch" ${canClick ? "" : "disabled"}>${icon("play")} Launch</button>`,
    ));

    const appDesktop = data.app?.desktop || {};
    const appStartup = data.app?.startup || {};
    const deskParts = [];
    if (appDesktop.mode === "webview") deskParts.push("Desktop app window");
    else if (appDesktop.mode === "browser") deskParts.push("App window");
    else deskParts.push("Headless / local API");
    if (appDesktop.background) deskParts.push("running in background");
    else if (appDesktop.window) deskParts.push("window open");
    if (appDesktop.tray) deskParts.push("tray active");
    else if (appDesktop.mode && appDesktop.mode !== "headless") deskParts.push("tray unavailable");
    if (appStartup.supported) {
      if (appStartup.registered && appStartup.enabled) deskParts.push("starts with Windows");
      else if (appStartup.enabled) deskParts.push("startup entry missing");
      else if (appStartup.registered) deskParts.push("startup entry present while off");
      else deskParts.push("Windows startup off");
    } else {
      deskParts.push("Windows startup unavailable");
    }
    const deskTone = appDesktop.tray || appDesktop.window ? "ok" : appDesktop.mode === "headless" ? "info" : "warn";
    rowList.push(diagRow(
      "Desktop & startup",
      deskTone,
      esc(deskParts.join(" · ")),
      "",
      `<button class="btn btn-ghost btn-sm" type="button" data-action="settings">${icon("sliders")} Background settings</button>`,
    ));

    let wireTone = "info";
    let wireVal = "Direct connection — no proxy environment variables";
    if (wiring.wired_to_couchhop) {
      wireTone = "ok";
      wireVal = `Wired to CouchHop <code>${esc(wiring.proxy_url || "")}</code>`;
    } else if (wiring.foreign_proxy) {
      wireTone = "warn";
      wireVal = `Routed through another proxy <code>${esc(wiring.proxy_url || "unknown")}</code>`;
    } else if (wiring.error) {
      wireTone = "bad";
      wireVal = esc(wiring.error);
    } else if (!wiring.exists) {
      wireTone = "warn";
      wireVal = "service.json was not found (CouchHop can create it when wiring)";
    }
    let wireActions = "";
    if (!wiring.wired_to_couchhop) {
      wireActions += `<button class="btn btn-amber btn-sm" type="button" data-action="wire-couchhop" ${canClick ? "" : "disabled"}>${icon("link")} Wire to CouchHop</button>`;
    }
    if (wiring.wired_to_couchhop || wiring.foreign_proxy) {
      wireActions += `<button class="btn btn-sm" type="button" data-action="wire-direct" ${canClick ? "" : "disabled"}>${icon("arrowRight")} ${wiring.foreign_proxy ? "Remove proxy" : "Restore direct"}</button>`;
    }
    if (Number(backups.count) > 0) {
      wireActions += `<button class="btn btn-ghost btn-sm" type="button" data-action="restore-backup" ${canClick ? "" : "disabled"}>${icon("refresh")} Restore backup</button>`;
    }
    rowList.push(diagRow("OpenCode wiring", wireTone, wireVal, wiring.path || "", wireActions));

    const backupTone = Number(backups.count) > 0 ? "ok" : "info";
    const backupVal = Number(backups.count) > 0
      ? `${Number(backups.count)} backup${Number(backups.count) === 1 ? "" : "s"} · newest ${esc(backups.latest || "unknown")}${backups.latest_at ? ` (${esc(fmtAgo(backups.latest_at))})` : ""}`
      : "No service.json backups yet";
    rowList.push(diagRow(
      "Config backups",
      backupTone,
      backupVal,
      "Backups can contain OpenCode credentials. Keep them private.",
      `<button class="btn btn-ghost btn-sm" type="button" data-action="open-folder" data-which="backups" ${canClick ? "" : "disabled"}>${icon("folder")} Backups</button>`,
    ));

    const proxyVal = `127.0.0.1:${proxy.port} · ${proxy.running ? "listening" : "stopped"} · ${Number(proxy.total) || 0} connections · ${Number(proxy.errors) || 0} errors`;
    rowList.push(diagRow(
      "Local proxy",
      proxy.running ? "ok" : "bad",
      esc(proxyVal),
      proxy.last_error ? `Last error: ${proxy.last_error}` : "",
      "",
    ));

    rowList.push(diagRow(
      "OpenCode database",
      db.found ? "ok" : "warn",
      esc(db.found ? `${fmtBytes(db.size)} · found` : "Not found"),
      db.path || "",
      "",
    ));
    rowList.push(diagRow(
      "OpenCode log",
      log.found ? "ok" : "warn",
      esc(log.found ? `${fmtBytes(log.size)} · found` : "Not found"),
      log.path || "",
      "",
    ));

    panel.innerHTML = `
      <div class="panel-head">
        <div class="panel-head-copy">
          <div class="eyebrow">System</div>
          <h2 class="panel-title">Diagnostics</h2>
          <div class="panel-sub">Live checks for WARP, OpenCode, desktop startup, local proxy, and safe config backups.</div>
        </div>
        <div class="panel-actions">
          <span class="badge ${data.app.protection && wiring.wired_to_couchhop ? "badge-resolved" : "badge-dim"}">${data.app.protection && wiring.wired_to_couchhop ? "Fully wired" : "Check wiring"}</span>
        </div>
      </div>
      <div class="diag-list">${rowList.join("")}</div>
      <div class="diag-footer">
        <button class="btn btn-sm" type="button" data-action="open-folder" data-which="data">${icon("folder")} Data folder</button>
        <button class="btn btn-ghost btn-sm" type="button" data-action="open-folder" data-which="probe">${icon("folder")} Probe logs</button>
        <button class="btn btn-ghost btn-sm" type="button" data-action="open-folder" data-which="resume">${icon("folder")} Recovery logs</button>
        <button class="btn btn-ghost btn-sm" type="button" data-action="open-folder" data-which="backups">${icon("folder")} Backups</button>
      </div>`;
  }

  /* ------------------------------------------------------------------ modals */
  function renderNotificationsModal() {
    const host = $("#notify-modal-body");
    if (!host || !state.data) return;
    const n = state.data.notifications || {};
    const items = Array.isArray(n.items) ? n.items : [];
    const unread = Number(n.unread) || 0;
    const cats = {};
    items.forEach((item) => {
      const c = String(item.category || "system");
      cats[c] = (cats[c] || 0) + 1;
    });
    if (!NOTIFY_FILTERS.some(([id]) => id === notify.filter)) notify.filter = "all";
    const filtered = items.filter((item) => {
      if (notify.filter === "all") return true;
      if (notify.filter === "unread") return !item.read;
      return String(item.category || "system") === notify.filter;
    });
    const chips = NOTIFY_FILTERS.map(([id, label]) => {
      const count = id === "all" ? items.length : id === "unread" ? unread : (cats[id] || 0);
      const disabled = id !== "all" && id !== "unread" && count === 0 ? "disabled" : "";
      return `<button class="notify-chip ${notify.filter === id ? "active" : ""}" type="button" data-action="notify-filter" data-filter="${esc(id)}" aria-pressed="${notify.filter === id}" ${disabled}>${esc(label)}${count ? `<span class="chip-count">${esc(count)}</span>` : ""}</button>`;
    }).join("");
    const rows = filtered.map((item) => {
      const meta = notificationCategory(item.category);
      const tone = ["info", "ok", "warn", "error"].includes(item.tone) ? item.tone : "info";
      return `<button class="notify-item tone-${tone}${item.read ? "" : " unread"}" type="button" data-action="notify-read" data-id="${esc(item.id)}" title="${item.read ? "Read" : "Click to mark read"}">
        <span class="notify-icon">${icon(meta.icon)}</span>
        <span class="notify-copy">
          <span class="notify-top">
            <span class="notify-title">${esc(item.title || meta.label)}</span>
            <span class="notify-time">${esc(fmtAgo(item.ts))}</span>
          </span>
          <span class="notify-msg">${esc(item.message || "")}</span>
          <span class="notify-meta">
            <span class="notify-cat">${esc(meta.label)}</span>
            ${item.native ? `<span class="notify-native">${icon("bell")} Tray alert</span>` : ""}
          </span>
        </span>
        ${item.read ? "" : '<span class="notify-unread-dot" aria-label="Unread"></span>'}
      </button>`;
    }).join("");
    const notes = [];
    if (n.enabled === false) {
      notes.push(`<div class="modal-note warn"><strong>Notifications are off.</strong> Turn them on in Settings → Background &amp; notifications.</div>`);
    } else if (n.native === false) {
      notes.push(`<div class="modal-note">Tray balloons are not available in this session. New alerts still appear here and as in-app toasts while the window is open.</div>`);
    }
    const emptyText = items.length
      ? (notify.filter === "unread" ? "You are all caught up." : "Nothing in this category yet.")
      : "CouchHop will announce free limits, egress hops, quota probes, and recovery actions here.";
    host.innerHTML = `
      <div class="notify-toolbar">
        <div class="notify-chips" role="group" aria-label="Filter notifications">${chips}</div>
        <div class="notify-tools">
          <button class="btn btn-ghost btn-sm" type="button" data-action="notify-read-all" ${unread ? "" : "disabled"}>${icon("check")} Mark all read</button>
          <button class="btn btn-ghost btn-sm" type="button" data-action="notify-clear" ${items.length ? "" : "disabled"}>${icon("trash")} Clear all</button>
        </div>
      </div>
      ${notes.join("")}
      ${filtered.length ? `<div class="notify-list">${rows}</div>` : `<div class="notify-empty">${icon("bell")}<div class="notify-empty-title">${esc(emptyText)}</div></div>`}
      <div class="modal-actions notify-foot">
        <span class="notify-count">${items.length} kept locally · ${unread} unread</span>
        <span class="spacer"></span>
        <button class="btn btn-primary btn-sm" type="button" data-action="close-modal">${icon("check")} Done</button>
      </div>`;
    notify.fingerprint = notificationFingerprint(items);
  }

  function openNotificationsModal() {
    if (!state.data) return;
    openModal(modalShell({
      title: "Notifications",
      sub: "Free limits, egress hops, quota probes, and recovery actions as they happen.",
      body: `<div id="notify-modal-body"></div>`,
    }), { kind: "notifications", focus: ".modal-close" });
    renderNotificationsModal();
  }

  async function markNotificationsRead({ ids = null, all = false } = {}) {
    const data = state.data;
    if (!data) return;
    const snap = data.notifications || (data.notifications = {});
    const items = Array.isArray(snap.items) ? snap.items : [];
    const wanted = new Set((ids || []).map(String));
    let changed = 0;
    for (const item of items) {
      if (!item.read && (all || wanted.has(String(item.id)))) {
        item.read = true;
        changed += 1;
      }
    }
    if (!changed) return;
    snap.unread = Math.max(0, (Number(snap.unread) || 0) - changed);
    syncBell(data);
    if (modal.kind === "notifications") renderNotificationsModal();
    try {
      const res = await api("/api/notifications/read", all ? { all: true } : { ids: ids || [] });
      if (state.data && res && res.notifications) state.data.notifications = res.notifications;
    } catch (err) {
      toast(err.message || String(err), "error");
    } finally {
      if (state.data) syncBell(state.data);
      if (modal.kind === "notifications") renderNotificationsModal();
    }
  }

  async function clearNotifications() {
    const data = state.data;
    if (!data) return;
    data.notifications = { ...(data.notifications || {}), items: [], unread: 0, total: 0 };
    syncBell(data);
    if (modal.kind === "notifications") renderNotificationsModal();
    try {
      const res = await api("/api/notifications/clear", {});
      if (state.data && res && res.notifications) state.data.notifications = res.notifications;
    } catch (err) {
      toast(err.message || String(err), "error");
    } finally {
      if (state.data) syncBell(state.data);
      if (modal.kind === "notifications") renderNotificationsModal();
    }
  }

  function maybeOpenPendingSettings() {
    if (!pendingSettings || !state.data) return;
    pendingSettings = false;
    if (location.hash === "#settings") {
      try { history.replaceState(null, "", location.pathname + location.search); } catch (_err) { /* ignore */ }
    }
    if (!modal.kind) openSettingsModal();
  }

  function openSettingsModal() {
    const data = state.data;
    if (!data) return;
    const s = data.app.settings || {};
    const checkRows = [
      ["auto_resume", "Auto-recover sessions", "Retry blocked chats when clean egress is ready; continue stale ones in a fresh chat."],
      ["probe_before_resume", "Probe before recovery", "Open a fresh archived probe chat first and only touch real sessions if it has quota."],
      ["auto_hop_idle", "Auto-hop spent IPs", "Rotate WARP or Tor when the current IP hits the free limit."],
      ["restore_direct_on_exit", "Restore OpenCode on exit", "Remove CouchHop proxy settings from service.json when CouchHop quits."],
      ["probe_cleanup", "Delete probe chats", "Remove the temporary archived probe chat after each test."],
    ].map(([key, title, desc]) => `<div class="check-row">
      <div class="check-copy"><div class="check-title">${esc(title)}</div><div class="check-desc">${esc(desc)}</div></div>
      <button class="switch" type="button" role="switch" aria-checked="${Boolean(s[key])}" aria-label="${esc(title)}" data-action="modal-setting" data-setting="${esc(key)}"></button>
    </div>`).join("");

    const backgroundRows = [
      ["start_on_login", "Start with Windows", "Launch CouchHop in the background when you sign in."],
      ["run_in_background", "Keep running in the background", "Closing the window hides CouchHop to the tray so proxy and recovery keep working."],
      ["notifications_enabled", "Notifications", "Announce free limits, egress hops, probes, and recovery actions with tray balloons and toasts."],
    ].map(([key, title, desc]) => `<div class="check-row">
      <div class="check-copy"><div class="check-title">${esc(title)}</div><div class="check-desc">${esc(desc)}</div></div>
      <button class="switch" type="button" role="switch" aria-checked="${Boolean(s[key])}" aria-label="${esc(title)}" data-action="modal-setting" data-setting="${esc(key)}"></button>
    </div>`).join("");

    const desktop = data.app.desktop || {};
    const startup = data.app.startup || {};
    const statusItems = [];
    if (desktop.tray) statusItems.push(`<span class="setting-status-item ok">${icon("bell")} Tray active</span>`);
    if (desktop.background) statusItems.push(`<span class="setting-status-item ok">${icon("desktop")} Running in background</span>`);
    else if (desktop.window) statusItems.push(`<span class="setting-status-item">${icon("desktop")} Window open</span>`);
    else if (desktop.mode && desktop.mode !== "headless") statusItems.push(`<span class="setting-status-item dim">${icon("desktop")} Window hidden</span>`);
    else statusItems.push(`<span class="setting-status-item dim">${icon("server")} Headless / API only</span>`);
    if (startup.supported) {
      if (startup.registered && startup.enabled) statusItems.push(`<span class="setting-status-item ok">${icon("check")} Starts with Windows</span>`);
      else if (startup.enabled) statusItems.push(`<span class="setting-status-item warn">${icon("alert")} Startup entry not registered</span>`);
      else if (startup.registered) statusItems.push(`<span class="setting-status-item warn">${icon("alert")} Startup entry still present</span>`);
      else statusItems.push(`<span class="setting-status-item">${icon("power")} Windows startup off</span>`);
    } else {
      statusItems.push(`<span class="setting-status-item dim">${icon("info")} Windows startup unavailable</span>`);
    }

    const numField = (name, label, value, min, max, hint = "") => `<div class="field">
      <label class="field-label" for="set-${name}">${esc(label)}</label>
      <input class="input" id="set-${name}" name="${name}" type="number" min="${min}" max="${max}" value="${esc(value ?? "")}" required>
      ${hint ? `<div class="field-hint">${esc(hint)}</div>` : ""}
    </div>`;

    const body = `<form id="settings-form" autocomplete="off">
      <div class="modal-body">
        <div class="field">
          <label class="field-label" for="set-probe_model">Probe model (optional)</label>
          <input class="input" id="set-probe_model" name="probe_model" type="text" value="${esc(s.probe_model || "")}" placeholder="Auto-detect from the blocked session or CLI log">
          <div class="field-hint">Leave blank to reuse the blocked session's model, or the latest model seen in the OpenCode log. Example: opencode/deepseek-v4.1-flash-free#max</div>
        </div>
        <div class="field">
          <label class="field-label" for="set-custom_proxy">Custom proxy URL</label>
          <input class="input" id="set-custom_proxy" name="custom_proxy" type="text" value="${esc(s.custom_proxy || "")}" placeholder="http://host:port or socks5://user:pass@host:1080">
          <div class="field-hint">Used when the Custom lane is active. Supports http://, https://, and socks5:// with optional credentials. Saved locally; redacted in diagnostics.</div>
        </div>
        <div class="form-section">
          <div class="form-section-title">Recovery behavior</div>
          ${checkRows}
        </div>
        <div class="form-section">
          <div class="form-section-title">Background &amp; notifications</div>
          ${backgroundRows}
          <div class="setting-status">${statusItems.join("")}</div>
          <div class="field-hint">Saved changes update the Windows startup entry immediately. Tray balloons and toasts announce free limits, hops, probes, and recovery even while the window is hidden. Open the bell in the header to review recent notifications.</div>
        </div>
        <div class="form-section">
          <div class="form-section-title">Timing &amp; limits</div>
          <div class="field-grid">
            ${numField("probe_timeout", "Probe timeout (seconds)", s.probe_timeout, 10, 180)}
            ${numField("resume_timeout", "Recovery timeout (seconds)", s.resume_timeout, 15, 240, "Applies to old-chat retries and fresh continuations.")}
            ${numField("max_hops_without_success", "Spent IPs before a 60s cooldown", s.max_hops_without_success, 1, 10)}
            ${numField("ip_refresh_seconds", "Egress IP refresh (seconds)", s.ip_refresh_seconds, 15, 3600)}
          </div>
        </div>
        <div class="modal-note">CouchHop backs up <code>service.json</code> before every wiring change. Backups contain the OpenCode service password, so keep this data folder private. The OpenCode database is only ever opened read-only.</div>
      </div>
      <div class="modal-actions">
        <button class="btn btn-ghost" type="button" data-action="close-modal">Cancel</button>
        <button class="btn btn-primary" type="submit">${icon("check")} Save settings</button>
      </div>
    </form>`;

    openModal(modalShell({
      title: "Settings",
      sub: "Recovery behavior, background, notifications, and custom egress. Changes apply immediately.",
      body,
    }), { kind: "settings", focus: "#set-probe_model" });
  }

  function openCustomModal() {
    const data = state.data;
    if (!data) return;
    const current = String(data.app.settings?.custom_proxy || "");
    const body = `<form id="custom-proxy-form" autocomplete="off">
      <div class="modal-body">
        <div class="field">
          <label class="field-label" for="custom-proxy-input">Proxy URL</label>
          <input class="input" id="custom-proxy-input" name="url" type="text" value="${esc(current)}" placeholder="http://127.0.0.1:8080 or socks5://user:pass@host:1080" required>
          <div class="field-hint">Supports <code>http://</code>, <code>https://</code>, and <code>socks5://</code> proxies, with optional username and password. Stored locally in settings.json and redacted in diagnostics.</div>
        </div>
        <div class="modal-note">Saving switches the active egress lane to <strong>Custom</strong> and checks the new IP immediately. Custom proxies have no automatic rotation hook, so use WARP or Tor for auto-hop.</div>
      </div>
      <div class="modal-actions">
        <button class="btn btn-ghost" type="button" data-action="close-modal">Cancel</button>
        <button class="btn btn-primary" type="submit">${icon("link")} Use custom proxy</button>
      </div>
    </form>`;
    openModal(modalShell({
      title: "Custom proxy",
      sub: "Forward CouchHop traffic through your own HTTP(S) or SOCKS5 proxy.",
      body,
    }), { kind: "custom", focus: "#custom-proxy-input" });
  }

  function openLaunchModal() {
    const data = state.data;
    if (!data) return;
    const on = Boolean(data.app.protection);
    const w = data.opencode.wiring || {};
    const needsWire = !w.wired_to_couchhop || w.foreign_proxy;
    let noteClass = "";
    let note;
    if (!on && needsWire) {
      noteClass = "warn";
      note = `Protection is paused. CouchHop will back up <code>service.json</code>, wire OpenCode to <code>http://127.0.0.1:${data.proxy.port}</code> (restarting its background service), then launch.`;
    } else if (on && needsWire) {
      noteClass = "warn";
      note = "Protection is on, but OpenCode is not wired to CouchHop. Launching will wire it first.";
    } else if (!on) {
      note = "OpenCode is wired to CouchHop, but protection is paused. Launching turns protection on first.";
    } else {
      note = "Protection is on. OpenCode will launch using CouchHop's local proxy and guard.";
    }
    const body = `<div class="modal-body">
      <button class="lane-btn" type="button" data-action="launch-now" data-target="desktop">
        <span class="lane-icon">${icon("desktop")}</span>
        <span class="lane-copy"><span class="lane-name">OpenCode Desktop</span><span class="lane-state">Open the desktop app</span></span>
      </button>
      <button class="lane-btn" type="button" data-action="launch-now" data-target="cli">
        <span class="lane-icon">${icon("terminal")}</span>
        <span class="lane-copy"><span class="lane-name">OpenCode CLI</span><span class="lane-state">Open a new terminal</span></span>
      </button>
      <div class="modal-note ${noteClass}">${note}</div>
    </div>
    <div class="modal-actions">
      <button class="btn btn-ghost" type="button" data-action="close-modal">Cancel</button>
    </div>`;
    openModal(modalShell({
      title: "Launch OpenCode",
      sub: "Choose how to open OpenCode with CouchHop active.",
      body,
    }), { kind: "launch", focus: ".modal-close" });
  }

  function confirmFix() {
    const data = state.data;
    if (!data) return;
    const w = data.opencode.wiring || {};
    const port = data.proxy.port;
    let body;
    if (w.foreign_proxy) {
      body = `<div class="modal-note warn"><strong>Another proxy is currently configured.</strong> OpenCode's <code>service.json</code> points at <code>${esc(w.proxy_url || "another proxy")}</code>. CouchHop will back up the file, switch it to <code>http://127.0.0.1:${port}</code>, and restart OpenCode's background service. Old openhop may keep running, but OpenCode will no longer use it.</div>`;
    } else if (!w.wired_to_couchhop) {
      body = `<div class="modal-note"><strong>CouchHop will take over OpenCode.</strong> It backs up <code>service.json</code>, routes OpenCode through <code>http://127.0.0.1:${port}</code>, restarts the background service, checks the egress IP, and turns protection on.${w.exists ? "" : " The file does not exist yet and will be created."}</div>`;
    } else {
      body = `<div class="modal-note"><strong>Run a full check.</strong> CouchHop will make sure ${esc(data.egress.label || "the egress lane")} is ready, verify the egress IP, reconnect OpenCode if needed, and wake the guard.</div>`;
    }
    askConfirm({
      title: "Fix everything",
      sub: "Repair the egress route and make sure OpenCode is wired to CouchHop.",
      body,
      confirmLabel: "Fix everything",
      onConfirm: () => runTask(async () => {
        const res = await api("/api/fix", {});
        const tone = res.ok ? ((res.warnings || []).length ? "warn" : "ok") : "error";
        return { message: res.message || (res.ok ? "CouchHop is ready." : "Fix failed."), tone, timeout: 7500 };
      }),
    });
  }

  function setProtection(enabled) {
    runTask(async () => {
      const res = await api("/api/protection", { enabled: Boolean(enabled) });
      return {
        message: res.message || (res.ok ? (enabled ? "Protection is on." : "Protection paused.") : "Could not change protection."),
        tone: res.ok ? "ok" : "error",
      };
    });
  }

  function requestEnableProtection() {
    const data = state.data;
    if (!data) return;
    const w = data.opencode.wiring || {};
    if (w.wired_to_couchhop && !w.foreign_proxy) {
      setProtection(true);
      return;
    }
    const port = data.proxy.port;
    const lead = w.foreign_proxy
      ? `<strong>OpenCode is currently using another proxy.</strong> <code>${esc(w.proxy_url || "another proxy")}</code> will be replaced.`
      : w.exists
        ? "<strong>OpenCode is not wired to CouchHop yet.</strong>"
        : "<strong>No OpenCode service.json exists yet.</strong> CouchHop will create one.";
    askConfirm({
      title: "Turn protection on",
      sub: "Wire OpenCode to CouchHop and start auto recovery.",
      body: `<div class="modal-note warn">${lead} CouchHop will back up <code>service.json</code>, set its proxy to <code>http://127.0.0.1:${port}</code>, and restart OpenCode's background service. Then it wakes the guard and checks the egress IP.</div>`,
      confirmLabel: "Turn on & wire",
      onConfirm: () => setProtection(true),
    });
  }

  function requestDisableProtection() {
    const data = state.data;
    if (!data) return;
    const w = data.opencode.wiring || {};
    const wired = Boolean(w.wired_to_couchhop);
    if (!wired) {
      setProtection(false);
      return;
    }
    askConfirm({
      title: "Pause protection",
      sub: "OpenCode will return to its normal connection.",
      body: `<div class="modal-note">CouchHop will remove its proxy settings from <code>service.json</code> and restart OpenCode's background service. Blocked sessions stay in the list so you can retry or continue them later.</div>`,
      confirmLabel: "Pause & restore direct",
      tone: "danger",
      onConfirm: () => setProtection(false),
    });
  }

  function doWire(mode) {
    runTask(async () => {
      const res = await api("/api/wire", { mode });
      let tone = res.ok ? (res.restarted === false ? "warn" : "ok") : "warn";
      if (!res.ok) tone = "error";
      return { message: res.message || "OpenCode wiring updated.", tone, timeout: 7000 };
    });
  }

  function confirmWireCouchhop() {
    const data = state.data;
    if (!data) return;
    const w = data.opencode.wiring || {};
    const port = data.proxy.port;
    askConfirm({
      title: "Wire to CouchHop",
      sub: "Route OpenCode through CouchHop's local proxy.",
      body: `<div class="modal-note ${w.foreign_proxy ? "warn" : ""}">${w.foreign_proxy ? `<strong>Another proxy is configured.</strong> Its settings will be replaced. ` : ""}CouchHop will back up <code>service.json</code>, set the proxy to <code>http://127.0.0.1:${port}</code>, and restart OpenCode's background service. Protection stays off until you turn it on or press Fix everything.</div>`,
      confirmLabel: "Wire OpenCode",
      onConfirm: () => doWire("couchhop"),
    });
  }

  function confirmWireDirect() {
    const data = state.data;
    if (!data) return;
    const w = data.opencode.wiring || {};
    askConfirm({
      title: w.foreign_proxy ? "Remove proxy from OpenCode" : "Restore direct connection",
      sub: "OpenCode will use its normal internet connection.",
      body: `<div class="modal-note">${w.foreign_proxy ? `The current proxy entry <code>${esc(w.proxy_url || "unknown")}</code> ` : "CouchHop's proxy settings "}will be removed from <code>service.json</code> after a backup is saved. OpenCode's background service restarts, and protection is paused. Blocked sessions stay in the list.</div>`,
      confirmLabel: w.foreign_proxy ? "Remove proxy" : "Restore direct",
      tone: "danger",
      onConfirm: () => doWire("direct"),
    });
  }

  function confirmRestoreBackup() {
    const data = state.data;
    if (!data) return;
    const b = data.opencode.wiring?.backups || {};
    if (!Number(b.count)) {
      toast("No service.json backup exists yet.", "warn");
      return;
    }
    askConfirm({
      title: "Restore service.json backup",
      sub: "Roll OpenCode's wiring back to the newest backup.",
      body: `<div class="modal-note warn"><strong>Newest backup:</strong> <code>${esc(b.latest || "unknown")}</code>${b.latest_at ? ` (${esc(fmtAgo(b.latest_at))})` : ""}. The current file is backed up first, then replaced with this backup and the OpenCode service restarts. Protection is paused. If the backup pointed at another proxy, OpenCode will use that proxy again.</div>`,
      confirmLabel: "Restore backup",
      tone: "danger",
      onConfirm: () => doWire("restore"),
    });
  }

  function confirmLaneDirect() {
    askConfirm({
      title: "Switch to Direct?",
      sub: "Traffic will use your normal internet connection.",
      body: `<div class="modal-note warn">Direct mode bypasses WARP and Tor. Use it for diagnostics only, or when you deliberately want OpenCode on your normal IP.</div>`,
      confirmLabel: "Use Direct",
      tone: "danger",
      onConfirm: () => doSetLane("direct"),
    });
  }

  function confirmQuit() {
    const data = state.data;
    const wired = Boolean(data?.opencode?.wiring?.wired_to_couchhop);
    askConfirm({
      title: "Quit CouchHop?",
      sub: "Stop the local proxy, watcher, and guard.",
      body: `<div class="modal-note ${wired ? "warn" : ""}">${wired ? "OpenCode will be restored to its normal direct connection before exit, unless that option is disabled in Settings." : "CouchHop will stop its local proxy and recovery guard. OpenCode's service.json is left unchanged."}</div>`,
      confirmLabel: "Quit CouchHop",
      tone: "danger",
      onConfirm: async () => {
        setBusy(true);
        try {
          const res = await api("/api/shutdown", {});
          state.shuttingDown = true;
          toast(res.message || "CouchHop is shutting down.", "info", 6000);
          renderShutdown();
        } catch (err) {
          toast(err.message || String(err), "error");
        } finally {
          setBusy(false);
        }
      },
    });
  }

  /* ------------------------------------------------------------------ actions */
  async function doHop() {
    const res = await api("/api/hop", {});
    return { message: res.message || (res.ok ? "Egress hopped." : "Hop failed."), tone: res.ok ? "ok" : "warn" };
  }

  async function doProbe() {
    const res = await api("/api/probe", {});
    if (!res.verdict) {
      return { message: res.message || res.note || "Quota probe failed.", tone: res.ok ? "ok" : "warn" };
    }
    const elapsed = Number(res.elapsed) || 0;
    if (res.verdict === "works") {
      return { message: `Fresh probe answered in ${elapsed ? `${elapsed}s` : "time"} — this egress has free quota.`, tone: "ok" };
    }
    if (res.verdict === "spent") {
      const back = res.back_at ? ` around ${fmtClock(res.back_at)}` : "";
      return { message: `Fresh probe hit the free limit${back}.`, tone: "warn" };
    }
    return { message: `Quota probe inconclusive: ${res.note || "no answer"}.`, tone: "warn" };
  }

  async function doCheckIp() {
    const res = await api("/api/check-ip", {});
    return { message: res.message || (res.ok ? "Egress IP verified." : "IP check failed."), tone: res.ok ? "ok" : "warn" };
  }

  async function doWake() {
    const res = await api("/api/guard/wake", {});
    return { message: res.message || "Guard nudged.", tone: res.ok ? "ok" : "warn" };
  }

  async function doContinue(sid) {
    const res = await api("/api/continue", { session_id: sid });
    const oldTitle = res.old_title || res.title || sid;
    if (res.ok) {
      const newTitle = res.title || "Fresh chat";
      return {
        message: `Continued “${oldTitle}” in fresh chat “${newTitle}” (${res.session_id || "new chat"}).`,
        tone: "ok",
        timeout: 8000,
      };
    }
    if (res.reason === "free-limit") {
      return {
        message: `Fresh chat for “${oldTitle}” also hit the free limit.`,
        tone: "warn",
        timeout: 8000,
      };
    }
    return {
      message: `Fresh continuation of “${oldTitle}” failed: ${res.note || "unknown error"}`,
      tone: "error",
      timeout: 8000,
    };
  }

  async function doResume(sid) {
    const res = await api("/api/resume", { session_id: sid });
    const title = res.title || sid;
    if (res.ok) {
      return { message: `Resumed the old chat “${title}”.`, tone: "ok", timeout: 7000 };
    }
    if (res.reason === "free-limit") {
      return {
        message: `Old chat “${title}” still hit the free limit. Use Continue fresh to carry on in a new chat.`,
        tone: "warn",
        timeout: 8000,
      };
    }
    return {
      message: `Old-chat retry of “${title}” failed: ${res.note || "unknown error"}`,
      tone: "error",
      timeout: 8000,
    };
  }

  async function doDismiss(sid) {
    const res = await api("/api/sessions/dismiss", { session_id: sid });
    return { message: res.message || (res.ok ? "Session dismissed." : "Could not dismiss session."), tone: res.ok ? "ok" : "warn" };
  }

  async function doClearFinished() {
    const res = await api("/api/sessions/clear", {});
    return { message: res.message || "Finished sessions cleared.", tone: res.ok ? "ok" : "warn" };
  }

  async function doWarpRepair() {
    const res = await api("/api/warp/repair", {});
    return { message: res.message || (res.ok ? "WARP repaired." : "WARP repair failed."), tone: res.ok ? "ok" : "error" };
  }

  async function doOpenFolder(which) {
    const res = await api("/api/open-folder", { which });
    return { message: res.message || (res.ok ? "Folder opened." : "Could not open folder."), tone: res.ok ? "ok" : "warn" };
  }

  async function doOpenLink(target) {
    const res = await api("/api/open-link", { target });
    return { message: res.message || (res.ok ? "Link opened." : "Could not open link."), tone: res.ok ? "ok" : "warn" };
  }

  async function doSetLane(lane) {
    const res = await api("/api/lane", { lane });
    let tone = res.ok ? (res.ip_ok === false ? "warn" : "ok") : "warn";
    if (!res.ok) tone = "error";
    return {
      message: res.message || (res.ok ? `Switched to ${laneShort(lane)}.` : `Could not switch to ${laneShort(lane)}.`),
      tone,
      timeout: 7000,
    };
  }

  async function doLaunch(target) {
    const res = await api("/api/launch", { target });
    return { message: res.message || "Launching OpenCode.", tone: res.ok ? "ok" : "warn" };
  }

  async function doQuickSetting(key, next) {
    const labels = {
      auto_resume: "Auto recovery",
      probe_before_resume: "Probe before recovery",
      auto_hop_idle: "Auto-hop",
    };
    const res = await api("/api/settings", { [key]: Boolean(next) });
    const label = labels[key] || key;
    if (res.ok) return { message: `${label} ${next ? "on" : "off"}.`, tone: "ok" };
    return { message: res.message || "Could not update setting.", tone: "warn" };
  }

  function requestLane(lane) {
    const data = state.data;
    if (!data) return;
    if (lane === data.egress.active) {
      toast(`Already using ${laneShort(lane)}.`, "info");
      return;
    }
    if (lane === "custom" && !String(data.app.settings?.custom_proxy || "").trim()) {
      openCustomModal();
      return;
    }
    if (lane === "direct") {
      confirmLaneDirect();
      return;
    }
    runTask(() => doSetLane(lane));
  }

  async function copyIp() {
    const ip = state.data?.egress?.ip;
    if (!ip) return;
    try {
      await navigator.clipboard.writeText(ip);
      toast("Egress IP copied.", "ok");
    } catch (_err) {
      toast("Could not copy automatically. Select the IP and copy it manually.", "warn");
    }
  }

  /* ------------------------------------------------------------------ events */
  document.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target : null;
    if (!target) return;
    const modalRoot = $("#modal-root");
    if (modalRoot && !modalRoot.classList.contains("hidden") && event.target === modalRoot) {
      closeModal();
      return;
    }
    const el = target.closest("[data-action]");
    if (!el) return;
    if (el instanceof HTMLButtonElement && el.disabled) return;
    const action = el.dataset.action || "";

    if (action === "close-modal") { closeModal(); return; }
    if (action === "modal-confirm") {
      const cb = modal.onConfirm;
      closeModal();
      if (typeof cb === "function") cb();
      return;
    }
    if (action === "modal-setting") {
      const on = el.getAttribute("aria-checked") === "true";
      el.setAttribute("aria-checked", String(!on));
      return;
    }

    switch (action) {
      case "toggle-protection": {
        const on = Boolean(state.data?.app?.protection);
        if (on) requestDisableProtection();
        else requestEnableProtection();
        return;
      }
      case "lane": requestLane(el.dataset.lane || ""); return;
      case "edit-custom": openCustomModal(); return;
      case "fix": confirmFix(); return;
      case "hop": runTask(doHop); return;
      case "probe": runTask(doProbe); return;
      case "check-ip": runTask(doCheckIp); return;
      case "wake": runTask(doWake); return;
      case "set-view":
        applyView(el.dataset.view || "simple", { persist: true, scroll: true });
        return;
      case "settings": openSettingsModal(); return;
      case "notifications": openNotificationsModal(); return;
      case "notify-filter":
        notify.filter = el.dataset.filter || "all";
        renderNotificationsModal();
        return;
      case "notify-read":
        markNotificationsRead({ ids: [el.dataset.id || ""] });
        return;
      case "notify-read-all":
        markNotificationsRead({ all: true });
        return;
      case "notify-clear":
        clearNotifications();
        return;
      case "launch": openLaunchModal(); return;
      case "launch-now": {
        const targetName = el.dataset.target === "cli" ? "cli" : "desktop";
        closeModal();
        runTask(() => doLaunch(targetName));
        return;
      }
      case "quick-setting": {
        const key = el.dataset.setting || "";
        const next = el.getAttribute("aria-checked") !== "true";
        runTask(() => doQuickSetting(key, next));
        return;
      }
      case "continue":
        runTask(() => doContinue(el.dataset.sid || ""));
        return;
      case "resume":
        runTask(() => doResume(el.dataset.sid || ""));
        return;
      case "dismiss":
        runTask(() => doDismiss(el.dataset.sid || ""));
        return;
      case "clear-finished": runTask(doClearFinished); return;
      case "warp-repair": runTask(doWarpRepair); return;
      case "open-folder":
        runTask(() => doOpenFolder(el.dataset.which || "data"));
        return;
      case "open-link":
        runTask(() => doOpenLink(el.dataset.target || "github"));
        return;
      case "wire-couchhop": confirmWireCouchhop(); return;
      case "wire-direct": confirmWireDirect(); return;
      case "restore-backup": confirmRestoreBackup(); return;
      case "quit": confirmQuit(); return;
      case "copy-ip": copyIp(); return;
      case "retry": refreshState(); return;
      case "reload": location.reload(); return;
      default:
        return;
    }
  });

  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) return;

    if (form.id === "settings-form") {
      event.preventDefault();
      const fd = new FormData(form);
      const patch = {
        probe_model: String(fd.get("probe_model") || "").trim(),
        custom_proxy: String(fd.get("custom_proxy") || "").trim(),
        probe_timeout: Number(fd.get("probe_timeout")),
        resume_timeout: Number(fd.get("resume_timeout")),
        max_hops_without_success: Number(fd.get("max_hops_without_success")),
        ip_refresh_seconds: Number(fd.get("ip_refresh_seconds")),
      };
      for (const key of ["probe_timeout", "resume_timeout", "max_hops_without_success", "ip_refresh_seconds"]) {
        if (!Number.isFinite(patch[key])) {
          toast(`Enter a valid number for ${key.replace(/_/g, " ")}.`, "warn");
          return;
        }
      }
      form.querySelectorAll("[data-setting]").forEach((btn) => {
        const key = btn.dataset.setting;
        if (key) patch[key] = btn.getAttribute("aria-checked") === "true";
      });
      runTask(async () => {
        const res = await api("/api/settings", patch);
        if (res.ok) {
          closeModal();
          return { message: res.message || "Settings saved.", tone: "ok" };
        }
        return { message: res.message || "Could not save settings.", tone: "warn" };
      });
      return;
    }

    if (form.id === "custom-proxy-form") {
      event.preventDefault();
      const fd = new FormData(form);
      const url = String(fd.get("url") || "").trim();
      if (!url) {
        toast("Enter a proxy URL.", "warn");
        return;
      }
      runTask(async () => {
        const res = await api("/api/lane", { lane: "custom", custom_proxy: url });
        if (res.ok) {
          closeModal();
          return { message: res.message || "Using custom proxy.", tone: res.ip_ok === false ? "warn" : "ok" };
        }
        return { message: res.message || "Could not use that custom proxy.", tone: "warn" };
      });
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const root = $("#modal-root");
    if (root && !root.classList.contains("hidden")) closeModal();
  });

  /* ------------------------------------------------------------------ window chrome */
  const chrome = {
    ready: false,
    api: null,
    drag: null,
    bindings: false,
    probes: 0,
  };

  function windowApi() {
    try {
      const api = window.pywebview && window.pywebview.api;
      if (
        api &&
        typeof api.minimize_window === "function" &&
        typeof api.close_window === "function" &&
        typeof api.begin_drag === "function" &&
        typeof api.begin_resize === "function"
      ) return api;
    } catch (_err) { /* ignore */ }
    return null;
  }

  function updateWindowFrame() {
    const edge = $("#frame-edge");
    const accentTop = $("#frame-accent-top");
    const accentLeft = $("#frame-accent-left");
    if (!edge || !accentTop || !accentLeft) return;
    const w = Math.max(200, window.innerWidth || 0);
    const h = Math.max(200, window.innerHeight || 0);
    const inset = 1.25;
    const radius = 18;
    const rx = Math.max(1, radius - inset);
    edge.setAttribute("x", inset.toFixed(2));
    edge.setAttribute("y", inset.toFixed(2));
    edge.setAttribute("width", Math.max(1, w - inset * 2).toFixed(2));
    edge.setAttribute("height", Math.max(1, h - inset * 2).toFixed(2));
    edge.setAttribute("rx", rx.toFixed(2));
    edge.setAttribute("ry", rx.toFixed(2));
    const topStart = inset + radius + 3;
    accentTop.setAttribute("x1", topStart.toFixed(2));
    accentTop.setAttribute("y1", (inset + 1).toFixed(2));
    accentTop.setAttribute("x2", (topStart + 128).toFixed(2));
    accentTop.setAttribute("y2", (inset + 1).toFixed(2));
    const leftStart = inset + radius + 3;
    accentLeft.setAttribute("x1", (inset + 1).toFixed(2));
    accentLeft.setAttribute("y1", leftStart.toFixed(2));
    accentLeft.setAttribute("x2", (inset + 1).toFixed(2));
    accentLeft.setAttribute("y2", (leftStart + 82).toFixed(2));
  }

  function enableTitlebar() {
    const api = windowApi();
    if (!api) return false;
    chrome.api = api;
    if (chrome.ready) return true;
    chrome.ready = true;
    document.body.classList.add("has-titlebar");
    syncOverviewLayout();
    updateWindowFrame();
    // First bridge call lets Python apply the rounded window region and lock
    // the native form against maximizing.
    try {
      const pending = api.get_window_state();
      if (pending && typeof pending.catch === "function") pending.catch(() => {});
    } catch (_err) { /* ignore */ }
    return true;
  }

  function minimizeWindow() {
    const api = chrome.api || windowApi();
    if (!api) return;
    try {
      const pending = api.minimize_window();
      if (pending && typeof pending.catch === "function") pending.catch(() => {});
    } catch (_err) { /* ignore */ }
  }

  function closeWindow() {
    const api = chrome.api || windowApi();
    if (!api) return;
    try {
      const pending = api.close_window();
      if (pending && typeof pending.catch === "function") pending.catch(() => {});
    } catch (_err) { /* ignore */ }
  }

  function bindWindowChrome() {
    if (chrome.bindings) return;
    chrome.bindings = true;
    const bar = $("#titlebar");
    if (bar) {
      const endDrag = (event) => {
        const drag = chrome.drag;
        if (!drag) return;
        if (event && drag.id !== event.pointerId) return;
        if (!drag.dragging) chrome.drag = null;
      };
      bar.addEventListener("pointerdown", (event) => {
        if (!chrome.ready || event.button !== 0) return;
        const target = event.target instanceof Element ? event.target : null;
        if (!target || target.closest("button, .win-controls")) return;
        chrome.drag = { id: event.pointerId, sx: event.screenX, sy: event.screenY, dragging: false };
        try { bar.setPointerCapture(event.pointerId); } catch (_err) { /* ignore */ }
      });
      bar.addEventListener("pointermove", (event) => {
        const drag = chrome.drag;
        if (!drag || drag.id !== event.pointerId || drag.dragging) return;
        if (Math.hypot(event.screenX - drag.sx, event.screenY - drag.sy) < 4) return;
        drag.dragging = true;
        const api = chrome.api;
        if (!api) { chrome.drag = null; return; }
        try {
          const pending = api.begin_drag();
          if (pending && typeof pending.then === "function") {
            pending.catch(() => {}).then(() => {
              if (chrome.drag === drag) chrome.drag = null;
            });
          } else if (chrome.drag === drag) {
            chrome.drag = null;
          }
        } catch (_err) {
          chrome.drag = null;
        }
      });
      bar.addEventListener("pointerup", endDrag);
      bar.addEventListener("pointercancel", endDrag);
      bar.addEventListener("lostpointercapture", () => {
        const drag = chrome.drag;
        if (drag && !drag.dragging) chrome.drag = null;
      });
      bar.addEventListener("contextmenu", (event) => {
        if (!chrome.ready) return;
        const target = event.target instanceof Element ? event.target : null;
        if (target && target.closest("button, .win-controls")) return;
        event.preventDefault();
      });
    }
    $("#win-min")?.addEventListener("click", minimizeWindow);
    $("#win-close")?.addEventListener("click", closeWindow);
    document.querySelectorAll(".resize-handle").forEach((handle) => {
      handle.addEventListener("pointerdown", (event) => {
        if (!chrome.ready || event.button !== 0) return;
        const api = chrome.api;
        if (!api) return;
        event.preventDefault();
        try {
          const pending = api.begin_resize(handle.dataset.resize || "");
          if (pending && typeof pending.then === "function") {
            pending.catch(() => {}).then(() => { updateWindowFrame(); });
          }
        } catch (_err) { /* ignore */ }
      });
    });
    window.addEventListener("resize", () => { updateWindowFrame(); });
  }

  function bootWindowChrome() {
    bindWindowChrome();
    updateWindowFrame();
    window.addEventListener("pywebviewready", enableTitlebar);
    if (windowApi()) {
      enableTitlebar();
      return;
    }
    // Edge WebView2 exposes chrome.webview from the first script tick. Show the
    // frame immediately so the page does not jump while pywebview injects its API.
    if (window.chrome && window.chrome.webview) {
      document.body.classList.add("has-titlebar");
      updateWindowFrame();
      const probe = () => {
        if (enableTitlebar()) return;
        chrome.probes += 1;
        if (chrome.probes <= 40) {
          window.setTimeout(probe, 100);
        } else if (!chrome.ready) {
          document.body.classList.remove("has-titlebar");
          syncOverviewLayout();
        }
      };
      probe();
    }
  }

  /* ------------------------------------------------------------------ polling */
  function renderOverviewNotice({ tone = "warn", kicker = "Connection", title, sub = "", detail = "", action = "" }) {
    const hero = $("#overview-hero");
    const heroBody = $("#overview-hero-body");
    if (hero && heroBody) {
      const iconName = tone === "bad" ? "alert" : tone === "warn" ? "alert" : "power";
      hero.className = `overview-hero ov-hero-${tone}`;
      heroBody.innerHTML = `
        <div class="ov-hero-main">
          <div class="ov-hero-icon">${icon(iconName)}</div>
          <div class="ov-hero-copy">
            <div class="ov-kicker">${esc(kicker)}</div>
            <h1 class="ov-hero-title">${esc(title)}</h1>
            <p class="ov-hero-sub">${esc(sub)}</p>
          </div>
        </div>
        ${detail ? `<div class="ov-alerts"><div class="burn-banner">${icon("info")}<div>${esc(detail)}</div></div></div>` : ""}
        ${action ? `<div class="ov-notice-actions">${action}</div>` : ""}`;
    }
    $("#overview-actions")?.classList.add("hidden");
    $("#overview-extra")?.classList.add("hidden");
    $("#overview-hint")?.classList.add("hidden");
  }

  function renderOffline(message) {
    const protPill = $("#pill-protection");
    const wirePill = $("#pill-wiring");
    setPill(protPill, "bad", "OFFLINE");
    setPill(wirePill, "dim", "NO LINK");
    if (state.data && !state.authBlocked) {
      render();
      return;
    }
    const auth = state.authBlocked;
    renderOverviewNotice({
      tone: "warn",
      kicker: "Connection",
      title: auth ? "Session token expired" : "CouchHop is not reachable",
      sub: auth ? "Reload from the current CouchHop window or URL to reconnect." : "The local control server did not answer. Retrying every few seconds.",
      detail: `${message || "Connection failed."}${auth ? " Each CouchHop start uses a fresh local session token." : ""}`,
      action: `<button class="btn btn-primary" type="button" data-action="${auth ? "reload" : "retry"}">${icon("refresh")} ${auth ? "Reload page" : "Retry connection"}</button>`,
    });
    $("#guard-panel")?.classList.add("hidden");
    $("#stats-grid")?.classList.add("hidden");
    $(".main-grid")?.classList.add("hidden");
    $(".hero-grid")?.classList.add("single");
    const panel = $("#protection-panel");
    if (!panel) return;
    panel.innerHTML = `
      <div class="panel-head">
        <div class="panel-head-copy">
          <div class="eyebrow">Connection</div>
          <h2 class="panel-title">${auth ? "Session token expired" : "CouchHop is not reachable"}</h2>
          <div class="panel-sub">${auth ? "Reload the page from the current CouchHop tab or URL." : "The local control server did not answer. Retrying every few seconds."}</div>
        </div>
      </div>
      <div class="empty-state">
        ${icon(auth ? "lock" : "alert")}
        <div class="empty-title">${auth ? "Reload CouchHop to reconnect" : "Cannot reach CouchHop"}</div>
        <div class="empty-desc">${esc(message)}${auth ? " Each CouchHop start uses a fresh local session token." : ""}</div>
        <button class="btn btn-primary" type="button" data-action="${auth ? "reload" : "retry"}">${icon("refresh")} ${auth ? "Reload page" : "Retry connection"}</button>
      </div>`;
  }

  function renderShutdown() {
    state.connected = false;
    setPill($("#pill-protection"), "bad", "STOPPED");
    setPill($("#pill-wiring"), "dim", "OFFLINE");
    document.querySelectorAll(".app-shell button").forEach((btn) => { btn.disabled = true; });
    renderOverviewNotice({
      tone: "idle",
      kicker: "Session",
      title: "CouchHop has exited",
      sub: "The local proxy, watcher, and guard are off.",
      detail: "OpenCode was restored according to your exit setting. You can close this window. Start CouchHop again from its launcher to resume control.",
    });
    const panel = $("#protection-panel");
    if (!panel) return;
    panel.innerHTML = `
      <div class="panel-head">
        <div class="panel-head-copy">
          <div class="eyebrow">Session</div>
          <h2 class="panel-title">CouchHop stopped</h2>
          <div class="panel-sub">The local proxy, watcher, and guard are off.</div>
        </div>
        <div class="panel-actions"><span class="pill pill-dim"><span class="dot"></span><span class="pill-text">OFFLINE</span></span></div>
      </div>
      <div class="empty-state">
        ${icon("power")}
        <div class="empty-title">CouchHop has exited</div>
        <div class="empty-desc">OpenCode was restored according to your exit setting. You can close this tab. Start CouchHop again from its launcher to resume control.</div>
      </div>`;
  }

  async function refreshState() {
    if (state.polling || state.shuttingDown || state.authBlocked) return;
    state.polling = true;
    try {
      const data = await api("/api/state");
      const wasConnected = state.connected;
      const everConnected = state.everConnected;
      state.data = data;
      state.serverBusy = Boolean(data.busy);
      syncBusyClass();
      state.connected = true;
      state.everConnected = true;
      render();
      if (everConnected && !wasConnected) toast("CouchHop reconnected.", "ok");
    } catch (err) {
      const wasConnected = state.connected;
      state.connected = false;
      state.serverBusy = false;
      syncBusyClass();
      if (err.status === 403) {
        state.authBlocked = true;
        renderOffline(err.message || "CouchHop rejected the local session token.");
        return;
      }
      if (state.data) render();
      else renderOffline(err.message || "Connection failed.");
      if (wasConnected) toast("Lost connection to CouchHop. Retrying…", "warn");
    } finally {
      state.polling = false;
    }
  }

  window.couchhopOpenSettings = () => openSettingsModal();
  window.addEventListener("hashchange", () => {
    if (location.hash !== "#settings") return;
    try { history.replaceState(null, "", location.pathname + location.search); } catch (_err) { /* ignore */ }
    pendingSettings = false;
    if (state.data) openSettingsModal();
    else pendingSettings = true;
  });

  applyView(readSavedView());
  bootWindowChrome();
  setInterval(() => { refreshState(); }, 2000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshState();
  });

  refreshState();
})();
