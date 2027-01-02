"use strict";

const byId = id => document.getElementById(id);
const set = (id, value) => { byId(id).textContent = value; };
const main = document.querySelector("main");
const gate = byId("gate");
const body = document.querySelector("tbody");
const storageKey = "mbot2-viewer";
const title = text => text[0].toUpperCase() + text.slice(1);
const count = number => number.toLocaleString("en-US");
const size = n => n >= 1e6 ? (n / 1e6).toFixed(2) + " MB" : (n / 1000).toFixed(1) + " KB";
const clock = seconds => [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
  .map(n => String(n).padStart(2, "0")).join(":");
const ago = seconds => seconds === null ? "—" : seconds < 2 ? "Just now" : seconds < 60 ? seconds + "s ago" :
  seconds < 3600 ? Math.floor(seconds / 60) + "m ago" : Math.floor(seconds / 3600) + "h ago";

let selected = null;
let filter = "all";
let sessions = [];
const rows = new Map();
const historyPoints = [];

function plot(rx, tx) {
  historyPoints.push([rx, tx]);
  if (historyPoints.length > 40) historyPoints.shift();
  const max = Math.max(0.01, ...historyPoints.flat());
  ["rxline", "txline"].forEach((id, series) => {
    const points = historyPoints.map((point, i) =>
      [170 * i / Math.max(1,historyPoints.length - 1), 50 - 46 * point[series] / max].join(","));
    byId(id).setAttribute("points", points.join(" "));
  });
}

function details() {
  const item = sessions.find(s => s.name === selected);
  byId("hint").hidden = !!item;
  byId("selected").hidden = !item;
  if (!item) {
    set("detailTitle", "Roster details");
    set("hint", selected ? selected + " has ended or expired." : "Select a row to inspect connections and traffic.");
    return;
  }
  set("name", item.name);
  set("detailTitle", item.status === "classroom" ? "Classroom only · No hardware session" : "Hardware session");
  set("badge", title(item.status));
  byId("badge").className = "pill " + item.status;
  for (const role of ["browser", "bridge"]) {
    set(role, title(item[role]));
    byId(role).className = item[role];
  }
  const paired = item.status === "paired";
  byId("linkIcon").parentElement.classList.toggle("connected", paired);
  set("linkIcon", paired ? "✓" : "–");
  set("count", count(item.messages));
  set("age", clock(item.age));
  set("inactive", ago(item.inactive));
  set("received", size(item.received));
  set("sent", size(item.bytes));
}

function newRow(name) {
  const row = body.insertRow();
  for (const column of document.querySelectorAll("th")) row.insertCell().dataset.label = column.textContent;
  const button = document.createElement("button");
  button.textContent = name;
  row.cells[0].append(button);
  for (const index of [1, 2, 3]) row.cells[index].append(document.createElement("span"));
  row.onclick = () => {
    selected = name;
    roster();
    if (matchMedia("(max-width: 1150px)").matches) byId("detail").scrollIntoView({block: "nearest"});
  };
  rows.set(name, row);
  return row;
}

function roster() {
  const current = new Set(sessions.map(s => s.name));
  for (const [name, row] of rows) {
    if (!current.has(name)) {
      row.remove();
      rows.delete(name);
    }
  }
  let visible = 0;
  for (const s of sessions) {
    const row = rows.get(s.name) || newRow(s.name);
    row.hidden = filter !== "all" && filter !== s.status;
    if (row.hidden) continue;
    visible++;
    row.classList.toggle("chosen", s.name === selected);
    row.cells[0].firstChild.setAttribute("aria-pressed", String(s.name === selected));
    [s.status, s.browser, s.bridge].forEach((value, i) => {
      const field = row.cells[i + 1].firstChild;
      field.className = (i === 0 ? "pill " : "presence ") + value;
      field.textContent = title(value);
    });
    row.cells[4].textContent = clock(s.age);
    row.cells[5].textContent = ago(s.inactive);
    row.cells[6].textContent = count(s.messages);
    row.cells[7].textContent = size(s.bytes);
  }
  byId("empty").hidden = visible > 0;
  set("empty", sessions.length ? "No entries match this filter." : "Waiting for a browser or iPad.");
  details();
}

document.querySelectorAll("nav button").forEach(button => {
  button.onclick = () => {
    filter = button.dataset.filter;
    document.querySelectorAll("nav button").forEach(b => b.setAttribute("aria-pressed", String(b === button)));
    roster();
  };
});

function render(data) {
  sessions = [...data.sessions, ...data.presence];
  if (selected === null && sessions.length) selected = sessions[0].name;
  for (const key of ["status","browser_url","bridge_url","advertised_url","dashboard_url","classroom","paired",
                     "registered_browsers","registered_ipads",
                     "waiting","disconnected","browsers","bridges","viewers"]) set(key, data[key]);
  byId("unencrypted").hidden = !data.unencrypted;
  set("rows", sessions.length);
  set("registered", data.presence.length);
  set("capacity", data.active + " / " + data.capacity + " hardware sessions");
  set("duration", clock(data.uptime));
  set("uptime", "Up " + clock(data.uptime));
  set("cpu", data.cpu === null ? "—" : data.cpu.toFixed(1) + "%");
  set("memory", data.memory === null ? "—" : size(data.memory));
  set("rx", data.rx.toFixed(2));
  set("tx", data.tx.toFixed(2));
  set("messages", count(data.messages));
  set("bytes", size(data.bytes));
  set("version", "Broker v" + data.version);
  set("protocol", "Protocol " + data.protocol);
  plot(data.rx, data.tx);
  roster();
  gate.hidden = true;
  main.hidden = false;
  byId("live").hidden = false;
}

function clearDashboard(revoked) {
  if (revoked) sessionStorage.removeItem(storageKey);
  sessions = [];
  selected = null;
  rows.clear();
  historyPoints.length = 0;
  main.replaceChildren();
  main.hidden = true;
  byId("live").replaceChildren();
  byId("live").hidden = true;
  gate.hidden = false;
  gate.querySelector("h1").textContent = revoked ? "Access revoked" : "Dashboard disconnected";
  gate.querySelector("p").textContent = revoked ? "Open a new link from the broker desktop." :
    "Check the connection and reload this page.";
}

async function connect() {
  let token = new URLSearchParams(location.hash.slice(1)).get("token");
  history.replaceState(null, "", "/");
  token = token || sessionStorage.getItem(storageKey);
  if (!token) {
    gate.querySelector("h1").textContent = "Dashboard link required";
    gate.querySelector("p").textContent = "Use Open dashboard on the broker desktop or request a private link.";
    return;
  }
  const response = await fetch("/api/live", {
    headers: {Authorization: "Bearer " + token}, redirect: "error", cache: "no-store"
  });
  if (response.status === 401) return clearDashboard(true);
  if (!response.ok) return clearDashboard(false);
  sessionStorage.setItem(storageKey, token);
  token = null;
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const {value, done} = await reader.read();
    if (done) return clearDashboard(false);
    buffer += decoder.decode(value, {stream: true});
    const lines = buffer.split("\n");
    buffer = lines.pop();
    for (const line of lines) {
      const event = JSON.parse(line);
      if (event.revoked) return clearDashboard(true);
      render(event);
    }
  }
}

window.addEventListener("pagehide", () => clearDashboard(false));
window.addEventListener("pageshow", e => { if (e.persisted) location.reload(); });
connect().catch(() => clearDashboard(false));
// Following another link in this tab changes only the fragment. Start a fresh
// document so a revoked view cannot keep its old stream or selected session.
window.addEventListener("hashchange", () => {
  if (location.hash) location.reload();
});
