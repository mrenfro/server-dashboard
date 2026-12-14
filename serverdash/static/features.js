"use strict";
/* Server Dashboard: Health, Commands, Automatic updates and Alerts.
   Loaded after app.js and uses its helpers (api, state, esc, openModal, runJobs, ...). */

Object.assign(state, {
  health: { sec: null, svc: null },   // {loading} | {error} | {data}
  watchList: null,                    // services to watch, kept apart so reloads never lose it
  cmd: { text: "", root: false, targets: null, editShortcuts: false, run: [] },
  snippets: null,
  sched: null,
  alerts: null,
});

const DAY_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const DAY_LONG = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const STATE_LED = { ok: "ok", warn: "warn", bad: "bad", info: "", unknown: "" };

/* ================================================================== Health */

function renderHealth() {
  if (!state.servers.length) { renderOverview(); return; }
  view.innerHTML = `
    <section class="summary">
      <div class="summary-text"><h1 id="health-title">Checking your servers…</h1>
        <p>A security checklist and the services you care about, side by side for every server. Tap any cell for details.</p></div>
      <div class="toolbar"><button class="btn ghost" data-action="health-refresh">Refresh</button></div>
    </section>
    <div class="panel">
      <div class="section-head"><h2>Security checklist</h2></div>
      <div class="matrix-wrap" id="sec-table"></div>
    </div>
    <div class="panel">
      <div class="section-head"><h2>Services</h2><p>Restart a service, or read its recent log.</p></div>
      <div class="matrix-wrap" id="svc-table"></div>
      <div class="watch-edit">
        <p class="small-print">Services to watch. The dashboard alerts you if one of these stops.</p>
        <div class="chips" id="watch-chips"></div>
        <form class="row" data-form="watch-add" style="margin-top:10px">
          <input type="text" name="svc" placeholder="Add a service, e.g. mariadb" aria-label="Service name" style="flex:1;min-width:180px" autocapitalize="off" spellcheck="false">
          <button class="btn secondary" type="submit">Watch</button>
        </form>
      </div>
    </div>`;
  if (!state.health.sec || state.health.sec.error) loadSecurity(); else renderSecurityTable();
  if (!state.health.svc || state.health.svc.error) loadServices(); else renderServicesTable();
}

async function loadSecurity() {
  state.health.sec = { loading: true };
  renderSecurityTable();
  try { state.health.sec = { data: await api("/security") }; } catch (e) { state.health.sec = { error: e.message }; }
  if (state.view === "health") renderSecurityTable();
}

async function loadServices() {
  state.health.svc = { loading: true };
  renderServicesTable();
  try {
    state.health.svc = { data: await api("/services") };
    state.watchList = state.health.svc.data.watch;
  } catch (e) { state.health.svc = { error: e.message }; }
  if (state.view === "health") renderServicesTable();
}

function healthTitle() {
  const el = $("#health-title");
  const sec = state.health.sec?.data;
  if (!el || !sec) return;
  let warn = 0, bad = 0;
  for (const s of sec.servers) for (const c of s.checks) { if (c.state === "warn") warn++; if (c.state === "bad") bad++; }
  const svc = state.health.svc?.data;
  let down = 0;
  if (svc) for (const s of svc.servers) if (s.online) for (const v of Object.values(s.services)) if (v.state === "failed") down++;
  const total = warn + bad + down;
  const offline = sec.servers.filter((s) => !s.online).length;
  el.textContent = total
    ? `${plural(total, "thing", "things")} to look at${bad + down ? `, ${bad + down} of them important` : ""}.`
    : offline ? "Everything that's online checks out." : "Everything checks out.";
}

function matrixHead(servers) {
  return `<thead><tr><th scope="col"><span class="sr">Check</span></th>${servers.map((s) =>
    `<th scope="col"><span class="tape small">${esc(s.name)}</span></th>`).join("")}</tr></thead>`;
}

function renderSecurityTable() {
  const el = $("#sec-table");
  if (!el) return;
  const h = state.health.sec;
  if (!h || h.loading) { el.innerHTML = `<p class="muted">Running checks on every server…</p>`; return; }
  if (h.error) { el.innerHTML = `<p class="muted">${esc(h.error)}</p>`; return; }
  const servers = h.data.servers;
  const first = servers.find((s) => s.checks.length);
  if (!first) { el.innerHTML = `<p class="muted">No server is responding right now.</p>`; return; }
  const rows = first.checks.map((c) => `<tr><th scope="row">${esc(c.label)}</th>${servers.map((s) => {
    if (!s.online) return `<td class="cell off" title="${esc(s.error)}">Offline</td>`;
    const x = s.checks.find((k) => k.id === c.id);
    if (!x) return `<td class="cell">–</td>`;
    const tappable = x.hint || x.fix;
    return `<td class="cell${tappable ? " tap" : ""}" ${tappable ? `data-action="sec-detail" data-sid="${s.id}" data-check="${esc(x.id)}" tabindex="0" role="button"` : ""} title="${esc(x.value)}">
      <span class="led ${STATE_LED[x.state] || ""}"></span><span>${esc(x.value)}</span></td>`;
  }).join("")}</tr>`).join("");
  el.innerHTML = `<table class="matrix">${matrixHead(servers)}<tbody>${rows}</tbody></table>`;
  healthTitle();
}

function renderServicesTable() {
  const el = $("#svc-table");
  if (!el) return;
  const h = state.health.svc;
  renderWatchChips();
  if (!h || h.loading) { el.innerHTML = `<p class="muted">Reading services…</p>`; return; }
  if (h.error) { el.innerHTML = `<p class="muted">${esc(h.error)}</p>`; return; }
  const { watch, servers } = h.data;
  const shown = watch.filter((n) => servers.some((s) => s.online && s.services[n] && s.services[n].state !== "missing"));
  const failedExtra = [...new Set(servers.flatMap((s) => (s.failed || []).map((u) => u.replace(/\.service$/, ""))))].filter((n) => !shown.includes(n));
  const names = [...shown, ...failedExtra];
  if (!names.length) { el.innerHTML = `<p class="muted">None of the watched services were found on your servers.</p>`; return; }
  const label = { active: "Running", inactive: "Stopped", failed: "Failed", activating: "Starting", deactivating: "Stopping", reloading: "Reloading" };
  const rows = names.map((n) => `<tr><th scope="row">${esc(n)}</th>${servers.map((s) => {
    if (!s.online) return `<td class="cell off">Offline</td>`;
    const v = s.services[n] || ((s.failed || []).some((u) => u.replace(/\.service$/, "") === n) ? { state: "failed" } : null);
    if (!v || v.state === "missing") return `<td class="cell muted">Not installed</td>`;
    const led = v.state === "active" ? "ok" : v.state === "failed" ? "bad" : "warn";
    return `<td class="cell tap" data-action="svc-detail" data-sid="${s.id}" data-name="${esc(n)}" tabindex="0" role="button">
      <span class="led ${led}"></span><span>${esc(label[v.state] || v.state)}</span></td>`;
  }).join("")}</tr>`).join("");
  el.innerHTML = `<table class="matrix">${matrixHead(servers)}<tbody>${rows}</tbody></table>`;
  healthTitle();
}

function renderWatchChips() {
  const el = $("#watch-chips");
  if (!el) return;
  const watch = state.watchList || [];
  el.innerHTML = watch.map((n) => `<span class="chip static">${esc(n)}<button type="button" class="chip-x" data-action="unwatch" data-name="${esc(n)}" aria-label="Stop watching ${esc(n)}">×</button></span>`).join("");
}

async function saveWatch(list) {
  const data = await api("/services/watch", { method: "PUT", body: { services: list } });
  state.watchList = data.watch;
  renderWatchChips();
  loadServices();
}

jobEndHooks.push((job) => {
  if (["service", "apt_install", "upgrade", "reboot"].includes(job.action)) {
    state.health.sec = null; state.health.svc = null;
    if (state.view === "health") { loadSecurity(); loadServices(); }
  }
});

/* ================================================================== Commands */

function cmdTargets() {
  if (!state.cmd.targets) state.cmd.targets = new Set((state.statusLoaded ? onlineServers() : state.servers).map((s) => s.id));
  return state.cmd.targets;
}

function renderCommands() {
  if (!state.servers.length) { renderOverview(); return; }
  const c = state.cmd;
  view.innerHTML = `
    <section class="summary">
      <div class="summary-text"><h1>Run a command</h1>
        <p>Runs on every server you pick at the same time, as the dashboard's user. Tick “Run as root” for commands that need sudo.</p></div>
    </section>
    <div class="panel">
      <div class="section-head"><h2>Run on</h2></div>
      <div class="chips" id="cmd-targets"></div>
      <form data-form="cmd-run" style="display:grid;gap:12px;margin-top:16px">
        <textarea data-bind-cmd="text" class="cmd-input" rows="3" placeholder="e.g. df -h" aria-label="Command" autocapitalize="off" autocorrect="off" spellcheck="false">${esc(c.text)}</textarea>
        <div class="row" style="justify-content:space-between">
          <label class="check"><input type="checkbox" data-bind-cmd="root" ${c.root ? "checked" : ""}><span>Run as root<small>Needs full sudo on the server (prepare-server.sh --full-sudo).</small></span></label>
          <div class="row">
            <button type="button" class="btn ghost" data-action="cmd-save">Save as shortcut</button>
            <button type="submit" class="btn primary">Run</button>
          </div>
        </div>
      </form>
      <div class="section-head" style="margin-top:18px"><p class="small-print">Shortcuts</p>
        <button type="button" class="btn ghost small" data-action="cmd-edit-shortcuts">${c.editShortcuts ? "Done" : "Edit"}</button></div>
      <div class="chips" id="cmd-shortcuts"></div>
    </div>
    <div id="cmd-results" class="cmd-results"></div>`;
  renderCmdTargets();
  renderShortcuts();
  renderCmdResults();
  if (!state.snippets) api("/snippets").then((d) => { state.snippets = d.snippets; renderShortcuts(); }).catch(fail);
}

function renderCmdTargets() {
  const el = $("#cmd-targets");
  if (!el) return;
  const t = cmdTargets();
  el.innerHTML = state.servers.map((s) => {
    const off = s.status && !s.status.online;
    return `<button type="button" class="chip" data-action="cmd-target" data-sid="${s.id}" aria-pressed="${t.has(s.id)}">
      <span class="led ${ledClass(s)}"></span>${esc(s.name)}${off ? " <small>offline</small>" : ""}</button>`;
  }).join("");
}

function renderShortcuts() {
  const el = $("#cmd-shortcuts");
  if (!el) return;
  if (!state.snippets) { el.innerHTML = `<span class="muted">Loading…</span>`; return; }
  if (!state.snippets.length) { el.innerHTML = `<span class="muted">No shortcuts yet. Type a command and choose “Save as shortcut”.</span>`; return; }
  el.innerHTML = state.snippets.map((s) => state.cmd.editShortcuts
    ? `<span class="chip static">${esc(s.name)}<button type="button" class="chip-x" data-action="cmd-del-shortcut" data-id="${esc(s.id)}" aria-label="Delete ${esc(s.name)}">×</button></span>`
    : `<button type="button" class="chip" data-action="cmd-use" data-id="${esc(s.id)}" title="${esc(s.command)}">${s.root ? "# " : ""}${esc(s.name)}</button>`).join("");
}

function renderCmdResults() {
  const el = $("#cmd-results");
  if (!el) return;
  const runs = state.cmd.run;
  if (!runs.length) { el.innerHTML = ""; return; }
  el.innerHTML = runs.map((r, i) => {
    const led = { running: "busy", queued: "busy", success: "ok", failed: "bad" }[r.status] || "";
    const meta = r.status === "success" || r.status === "failed"
      ? `${r.exit_code === 0 ? "Finished" : `Exit code ${r.exit_code}`}, ${duration(r.finished_at - r.started_at)}`
      : r.status === "queued" ? "Waiting for another job" : "Running…";
    return `<section class="cmd-result" aria-label="Output from ${esc(r.name)}">
      <header><span class="led ${led}"></span><span class="tape small">${esc(r.name)}</span><span class="muted">${esc(meta)}</span>
        <button type="button" class="btn ghost small" data-action="open-log" data-jid="${esc(r.id)}">Full log</button></header>
      <pre class="console" id="cmd-out-${i}">${esc(r.lines.join("\n")) || '<span class="muted">(no output)</span>'}</pre>
    </section>`;
  }).join("");
  runs.forEach((r, i) => { const pre = $(`#cmd-out-${i}`); if (pre) pre.scrollTop = pre.scrollHeight; });
}

let cmdPollTimer = null;
async function pollCmdResults() {
  clearTimeout(cmdPollTimer);
  const runs = state.cmd.run;
  const pending = runs.filter((r) => r.status !== "success" && r.status !== "failed");
  await Promise.all(pending.map(async (r) => {
    try {
      const d = await api(`/jobs/${encodeURIComponent(r.id)}?since=${r.seen}`);
      r.seen = d.total;
      // drop the dashboard's own framing lines; keep what the command printed
      for (const line of d.lines) {
        if (line.startsWith("$ ssh ") || line.startsWith("--- SUCCESS") || line.startsWith("--- FAILED") || line.startsWith("Waiting for another job")) continue;
        r.lines.push(line);
      }
      Object.assign(r, { status: d.status, exit_code: d.exit_code, started_at: d.started_at, finished_at: d.finished_at });
    } catch { /* try again next tick */ }
  }));
  if (state.view === "commands") renderCmdResults();
  if (runs.some((r) => r.status !== "success" && r.status !== "failed")) cmdPollTimer = setTimeout(pollCmdResults, 700);
}

async function runCommand() {
  const c = state.cmd;
  const text = c.text.trim();
  const sids = [...cmdTargets()].filter(serverById);
  if (!text) { toast("Type a command first", { error: true }); return; }
  if (!sids.length) { toast("Choose at least one server", { error: true }); return; }
  if (c.root && !(await confirmBox("Run as root?", `<code>${esc(text.length > 200 ? text.slice(0, 200) + "…" : text)}</code> will run as root on ${esc(listNames(sids.map((id) => serverById(id).name)))}.`, "Run as root", true))) return;
  const data = await api("/jobs", { method: "POST", body: { action: "command", servers: sids, params: { command: text, root: c.root } } });
  state.jobs = [...data.jobs, ...state.jobs];
  c.run = data.jobs.map((j) => ({ id: j.id, name: j.server_name, status: j.status, exit_code: null, lines: [], seen: 0 }));
  renderCmdResults();
  $("#cmd-results").scrollIntoView({ behavior: "smooth", block: "start" });
  pollCmdResults();
}

document.addEventListener("input", (ev) => {
  const el = ev.target;
  if (el.dataset.bindCmd) state.cmd[el.dataset.bindCmd] = el.type === "checkbox" ? el.checked : el.value;
  // Server form: suggest the usual Webmin address from the host until the user types their own
  if (el.name === "host" && el.closest("#modal")) {
    const w = $('#modal input[name="webmin_url"]');
    if (w && w.dataset.autoWebmin === "1") w.value = el.value.trim() ? `https://${el.value.trim()}:10000` : "";
  }
  if (el.name === "webmin_url") el.dataset.autoWebmin = "";
});
document.addEventListener("change", (ev) => {
  const el = ev.target;
  if (el.dataset.bindCmd && el.type === "checkbox") state.cmd[el.dataset.bindCmd] = el.checked;
});
document.addEventListener("keydown", (ev) => {
  if ((ev.key === "Enter" || ev.key === " ") && ev.target.matches("td.tap")) { ev.preventDefault(); ev.target.click(); }
  // Ctrl/Cmd+Enter runs the command
  if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey) && ev.target.matches(".cmd-input")) {
    ev.preventDefault();
    ev.target.form.requestSubmit();
  }
});

/* ================================================================== Automatic updates (on the Updates page) */

async function loadSchedule() {
  try { state.sched = await api("/schedule"); } catch (e) { state.sched = { error: e.message }; }
  if (state.view === "updates") renderAutoPanel();
  if (state.sched?.current) setTimeout(() => { if (state.view === "updates" || state.sched?.current) loadSchedule(); }, 3000);
}

function scheduleSentence(sc) {
  const days = sc.days.length === 7 ? "every day" : sc.days.length === 5 && !sc.days.includes(5) && !sc.days.includes(6) ? "every weekday"
    : "every " + listNames(sc.days.map((d) => DAY_LONG[d]));
  const what = sc.mode === "security" ? "security updates only" : `all updates${sc.full ? " (full upgrade)" : ""}`;
  const reboot = sc.reboot === "if-needed" ? "rebooting when an update needs it" : "never rebooting";
  return `${days} at ${sc.time}, ${what}, ${reboot}`;
}

function renderAutoPanel() {
  const el = $("#auto-panel");
  if (!el) return;
  if (!state.sched) { el.innerHTML = `<div class="section-head"><h2>Automatic updates</h2></div><p class="muted">Loading…</p>`; loadSchedule(); return; }
  if (state.sched.error) { el.innerHTML = `<div class="section-head"><h2>Automatic updates</h2></div><p class="muted">${esc(state.sched.error)}</p>`; return; }
  const { schedule: sc, current, history, tz, next_run_text } = state.sched;
  const order = sc.servers.map(serverById).filter(Boolean).map((s) => s.name);
  let body;
  if (current) {
    body = `<p><b>Running now.</b> One server at a time; each must be healthy before the next one starts.</p>
      ${rolloutSteps(current)}
      <div class="row" style="margin-top:12px"><button type="button" class="btn ghost" data-action="sched-stop">Stop after this server</button></div>`;
  } else {
    body = sc.enabled
      ? `<p><b>On:</b> ${esc(scheduleSentence(sc))} (${esc(tz)}, this machine's clock).</p>
         <p class="muted">Order: ${esc(order.join(" → ") || "no servers chosen")}. ${next_run_text ? `Next run ${esc(next_run_text)}.` : ""}</p>`
      : `<p><b>Off.</b> Pick a day and time and the dashboard updates your servers one at a time. After each one it reboots if needed, checks its services are still running, and stops if anything looks wrong.</p>`;
    body += `<div class="row" style="margin-top:12px">
        <button type="button" class="btn secondary" data-action="sched-edit">${sc.enabled ? "Change schedule" : "Set up a schedule"}</button>
        <button type="button" class="btn ghost" data-action="sched-run" ${sc.servers.length ? "" : "disabled title=\"Set up a schedule first\""}>Run now</button>
      </div>`;
    const last = history && history[0];
    if (last) {
      const led = { success: "ok", failed: "bad", stopped: "warn" }[last.result] || "";
      body += `<div class="last-run"><p><span class="led ${led}"></span> <b>Last run ${esc(ago(last.started_at))}${last.trigger === "manual" ? " (started by you)" : ""}:</b> ${esc(last.summary)}</p>${rolloutSteps(last)}</div>`;
    }
  }
  el.innerHTML = `<div class="section-head"><h2>Automatic updates</h2></div>${body}`;
}

function rolloutSteps(r) {
  const led = { done: "ok", failed: "bad", running: "busy", skipped: "", waiting: "" };
  return `<ul class="list steps-list">${r.servers.map((s) => `
    <li><span class="led ${led[s.state] || ""}"></span><div class="grow"><div class="name">${esc(s.name)}</div>
      <div class="meta">${esc(s.message || { waiting: "Waiting its turn", skipped: "Skipped" }[s.state] || s.state)}</div></div>
      ${s.jobs && s.jobs.length ? `<div class="actions"><button type="button" class="btn ghost small" data-action="open-log" data-jid="${esc(s.jobs[s.jobs.length - 1])}">Log</button></div>` : ""}
    </li>`).join("")}</ul>`;
}

function schedFormHTML(sc, health, order) {
  const inc = new Set(sc.servers);
  return `
    <label class="check"><input type="checkbox" name="enabled" ${sc.enabled ? "checked" : ""}><span>Run automatically<small>Untick to pause. “Run now” still works.</small></span></label>
    <div class="field"><span>Days</span><div class="chips">${DAY_SHORT.map((d, i) =>
      `<label class="chip day"><input type="checkbox" name="day" value="${i}" ${sc.days.includes(i) ? "checked" : ""}>${d}</label>`).join("")}</div></div>
    <label class="field"><span>Time</span><input type="time" name="time" value="${esc(sc.time)}" required style="max-width:160px">
      Uses this machine's clock (${esc(state.sched.tz)}). Pick a quiet hour.</label>
    <div class="field"><span>What to install</span>
      <label class="check"><input type="radio" name="mode" value="security" ${sc.mode === "security" ? "checked" : ""}><span>Security updates only<small>The safest choice to run unattended.</small></span></label>
      <label class="check"><input type="radio" name="mode" value="all" ${sc.mode === "all" ? "checked" : ""}><span>All updates</span></label>
    </div>
    <div class="field"><span>Reboots</span>
      <label class="check"><input type="radio" name="reboot" value="if-needed" ${sc.reboot === "if-needed" ? "checked" : ""}><span>Reboot when an update needs it<small>Waits for the server to come back before moving on.</small></span></label>
      <label class="check"><input type="radio" name="reboot" value="never" ${sc.reboot === "never" ? "checked" : ""}><span>Never reboot<small>You'll get a “needs a reboot” alert instead.</small></span></label>
    </div>
    <div class="grid-2">
      <label class="check"><input type="checkbox" name="snaps" ${sc.snaps ? "checked" : ""}><span>Update snaps too</span></label>
      <label class="check"><input type="checkbox" name="autoremove" ${sc.autoremove ? "checked" : ""}><span>Remove unused packages</span></label>
    </div>
    <div class="field"><span>Servers, in order</span>
      <p class="small-print">Put your least important server first so problems show up there. A health check address is optional: if it doesn't answer after the update, the rollout stops.</p>
      <ol class="sched-order" id="sched-order">${order.map((id, i) => {
        const s = serverById(id);
        return `<li data-sid="${id}">
          <label class="check"><input type="checkbox" name="inc" value="${id}" ${inc.has(id) ? "checked" : ""}><span class="tape small">${esc(s.name)}</span></label>
          <input type="text" name="url-${id}" value="${esc(health[id]?.url || "")}" placeholder="Health check, e.g. https://${esc(s.host)}/" aria-label="Health check for ${esc(s.name)}" autocapitalize="off" spellcheck="false">
          <span class="order-btns"><button type="button" class="btn ghost small" data-action="sched-move" data-sid="${id}" data-dir="-1" ${i === 0 ? "disabled" : ""} aria-label="Move ${esc(s.name)} up">↑</button><button type="button" class="btn ghost small" data-action="sched-move" data-sid="${id}" data-dir="1" ${i === order.length - 1 ? "disabled" : ""} aria-label="Move ${esc(s.name)} down">↓</button></span>
        </li>`;
      }).join("")}</ol>
    </div>`;
}

let schedOrder = [];

async function editSchedule() {
  if (!state.sched || state.sched.error) await loadSchedule();
  const { schedule: sc, health } = state.sched;
  schedOrder = [...sc.servers.filter(serverById), ...state.servers.map((s) => s.id).filter((id) => !sc.servers.includes(id))];
  await openModal({
    title: "Automatic updates", body: schedFormHTML(sc, health, schedOrder), okLabel: "Save", wide: true,
    onSubmit: async (form) => {
      const fd = new FormData(form);
      const inc = new Set(fd.getAll("inc"));
      const payload = {
        enabled: form.enabled.checked,
        days: fd.getAll("day").map(Number),
        time: fd.get("time"),
        mode: fd.get("mode"),
        reboot: fd.get("reboot"),
        snaps: form.snaps.checked,
        autoremove: form.autoremove.checked,
        servers: schedOrder.filter((id) => inc.has(id)),
        health: Object.fromEntries(schedOrder.map((id) => [id, { url: (fd.get(`url-${id}`) || "").trim() }])),
      };
      state.sched = await api("/schedule", { method: "PUT", body: payload });
      renderAutoPanel();
      toast(payload.enabled ? `Automatic updates on. Next run ${state.sched.next_run_text || "soon"}.` : "Schedule saved. Automatic runs are paused.");
    },
  });
}

function moveSchedServer(sid, dir) {
  const i = schedOrder.indexOf(sid), j = i + dir;
  if (i < 0 || j < 0 || j >= schedOrder.length) return;
  // keep what the user typed before redrawing the list
  const form = $("#modal-form");
  const fd = new FormData(form);
  [schedOrder[i], schedOrder[j]] = [schedOrder[j], schedOrder[i]];
  const sc = { ...state.sched.schedule, servers: fd.getAll("inc") };
  const health = Object.fromEntries(schedOrder.map((id) => [id, { url: fd.get(`url-${id}`) || "" }]));
  const tmp = document.createElement("div");
  tmp.innerHTML = schedFormHTML(sc, health, schedOrder);
  $("#sched-order").replaceWith($("#sched-order", tmp));
  $(`#sched-order [data-sid="${sid}"][data-dir="${dir}"]`)?.focus();
}

/* ================================================================== Alerts (on the Setup page) */

const CHANNEL_TYPES = {
  ntfy: { label: "ntfy (phone push, easiest)", help: "Install the free ntfy app on your phone, subscribe to a topic name only you know, and enter the same topic here.",
    fields: [["topic", "Topic", "text", "e.g. my-servers-x7k2q"], ["server", "Server", "text", "https://ntfy.sh"], ["token", "Access token (optional)", "password", ""]] },
  telegram: { label: "Telegram", help: "Create a bot with @BotFather to get its token. Send your bot a message, then open https://api.telegram.org/bot<token>/getUpdates to find your chat ID.",
    fields: [["bot_token", "Bot token", "password", "123456:ABC…"], ["chat_id", "Chat ID", "text", "e.g. 123456789"]] },
  discord: { label: "Discord", help: "In your Discord server: Server Settings → Integrations → Webhooks → New Webhook → Copy Webhook URL.",
    fields: [["url", "Webhook URL", "text", "https://discord.com/api/webhooks/…"]] },
  slack: { label: "Slack", help: "Create an Incoming Webhook for your Slack workspace and paste its URL.",
    fields: [["url", "Webhook URL", "text", "https://hooks.slack.com/services/…"]] },
  email: { label: "Email", help: "Use your email provider's SMTP details. For Gmail: smtp.gmail.com, port 587, STARTTLS, and an app password.",
    fields: [["to_addr", "Send to", "text", "you@example.com"], ["from_addr", "From", "text", "dashboard@example.com"], ["host", "SMTP server", "text", "smtp.example.com"],
             ["port", "Port", "text", "587"], ["security", "Security", "select", ""], ["username", "Username", "text", ""], ["password", "Password", "password", ""]] },
  webhook: { label: "Webhook (anything else)", help: "Sends a JSON POST with title, message and level. Works with Home Assistant, n8n, Gotify proxies and similar.",
    fields: [["url", "URL", "text", "https://…"]] },
};

async function loadAlerts() {
  try { state.alerts = await api("/alerts"); } catch (e) { state.alerts = { error: e.message }; }
  if (state.view === "setup") renderAlertsPanel();
}

function renderAlertsPanel() {
  const el = $("#alerts-panel");
  if (!el) return;
  if (!state.alerts) { el.innerHTML = `<div class="section-head"><h2>Alerts</h2></div><p class="muted">Loading…</p>`; loadAlerts(); return; }
  if (state.alerts.error) { el.innerHTML = `<div class="section-head"><h2>Alerts</h2></div><p class="muted">${esc(state.alerts.error)}</p>`; return; }
  const { alerts: a, channel_status: cs, log, last_check } = state.alerts;
  const r = a.rules;
  const channels = a.channels.length ? `<ul class="list">${a.channels.map((c) => {
    const st = cs[c.id];
    const led = !c.enabled ? "" : st ? (st.ok ? "ok" : "bad") : "";
    const meta = !c.enabled ? "Paused" : st ? (st.ok ? `Last sent ${ago(st.at)}` : `Last attempt failed: ${st.error}`) : CHANNEL_TYPES[c.type].label.replace(/ \(.*\)/, "");
    return `<li class="wrap"><span class="led ${led}"></span><div class="grow"><div class="name">${esc(c.name)}</div><div class="meta">${esc(meta)}</div></div>
      <div class="actions"><button type="button" class="btn ghost small" data-action="alert-test" data-id="${esc(c.id)}">Send test</button>
      <button type="button" class="btn ghost small" data-action="alert-edit" data-id="${esc(c.id)}">Edit</button>
      <button type="button" class="btn danger small" data-action="alert-remove" data-id="${esc(c.id)}">Remove</button></div></li>`;
  }).join("")}</ul>` : `<p class="muted">No alert channels yet. Add one to get messages on your phone.</p>`;
  const recent = log.length ? `<ul class="list alert-log">${log.slice(0, 6).map((x) => `<li><span class="led ${{ ok: "ok", info: "", warn: "warn", bad: "bad" }[x.level] || ""}"></span>
      <div class="grow"><div class="name">${esc(x.title)}</div><div class="meta">${esc(ago(x.at))}, ${x.sent_to ? `sent to ${plural(x.sent_to, "channel", "channels")}` : "not sent (no channels)"}${Object.keys(x.errors || {}).length ? `, failed: ${esc(Object.keys(x.errors).join(", "))}` : ""}</div></div></li>`).join("")}</ul>`
    : `<p class="muted">Nothing sent yet.</p>`;
  el.innerHTML = `
    <div class="section-head"><h2>Alerts</h2><div class="row">
      <button type="button" class="btn ghost small" data-action="alert-check">Check servers now</button>
      <button type="button" class="btn secondary small" data-action="alert-add">Add a channel</button></div></div>
    <p class="muted" style="margin-bottom:10px">While the dashboard is running it checks every server every ${a.interval_min} minutes and messages you when something changes.${last_check ? ` Last check ${esc(ago(last_check))}.` : ""}</p>
    ${channels}
    <form data-form="alert-rules" class="rules">
      <p class="small-print" style="margin:16px 0 8px">Send an alert when</p>
      <div class="grid-2">
        <label class="check"><input type="checkbox" name="offline" ${r.offline ? "checked" : ""}><span>A server stops responding<small>After two missed checks in a row, and again when it's back.</small></span></label>
        <label class="check"><input type="checkbox" name="security_updates" ${r.security_updates ? "checked" : ""}><span>New security updates arrive</span></label>
        <label class="check"><input type="checkbox" name="service_down" ${r.service_down ? "checked" : ""}><span>A watched service stops<small>Watched services are listed on the Health page.</small></span></label>
        <label class="check"><input type="checkbox" name="reboot_required" ${r.reboot_required ? "checked" : ""}><span>A server needs a reboot</span></label>
        <label class="check"><input type="checkbox" name="job_failed" ${r.job_failed ? "checked" : ""}><span>An update or install fails</span></label>
        <label class="check"><input type="checkbox" name="rollout" ${r.rollout ? "checked" : ""}><span>Automatic updates finish or stop</span></label>
      </div>
      <div class="grid-2" style="margin-top:12px">
        <label class="field"><span>Disk warning at</span><select name="disk_percent">${[0, 80, 85, 90, 95].map((v) => `<option value="${v}" ${+r.disk_percent === v ? "selected" : ""}>${v ? v + "% full" : "Off"}</option>`).join("")}</select></label>
        <label class="field"><span>Check every</span><select name="interval_min">${[1, 2, 5, 10, 15, 30, 60].map((v) => `<option value="${v}" ${+a.interval_min === v ? "selected" : ""}>${plural(v, "minute", "minutes")}</option>`).join("")}</select></label>
      </div>
      <div class="row" style="justify-content:flex-end;margin-top:12px"><button type="submit" class="btn secondary">Save alert settings</button></div>
    </form>
    <p class="small-print" style="margin:16px 0 6px">Recent alerts</p>
    ${recent}`;
}

function channelFormHTML(ch) {
  const t = CHANNEL_TYPES[ch.type];
  const fields = t.fields.map(([name, label, type, ph]) => {
    const v = ch[name] ?? (name === "server" ? "https://ntfy.sh" : name === "port" ? "587" : "");
    if (type === "select") {
      return `<label class="field"><span>${label}</span><select name="${name}">${[["starttls", "STARTTLS (port 587)"], ["ssl", "SSL/TLS (port 465)"], ["none", "None"]].map(([k, l]) =>
        `<option value="${k}" ${(v || "starttls") === k ? "selected" : ""}>${l}</option>`).join("")}</select></label>`;
    }
    return `<label class="field"><span>${label}</span><input type="${type}" name="${name}" value="${esc(v)}" placeholder="${esc(ph)}" autocomplete="off" autocapitalize="off" spellcheck="false"></label>`;
  }).join("");
  return `
    <label class="field"><span>Type</span><select name="type" data-channel-type>${Object.entries(CHANNEL_TYPES).map(([k, v]) =>
      `<option value="${k}" ${k === ch.type ? "selected" : ""}>${v.label}</option>`).join("")}</select></label>
    <p class="small-print">${esc(t.help)}</p>
    <label class="field"><span>Name</span><input type="text" name="name" value="${esc(ch.name || "")}" placeholder="e.g. My phone" maxlength="40"></label>
    <div class="grid-2">${fields}</div>
    <label class="check"><input type="checkbox" name="enabled" ${ch.enabled !== false ? "checked" : ""}><span>Send alerts to this channel</span></label>
    <div class="row"><button type="button" class="btn ghost small" data-action="alert-test-form">Send a test now</button><span class="small-print" id="alert-test-result"></span></div>`;
}

function channelFromForm(form, base = {}) {
  const fd = Object.fromEntries(new FormData(form));
  const t = fd.type;
  const ch = { id: base.id || "", type: t, name: fd.name || CHANNEL_TYPES[t].label.replace(/ \(.*\)/, ""), enabled: form.enabled.checked };
  for (const [name] of CHANNEL_TYPES[t].fields) ch[name] = (fd[name] || "").trim();
  return ch;
}

let channelDraft = null;

async function editChannel(id) {
  const existing = id ? state.alerts.alerts.channels.find((c) => c.id === id) : null;
  channelDraft = existing ? { ...existing } : { type: "ntfy", topic: "servers-" + Math.random().toString(36).slice(2, 8), name: "My phone", enabled: true };
  await openModal({
    title: existing ? `Edit ${existing.name}` : "Add an alert channel", body: channelFormHTML(channelDraft), okLabel: "Save", wide: true,
    onSubmit: async (form) => {
      const ch = channelFromForm(form, channelDraft);
      const current = state.alerts.alerts.channels;
      const channels = existing ? current.map((c) => (c.id === existing.id ? ch : c)) : [...current, ch];
      const { alerts } = await api("/alerts", { method: "PUT", body: { ...state.alerts.alerts, channels } });
      state.alerts.alerts = alerts;
      renderAlertsPanel();
      toast(existing ? "Channel saved" : "Channel added. Use “Send test” to check it.");
    },
  });
  channelDraft = null;
}

document.addEventListener("change", (ev) => {
  if (ev.target.matches("[data-channel-type]") && channelDraft) {
    const form = $("#modal-form");
    const keep = channelFromForm(form, channelDraft);
    channelDraft = { id: channelDraft.id, type: ev.target.value, name: keep.name, enabled: keep.enabled };
    $("#modal-body").innerHTML = channelFormHTML(channelDraft);
  }
});

/* ================================================================== actions & forms */

Object.assign(actions, {
  "logout": async () => { try { await api("/logout", { method: "POST" }); } catch { /* ignore */ } showLogin(); },

  "health-refresh": () => { loadSecurity(); loadServices(); },
  "sec-detail": async (el) => {
    const s = state.health.sec.data.servers.find((x) => x.id === el.dataset.sid);
    const c = s.checks.find((x) => x.id === el.dataset.check);
    const ok = await openModal({
      title: `${c.label} on ${s.name}`,
      body: `<p><b>${esc(c.value)}</b></p>${c.hint ? `<p>${esc(c.hint)}</p>` : ""}`,
      okLabel: c.fix ? c.fix.label : null, cancelLabel: c.fix ? "Cancel" : "Close",
    });
    if (ok && c.fix) await runJobs(c.fix.action, [s.id], c.fix.params);
  },
  "svc-detail": async (el) => {
    const s = serverById(el.dataset.sid), n = el.dataset.name;
    const row = state.health.svc.data.servers.find((x) => x.id === s.id);
    const v = row.services[n] || { state: "failed" };
    const isSsh = ["ssh", "sshd", "ssh.service", "sshd.service"].includes(n);
    await openModal({
      title: `${n} on ${s.name}`,
      body: `<p>${esc(v.description || n)}: <b>${esc(v.state)}</b>${v.sub ? ` (${esc(v.sub)})` : ""}${v.enabled ? `, ${esc(v.enabled)} at boot` : ""}.</p>
        <div class="row">
          ${v.state === "active" ? `<button type="button" class="btn secondary" data-action="svc-op" data-op="restart" data-sid="${s.id}" data-name="${esc(n)}">Restart</button>
            ${isSsh ? "" : `<button type="button" class="btn danger" data-action="svc-op" data-op="stop" data-sid="${s.id}" data-name="${esc(n)}">Stop</button>`}`
          : `<button type="button" class="btn primary" data-action="svc-op" data-op="start" data-sid="${s.id}" data-name="${esc(n)}">Start</button>`}
          <button type="button" class="btn ghost" data-action="svc-logs" data-sid="${s.id}" data-name="${esc(n)}">Show log</button>
        </div>
        <pre id="svc-log" hidden></pre>`,
      okLabel: null, cancelLabel: "Close", wide: true,
    });
  },
  "svc-op": async (el) => {
    const s = serverById(el.dataset.sid), n = el.dataset.name, op = el.dataset.op;
    $("#modal").close();
    if (op === "stop" && !(await confirmBox(`Stop ${n} on ${s.name}?`, `${esc(n)} stays stopped until you start it or the server reboots.`, "Stop", true))) return;
    await runJobs("service", [s.id], { name: n, op });
  },
  "svc-logs": async (el) => {
    const pre = $("#svc-log");
    pre.hidden = false;
    pre.textContent = "Loading…";
    try {
      const d = await api(`/servers/${el.dataset.sid}/services/logs?name=${encodeURIComponent(el.dataset.name)}`);
      pre.textContent = d.logs.trim() || "(empty)";
      if (/not seeing messages from other users/i.test(d.logs)) pre.textContent += "\n\nThe dashboard user can't read the system log yet. Run scripts/prepare-server.sh for this server again.";
      pre.scrollTop = pre.scrollHeight;
    } catch (e) { pre.textContent = e.message; }
  },
  "unwatch": async (el) => {
    if (!state.watchList) return;
    const list = state.watchList.filter((n) => n !== el.dataset.name);
    await saveWatch(list);
  },

  "cmd-target": (el) => {
    const t = cmdTargets(), id = el.dataset.sid;
    if (t.has(id)) t.delete(id); else t.add(id);
    renderCmdTargets();
  },
  "cmd-use": (el) => {
    const snip = state.snippets.find((x) => x.id === el.dataset.id);
    state.cmd.text = snip.command;
    state.cmd.root = !!snip.root;
    $(".cmd-input").value = snip.command;
    $('[data-bind-cmd="root"]').checked = !!snip.root;
    $(".cmd-input").focus();
  },
  "cmd-edit-shortcuts": () => { state.cmd.editShortcuts = !state.cmd.editShortcuts; renderCommands(); },
  "cmd-del-shortcut": async (el) => {
    const d = await api(`/snippets/${encodeURIComponent(el.dataset.id)}`, { method: "DELETE" });
    state.snippets = d.snippets;
    renderShortcuts();
  },
  "cmd-save": async () => {
    const text = state.cmd.text.trim();
    if (!text) { toast("Type a command first", { error: true }); return; }
    await openModal({
      title: "Save as shortcut",
      body: `<label class="field"><span>Name</span><input type="text" name="name" required maxlength="40" placeholder="e.g. Nginx config test"></label><pre>${esc(text)}</pre>`,
      okLabel: "Save",
      onSubmit: async (form) => {
        const d = await api("/snippets", { method: "POST", body: { name: form.elements.namedItem("name").value, command: text, root: state.cmd.root } });
        state.snippets = d.snippets;
        renderShortcuts();
      },
    });
  },

  "sched-edit": () => editSchedule(),
  "sched-move": (el) => moveSchedServer(el.dataset.sid, +el.dataset.dir),
  "sched-run": async () => {
    const sc = state.sched.schedule;
    const names = sc.servers.map(serverById).filter(Boolean).map((s) => s.name);
    if (!(await confirmBox("Run automatic updates now?", `Updates ${esc(listNames(names))} one at a time, in that order (${esc(sc.mode === "security" ? "security updates only" : "all updates")}${sc.reboot === "if-needed" ? ", rebooting if needed" : ""}). It stops at the first problem.`, "Run now"))) return;
    state.sched = await api("/schedule/run", { method: "POST" });
    renderAutoPanel();
    loadSchedule();
  },
  "sched-stop": async () => {
    state.sched = await api("/schedule/stop", { method: "POST" });
    toast("It will stop after the server it's working on.");
    renderAutoPanel();
  },

  "alert-add": () => editChannel(null),
  "alert-edit": (el) => editChannel(el.dataset.id),
  "alert-remove": async (el) => {
    const ch = state.alerts.alerts.channels.find((c) => c.id === el.dataset.id);
    if (!(await confirmBox(`Remove ${ch.name}?`, "Alerts will no longer be sent there.", "Remove", true))) return;
    const channels = state.alerts.alerts.channels.filter((c) => c.id !== ch.id);
    const { alerts } = await api("/alerts", { method: "PUT", body: { ...state.alerts.alerts, channels } });
    state.alerts.alerts = alerts;
    renderAlertsPanel();
  },
  "alert-test": async (el) => {
    const ch = state.alerts.alerts.channels.find((c) => c.id === el.dataset.id);
    el.disabled = true;
    try {
      await api("/alerts/test", { method: "POST", body: { channel: ch } });
      toast(`Test sent to ${ch.name}. Check it arrived.`);
    } catch (e) { fail(e); }
    el.disabled = false;
    loadAlerts();
  },
  "alert-test-form": async (el) => {
    const out = $("#alert-test-result");
    out.textContent = "Sending…";
    el.disabled = true;
    try {
      await api("/alerts/test", { method: "POST", body: { channel: channelFromForm($("#modal-form"), channelDraft || {}) } });
      out.textContent = "Sent. Check it arrived.";
    } catch (e) { out.textContent = e.message; }
    el.disabled = false;
  },
  "alert-check": async (el) => {
    el.disabled = true;
    el.innerHTML = `<span class="spin"></span>Checking`;
    try {
      const d = await api("/alerts/check", { method: "POST" });
      toast(d.events.length ? `Sent: ${d.events.map((e) => e.title).join("; ")}` : "Checked every server. Nothing new to report.", { timeout: 7000 });
    } catch (e) { fail(e); }
    loadAlerts();
  },
});

Object.assign(forms, {
  "cmd-run": () => runCommand(),
  "watch-add": async () => {
    const input = $('[data-form="watch-add"] input[name="svc"]');
    const name = input.value.trim().replace(/\.service$/, "");
    if (!name || !state.watchList) return;
    const list = [...state.watchList, name];
    await saveWatch(list);
    input.value = "";
  },
  "alert-rules": async () => {
    const form = $('[data-form="alert-rules"]');
    const rules = {};
    for (const k of ["offline", "security_updates", "service_down", "reboot_required", "job_failed", "rollout"]) rules[k] = form[k].checked;
    rules.disk_percent = +form.disk_percent.value;
    const { alerts } = await api("/alerts", { method: "PUT", body: { ...state.alerts.alerts, rules, interval_min: +form.interval_min.value } });
    state.alerts.alerts = alerts;
    toast("Alert settings saved");
    renderAlertsPanel();
  },
});

renderers.health = renderHealth;
renderers.commands = renderCommands;

// Refresh cached panels when their page is opened
window.addEventListener("hashchange", () => {
  if (location.hash === "#updates") loadSchedule();
  if (location.hash === "#setup") loadAlerts();
});

boot();
