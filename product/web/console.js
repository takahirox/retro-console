const $ = id => document.getElementById(id);
let token = "";
let state;
const notice = message => { $("notice").textContent = message; };

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options, cache: "no-store",
    headers: {...options.headers, Authorization: "Bearer " + token}
  });
  const data = await response.json();
  if (!response.ok) throw Error(data.error || "Request failed");
  return data;
}

function options(select, entries) {
  const selected = select.value;
  select.replaceChildren(...entries.map(([value, label]) => new Option(label, value)));
  if (entries.some(([value]) => value === selected)) select.value = selected;
}

async function refresh() {
  state = await api("/api/state");
  $("management").hidden = false;
  $("version").textContent = state.version;
  options($("library"), state.library.map(name => [name, name]));
  $("game").textContent = state.error || (state.game ? "Playing " + state.game : "No game running");
  $("play").disabled = !state.library.length;
  $("reset").disabled = $("stop").disabled = !state.game;
  $("sharing").textContent = state.sharing ? "Disable sharing" : "Enable sharing";
  $("viewing").hidden = !state.sharing;
  if (state.sharing) $("viewing").href = "/watch#" + state.viewer;
  else $("viewing").removeAttribute("href");
  $("guests").textContent = state.sharing ? state.viewers + " connected viewer(s)" : "Sharing is off";

  const {bluetooth, network, reader} = state.device;
  options($("devices"), bluetooth.devices.map(device => [
    device.path, device.name + (device.connected ? " · connected" : device.paired ? " · paired" : "")
  ]));
  $("bluetooth").textContent = bluetooth.discovering ? "Discovering controllers"
    : bluetooth.available ? "Bluetooth ready" : "No Bluetooth adapter";
  const selected = bluetooth.devices.find(device => device.path === $("devices").value);
  $("pair").disabled = !selected || selected.paired;
  $("reconnect").disabled = !selected?.paired || selected.connected;
  $("disconnect").disabled = !selected?.connected;
  $("native").textContent = state.controllers.length ? "Linux input: " + state.controllers.join(", ") : "";
  $("network").textContent = network.active ? network.ssid + " · http://" + network.address + ":8080"
    : network.error || (network.ssid ? network.ssid + " · stopped" : "Access point is off");
  $("ap-start").disabled = network.active;
  $("ap-pending").hidden = !network.pending;
  $("reader").textContent = reader.error || (reader.state === "reading"
    ? "Reading cartridge " + reader.read + " / " + (reader.total || "?") + " bytes"
    : reader.name || "");
}

async function manage(callback) {
  try {
    await callback();
    notice("");
    await refresh();
  } catch (error) {
    notice(error.message);
  }
}

async function action(action, details = {}) {
  return api("/api/action", {method: "POST", body: JSON.stringify({action, ...details})});
}

$("access").onsubmit = event => {
  event.preventDefault();
  token = $("token").value.trim();
  $("management").hidden = true;
  manage(refresh);
};

$("upload").onsubmit = event => {
  event.preventDefault();
  const file = $("rom").files[0];
  manage(async () => {
    if (file.size > 4 * 1024 * 1024 + 512) throw Error("ROM exceeds the upload limit");
    await api("/api/library", {method: "POST", body: file, headers: {"X-ROM-Name": encodeURIComponent(file.name)}});
    $("rom").value = "";
  });
};

$("play").onclick = () => manage(() => action("launch", {name: $("library").value}));
$("sharing").onclick = () => manage(() => action("sharing", {enabled: !state.sharing}));
for (const name of ["stop", "reset", "cartridge", "discover", "ap-start", "ap-stop"]) {
  $(name).onclick = () => manage(() => action(name));
}
for (const name of ["pair", "disconnect", "reconnect"]) {
  $(name).onclick = () => manage(() => action(name, {path: $("devices").value}));
}
$("devices").onchange = () => refresh().catch(error => notice(error.message));
$("configure").onsubmit = event => {
  event.preventDefault();
  manage(async () => {
    await action("ap-configure", {ssid: $("ssid").value, password: $("password").value});
    $("password").value = "";
  });
};
setInterval(() => {
  if (token && !$("management").hidden) refresh().catch(error => notice(error.message));
}, 1250);
