import {Input} from "./input.js";

const $ = id => document.getElementById(id);
let session;
let lastMetrics;
let productToken = "";
const message = text => { $("message").textContent = text; };

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options, cache: "no-store",
    headers: {...options.headers, ...(session ? {Authorization: "Bearer " + session.token} : {})}
  });
  const data = await response.json();
  if (!response.ok) throw Error(data.error || "Dashboard request failed");
  return data;
}

async function refresh() {
  const state = await api("/api/state", {headers: {"X-Product-Token": productToken}});
  $("vm").textContent = "QEMU " + state.vm;
  $("vm").classList.toggle("active", state.vm === "running");
  $("power").disabled = state.vm !== "running";
  $("boot").disabled = state.vm !== "off";
  const guest = state.product;
  $("version").textContent = guest ? guest.device.profile + " · " + guest.version : "";
  $("game").textContent = guest ? guest.game || "At launcher" : state.product_error || "Waiting for guest state";
  const metrics = guest?.metrics;
  const busy = metrics?.busy_ticks - lastMetrics?.busy_ticks;
  const delta = metrics?.total_ticks - lastMetrics?.total_ticks;
  if (delta > 0 && busy >= 0) $("cpu").textContent = (busy / delta * 100).toFixed(1) + "%";
  else if (!metrics || delta < 0) $("cpu").textContent = "—";
  if (metrics) lastMetrics = metrics;
  $("ram").textContent = metrics?.total_kib
    ? Math.round(metrics.used_kib / 1024) + " / " + Math.round(metrics.total_kib / 1024) + " MiB" : "—";
  $("network").textContent = guest?.device.network.active ? guest.device.network.address : guest ? "Off" : "—";
  $("controllers").textContent = guest?.controllers.join(", ") || (guest ? "None" : "—");
  $("reader").textContent = guest?.device.reader.error || guest?.device.reader.state || "—";
}

async function operate(callback) {
  try {
    await callback();
    message("");
    await refresh();
  } catch (error) {
    message(error.message);
  }
}

function action(action, fields = {}) {
  return api("/api/action", {method: "POST", body: JSON.stringify({action, ...fields})});
}

async function init() {
  session = await api("/api/session");
  $("console").href = session.product + "/";
  $("viewer").href = session.product + "/watch";
  await refresh();
  let polling = false;
  setInterval(async () => {
    if (polling) return;
    polling = true;
    try { await refresh(); } catch (error) { message(error.message); }
    finally { polling = false; }
  }, 1200);
  new Input($("input"), document.querySelectorAll("[data-pad]"), body =>
    api("/api/input", {method: "POST", body}));
}

for (const name of ["boot", "power", "attach", "remove", "drop", "eject", "service-restart"]) {
  $(name).onclick = () => operate(() => action(name));
}
$("pair-failure").onclick = () => operate(async () => {
  const enabled = $("pair-failure").getAttribute("aria-pressed") !== "true";
  await action("pair-failure", {enabled});
  $("pair-failure").setAttribute("aria-pressed", enabled);
});
$("fault").onchange = () => operate(() => action("reader-fault", {fault: $("fault").value}));
$("observe").onsubmit = event => {
  event.preventDefault();
  productToken = $("token").value.trim();
  $("token").value = "";
  operate(refresh);
};
$("insert").onsubmit = event => {
  event.preventDefault();
  const file = $("rom").files[0];
  operate(() => api("/api/cartridge", {
    method: "POST", body: file, headers: {"X-ROM-Name": encodeURIComponent(file.name)}
  }));
};
$("logs").onclick = () => operate(async () => {
  const journal = $("journal");
  journal.textContent = (await api("/api/logs")).logs || "No journal entries";
  journal.scrollTop = journal.scrollHeight;
});
init().catch(error => message(error.message));
