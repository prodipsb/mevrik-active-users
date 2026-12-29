"use strict";
const $ = id => document.getElementById(id);
const STATUS = [
  ["agent_present", "In service"], ["agent_online", "Logged in, not started"],
  ["agent_break_request", "Break requested"], ["agent_on_hold", "On break"],
  ["agent_not_present", "Stopped service"], ["agent_offline", "Logged out"], ["none", "No status"],
];
const LABEL = Object.fromEntries(STATUS);
// Only active users are shown, the same three statuses the API's total counts.
const ACTIVE = STATUS.filter(([s]) => ["agent_online", "agent_present", "agent_on_hold"].includes(s));
const isActive = u => ACTIVE.some(([s]) => s === u.status);
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const COLUMNS = [
  ["name", "Name", u => (u.name || u.username).toLowerCase()],
  ["status", "Status", u => STATUS.findIndex(s => s[0] === u.status)],
  ["tasks", "Tasks", u => u.tasks],
  ["workgroups", "Workgroups", u => u.workgroups.join()],
  ["apps", "Apps", u => u.apps.map(appName).join()],
  ["roles", "Role", u => u.roles.join()],
  ["assigned", "Last activity", u => u.assigned || ""],
  ["login", "Last login", u => u.login || ""],
];
let state = null, latest = {}, users = [], loadedRun;
let sort = { key: "status", dir: 1 }, shown = 100, scheduleDirty = false;

// Text always goes in as text nodes, so names from the API can't inject HTML.
function el(tag, props, ...kids) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...kids.filter(k => k !== null && k !== undefined));
  return node;
}
const plural = (n, word) => `${n.toLocaleString("en")} ${word}${n === 1 ? "" : "s"}`;
const appName = id => state.apps.find(a => a.id === id).name;
const dhaka = opts => new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Dhaka", ...opts });
const timeOnly = dhaka({ hour: "2-digit", minute: "2-digit" });
const dayOnly = dhaka({ day: "numeric", month: "short" });
const yearDay = dhaka({ dateStyle: "short" });
const year = dhaka({ year: "numeric" });
const fullDay = dhaka({ day: "numeric", month: "short", year: "numeric" });
function when(iso) {
  if (!iso) return "Never";
  const d = new Date(iso);
  if (yearDay.format(d) === yearDay.format(new Date())) return timeOnly.format(d);
  const day = year.format(d) === year.format(new Date()) ? dayOnly : fullDay;
  return `${day.format(d)}, ${timeOnly.format(d)}`;
}

async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} :
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error);
  return data;
}

async function apply(next) {
  state = next;
  const run = state.runs.length ? state.runs[0].id : 0;
  if (run !== loadedRun) {
    latest = await api("/api/users");
    loadedRun = run;
  }
  mergeUsers();
  render();
}
let refreshing = false;
async function refresh() {
  if (refreshing) return;
  refreshing = true;
  try { await apply(await api("/api/state")); }
  catch (e) { $("next").textContent = "Can't reach the dashboard server. Check that server.py is running."; }
  finally { refreshing = false; }
}

/* One person can be in several apps, and current_tasks already covers every app on
   their server. Merge on server + id so nobody and no task is counted twice. */
function mergeUsers() {
  const byId = new Map();
  for (const app of state.apps) {
    const data = latest[app.id];
    if (!app.enabled || !data) continue;
    for (const u of data.users) {
      const id = app.server + ":" + u.id, seen = byId.get(id);
      const apps = seen ? [...seen.apps, app.id] : [app.id];
      const base = seen && seen.fetched >= data.fetched ? seen : { ...u, status: u.status || "none", fetched: data.fetched };
      byId.set(id, { ...base, apps, key: id });
    }
  }
  users = [...byId.values()].filter(isActive);
}

function render() {
  $("demo").hidden = !state.demo;
  $("run").disabled = state.running;
  $("run").textContent = state.running ? "Fetching…" : "Fetch now";
  const last = state.runs[0];
  $("last").textContent = last ? `Last fetch: ${when(last.finished)}` : "Nothing fetched yet";
  $("next").textContent = state.next_run ? `Next scheduled fetch: ${when(state.next_run)}` : "Schedule is off";
  renderHeadline(); renderCards(); renderProblems(); renderRuns(); renderFilters(); renderTable();
  if (!scheduleDirty) fillSchedule(state.schedule);
}

function renderHeadline() {
  const hasData = state.apps.some(a => a.enabled && latest[a.id]);
  const needsKey = state.servers.every(s => !s.has_key);
  $("table-section").hidden = !hasData;
  $("headline").hidden = hasData;
  if (!hasData) {
    const last = state.runs[0];
    const failed = state.apps.some(a => a.enabled && last?.results[a.id]?.ok === false);
    $("headline").textContent = needsKey ? "Add your API key in Connection settings to start"
      : state.running ? "Loading your users…"
      : failed ? "Couldn't load your users. Check the errors below."
      : "Press Fetch now to load your users";
  }
}

const GROUPS = {
  total_active: ["Total active", isActive],
};
const hasStatus = (u, s) => GROUPS[s] ? GROUPS[s][1](u) : u.status === s;
const CARDS = [["agent_online", "Logged in, not started"], ["agent_present", "In service"],
  ["agent_on_hold", "On break"], ["total_active", "Total"]];
function renderCards() {
  $("cards").hidden = $("table-section").hidden;
  if (!$("cards").children.length) {
    $("cards").append(...CARDS.map(([s, label]) => el("button", {
      type: "button", className: s === "total_active" ? "card total" : "card",
      onclick: () => {
        ["q", "f-app", "f-group"].forEach(id => { $(id).value = ""; });
        $("f-status").value = s; shown = 100; renderTable(); $("table-section").scrollIntoView();
      },
    }, s === "total_active" ? null : el("span", { className: "dot s-" + s }),
    label, el("span", { className: "value" }))));
  }
  CARDS.forEach(([s], i) => {
    $("cards").children[i].lastChild.textContent = users.filter(u => hasStatus(u, s)).length.toLocaleString("en");
  });
}

function renderProblems() {
  const byMessage = new Map();
  const last = state.runs[0];
  for (const a of state.apps) {
    const r = last && a.enabled && last.results[a.id];
    if (r && !r.ok) byMessage.set(r.error, [...(byMessage.get(r.error) || []), a]);
  }
  $("problems").replaceChildren(...[...byMessage].map(([msg, apps]) => el("p", { className: "problem" },
    el("strong", {}, apps.map(a => a.name).join(", ") + ": "), msg,
    apps.some(a => latest[a.id]) ? " Showing the last data that loaded." : "")));
}

function renderRuns() {
  $("runs").replaceChildren(...(state.runs.length ? state.runs.slice(0, 8).map(r => {
    const all = Object.values(r.results), bad = all.filter(x => !x.ok).length;
    return el("li", {}, `${when(r.started)}, ${r.trigger === "manual" ? "manual" : "scheduled"}`, el("br"),
      el("span", { className: bad ? "bad" : "muted" }, bad ? `${bad} of ${plural(all.length, "app")} failed` : `${plural(all.length, "app")} loaded`));
  }) : [el("li", { className: "muted" }, "Fetches will be listed here.")]));
}

function setOptions(select, options) {
  const value = select.value;
  select.replaceChildren(...options.map(([v, t]) => el("option", { value: v }, t)));
  select.value = options.some(o => o[0] === value) ? value : "";
}
function renderFilters() {
  setOptions($("f-app"), [["", "All apps"], ...state.apps.filter(a => a.enabled).map(a => [a.id, a.name])]);
  setOptions($("f-status"), [["", "All statuses"], ...ACTIVE, ...Object.entries(GROUPS).map(([k, g]) => [k, g[0]])]);
  setOptions($("f-group"), [["", "All workgroups"], ...[...new Set(users.flatMap(u => u.workgroups))].sort().map(g => [g, g])]);
}
function visible() {
  const q = $("q").value.trim().toLowerCase(), app = $("f-app").value, st = $("f-status").value, g = $("f-group").value;
  const get = COLUMNS.find(c => c[0] === sort.key)[2];
  return users.filter(u => (!q || (u.name + " " + u.username).toLowerCase().includes(q)) && (!app || u.apps.includes(app)) &&
    (!st || hasStatus(u, st)) && (!g || u.workgroups.includes(g)))
    .sort((a, b) => { const x = get(a), y = get(b); return (x < y ? -1 : x > y ? 1 : 0) * sort.dir || b.tasks - a.tasks; });
}
// The table is redrawn every few seconds, so which rows are open is remembered here.
const openGroups = new Set();
function workgroups(u) {
  const all = u.workgroups, open = openGroups.has(u.key);
  if (all.length <= 2) return [all.join(", ")];
  return [(open ? all : all.slice(0, 2)).join(", "), " ", el("button", {
    type: "button", className: "expand", ariaExpanded: String(open),
    onclick: () => { if (open) openGroups.delete(u.key); else openGroups.add(u.key); renderTable(); },
  }, open ? "Show less" : `+${all.length - 2} more`)];
}
function renderTable() {
  const list = visible();
  $("count").textContent = list.length ? `Showing ${Math.min(shown, list.length)} of ${plural(list.length, "user")}` : "No users match these filters.";
  $("rows").replaceChildren(...list.slice(0, shown).map(u => el("tr", {},
    el("td", {}, u.name || u.username, u.name ? el("small", {}, u.username) : null),
    el("td", { className: "nowrap" }, el("span", { className: "dot s-" + (LABEL[u.status] ? u.status : "none") }), LABEL[u.status] || u.status),
    el("td", { className: "num" }, String(u.tasks)),
    el("td", {}, ...workgroups(u)), el("td", {}, u.apps.map(appName).join(", ")), el("td", {}, u.roles.join(", ")),
    el("td", { className: "nowrap" }, when(u.assigned)), el("td", { className: "nowrap" }, when(u.login)))));
  $("more").hidden = list.length <= shown;
  document.querySelectorAll("#head th").forEach(th => {
    const on = th.dataset.key === sort.key;
    th.setAttribute("aria-sort", on ? (sort.dir > 0 ? "ascending" : "descending") : "none");
    th.firstChild.textContent = th.dataset.label + (on ? (sort.dir > 0 ? " ▲" : " ▼") : "");
  });
}
COLUMNS.forEach(([key, label]) => {
  const th = el("th", { scope: "col" }, el("button", { type: "button" }, label));
  Object.assign(th.dataset, { key, label });
  th.firstChild.onclick = () => { sort = { key, dir: sort.key === key ? -sort.dir : key === "tasks" ? -1 : 1 }; renderTable(); };
  $("head").append(th);
});
["q", "f-app", "f-status", "f-group"].forEach(id => $(id).addEventListener("input", () => { shown = 100; renderTable(); }));
$("clear").onclick = () => { ["q", "f-app", "f-status", "f-group"].forEach(id => { $(id).value = ""; }); renderTable(); };
$("more").onclick = () => { shown += 200; renderTable(); };
$("csv").onclick = () => {
  // A leading = + - @ would run as a formula in Excel, so it gets a quote in front.
  const cell = v => `"${String(v === null ? "" : v).replace(/^[=+\-@\t\r]/, "'$&").replace(/"/g, '""')}"`;
  const rows = visible().map(u => [u.id, u.username, u.name, LABEL[u.status] || u.status, u.tasks, u.workgroups.join("; "),
    u.apps.map(appName).join("; "), u.roles.join("; "), u.assigned, u.login]);
  const head = ["ID", "Username", "Name", "Status", "Tasks", "Workgroups", "Apps", "Roles", "Last activity", "Last login"];
  const url = URL.createObjectURL(new Blob(["\ufeff" + [head, ...rows].map(r => r.map(cell).join(",")).join("\r\n")], { type: "text/csv" }));
  el("a", { href: url, download: "mevrik-users.csv" }).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};

/* Fetching and schedule */
$("run").onclick = async () => {
  $("run").disabled = true;
  try { await apply(await api("/api/run", {})); } catch (e) { $("last").textContent = e.message; }
  setTimeout(refresh, 600);
};
function addTime(value) {
  const row = el("div", { className: "time" }, el("input", { type: "time", value, required: true, ariaLabel: "Fetch time" }));
  row.append(el("button", { type: "button", className: "quiet", onclick: () => { row.remove(); scheduleDirty = true; } }, "Remove"));
  $("times").append(row);
}
function showMode() {
  const mode = $("schedule").elements.mode.value;
  $("interval-fields").hidden = mode !== "interval";
  $("daily-fields").hidden = mode !== "daily";
  // Hidden required fields would silently block the form.
  $("schedule").querySelectorAll(".fields input").forEach(i => { i.disabled = i.closest(".fields").hidden; });
}
function fillSchedule(s) {
  $("schedule").elements.mode.value = s.mode;
  $("every").value = s.every_minutes;
  $("times").replaceChildren(); s.times.forEach(addTime);
  $("days").querySelectorAll("input").forEach(i => { i.checked = s.days.includes(+i.value); });
  showMode();
}
DAYS.forEach((d, i) => $("days").append(el("label", {}, el("input", { type: "checkbox", value: i }), " " + d)));
$("add-time").onclick = () => { scheduleDirty = true; addTime("12:00"); };
$("schedule").addEventListener("input", () => { scheduleDirty = true; $("schedule-msg").textContent = ""; showMode(); });
$("schedule").onsubmit = async e => {
  e.preventDefault();
  const msg = $("schedule-msg");
  try {
    const next = await api("/api/schedule", {
      mode: $("schedule").elements.mode.value, every_minutes: +$("every").value,
      times: [...$("times").querySelectorAll("input")].map(i => i.value).filter(Boolean),
      days: [...$("days").querySelectorAll("input:checked")].map(i => +i.value),
    });
    scheduleDirty = false; msg.className = "msg"; msg.textContent = "Schedule saved.";
    await apply(next);
  } catch (err) { msg.className = "msg error"; msg.textContent = err.message; }
};

/* Connection settings */
$("open-settings").onclick = () => {
  $("settings-msg").textContent = "";
  $("server-fields").replaceChildren(...state.servers.map(s => {
    const key = el("input", { type: "password", name: s.id + "-key", autocomplete: "off", disabled: s.key_from_env,
      placeholder: s.key_from_env ? "Set by an environment variable" : s.has_key ? "Saved. Type a new key to replace it" : "Paste the key from the Mevrik team" });
    return el("fieldset", { className: "server" },
      el("legend", {}, `${s.name} (${state.apps.filter(a => a.server === s.id).map(a => a.name).join(", ")})`),
      el("label", {}, "Address", el("input", { type: "url", name: s.id + "-url", value: s.base_url, required: true })),
      el("label", {}, "API key", key),
      s.has_key && !s.key_from_env ? el("label", {}, el("input", { type: "checkbox", name: s.id + "-clear" }), " Remove the saved key") : null);
  }));
  $("app-fields").querySelectorAll("label").forEach(l => l.remove());
  state.apps.forEach(a => $("app-fields").append(el("label", {}, el("input", { type: "checkbox", value: a.id, checked: a.enabled }), " " + a.name)));
  $("settings").showModal();
};
$("cancel").onclick = () => $("settings").close();
$("settings").addEventListener("close", () => $("server-fields").replaceChildren());
$("settings-form").onsubmit = async e => {
  e.preventDefault();
  const f = $("settings-form").elements, servers = {};
  state.servers.forEach(s => {
    const clear = f[s.id + "-clear"];
    servers[s.id] = { base_url: f[s.id + "-url"].value, api_key: f[s.id + "-key"].value, clear_key: !!(clear && clear.checked) };
  });
  const msg = $("settings-msg");
  try {
    const next = await api("/api/settings", { servers, apps: [...$("app-fields").querySelectorAll("input:checked")].map(i => i.value) });
    $("settings").close();
    await apply(next);
  } catch (err) { msg.className = "msg error"; msg.textContent = err.message; }
};

refresh();
setInterval(() => { if (!document.hidden) refresh(); }, 3000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
