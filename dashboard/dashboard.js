import {Receiver} from "./media.js";
import {Input, sdlBindings} from "./input.js";

const $ = id => document.getElementById(id);
const all = selector => Array.from(document.querySelectorAll(selector));
const text = (id, value) => { $(id).textContent = value; };
const unavailable = "Unavailable";
let token;
let state;
let panel = "library";
let preview = true;
let feedActive = false;
let lastLibrary;
let lastEvents;

async function api(path, options = {}) {
  const headers = new Headers(options.headers);
  if (token) headers.set("Authorization", "Bearer " + token);
  const response = await fetch("/api/" + path, {...options, headers, cache: "no-store"});
  const payload = await response.json();
  if (!response.ok) throw Error(payload.error || "Dashboard request failed");
  return payload;
}

function showError(error) {
  text("error", error.message);
  $("error").hidden = false;
}

async function refresh() {
  try {
    state = await api("state");
    render();
  } catch (error) {
    showError(error);
    text("vm-badge", "Dashboard unreachable");
    if (feedActive) receiver.disconnect();
    feedActive = false;
  }
}

async function action(name, values = {}) {
  try {
    await api("action", {method: "POST", headers: {"Content-Type": "application/json"},
                         body: JSON.stringify({action: name, ...values})});
    await refresh();
  } catch (error) {
    showError(error);
  }
}

const receiver = new Receiver($("stage"), $("game-screen"), $("game-placeholder"), () => {});
function badge(id, label, active) {
  text(id, label);
  $(id).classList.toggle("active", Boolean(active));
}

function render() {
  const ready = state.phase === "Running";
  const working = Boolean(state.busy);
  const game = state.game;
  badge("vm-badge", state.phase + (state.phase === "Failed" && state.vm_running ? " · VM on" : ""), ready);
  badge("architecture", state.arch || unavailable, ready);
  badge("game-source", game ? (game.source === "library" ? "Digital ROM" : "Virtual cartridge") : "Idle", game);
  text("game-name", game?.name || "No game running");
  text("game-frame", state.frame ? state.frame.join(" × ") : "Frame size unavailable");
  text("operation", state.busy || "Idle");
  $("error").hidden = !state.error;
  text("error", state.error || "");
  text("core", game?.core || unavailable);
  text("cpu", state.cpu === null ? unavailable : state.cpu.toFixed(1) + "%");
  text("memory", state.memory ? state.memory.map(n => (n / 1024).toFixed(0)).join(" / ") + " MiB" : unavailable);
  text("fps", state.fps === null ? unavailable : state.fps.toFixed(1) + " fps");
  text("peak", state.peak === null ? unavailable : state.peak === 0
       ? "Silent" : (state.peak * 100).toFixed(1) + "% peak");
  text("stream-status", state.streaming ? state.clients + " watching · " + (state.stream_bps / 1024).toFixed(1)
       + " KiB/s" : "Off");
  all(".cartridge-name").forEach(node => { node.textContent = state.cartridge || "Empty"; });
  badge("controller-badge", state.devices.length ? "Connected" : "Disconnected", state.devices.length);
  text("devices", state.devices.join(" · ") || "Focus the viewport to use the keyboard.");
  for (const button of all("[data-pad]")) {
    const pressed = Boolean(state.mask & (1 << Number(button.dataset.pad)));
    button.classList.toggle("pressed", pressed);
    button.setAttribute("aria-pressed", pressed);
  }

  const activity = {
    boot: !ready, shutdown: state.vm_running, restart: state.vm_running,
    stop: game && ready, reset: game && ready,
    "play-library": state.library.length && ready, "play-cartridge": state.cartridge && ready,
    eject: state.cartridge, "stream-start": ready, "stream-stop": state.streaming,
    "lan-on": state.streaming && !state.lan, "lan-off": Boolean(state.lan)
  };
  const streamToggle = $("stream-toggle");
  streamToggle.dataset.action = state.streaming ? "stream-stop" : "stream-start";
  streamToggle.textContent = state.streaming ? "Stop stream" : "Start stream";
  const lanToggle = $("lan-toggle");
  lanToggle.dataset.action = state.lan ? "lan-off" : "lan-on";
  lanToggle.textContent = state.lan ? "Disable LAN" : "Enable LAN";
  $("lan-address").disabled = $("lan-port").disabled = Boolean(state.lan);
  for (const button of all("[data-action]")) {
    if (button.dataset.action !== "clear-log") button.disabled = working || !activity[button.dataset.action];
  }
  $("library-file").disabled = working || !ready;
  $("cartridge-file").disabled = working || !ready || Boolean(state.cartridge);
  $("rom-list").disabled = !state.library.length;
  $("preview-toggle").disabled = !state.streaming;

  fillLibrary();
  fillEvents();
  const shouldFeed = ready && Boolean(game);
  if (shouldFeed !== feedActive) {
    feedActive = shouldFeed;
    if (shouldFeed) receiver.connect(token);
    else receiver.disconnect();
  }
  renderPreview();
}

function fillLibrary() {
  const next = JSON.stringify(state.library);
  if (next === lastLibrary) return;
  lastLibrary = next;
  const list = $("rom-list");
  const selected = list.value;
  list.replaceChildren(...(state.library.length
    ? state.library.map(name => new Option(name, name)) : [new Option("Library is empty", "")]));
  if (state.library.includes(selected)) list.value = selected;
}

function fillEvents() {
  const next = JSON.stringify(state.events);
  if (lastEvents === next) return;
  lastEvents = next;
  const rows = [...state.events].reverse().map(event => {
    const row = document.createElement("li");
    const time = document.createElement("time");
    time.dateTime = event.time;
    time.textContent = new Date(event.time).toLocaleTimeString([], {hour12: false});
    const message = document.createElement("span");
    message.textContent = event.message;
    row.className = event.level;
    row.append(time, message);
    return row;
  });
  $("events").replaceChildren(...rows);
}

function renderPreview() {
  const path = "/watch#" + state.viewer_token;
  const url = state.streaming ? (state.lan || location.origin) + path : "";
  $("viewer-url").value = url;
  $("open-viewer").href = url;
  $("open-viewer").hidden = !url;
  $("phone-idle").hidden = state.streaming && preview;
  $("phone-idle").textContent = state.streaming ? "Preview disconnected" : "Stream off";
  const phone = $("phone");
  $("preview-toggle").textContent = state.streaming && preview ? "Disconnect" : "Connect";
  if (state.streaming && preview) {
    if (phone.getAttribute("src") !== path) phone.setAttribute("src", path);
    phone.hidden = false;
  } else {
    phone.removeAttribute("src");
    phone.hidden = true;
  }
}

function selectPanel(name) {
  panel = name;
  for (const item of all(".control-panel")) item.hidden = item.id !== "panel-" + panel;
  for (const nav of all("nav [data-panel]")) {
    if (nav.dataset.panel === panel) nav.setAttribute("aria-current", "page");
    else nav.removeAttribute("aria-current");
  }
}

async function upload(event) {
  const file = event.target.files[0];
  if (!file) return;
  const endpoint = event.target.id === "library-file" ? "library" : "cartridge";
  try {
    await api(endpoint, {method: "POST", headers: {"Content-Type": "application/octet-stream",
              "X-ROM-Name": encodeURIComponent(file.name)}, body: file});
    await refresh();
  } catch (error) {
    showError(error);
  } finally {
    event.target.value = "";
  }
}

function setting(name, fallback) {
  return localStorage.getItem(name) ?? fallback;
}

async function setup() {
  token = (await api("session")).token;
  const volume = $("volume");
  const scale = $("scale");
  const mapping = $("mapping");
  const line = $("sdl-line");
  volume.value = setting("volume", "70");
  scale.value = setting("scale", "fit");
  mapping.value = setting("mapping", "standard");
  line.value = setting("sdl-line", "");
  receiver.setVolume(volume.value / 100);
  receiver.scale = scale.value;
  const input = new Input($("stage"), all("[data-pad]"), body =>
    api("input", {method: "POST", headers: {"Content-Type": "application/json"}, body}));

  function changeMapping() {
    input.mode = mapping.value;
    $("sdl-mapping").hidden = input.mode !== "sdl";
    localStorage.setItem("mapping", mapping.value);
    localStorage.setItem("sdl-line", line.value);
    text("mapping-status", "");
    if (input.mode === "sdl") {
      try {
        input.bindings = sdlBindings(line.value);
      } catch (error) {
        input.bindings = null;
        text("mapping-status", error.message);
      }
    }
    input.poll();
  }

  mapping.onchange = line.onchange = changeMapping;
  changeMapping();
  for (const node of all("[data-panel]")) node.onclick = () => selectPanel(node.dataset.panel);
  for (const button of all("[data-action]")) {
    button.onclick = () => {
      const name = button.dataset.action;
      if (name === "play-library") action(name, {name: $("rom-list").value});
      else if (name === "lan-on") action(name, {address: $("lan-address").value.trim(),
                                               port: $("lan-port").valueAsNumber});
      else action(name);
    };
  }
  $("library-file").onchange = $("cartridge-file").onchange = upload;
  $("preview-toggle").onclick = () => { preview = !preview; renderPreview(); };
  $("viewer-url").onclick = () => $("viewer-url").select();
  $("fullscreen").onclick = $("video-fullscreen").onclick = async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else {
        await $("stage").requestFullscreen();
        $("stage").focus();
      }
    } catch (error) { showError(error); }
  };
  volume.oninput = () => {
    receiver.setVolume(volume.value / 100);
    localStorage.setItem("volume", volume.value);
  };
  scale.onchange = () => {
    receiver.scale = scale.value;
    receiver.resize();
    localStorage.setItem("scale", scale.value);
  };
  $("mute").onclick = async () => {
    try {
      await receiver.toggleAudio();
      text("mute", receiver.muted ? "Unmute" : "Mute");
    } catch (error) { showError(error); }
  };
  setInterval(() => {
    const level = receiver.audioLevel();
    text("audio-output", level === null ? "Audio output disabled"
      : "Output " + (level * 100).toFixed(1) + "% RMS" + (receiver.muted ? " · Muted" : ""));
  }, 150);
  selectPanel(panel);
  await refresh();
  document.documentElement.dataset.ready = "true";
  while (true) {
    await new Promise(resolve => setTimeout(resolve, 250));
    await refresh();
  }
}

setup().catch(showError);
