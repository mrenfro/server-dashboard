"use strict";
/* Server Dashboard front end. Plain JavaScript, no build step. */

const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const view = $("#view");

const state = {
  me: null,
  servers: [],          // [{id,name,host,port,user,identity_file,status,busy}]
  statusLoaded: false,
  catalog: { apt: [], snap: [], docker: [] },
  jobs: [],
  view: "overview",
  // updates page
  updOpts: { snaps: true, autoremove: true, full: false, security_only: false },
  updSel: null,          // Set of server ids
  updOpen: new Set(),
  updPkgs: {},           // sid -> {loading, packages, error}
  // apps page
  kind: "apt",
  targets: null,         // Set of server ids
  f: { apt: "", aptQ: "", snapName: "", snapClassic: false, snapChannel: "", snapQ: "", instFilter: "",
       dk: { image: "", name: "", ports: "", volumes: "", env: "", restart: "unless-stopped" } },
  aptResults: null, snapResults: null, searching: false,
  instSid: null,
  installed: {},         // `${kind}:${sid}` -> {loading, error, data}
};

/* ------------------------------------------------------------------ utilities */

async function api(path, { method = "GET", body } = {}) {
  const headers = { "X-Requested-With": "serverdash" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let res;
  try {
    res = await fetch("/api" + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), credentials: "same-origin" });
  } catch {
    throw new Error("Can't reach the dashboard. Is it still running?");
  }
  let data = {};
  try { data = await res.json(); } catch { /* not JSON */ }
  if (res.status === 401 && path !== "/login") {
    showLogin();
    throw new Error("Please sign in");
  }
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

function toast(message, { error = false, actionLabel, onAction, timeout = 5000 } = {}) {
  const el = document.createElement("div");
  el.className = "toast" + (error ? " error" : "");
  el.innerHTML = `<span>${esc(message)}</span>`;
  if (actionLabel) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = actionLabel;
    b.addEventListener("click", () => { el.remove(); onAction(); });
    el.append(b);
  }
  $("#toasts").append(el);
  setTimeout(() => el.remove(), error ? Math.max(timeout, 8000) : timeout);
}

const fail = (e) => { if (e.message !== "Please sign in") toast(e.message, { error: true }); };

function ago(ts) {
  if (!ts) return "never";
  const s = Date.now() / 1000 - ts;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  const d = Math.floor(s / 86400);
  return `${d} day${d === 1 ? "" : "s"} ago`;
}
function duration(sec) {
  if (sec == null) return "";
  if (sec < 60) return `${Math.round(sec)} s`;
  const m = Math.floor(sec / 60), s = Math.round(sec % 60);
  return `${m} min ${s} s`;
}
function uptime(sec) {
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d) return `up ${d} day${d === 1 ? "" : "s"}`;
  if (h) return `up ${h} h ${m} min`;
  return `up ${m} min`;
}
function gb(bytes) {
  const g = bytes / 1024 ** 3;
  return g >= 100 ? `${Math.round(g)} GB` : `${g.toFixed(1)} GB`;
}
function listNames(names) {
  if (names.length <= 1) return names.join("");
  return names.slice(0, -1).join(", ") + " and " + names[names.length - 1];
}
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const serverById = (id) => state.servers.find((s) => s.id === id);
const onlineServers = () => state.servers.filter((s) => s.status && s.status.online);

function ledClass(s) {
  const st = s.status;
  if (!st) return "";
  if (!st.online) return "bad";
  if (s.busy) return "busy";
  if (st.updates > 0 || st.reboot_required) return "warn";
  return "ok";
}

/* ------------------------------------------------------------------ modal */

function openModal({ title, body, okLabel = "OK", cancelLabel = "Cancel", danger = false, wide = false, onSubmit }) {
  const dlg = $("#modal"), form = $("#modal-form"), ok = $("#modal-ok");
  $("#modal-cancel").textContent = cancelLabel;
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = body;
  ok.textContent = okLabel || "";
  ok.hidden = !okLabel;
  ok.className = "btn " + (danger ? "danger" : "primary");
  dlg.classList.toggle("wide", wide);
  return new Promise((resolve) => {
    const cleanup = () => {
      form.removeEventListener("submit", onSub);
      dlg.removeEventListener("cancel", onCancel);
      dlg.removeEventListener("close", onCancel);
      ok.disabled = false;
    };
    // Esc, or the dialog being closed from code, counts as cancel
    const onCancel = () => { cleanup(); resolve(false); };
    const onSub = async (ev) => {
      if (ev.submitter && ev.submitter.value !== "ok") { cleanup(); resolve(false); return; }
      ev.preventDefault();
      if (onSubmit) {
        ok.disabled = true;
        try { await onSubmit(form); } catch (e) {
          ok.disabled = false;
          let err = $(".modal-error", form);
          if (!err) { err = document.createElement("p"); err.className = "modal-error"; err.style.color = "var(--bad)"; $("#modal-body").append(err); }
          err.textContent = e.message;
          return;
        }
      }
      cleanup();
      dlg.close();
      resolve(true);
    };
    form.addEventListener("submit", onSub);
    dlg.addEventListener("cancel", onCancel);
    dlg.addEventListener("close", onCancel);
    dlg.showModal();
    const first = $("input, select, textarea", $("#modal-body"));
    if (first) first.focus();
  });
}

const confirmBox = (title, text, okLabel, danger = false) =>
  openModal({ title, body: `<p>${text}</p>`, okLabel, danger });

/* ------------------------------------------------------------------ login */

function showLogin(message = "") {
  state.me = null;
  stopPolling();
  $("#topbar").hidden = true;
  view.innerHTML = `
    <div class="login">
      <form id="login-form" autocomplete="on">
        <div class="unit"><span class="led ok"></span><span class="tape">Server Dashboard</span></div>
        <label class="field"><span>Password</span>
          <input type="password" name="password" autocomplete="current-password" required autofocus>
        </label>
        <p class="error" id="login-error">${esc(message)}</p>
        <button class="btn primary" type="submit">Sign in</button>
        <p class="small-print">Forgot it? On the dashboard machine run <code>python -m serverdash --set-password</code>.</p>
      </form>
    </div>`;
  $("#login-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const btn = $("button[type=submit]", ev.target);
    btn.disabled = true;
    try {
      await api("/login", { method: "POST", body: { password: ev.target.password.value } });
      boot();
    } catch (e) {
      $("#login-error").textContent = e.message;
      btn.disabled = false;
      ev.target.password.select();
    }
  });
}

/* ------------------------------------------------------------------ data loading */

async function loadServerList() {
  const data = await api("/servers");
  const old = new Map(state.servers.map((s) => [s.id, s]));
  state.servers = data.servers.map((s) => ({ ...s, status: old.get(s.id)?.status || null, busy: old.get(s.id)?.busy || false }));
}

async function loadStatus(force = false, sid = null) {
  const qs = new URLSearchParams();
  if (force) qs.set("refresh", "1");
  if (sid) qs.set("server", sid);
  const data = await api("/status?" + qs);
  for (const s of data.servers) {
    const i = state.servers.findIndex((x) => x.id === s.id);
    if (i >= 0) state.servers[i] = s; else state.servers.push(s);
  }
  if (!sid) {
    const ids = new Set(data.servers.map((s) => s.id));
    state.servers = state.servers.filter((s) => ids.has(s.id));
    state.statusLoaded = true;
  }
  if (["overview", "updates"].includes(state.view)) render();
  else if (state.view === "apps") renderTargets();
}

async function loadJobs() {
  const before = new Map(state.jobs.map((j) => [j.id, j.status]));
  const data = await api("/jobs");
  state.jobs = data.jobs;
  updateBadge();
  const busy = new Set(state.jobs.filter((j) => !["success", "failed"].includes(j.status)).map((j) => j.server_id));
  state.servers.forEach((s) => { s.busy = busy.has(s.id); });
  for (const j of state.jobs) {
    const prev = before.get(j.id);
    if (prev && !["success", "failed"].includes(prev) && ["success", "failed"].includes(j.status)) jobEnded(j);
  }
  if (state.view === "activity") render();
}

const jobEndHooks = [];

function jobEnded(job) {
  loadStatus(true, job.server_id).catch(() => {});
  const k = Object.keys(state.installed).filter((key) => key.endsWith(":" + job.server_id));
  k.forEach((key) => delete state.installed[key]);
  delete state.updPkgs[job.server_id];
  if (state.view === "apps") renderInstalled();
  jobEndHooks.forEach((fn) => { try { fn(job); } catch (e) { console.error(e); } });
  const quiet = (job.action === "command" && state.view === "commands") || job.params?.source === "schedule";
  if (logJob !== job.id && !quiet) {
    toast(`${job.title} ${job.status === "success" ? "finished" : "failed"} on ${job.server_name}`, {
      error: job.status !== "success", actionLabel: "View log", onAction: () => openLog(job.id),
    });
  }
}

function updateBadge() {
  const n = state.jobs.filter((j) => !["success", "failed"].includes(j.status)).length;
  $$("[data-jobs-badge]").forEach((b) => { b.hidden = n === 0; b.textContent = n; });
}

async function runJobs(action, sids, params = {}) {
  if (!sids.length) { toast("Choose at least one server first", { error: true }); return null; }
  const data = await api("/jobs", { method: "POST", body: { action, servers: sids, params } });
  state.jobs = [...data.jobs, ...state.jobs];
  sids.forEach((id) => { const s = serverById(id); if (s) s.busy = true; });
  updateBadge();
  schedulePoll(1500);
  if (data.jobs.length === 1) {
    openLog(data.jobs[0].id);
  } else {
    toast(`${data.jobs[0].title} started on ${plural(data.jobs.length, "server", "servers")}`, {
      actionLabel: "Watch", onAction: () => { location.hash = "#activity"; },
    });
  }
  if (["overview", "updates", "activity"].includes(state.view)) render();
  return data.jobs;
}

/* ------------------------------------------------------------------ polling */

let pollTimer = null, statusTimer = null;
function schedulePoll(ms) {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(async () => {
    try { await loadJobs(); } catch { /* ignore */ }
    const running = state.jobs.some((j) => !["success", "failed"].includes(j.status));
    schedulePoll(running ? 2500 : 20000);
  }, ms);
}
function startPolling() {
  schedulePoll(2500);
  clearInterval(statusTimer);
  statusTimer = setInterval(() => {
    if (document.visibilityState === "visible" && state.me) loadStatus(false).catch(() => {});
  }, 30000);
}
function stopPolling() { clearTimeout(pollTimer); clearInterval(statusTimer); }
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && state.me) { loadStatus(false).catch(() => {}); schedulePoll(300); }
});

/* ------------------------------------------------------------------ log sheet */

let logStream = null, logJob = null, logBuffer = [], logFlushQueued = false;

function setLogHeader(job) {
  if (!job) return;
  $("#log-title").textContent = job.title;
  const led = $("#log-led");
  led.className = "led " + ({ running: "busy", success: "ok", failed: "bad" }[job.status] || "");
  let sub = `${job.server_name}, `;
  if (job.status === "queued") sub += "waiting to start";
  else if (job.status === "running") sub += `running since ${new Date(job.started_at * 1000).toLocaleTimeString()}`;
  else sub += `${job.status === "success" ? "finished" : "failed"} ${ago(job.finished_at)}, took ${duration(job.finished_at - job.started_at)}`;
  $("#log-sub").textContent = sub;
}

function classify(line) {
  if (line.startsWith("==> ")) return "step";
  if (line.startsWith("--- SUCCESS")) return "ok";
  if (line.startsWith("--- FAILED") || /^(ERROR|E:)/.test(line)) return "err";
  if (line.startsWith("!!") || /^(W:|WARNING)/.test(line)) return "warn";
  return "";
}

function flushLog() {
  logFlushQueued = false;
  const body = $("#log-body");
  const atBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 40;
  const frag = document.createDocumentFragment();
  for (const line of logBuffer) {
    const cls = classify(line);
    if (cls) {
      const span = document.createElement("span");
      span.className = cls;
      span.textContent = line + "\n";
      frag.append(span);
    } else {
      frag.append(line + "\n");
    }
  }
  logBuffer = [];
  body.append(frag);
  if (atBottom) body.scrollTop = body.scrollHeight;
}

function openLog(jid) {
  closeLogStream();
  logJob = jid;
  const body = $("#log-body");
  body.textContent = "";
  setLogHeader(state.jobs.find((j) => j.id === jid) || { title: "Job", server_name: "", status: "queued" });
  const sheet = $("#log-sheet");
  if (!sheet.open) sheet.showModal();
  const es = new EventSource(`/api/jobs/${encodeURIComponent(jid)}/stream`);
  logStream = es;
  es.onmessage = (e) => {
    logBuffer.push(JSON.parse(e.data).text);
    if (!logFlushQueued) { logFlushQueued = true; requestAnimationFrame(flushLog); }
  };
  es.addEventListener("status", (e) => setLogHeader(JSON.parse(e.data)));
  es.addEventListener("end", (e) => {
    const job = JSON.parse(e.data);
    setLogHeader(job);
    es.close();
    if (logStream === es) logStream = null;
    const i = state.jobs.findIndex((j) => j.id === job.id);
    const wasRunning = i >= 0 && !["success", "failed"].includes(state.jobs[i].status);
    if (i >= 0) state.jobs[i] = job;
    if (wasRunning) { jobEnded(job); loadJobs().catch(() => {}); }
  });
}

function closeLogStream() {
  if (logStream) { logStream.close(); logStream = null; }
}
$("#log-sheet").addEventListener("close", () => { closeLogStream(); logJob = null; });
$("#log-sheet").addEventListener("click", (e) => { if (e.target.id === "log-sheet") $("#log-sheet").close(); });

/* ------------------------------------------------------------------ render: overview */

function summaryText() {
  const n = state.servers.length;
  if (!state.statusLoaded) return { h: `Checking ${plural(n, "server", "servers")}…`, p: "" };
  const online = onlineServers();
  const offline = state.servers.filter((s) => s.status && !s.status.online);
  const updates = online.reduce((a, s) => a + s.status.updates, 0);
  const sec = online.reduce((a, s) => a + s.status.security_updates, 0);
  const reboot = online.filter((s) => s.status.reboot_required).map((s) => s.name);
  const busy = state.servers.filter((s) => s.busy).map((s) => s.name);

  let h;
  if (online.length === n && updates === 0) h = n === 1 ? "Your server is online and up to date." : `All ${n} servers are online and up to date.`;
  else {
    h = online.length === n ? (n === 1 ? "Your server is online. " : `All ${n} servers are online. `) : `${online.length} of ${n} servers online. `;
    if (updates) h += `${plural(updates, "update", "updates")} waiting${sec ? `, ${sec} of them security fixes` : ""}.`;
    else if (online.length) h += "Everything that's online is up to date.";
  }
  const p = [];
  if (busy.length) p.push(`Working on ${listNames(busy)} right now.`);
  if (reboot.length) p.push(`${listNames(reboot)} ${reboot.length === 1 ? "needs" : "need"} a reboot to finish updating.`);
  if (offline.length) p.push(`${listNames(offline.map((s) => s.name))} ${offline.length === 1 ? "isn't" : "aren't"} responding.`);
  return { h, p: p.join(" ") };
}

function meter(label, frac, text, title) {
  const f = Math.max(0, Math.min(1, frac || 0));
  const lit = Math.round(f * 12);
  const heat = f >= 0.9 ? " hot" : f >= 0.7 ? " warm" : "";
  let segs = "";
  for (let i = 0; i < 12; i++) segs += `<i${i < lit ? ' class="on"' : ""}></i>`;
  return `<div class="meter" title="${esc(title)}"><span>${label}</span><span class="segs${heat}" role="meter" aria-label="${esc(label + " " + text)}" aria-valuenow="${Math.round(f * 100)}" aria-valuemin="0" aria-valuemax="100">${segs}</span><span>${esc(text)}</span></div>`;
}

function unitHTML(s) {
  const st = s.status;
  const led = ledClass(s);
  const id = `
    <div class="unit-id">
      <span class="led ${led}" title="${esc({ ok: "Online, up to date", warn: "Online, needs attention", bad: "Not responding", busy: "Working" }[led] || "Checking")}"></span>
      <span class="tape" title="${esc(s.name)}">${esc(s.name)}</span>
      <span class="unit-host">${esc(s.user)}@${esc(s.host)}${s.port && s.port !== 22 ? ":" + s.port : ""}</span>
    </div>`;
  if (!st) {
    return `<article class="unit">${id}<div class="unit-error">Checking…</div></article>`;
  }
  if (!st.online) {
    return `<article class="unit">${id}
      <div class="unit-error"><b>Not responding.</b> ${esc(st.error)}</div>
      <div class="unit-actions"><button class="btn ghost small" data-action="refresh-one" data-sid="${s.id}">Try again</button>${s.webmin_url ? webminLink(s) : ""}</div>
    </article>`;
  }
  const cpu = st.load[0] / (st.cpus || 1);
  const mem = st.mem_total ? st.mem_used / st.mem_total : 0;
  const disk = st.disk_total ? st.disk_used / st.disk_total : 0;
  let upd;
  if (st.updates > 0) {
    upd = `<span class="count">${st.updates}</span> ${st.updates === 1 ? "update" : "updates"}${st.security_updates ? ` <span class="sec">${st.security_updates} security</span>` : ""}`;
  } else {
    upd = `<span class="count fine">✓</span> Up to date`;
  }
  if (st.apt_updated_at) upd += `<span class="note">Checked ${ago(st.apt_updated_at)}</span>`;
  if (!st.sudo) upd += `<span class="note" style="color:var(--warn)">Needs sudo set up</span>`;
  if (s.busy) upd += ` <span class="pill busy">Working…</span>`;
  else if (st.reboot_required) upd += ` <span class="pill reboot">Needs reboot</span>`;

  const dis = s.busy ? "disabled" : "";
  const actions = [];
  if (st.updates > 0) actions.push(`<button class="btn primary small" data-action="upgrade" data-sid="${s.id}" ${dis}>Install updates</button>`);
  else actions.push(`<button class="btn ghost small" data-action="check" data-sid="${s.id}" ${dis}>Check now</button>`);
  if (st.reboot_required) actions.push(`<button class="btn secondary small" data-action="reboot" data-sid="${s.id}" ${dis}>Reboot</button>`);
  if (s.webmin_url) actions.push(webminLink(s));

  return `<article class="unit">${id}
    <div class="unit-os"><strong title="${esc(st.os)}">${esc(st.os || "Linux")}</strong><span>${uptime(st.uptime_s)}, kernel ${esc(st.kernel)}</span></div>
    <div class="meters">
      ${meter("CPU", cpu, `${Math.round(cpu * 100)}%`, `Load ${st.load.map((x) => x.toFixed(2)).join(" / ")} on ${st.cpus} cores`)}
      ${meter("Memory", mem, `${Math.round(mem * 100)}%`, `${gb(st.mem_used)} of ${gb(st.mem_total)} in use`)}
      ${meter("Disk", disk, `${Math.round(disk * 100)}%`, `${gb(st.disk_used)} of ${gb(st.disk_total)} used on /`)}
    </div>
    <div class="unit-updates">${upd}</div>
    <div class="unit-actions">${actions.join("")}</div>
  </article>`;
}

function webminLink(s) {
  return `<a class="btn ghost small" href="${esc(s.webmin_url)}" target="_blank" rel="noopener noreferrer" title="Open Webmin for ${esc(s.name)} in a new tab">Webmin</a>`;
}

function renderOverview() {
  if (!state.servers.length) {
    view.innerHTML = `
      <div class="empty">
        <h2>No servers yet</h2>
        <p>Add your Ubuntu servers and they'll show up here with their health and pending updates.</p>
        <a class="btn primary" href="#setup">Add a server</a>
      </div>`;
    return;
  }
  const { h, p } = summaryText();
  const anyUpdates = onlineServers().some((s) => s.status.updates > 0 && !s.busy);
  view.innerHTML = `
    <section class="summary">
      <div class="summary-text"><h1>${esc(h)}</h1>${p ? `<p>${esc(p)}</p>` : ""}</div>
      <div class="toolbar">
        <button class="btn ghost" data-action="refresh-all">Refresh</button>
        <button class="btn secondary" data-action="check-all">Check all for updates</button>
        ${anyUpdates ? `<button class="btn primary" data-action="upgrade-all">Install all updates</button>` : ""}
      </div>
    </section>
    <section class="rack" aria-label="Servers">${state.servers.map(unitHTML).join("")}</section>`;
}

/* ------------------------------------------------------------------ render: updates */

function updSelection() {
  if (state.updSel) return state.updSel;
  // default: every server that's online (or all of them until status arrives)
  const sel = new Set((state.statusLoaded ? onlineServers() : state.servers).map((s) => s.id));
  if (state.statusLoaded) state.updSel = sel;
  return sel;
}

function renderUpdates() {
  if (!state.servers.length) { renderOverview(); return; }
  const sel = updSelection();
  const online = onlineServers();
  const total = online.reduce((a, s) => a + s.status.updates, 0);
  const withUpd = online.filter((s) => s.status.updates > 0).length;
  const selected = [...sel].filter((id) => serverById(id));
  const o = state.updOpts;

  const rows = state.servers.map((s) => {
    const st = s.status;
    let counts = "Checking…";
    if (st && !st.online) counts = "Not responding";
    else if (st) counts = st.updates ? `${plural(st.updates, "update", "updates")}${st.security_updates ? `, ${st.security_updates} security` : ""}` : "Up to date";
    if (s.busy) counts += ", working…";
    const pk = state.updPkgs[s.id];
    let inner = "";
    if (state.updOpen.has(s.id)) {
      if (!pk || pk.loading) inner = `<p class="muted">Loading package list…</p>`;
      else if (pk.error) inner = `<p class="muted">${esc(pk.error)}</p>`;
      else if (!pk.packages.length) inner = `<p class="muted">No packages waiting. Use “Check for updates” to refresh the list from Ubuntu's servers.</p>`;
      else inner = pk.packages.map((p) => `<div class="pkg"><span>${esc(p.name)}${p.security ? '<span class="tag sec">security</span>' : ""}</span><span>${esc(p.current)} → ${esc(p.version)}</span></div>`).join("");
    }
    return `
      <li class="upd-li">
        <label class="check" title="Include ${esc(s.name)}"><input type="checkbox" data-sel="${s.id}" ${sel.has(s.id) ? "checked" : ""} aria-label="Include ${esc(s.name)}"></label>
        <details class="server-updates grow" data-sid="${s.id}" ${state.updOpen.has(s.id) ? "open" : ""}>
          <summary><span class="led ${ledClass(s)}"></span><span class="tape">${esc(s.name)}</span><span class="muted">${esc(counts)}</span></summary>
          <div class="pkgs">${inner}</div>
        </details>
      </li>`;
  }).join("");

  view.innerHTML = `
    <section class="summary">
      <div class="summary-text">
        <h1>${state.statusLoaded ? (total ? `${plural(total, "update", "updates")} waiting on ${plural(withUpd, "server", "servers")}` : "Everything is up to date") : "Checking for updates…"}</h1>
        <p>Pick the servers, then install. Each server updates in the background and you can watch its log as it runs.</p>
      </div>
      <div class="toolbar">
        <button class="btn secondary" data-action="check-selected" ${selected.length ? "" : "disabled"}>Check for updates</button>
        <button class="btn primary" data-action="upgrade-selected" ${selected.length ? "" : "disabled"}>Install updates on ${plural(selected.length, "server", "servers")}</button>
      </div>
    </section>
    <div class="panel">
      <ul class="list">${rows}</ul>
    </div>
    <div class="panel">
      <div class="section-head"><h2>Options</h2></div>
      <div class="grid-2">
        <label class="check"><input type="checkbox" data-opt="snaps" ${o.snaps ? "checked" : ""}><span>Update snaps too<small>Runs snap refresh after apt.</small></span></label>
        <label class="check"><input type="checkbox" data-opt="autoremove" ${o.autoremove ? "checked" : ""}><span>Remove unused packages<small>Clears out old kernels and leftovers (apt autoremove).</small></span></label>
        <label class="check"><input type="checkbox" data-opt="full" ${o.full ? "checked" : ""}><span>Full upgrade<small>Also installs updates that add or remove packages (apt dist-upgrade). Use when updates are being “kept back”.</small></span></label>
        <label class="check"><input type="checkbox" data-opt="security_only" ${o.security_only ? "checked" : ""}><span>Only security updates<small>Installs just the fixes from Ubuntu's security pocket and leaves everything else as it is.</small></span></label>
      </div>
    </div>
    <div class="panel" id="auto-panel"></div>`;
  renderAutoPanel();
}

async function loadUpdPkgs(sid) {
  state.updPkgs[sid] = { loading: true };
  try {
    const data = await api(`/servers/${sid}/updates`);
    state.updPkgs[sid] = { packages: data.packages };
  } catch (e) {
    state.updPkgs[sid] = { error: e.message };
  }
  if (state.view === "updates") render();
}

/* ------------------------------------------------------------------ render: apps */

function renderApps() {
  if (!state.servers.length) { renderOverview(); return; }
  if (!state.targets) state.targets = new Set(onlineServers().map((s) => s.id));
  if (!state.instSid || !serverById(state.instSid)) state.instSid = (onlineServers()[0] || state.servers[0]).id;
  const k = state.kind;
  view.innerHTML = `
    <section class="summary">
      <div class="summary-text"><h1>Install apps</h1>
        <p>Choose where to install, then pick a package from apt, a snap, or a Docker container.</p></div>
    </section>
    <div class="panel">
      <div class="section-head"><h2>Install on</h2></div>
      <div class="chips" id="targets"></div>
    </div>
    <div>
      <div class="segmented" role="tablist" aria-label="Package type">
        ${[["apt", "apt"], ["snap", "Snap"], ["docker", "Docker"]].map(([id, label]) =>
          `<button role="tab" type="button" data-action="kind" data-kind="${id}" aria-selected="${k === id}">${label}</button>`).join("")}
      </div>
    </div>
    <div class="panel" id="install-panel"></div>
    <div class="panel" id="installed-panel"></div>`;
  renderTargets();
  renderInstallPanel();
  renderInstalled();
}

function renderTargets() {
  const el = $("#targets");
  if (!el) return;
  el.innerHTML = state.servers.map((s) => {
    const off = s.status && !s.status.online;
    return `<button type="button" class="chip" data-action="target" data-sid="${s.id}" aria-pressed="${state.targets.has(s.id)}" ${off ? 'title="Not responding"' : ""}>
      <span class="led ${ledClass(s)}"></span>${esc(s.name)}${off ? " <small>offline</small>" : ""}</button>`;
  }).join("");
  if (state.kind === "docker") renderDockerNotice();
}

const targetIds = () => [...state.targets].filter((id) => serverById(id));
const targetNames = () => listNames(targetIds().map((id) => serverById(id).name));

function renderInstallPanel() {
  const el = $("#install-panel");
  if (!el) return;
  const f = state.f;
  if (state.kind === "apt") {
    el.innerHTML = `
      <div class="section-head"><h2>apt packages</h2><p>From Ubuntu's own repositories.</p></div>
      <form class="row" data-form="apt-install">
        <input type="text" class="grow" style="flex:1;min-width:200px" data-bind="apt" value="${esc(f.apt)}" placeholder="Package names, e.g. nginx htop" aria-label="Package names" autocapitalize="off" autocorrect="off" spellcheck="false">
        <button class="btn primary" type="submit">Install</button>
      </form>
      <p class="small-print" style="margin:14px 0 8px">Common picks, tap to add</p>
      <div class="chips">${state.catalog.apt.map((p) => `<button type="button" class="chip" data-action="add-pkg" data-name="${esc(p.name)}" title="${esc(p.summary)}">${esc(p.name)}</button>`).join("")}</div>
      <form class="row" data-form="apt-search" style="margin-top:18px">
        <input type="search" style="flex:1;min-width:200px" data-bind="aptQ" value="${esc(f.aptQ)}" placeholder="Search packages" aria-label="Search apt packages" autocapitalize="off" spellcheck="false">
        <button class="btn secondary" type="submit">Search</button>
      </form>
      <div id="search-results">${searchResultsHTML()}</div>`;
  } else if (state.kind === "snap") {
    el.innerHTML = `
      <div class="section-head"><h2>Snaps</h2><p>From the Snap Store. Some apps need “classic” confinement.</p></div>
      <form data-form="snap-install" style="display:grid;gap:12px">
        <div class="grid-2">
          <label class="field"><span>Snap name</span><input type="text" data-bind="snapName" value="${esc(f.snapName)}" placeholder="e.g. certbot" required autocapitalize="off" spellcheck="false"></label>
          <label class="field"><span>Channel</span><input type="text" data-bind="snapChannel" value="${esc(f.snapChannel)}" placeholder="Leave empty for latest/stable" autocapitalize="off" spellcheck="false"></label>
        </div>
        <div class="row" style="justify-content:space-between">
          <label class="check"><input type="checkbox" data-bind="snapClassic" ${f.snapClassic ? "checked" : ""}><span>Classic confinement<small>Full system access; required by tools like certbot and microk8s.</small></span></label>
          <button class="btn primary" type="submit">Install</button>
        </div>
      </form>
      <p class="small-print" style="margin:14px 0 8px">Common picks, tap to choose</p>
      <div class="chips">${state.catalog.snap.map((p) => `<button type="button" class="chip" data-action="pick-snap" data-name="${esc(p.name)}" data-classic="${p.classic ? 1 : ""}" title="${esc(p.summary)}">${esc(p.name)}</button>`).join("")}</div>
      <form class="row" data-form="snap-search" style="margin-top:18px">
        <input type="search" style="flex:1;min-width:200px" data-bind="snapQ" value="${esc(f.snapQ)}" placeholder="Search the Snap Store" aria-label="Search snaps" autocapitalize="off" spellcheck="false">
        <button class="btn secondary" type="submit">Search</button>
      </form>
      <div id="search-results">${searchResultsHTML()}</div>`;
  } else {
    const d = f.dk;
    el.innerHTML = `
      <div class="section-head"><h2>Docker containers</h2><p>Start from a template or fill in your own image.</p></div>
      <div id="docker-notice"></div>
      <div class="templates">${state.catalog.docker.map((t, i) => `<button type="button" class="template" data-action="template" data-i="${i}"><b>${esc(t.title)}</b><span>${esc(t.summary)}</span></button>`).join("")}</div>
      <form data-form="docker-run" style="display:grid;gap:12px;margin-top:18px">
        <div class="grid-2">
          <label class="field"><span>Image</span><input type="text" data-bind="dk.image" value="${esc(d.image)}" placeholder="e.g. nginx:stable" required autocapitalize="off" spellcheck="false"></label>
          <label class="field"><span>Container name</span><input type="text" data-bind="dk.name" value="${esc(d.name)}" placeholder="e.g. web" required autocapitalize="off" spellcheck="false"></label>
        </div>
        <div class="grid-2">
          <label class="field"><span>Ports</span><textarea data-bind="dk.ports" placeholder="8080:80&#10;127.0.0.1:5432:5432" spellcheck="false">${esc(d.ports)}</textarea>One per line, server port first.</label>
          <label class="field"><span>Volumes</span><textarea data-bind="dk.volumes" placeholder="app_data:/data&#10;/srv/site:/usr/share/nginx/html:ro" spellcheck="false">${esc(d.volumes)}</textarea>Named volume or server folder, then the path inside.</label>
        </div>
        <div class="grid-2">
          <label class="field"><span>Environment variables</span><textarea data-bind="dk.env" placeholder="TZ=Europe/London" spellcheck="false">${esc(d.env)}</textarea>One KEY=value per line.</label>
          <label class="field"><span>Restart</span>
            <select data-bind="dk.restart">
              ${[["unless-stopped", "Unless I stop it"], ["always", "Always"], ["on-failure", "Only if it crashes"], ["no", "Never"]].map(([v, l]) => `<option value="${v}" ${d.restart === v ? "selected" : ""}>${l}</option>`).join("")}
            </select>
            Ports published by Docker skip ufw firewall rules, so bind private services to 127.0.0.1.
          </label>
        </div>
        <div class="row" style="justify-content:flex-end"><button class="btn primary" type="submit">Run container</button></div>
      </form>`;
    renderDockerNotice();
  }
}

function renderDockerNotice() {
  const el = $("#docker-notice");
  if (!el) return;
  const missing = targetIds().map(serverById).filter((s) => s.status && s.status.online && !s.status.docker);
  el.innerHTML = missing.length ? `
    <div class="row" style="justify-content:space-between;margin-bottom:14px;padding:12px 14px;border:1px solid #f2a93b55;border-radius:8px">
      <span>Docker isn't installed on ${esc(listNames(missing.map((s) => s.name)))}.</span>
      <button type="button" class="btn secondary small" data-action="docker-install" data-sids="${missing.map((s) => s.id).join(",")}">Install Docker</button>
    </div>` : "";
}

function searchResultsHTML() {
  const res = state.kind === "apt" ? state.aptResults : state.snapResults;
  if (state.searching) return `<p class="muted" style="margin-top:12px">Searching…</p>`;
  if (!res) return "";
  if (res.error) return `<p class="muted" style="margin-top:12px">${esc(res.error)}</p>`;
  if (!res.items.length) return `<p class="muted" style="margin-top:12px">Nothing found for “${esc(res.q)}”.</p>`;
  const rows = res.items.map((r) => state.kind === "apt"
    ? `<li><div class="grow"><div class="name">${esc(r.name)}</div><div class="meta">${esc(r.summary)}</div></div>
        <div class="actions"><button type="button" class="btn ghost small" data-action="add-pkg" data-name="${esc(r.name)}">Add</button></div></li>`
    : `<li><div class="grow"><div class="name">${esc(r.name)} <span class="tag">${esc(r.version)}</span>${r.classic ? '<span class="tag">classic</span>' : ""}</div><div class="meta">${esc(r.summary)} (by ${esc(r.publisher)})</div></div>
        <div class="actions"><button type="button" class="btn ghost small" data-action="pick-snap" data-name="${esc(r.name)}" data-classic="${r.classic ? 1 : ""}">Choose</button></div></li>`).join("");
  return `<p class="small-print" style="margin-top:14px">Results from ${esc(res.on)}</p><ul class="list">${rows}</ul>`;
}

/* installed list */

function installedKey() { return `${state.kind}:${state.instSid}`; }

function renderInstalled() {
  const el = $("#installed-panel");
  if (!el) return;
  const what = { apt: "Installed apt packages", snap: "Installed snaps", docker: "Containers" }[state.kind];
  el.innerHTML = `
    <div class="section-head">
      <h2>${what}</h2>
      <div class="row">
        <select data-action-change="inst-server" aria-label="Server" style="width:auto;min-height:34px;padding:5px 10px">
          ${state.servers.map((s) => `<option value="${s.id}" ${s.id === state.instSid ? "selected" : ""}>${esc(s.name)}</option>`).join("")}
        </select>
        <button type="button" class="btn ghost small" data-action="inst-refresh">Refresh</button>
      </div>
    </div>
    ${state.kind === "apt" ? `<input type="search" data-bind="instFilter" data-rerender="inst-list" value="${esc(state.f.instFilter)}" placeholder="Filter" aria-label="Filter packages" style="margin-bottom:8px">` : ""}
    <div id="inst-list"></div>`;
  renderInstalledList();
}

async function loadInstalled(force = false) {
  const key = installedKey(), sid = state.instSid, kind = state.kind;
  if (!force && state.installed[key] && !state.installed[key].error) return;
  state.installed[key] = { loading: true };
  renderInstalledList();
  const path = { apt: "apt", snap: "snaps", docker: "containers" }[kind];
  try {
    state.installed[key] = { data: await api(`/servers/${sid}/${path}`) };
  } catch (e) {
    state.installed[key] = { error: e.message };
  }
  if (installedKey() === key) renderInstalledList();
}

function renderInstalledList() {
  const el = $("#inst-list");
  if (!el) return;
  const s = serverById(state.instSid);
  const entry = state.installed[installedKey()];
  if (!entry) { loadInstalled(); return; }
  if (entry.loading) { el.innerHTML = `<p class="muted">Loading from ${esc(s.name)}…</p>`; return; }
  if (entry.error) { el.innerHTML = `<p class="muted">${esc(entry.error)}</p>`; return; }
  const d = entry.data;
  const sid = s.id;
  if (state.kind === "apt") {
    const q = state.f.instFilter.trim().toLowerCase();
    const pk = d.packages.filter((p) => !q || p.name.includes(q));
    el.innerHTML = `<p class="small-print">${plural(d.packages.length, "package", "packages")} installed by hand or by the installer${q ? `, ${pk.length} matching` : ""}.</p>
      <ul class="list">${pk.slice(0, 300).map((p) => `<li><div class="grow"><div class="name">${esc(p.name)}</div><div class="meta">${esc(p.version)}</div></div>
      <div class="actions"><button type="button" class="btn danger small" data-action="apt-remove" data-sid="${sid}" data-name="${esc(p.name)}">Remove</button></div></li>`).join("")}</ul>
      ${pk.length > 300 ? `<p class="small-print">Showing the first 300. Use the filter to find others.</p>` : ""}`;
  } else if (state.kind === "snap") {
    if (!d.available) { el.innerHTML = `<p class="muted">snapd isn't installed on ${esc(s.name)}.</p>`; return; }
    if (!d.snaps.length) { el.innerHTML = `<p class="muted">No snaps on ${esc(s.name)} yet.</p>`; return; }
    el.innerHTML = `<ul class="list">${d.snaps.map((p) => `<li class="wrap"><div class="grow"><div class="name">${esc(p.name)} <span class="tag">${esc(p.version)}</span></div>
      <div class="meta">Tracking ${esc(p.tracking)}, by ${esc(p.publisher)}${p.notes && p.notes !== "-" ? `, ${esc(p.notes)}` : ""}</div></div>
      <div class="actions"><button type="button" class="btn ghost small" data-action="snap-refresh" data-sid="${sid}" data-name="${esc(p.name)}">Update</button>
      <button type="button" class="btn danger small" data-action="snap-remove" data-sid="${sid}" data-name="${esc(p.name)}">Remove</button></div></li>`).join("")}</ul>`;
  } else {
    if (!d.available) {
      el.innerHTML = `<div class="row" style="justify-content:space-between"><span class="muted">Docker isn't installed on ${esc(s.name)}.</span>
        <button type="button" class="btn secondary small" data-action="docker-install" data-sids="${sid}">Install Docker</button></div>`;
      return;
    }
    if (!d.containers.length) { el.innerHTML = `<p class="muted">No containers on ${esc(s.name)} yet. Pick a template above to start one.</p>`; return; }
    el.innerHTML = `<ul class="list">${d.containers.map((c) => {
      const running = c.state === "running";
      const n = esc(c.name);
      return `<li class="wrap"><span class="led ${running ? "ok" : c.state === "exited" ? "" : "warn"}"></span>
        <div class="grow"><div class="name">${n} <span class="tag">${esc(c.image)}</span></div>
        <div class="meta">${esc(c.status)}${c.ports ? `, ${esc(c.ports)}` : ""}</div></div>
        <div class="actions">
          ${running ? `<button type="button" class="btn ghost small" data-action="ctr" data-op="stop" data-sid="${sid}" data-name="${n}">Stop</button>
                       <button type="button" class="btn ghost small" data-action="ctr" data-op="restart" data-sid="${sid}" data-name="${n}">Restart</button>`
                    : `<button type="button" class="btn ghost small" data-action="ctr" data-op="start" data-sid="${sid}" data-name="${n}">Start</button>`}
          <button type="button" class="btn ghost small" data-action="ctr-logs" data-sid="${sid}" data-name="${n}">Logs</button>
          ${c.updatable ? `<button type="button" class="btn secondary small" data-action="ctr-update" data-sid="${sid}" data-name="${n}" title="Pull the newest image and re-create">Update</button>` : ""}
          <button type="button" class="btn danger small" data-action="ctr" data-op="remove" data-sid="${sid}" data-name="${n}">Remove</button>
        </div></li>`;
    }).join("")}</ul>
    <p class="small-print">“Update” appears on containers started from this dashboard: it pulls the newest image and re-creates the container with the same settings. Named volumes keep their data.</p>`;
  }
}

/* ------------------------------------------------------------------ render: activity */

function renderActivity() {
  if (!state.jobs.length) {
    view.innerHTML = `<div class="empty"><h2>Nothing has run yet</h2><p>Updates, installs and reboots you start will be listed here with their full logs.</p></div>`;
    return;
  }
  const label = { queued: "Waiting", running: "Running", success: "Done", failed: "Failed" };
  view.innerHTML = `
    <section class="summary"><div class="summary-text"><h1>Activity</h1><p>Everything the dashboard has run on your servers. Tap a row to see its log.</p></div></section>
    <div class="panel"><ul class="list">${state.jobs.map((j) => `
      <li class="job-row" data-action="open-log" data-jid="${esc(j.id)}" tabindex="0" role="button">
        <span class="led ${{ running: "busy", success: "ok", failed: "bad" }[j.status] || ""}"></span>
        <div class="grow"><div class="name">${esc(j.title)}</div><div class="meta">${esc(j.server_name)}, ${label[j.status] || j.status}${j.finished_at && j.started_at ? ` in ${duration(j.finished_at - j.started_at)}` : ""}</div></div>
        <span class="when">${ago(j.created_at)}</span>
      </li>`).join("")}</ul></div>`;
}

/* ------------------------------------------------------------------ render: setup */

function renderSetup() {
  const key = state.me?.default_key || "~/.ssh/serverdash_ed25519";
  const list = state.servers.length ? `<ul class="list">${state.servers.map((s) => `
      <li class="wrap"><span class="led ${ledClass(s)}"></span>
        <div class="grow"><div class="name">${esc(s.name)}</div><div class="meta">${esc(s.user)}@${esc(s.host)}:${s.port}${s.identity_file ? `, key ${esc(s.identity_file)}` : ""}${s.status && !s.status.online ? ` (${esc(s.status.error)})` : ""}</div></div>
        <div class="actions">
          <button type="button" class="btn ghost small" data-action="test-server" data-sid="${s.id}">Test</button>
          <button type="button" class="btn ghost small" data-action="edit-server" data-sid="${s.id}">Edit</button>
          <button type="button" class="btn danger small" data-action="delete-server" data-sid="${s.id}">Remove</button>
        </div></li>`).join("")}</ul>`
    : `<p class="muted">No servers yet.</p>`;
  view.innerHTML = `
    <section class="summary">
      <div class="summary-text"><h1>Your servers</h1><p>The dashboard signs in to each server over SSH with its own key and runs updates with sudo.</p></div>
      <div class="toolbar"><button class="btn primary" data-action="add-server">Add a server</button></div>
    </section>
    <div class="panel">${list}</div>
    <div class="panel">
      <div class="section-head"><h2>Preparing a new server</h2></div>
      <ol class="steps">
        <li>On the machine running this dashboard, from the dashboard folder, run:
          <pre class="code">scripts/prepare-server.sh you@192.168.1.10</pre>
          <span class="muted">Use the login you normally SSH in with. It creates a <code>serverdash</code> user on the server, lets it run only apt-get, snap, docker, reboot and service restarts through sudo, and installs the dashboard's key (<code>${esc(key)}</code>). To use “Run as root” on the Commands page, run it with <code>--full-sudo</code> before the address.</span></li>
        <li>Choose <b>Add a server</b> above, enter the same address and keep the user as <code>serverdash</code>.</li>
        <li>Press <b>Test</b>. You should see the Ubuntu version and “sudo OK”.</li>
      </ol>
    </div>
    <div class="panel" id="alerts-panel"></div>
    <div class="phone-only"><button type="button" class="btn ghost" data-action="logout">Sign out</button></div>`;
  renderAlertsPanel();
}

function serverFormHTML(s = {}) {
  const me = state.me || {};
  return `
    <label class="field"><span>Name</span><input type="text" name="name" value="${esc(s.name || "")}" placeholder="e.g. web-01" required maxlength="40"></label>
    <div class="grid-2">
      <label class="field"><span>Address</span><input type="text" name="host" value="${esc(s.host || "")}" placeholder="192.168.1.10 or web.example.com" required autocapitalize="off" spellcheck="false"></label>
      <label class="field"><span>SSH port</span><input type="number" name="port" value="${esc(s.port || 22)}" min="1" max="65535" required></label>
    </div>
    <label class="field"><span>SSH user</span><input type="text" name="user" value="${esc(s.user || me.default_user || "serverdash")}" required autocapitalize="off" spellcheck="false"></label>
    <label class="field"><span>Private key file</span><input type="text" name="identity_file" value="${esc(s.identity_file || "")}" placeholder="${esc(me.default_key || "Leave empty to use your normal SSH keys")}" autocapitalize="off" spellcheck="false">
      Path on the dashboard machine. Leave empty to use the default key.</label>
    <label class="field"><span>Webmin address</span><input type="text" name="webmin_url" value="${esc(s.id ? s.webmin_url || "" : "")}" placeholder="https://192.168.1.10:10000" data-auto-webmin="${s.id ? "" : "1"}" autocapitalize="off" spellcheck="false">
      Adds a Webmin button to this server. Leave empty to hide it.</label>`;
}

/* ------------------------------------------------------------------ router */

const renderers = { overview: renderOverview, updates: renderUpdates, apps: renderApps, activity: renderActivity, setup: renderSetup };

function render() {
  if (!state.me) return;
  const fn = renderers[state.view] || renderOverview;
  // keep focus and scroll stable when re-rendering in the background
  const y = window.scrollY;
  fn();
  window.scrollTo(0, y);
}

function route() {
  const v = (location.hash || "#overview").slice(1);
  state.view = renderers[v] ? v : "overview";
  $$("[data-tab]").forEach((a) => { if (a.dataset.tab === state.view) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current"); });
  renderers[state.view]();
  window.scrollTo(0, 0);
}
window.addEventListener("hashchange", () => { if (state.me) route(); });

/* ------------------------------------------------------------------ actions */

const sidsFrom = (el) => (el.dataset.sids ? el.dataset.sids.split(",") : [el.dataset.sid]);

async function upgradeFlow(sids) {
  const servers = sids.map(serverById).filter(Boolean);
  const total = servers.reduce((a, s) => a + (s.status?.updates || 0), 0);
  const o = state.updOpts;
  const extras = [o.security_only ? "security fixes only" : o.full ? "full upgrade" : "", o.snaps ? "snaps too" : "", o.autoremove ? "remove unused packages" : ""].filter(Boolean);
  const sec = servers.reduce((a, s) => a + (s.status?.security_updates || 0), 0);
  const count = o.security_only ? sec : total;
  const ok = await confirmBox(
    `Install ${o.security_only ? "security " : ""}updates on ${servers.length === 1 ? servers[0].name : plural(servers.length, "server", "servers")}?`,
    `${count ? `${plural(count, "package", "packages")} will be upgraded` : "Package lists will be refreshed and any updates installed"} on ${esc(listNames(servers.map((s) => s.name)))}${extras.length ? ` (${esc(extras.join(", "))})` : ""}. Services may restart briefly. Nothing reboots unless you ask.`,
    "Install updates");
  if (ok) await runJobs("upgrade", sids, { ...o });
}

const actions = {
  "refresh-all": async (el) => {
    el.disabled = true;
    el.innerHTML = `<span class="spin"></span>Refreshing`;
    await loadStatus(true);
  },
  "refresh-one": (el) => loadStatus(true, el.dataset.sid),
  "check": (el) => runJobs("check_updates", [el.dataset.sid]),
  "check-all": () => runJobs("check_updates", onlineServers().map((s) => s.id)),
  "upgrade": (el) => upgradeFlow([el.dataset.sid]),
  "upgrade-all": () => upgradeFlow(onlineServers().filter((s) => s.status.updates > 0 && !s.busy).map((s) => s.id)),
  "check-selected": () => runJobs("check_updates", [...updSelection()].filter(serverById)),
  "upgrade-selected": () => upgradeFlow([...updSelection()].filter(serverById)),
  "reboot": async (el) => {
    const s = serverById(el.dataset.sid);
    if (await confirmBox(`Reboot ${s.name}?`, `${esc(s.name)} will restart now and be offline for a minute or two. Anything running on it will stop until it's back.`, "Reboot now", true)) {
      await runJobs("reboot", [s.id]);
      setTimeout(() => loadStatus(true, s.id).catch(() => {}), 90000);
    }
  },
  "open-log": (el) => openLog(el.dataset.jid),
  "close-log": () => $("#log-sheet").close(),

  "kind": (el) => {
    state.kind = el.dataset.kind;
    $$(".segmented button").forEach((b) => b.setAttribute("aria-selected", b.dataset.kind === state.kind));
    renderInstallPanel();
    renderInstalled();
  },
  "target": (el) => {
    const id = el.dataset.sid;
    if (state.targets.has(id)) state.targets.delete(id); else state.targets.add(id);
    renderTargets();
  },
  "add-pkg": (el) => {
    const cur = state.f.apt.split(/\s+/).filter(Boolean);
    for (const n of el.dataset.name.split(" ")) if (!cur.includes(n)) cur.push(n);
    state.f.apt = cur.join(" ");
    const input = $('[data-bind="apt"]');
    if (input) { input.value = state.f.apt; input.focus(); }
  },
  "pick-snap": (el) => {
    state.f.snapName = el.dataset.name;
    state.f.snapClassic = !!el.dataset.classic;
    renderInstallPanel();
    $('[data-bind="snapName"]').focus();
  },
  "template": (el) => {
    const t = state.catalog.docker[+el.dataset.i];
    state.f.dk = { image: t.image, name: t.name, ports: t.ports.join("\n"), volumes: t.volumes.join("\n"), env: t.env.join("\n"), restart: t.restart };
    renderInstallPanel();
    $('[data-form="docker-run"]').scrollIntoView({ behavior: "smooth", block: "start" });
    toast(`${t.title} filled in. Check the settings, then run it.`);
  },
  "docker-install": async (el) => {
    const sids = sidsFrom(el);
    const names = listNames(sids.map((id) => serverById(id).name));
    if (await confirmBox("Install Docker?", `Installs Docker from Ubuntu's repositories (the <code>docker.io</code> package) on ${esc(names)}.`, "Install Docker")) {
      await runJobs("docker_install", sids);
    }
  },
  "inst-refresh": () => loadInstalled(true),
  "apt-remove": async (el) => {
    const s = serverById(el.dataset.sid), n = el.dataset.name;
    const ok = await openModal({
      title: `Remove ${n} from ${s.name}?`,
      body: `<p>apt will remove <b>${esc(n)}</b> and anything that depends on it. Check the log afterwards to see exactly what went.</p>
             <label class="check"><input type="checkbox" name="purge"><span>Also delete its configuration files (purge)</span></label>`,
      okLabel: "Remove", danger: true,
      onSubmit: async (form) => { await runJobs("apt_remove", [s.id], { packages: [n], purge: form.purge.checked }); },
    });
    return ok;
  },
  "snap-remove": async (el) => {
    const s = serverById(el.dataset.sid), n = el.dataset.name;
    if (await confirmBox(`Remove ${n} from ${s.name}?`, `The snap and its data will be removed (snapd keeps an automatic snapshot for 31 days).`, "Remove", true)) {
      await runJobs("snap_remove", [s.id], { name: n });
    }
  },
  "snap-refresh": (el) => runJobs("snap_refresh", [el.dataset.sid], { name: el.dataset.name }),
  "ctr": async (el) => {
    const s = serverById(el.dataset.sid), n = el.dataset.name, op = el.dataset.op;
    if (op === "remove" && !(await confirmBox(`Remove container ${n}?`, `The container is deleted from ${esc(s.name)}. Data in named volumes stays and is reused if you run it again.`, "Remove", true))) return;
    await runJobs("docker_action", [s.id], { name: n, op });
  },
  "ctr-update": async (el) => {
    const s = serverById(el.dataset.sid), n = el.dataset.name;
    if (await confirmBox(`Update ${n}?`, `Pulls the newest image and re-creates <b>${esc(n)}</b> on ${esc(s.name)} with the same ports, volumes and settings. It will be down for a few seconds.`, "Update container")) {
      await runJobs("docker_update", [s.id], { name: n });
    }
  },
  "ctr-logs": async (el) => {
    const s = serverById(el.dataset.sid), n = el.dataset.name;
    try {
      const data = await api(`/servers/${s.id}/containers/logs?name=${encodeURIComponent(n)}`);
      openModal({ title: `${n} on ${s.name}: last 300 lines`, body: `<pre>${esc(data.logs || "(no output)")}</pre>`, okLabel: null, cancelLabel: "Close", wide: true });
      const pre = $("#modal-body pre");
      pre.scrollTop = pre.scrollHeight;
    } catch (e) { fail(e); }
  },

  "add-server": () => openModal({
    title: "Add a server", body: serverFormHTML(), okLabel: "Add server",
    onSubmit: async (form) => {
      const data = await api("/servers", { method: "POST", body: Object.fromEntries(new FormData(form)) });
      state.servers.push({ ...data.server, status: null, busy: false });
      state.targets?.add(data.server.id);
      state.updSel?.add(data.server.id);
      render();
      testServer(data.server.id);
    },
  }),
  "edit-server": (el) => {
    const s = serverById(el.dataset.sid);
    return openModal({
      title: `Edit ${s.name}`, body: serverFormHTML(s), okLabel: "Save",
      onSubmit: async (form) => {
        const data = await api(`/servers/${s.id}`, { method: "PUT", body: Object.fromEntries(new FormData(form)) });
        Object.assign(s, data.server, { status: null });
        render();
        testServer(s.id);
      },
    });
  },
  "delete-server": async (el) => {
    const s = serverById(el.dataset.sid);
    if (await confirmBox(`Remove ${s.name} from the dashboard?`, "Nothing changes on the server itself. You can add it again any time.", "Remove", true)) {
      try {
        await api(`/servers/${s.id}`, { method: "DELETE" });
        state.servers = state.servers.filter((x) => x.id !== s.id);
        render();
      } catch (e) { fail(e); }
    }
  },
  "test-server": (el) => testServer(el.dataset.sid),
};

async function testServer(sid) {
  const s = serverById(sid);
  toast(`Connecting to ${s.name}…`, { timeout: 2500 });
  try {
    await loadStatus(true, sid);
    const st = serverById(sid).status;
    if (st.online) toast(`${s.name}: connected. ${st.os}. ${st.sudo ? "sudo OK." : "sudo isn't set up yet: run scripts/prepare-server.sh."}`, { error: !st.sudo, timeout: 7000 });
    else toast(`${s.name}: ${st.error}`, { error: true });
    if (state.view === "setup") render();
  } catch (e) { fail(e); }
}

const forms = {
  "apt-install": async () => {
    const pkgs = state.f.apt.split(/[\s,]+/).filter(Boolean);
    if (!pkgs.length) { toast("Type at least one package name", { error: true }); return; }
    if (!targetIds().length) { toast("Choose at least one server under “Install on”", { error: true }); return; }
    if (await confirmBox(`Install ${pkgs.join(" ")}?`, `apt will install <b>${esc(pkgs.join(" "))}</b> on ${esc(targetNames())}.`, "Install")) {
      await runJobs("apt_install", targetIds(), { packages: pkgs });
    }
  },
  "snap-install": async () => {
    const f = state.f;
    if (!targetIds().length) { toast("Choose at least one server under “Install on”", { error: true }); return; }
    await runJobs("snap_install", targetIds(), { name: f.snapName.trim(), classic: f.snapClassic, channel: f.snapChannel.trim() });
  },
  "docker-run": async () => {
    if (!targetIds().length) { toast("Choose at least one server under “Install on”", { error: true }); return; }
    const d = state.f.dk;
    const spec = { ...d, ports: d.ports.split("\n"), volumes: d.volumes.split("\n"), env: d.env.split("\n") };
    await runJobs("docker_run", targetIds(), { spec });
  },
  "apt-search": () => doSearch("apt", state.f.aptQ),
  "snap-search": () => doSearch("snap", state.f.snapQ),
};

async function doSearch(kind, q) {
  q = q.trim();
  const on = targetIds().map(serverById).find((s) => s.status?.online) || onlineServers()[0];
  if (!on) { toast("No server is online to search on", { error: true }); return; }
  if (q.length < 2) { toast("Type at least 2 characters", { error: true }); return; }
  state.searching = true;
  $("#search-results").innerHTML = searchResultsHTML();
  let res;
  try {
    const data = await api(`/search/${kind}?server=${on.id}&q=${encodeURIComponent(q)}`);
    res = { q, on: on.name, items: data.results };
    if (data.available === false) res = { error: `snapd isn't installed on ${on.name}.` };
  } catch (e) {
    res = { error: e.message };
  }
  state.searching = false;
  if (kind === "apt") state.aptResults = res; else state.snapResults = res;
  const box = $("#search-results");
  if (box && state.kind === kind) box.innerHTML = searchResultsHTML();
}

/* event delegation */

document.addEventListener("click", async (ev) => {
  const el = ev.target.closest("[data-action]");
  if (!el || el.disabled) return;
  const fn = actions[el.dataset.action];
  if (!fn) return;
  ev.preventDefault();
  try { await fn(el, ev); } catch (e) { fail(e); }
});

document.addEventListener("keydown", (ev) => {
  if ((ev.key === "Enter" || ev.key === " ") && ev.target.matches("li[data-action]")) {
    ev.preventDefault();
    ev.target.click();
  }
});

document.addEventListener("submit", async (ev) => {
  const name = ev.target.dataset.form;
  if (!name) return;
  ev.preventDefault();
  const btn = $("button[type=submit]", ev.target);
  if (btn) btn.disabled = true;
  try { await forms[name](); } catch (e) { fail(e); } finally { if (btn) btn.disabled = false; }
});

function setBound(path, value) {
  const parts = path.split(".");
  let obj = state.f;
  while (parts.length > 1) obj = obj[parts.shift()];
  obj[parts[0]] = value;
}

document.addEventListener("input", (ev) => {
  const el = ev.target;
  if (el.dataset.bind) {
    setBound(el.dataset.bind, el.type === "checkbox" ? el.checked : el.value);
    if (el.dataset.rerender === "inst-list") renderInstalledList();
  }
});

document.addEventListener("change", (ev) => {
  const el = ev.target;
  if (el.dataset.bind && el.type === "checkbox") setBound(el.dataset.bind, el.checked);
  if (el.dataset.sel) {
    state.updSel = new Set($$("[data-sel]:checked").map((c) => c.dataset.sel));
    render();
  }
  if (el.dataset.opt) state.updOpts[el.dataset.opt] = el.checked;
  if (el.dataset.actionChange === "inst-server") {
    state.instSid = el.value;
    renderInstalledList();
  }
});

document.addEventListener("toggle", (ev) => {
  const d = ev.target;
  if (!(d instanceof HTMLDetailsElement) || !d.dataset.sid) return;
  const sid = d.dataset.sid;
  if (d.open) {
    if (state.updOpen.has(sid)) return;
    state.updOpen.add(sid);
    if (!state.updPkgs[sid] || state.updPkgs[sid].error) loadUpdPkgs(sid); else render();
  } else {
    state.updOpen.delete(sid);
  }
}, true);

$("#logout").addEventListener("click", async () => {
  try { await api("/logout", { method: "POST" }); } catch { /* ignore */ }
  showLogin();
});

/* ------------------------------------------------------------------ boot */

async function boot() {
  try {
    state.me = await api("/me");
  } catch {
    if (!state.me) showLogin();
    return;
  }
  $("#topbar").hidden = false;
  try {
    const [cat] = await Promise.all([api("/catalog"), loadServerList(), loadJobs()]);
    state.catalog = cat;
  } catch (e) { fail(e); }
  route();
  startPolling();
  loadStatus(false).catch(fail);
}
