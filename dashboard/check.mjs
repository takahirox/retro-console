// Exercise the dashboard via QEMU forwarding or the product via an isolated AP station.
import assert from "node:assert/strict";
import {copyFile, mkdir, mkdtemp, readFile, rm, writeFile} from "node:fs/promises";
import {execFile} from "node:child_process";
import {createRequire} from "node:module";
import {tmpdir} from "node:os";
import {promisify} from "node:util";
import {setTimeout as delay} from "node:timers/promises";
import {basename, extname, join, resolve} from "node:path";

const [dashboardURL, debugURL, productURL, tokenFile, fixturePath, ...extra] = process.argv.slice(2);
const apRejoin = dashboardURL === "--ap-rejoin";
const apOnly = dashboardURL === "--ap" || apRejoin;
const [screenshots] = apOnly ? [] : extra;
assert(fixturePath && extra.length === (apRejoin ? 0 : apOnly ? 2 : 1), `Usage: node dashboard/check.mjs
  DASHBOARD DEVTOOLS PRODUCT TOKEN_FILE FIXTURE_DIR SCREENSHOTS
  --ap DEVTOOLS PRODUCT TOKEN_FILE FC_FIXTURE NEW_SSID NEW_PASSPHRASE
  --ap-rejoin DEVTOOLS PRODUCT TOKEN_FILE FC_FIXTURE`);
// Debian Bookworm's Node uses the packaged WebSocket client.
const WebSocket = globalThis.WebSocket ?? createRequire(import.meta.url)("ws");
const exec = promisify(execFile);

async function until(fn, description, timeout = 12_000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const result = await fn();
    if (result) return result;
    await delay(120);
  }
  throw Error("Timed out waiting for " + description);
}

class CDP {
  static async open(url) {
    const socket = new WebSocket(url);
    await new Promise((resolve, reject) => {
      socket.addEventListener("open", resolve, {once: true});
      socket.addEventListener("error", reject, {once: true});
    });
    return new CDP(socket);
  }

  constructor(socket) {
    this.socket = socket;
    this.id = 0;
    this.pending = new Map();
    this.frames = new Map();
    socket.addEventListener("message", event => {
      const message = JSON.parse(event.data);
      if (message.method === "Runtime.executionContextCreated") {
        const context = message.params.context;
        if (context.auxData?.isDefault) this.frames.set(context.auxData.frameId, context.id);
      }
      if (!this.pending.has(message.id)) return;
      const {resolve, reject} = this.pending.get(message.id);
      this.pending.delete(message.id);
      if (message.error) reject(Error(message.error.message));
      else resolve(message.result);
    });
  }

  call(method, params = {}) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      this.pending.set(id, {resolve, reject});
      this.socket.send(JSON.stringify({id, method, params}));
    });
  }

  async evaluate(expression, options = {}) {
    const {result, exceptionDetails} = await this.call("Runtime.evaluate", {
      expression, returnByValue: true, awaitPromise: true, ...options
    });
    if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
    return result.value;
  }
}

const browser = await CDP.open((await (await fetch(debugURL + "/json/version")).json()).webSocketDebuggerUrl);
const contexts = [];
const pages = [];
async function newPage(phone = false) {
  const {browserContextId} = await browser.call("Target.createBrowserContext");
  contexts.push(browserContextId);
  const {targetId} = await browser.call("Target.createTarget", {url: "about:blank", browserContextId});
  const host = new URL(debugURL).host;
  const page = await CDP.open("ws://" + host + "/devtools/page/" + targetId);
  pages.push({page, targetId, browserContextId});
  await page.call("Page.enable");
  await page.call("Runtime.enable");
  await page.call("Emulation.setDeviceMetricsOverride", {
    width: phone ? 390 : 1440, height: phone ? 720 : 900, deviceScaleFactor: 1, mobile: false
  });
  return page;
}

const token = (await readFile(tokenFile, "utf8")).trim();
async function connect(url, options) {
  for (let attempt = 0; ; attempt++) {
    try {
      return await fetch(url, {...options, headers: {Connection: "close", ...options?.headers}});
    } catch (error) {
      if (attempt >= 4 || error.cause?.syscall !== "connect") throw error;
      await delay(150);
    }
  }
}
const productHeaders = {Authorization: "Bearer " + token};
const productState = async () => {
  const response = await connect(productURL + "/api/state", {headers: productHeaders});
  if (!response.ok) throw Error("Product status " + response.status);
  return response.json();
};
const action = async (action, details = {}, status = 200) => {
  const response = await connect(productURL + "/api/action", {
    method: "POST", headers: productHeaders, body: JSON.stringify({action, ...details})
  });
  const reply = await response.json();
  assert.equal(response.status, status, reply.error);
  return reply;
};
const text = (page, id) => page.evaluate(`document.getElementById(${JSON.stringify(id)})?.textContent`);
const form = (page, form, input, value) => page.evaluate(`(() => {
  document.getElementById(${JSON.stringify(input)}).value = ${JSON.stringify(value)};
  document.getElementById(${JSON.stringify(form)}).requestSubmit();
})()`);
const click = (page, id) => page.evaluate(`document.getElementById(${JSON.stringify(id)}).click()`);
const upload = async (app, file, form) => {
  const {result: {objectId}} = await app.call("Runtime.evaluate", {
    expression: 'document.querySelector("#rom")'
  });
  try {
    await app.call("DOM.setFileInputFiles", {objectId, files: [resolve(file)]});
  } finally {
    await app.call("Runtime.releaseObject", {objectId});
  }
  await app.evaluate(`document.getElementById(${JSON.stringify(form)}).requestSubmit()`);
};
const pixel = page => page.evaluate(`(() => {
  const canvas = document.querySelector("#watch-screen");
  return canvas && !canvas.hidden ? Array.from(canvas.getContext("2d")
    .getImageData(canvas.width / 2, canvas.height / 2, 1, 1).data).slice(0, 3).join(",") : "";
})()`);
const video = (phone, expected) => until(async () => await pixel(phone) === expected, "RGB " + expected);
const screenshot = async (page, name) => {
  await mkdir(screenshots, {recursive: true});
  const {data} = await page.call("Page.captureScreenshot", {format: "png"});
  await writeFile(resolve(screenshots, name), Buffer.from(data, "base64"));
};
const navigate = async (page, url, selector) => {
  await page.call("Page.navigate", {url});
  await until(() => page.evaluate(`!!document.querySelector(${JSON.stringify(selector)})
     && document.readyState === "complete"`), url.split("#")[0]);
};

async function embedded(page, origin, path, selector) {
  return until(async () => {
    const {frameTree} = await page.call("Page.getFrameTree");
    const frame = frameTree.childFrames?.find(({frame}) => frame.url.split("#")[0] === origin + path);
    const contextId = page.frames.get(frame?.frame.id);
    if (!contextId) return false;
    const panel = {
      evaluate: (expression, options) => page.evaluate(expression, {...options, contextId}),
      call: (method, params) => page.call(method, method === "Runtime.evaluate" ? {...params, contextId} : params)
    };
    try {
      return await panel.evaluate(`!!document.querySelector(${JSON.stringify(selector)})`) && panel;
    } catch {
      return false;
    }
  }, "embedded guest " + path);
}

async function openManagement() {
  const product = await newPage();
  await navigate(product, productURL, "#access");
  if (apOnly) {
    const statuses = await product.evaluate(`Promise.all([
      fetch("/api/state", {headers: {Authorization: "Bearer invalid"}}),
      fetch("/api/library", {method: "POST", headers: {"X-ROM-Name": "unauthorized.nes"}, body: "x"}),
      fetch("/api/action", {method: "POST", body: JSON.stringify({action: "ap-configure"})})
    ]).then(responses => responses.map(response => response.status))`);
    assert.deepEqual(statuses, [403, 403, 403]);
  }
  await until(async () => {
    if (!await product.evaluate('!!document.querySelector("#access").onsubmit')) {
      await navigate(product, productURL, "#access");
      return false;
    }
    await form(product, "access", "token", token);
    await delay(300);
    return product.evaluate('!document.querySelector("#management").hidden');
  }, "product management UI");
  return product;
}

async function importROM(product, file) {
  const name = basename(file);
  assert(!(await productState()).library.includes(name), name + " already exists in guest library");
  await upload(product, file, "upload");
  await until(async () => {
    const notice = await text(product, "notice");
    assert(!notice, notice);
    // The import form clears its file input only after a successful upload.
    return await product.evaluate('document.getElementById("rom").files.length === 0')
      && (await productState()).library.includes(name);
  }, "browser uploaded " + name);
  console.log("Browser imported previously absent ROM " + name);
  return name;
}

async function openViewer() {
  await action("sharing", {enabled: true});
  const phone = await newPage(true);
  const viewingToken = (await productState()).viewer;
  await phone.call("Runtime.enable");
  await phone.call("Network.enable");
  phone.socket.addEventListener("message", ({data}) => {
    const {method, params} = JSON.parse(data);
    if (method === "Network.loadingFailed") console.error("Loading failed:", params.errorText, params.type);
    if (method === "Runtime.exceptionThrown") console.error("Viewer script:", params.exceptionDetails.exception?.description);
  });
  await navigate(phone, productURL + "/watch#" + viewingToken, "#speaker");
  await phone.call("Page.bringToFront");
  await until(async () => {
    if (await text(phone, "speaker") === "Mute") return true;
    if (!await phone.evaluate('!!document.getElementById("speaker")?.onclick')) {
      await phone.call("Page.reload", {ignoreCache: true});
      await delay(500);
      return false;
    }
    await phone.call("Runtime.evaluate", {
      expression: 'document.getElementById("speaker").click()', userGesture: true
    });
    await delay(350);
    return await text(phone, "speaker") === "Mute";
  }, "audio enabled");
  return phone;
}

async function play(product, name) {
  await until(() => product.evaluate(`Array.from(document.getElementById("library").options)
    .some(option => option.value === ${JSON.stringify(name)})`), "ROM in browser library");
  await product.evaluate(`document.getElementById("library").value = ${JSON.stringify(name)}`);
  await click(product, "play");
  await until(async () => (await productState()).game === name, "browser launch");
}

async function fcAudio(phone) {
  await until(async () => Number((await text(phone, "output")).match(/Output ([0-9.]+)%/)?.[1]) > 1,
              "decoded FC audio");
}

async function checkAP(product) {
  const name = apRejoin ? basename(fixturePath) : await importROM(product, fixturePath);
  assert.equal((await productState()).device.network.pending, false);
  const phone = await openViewer();
  if (apRejoin) {
    assert.equal((await productState()).game, name);
  } else {
    await play(product, name);
  }
  await video(phone, "100,176,255");
  await exec("xdotool", ["keydown", "z"]);
  try {
    await video(phone, "92,228,48");
    await fcAudio(phone);
  } finally {
    await exec("xdotool", ["keyup", "z"]);
  }
  await video(phone, "100,176,255");
  console.log("Isolated WLAN Chromium rejected unauthorized access and decoded changing FC frames and Web Audio");
  if (!apRejoin) {
    const [newSsid, newPassphrase] = extra;
    const {ssid} = (await productState()).device.network;
    assert.notEqual(ssid, newSsid);
    await product.evaluate(`document.getElementById("ssid").value = ${JSON.stringify(newSsid)}`);
    await form(product, "configure", "password", newPassphrase);
    await until(() => product.evaluate('!document.getElementById("ap-pending").hidden'), "Wi-Fi save confirmation");
    await action("ap-configure", {ssid, password: "short"}, 400);
    const network = (await productState()).device.network;
    assert(network.active && network.pending && network.ssid === ssid);
    assert.equal((await productState()).game, name);
    console.log("Management form saved Wi-Fi credentials while the station remained connected to the original AP");
  }
}

async function checkDashboard() {
  const dashboard = await newPage();
  // Observe and close the actual WebSocket to test an abrupt RFB input disconnect.
  await dashboard.call("Page.addScriptToEvaluateOnNewDocument", {source: `
    window.WebSocket = new Proxy(window.WebSocket, {
      construct(target, args) {
        const socket = Reflect.construct(target, args);
        if (new URL(args[0]).pathname === "/display") window.testDisplaySocket = socket;
        return socket;
      }
    });
  `});
  await navigate(dashboard, dashboardURL, "#observe");
  await dashboard.call("Page.bringToFront");
  await dashboard.call("Emulation.setFocusEmulationEnabled", {enabled: true});
  const session = await (await fetch(dashboardURL + "/api/session")).json();
  const dashboardHeaders = {Authorization: "Bearer " + session.token};
  const dev = async (action, extra = {}) => {
    const response = await fetch(dashboardURL + "/api/action", {
      method: "POST", headers: dashboardHeaders, body: JSON.stringify({action, ...extra})
    });
    const reply = await response.json();
    assert.equal(response.status, 200, reply.error);
  };
  const vmState = async () => await (await fetch(dashboardURL + "/api/state", {headers: dashboardHeaders})).json();
  const live = () => until(async () => (await text(dashboard, "tv-status")).startsWith("Live")
    && await dashboard.evaluate('document.querySelector("#tv-stage canvas")?.width > 0'), "QEMU framebuffer", 30000);
  const tvPixel = (x = 0.5, y = 0.5) => dashboard.evaluate(`(() => {
    const canvas = document.querySelector("#tv-stage canvas");
    return canvas?.width ? Array.from(canvas.getContext("2d").getImageData(
      Math.floor(canvas.width * ${x}), Math.floor(canvas.height * ${y}), 1, 1
    ).data).slice(0, 3).join(",") : "";
  })()`);
  const tvVideo = color => until(async () => await tvPixel() === color, "TV RGB " + color);
  const focus = () => click(dashboard, "tv-focus");
  const keyboard = (code, type = "keyDown") => dashboard.call("Input.dispatchKeyEvent", {
    type, code: code.length === 1 ? "Key" + code.toUpperCase() : code, key: code,
    windowsVirtualKeyCode: {Enter: 13, Escape: 27, ArrowUp: 38, ArrowDown: 40,
      ArrowLeft: 37, ArrowRight: 39, z: 90, x: 88}[code]
  });
  const tap = async code => {
    await keyboard(code);
    await delay(65);
    await keyboard(code, "keyUp");
    await delay(60);
  };
  const fkey = async number => {
    await dashboard.evaluate(`document.querySelector('[data-fkey="${number}"]').click()`);
    await delay(250);
  };
  const game = name => until(async () => (await productState()).game === name, "guest game " + name);
  const launchTV = async name => {
    const library = (await productState()).library;
    await focus();
    for (const _ of library) await tap("ArrowUp");
    for (let index = 0; index < library.indexOf(name); index++) await tap("ArrowDown");
    await tap("Enter");
    await game(name);
  };

  const initial = await vmState();
  if (initial.vm === "running") {
    if (!initial.display) {
      await until(async () => (await text(dashboard, "tv-status")).includes("display unavailable"),
        "native VM transition instructions");
      assert(await dashboard.evaluate('document.getElementById("boot").disabled'));
      await dev("boot");
      assert.equal((await vmState()).display, false);
    }
    await click(dashboard, "power");
    await until(async () => await text(dashboard, "vm") === "QEMU off", "dashboard poweroff", 60000);
  }
  await click(dashboard, "boot");
  await live();
  const beforeProduct = await fetch(productURL + "/api/state", {headers: productHeaders}).catch(() => null);
  if (!beforeProduct?.ok) await screenshot(dashboard, "dashboard-boot.png");
  await until(async () => {
    try { return !(await productState()).game; } catch { return false; }
  }, "guest product after boot", 75000);
  await until(async () => await tvPixel(.4, .65) === "19,24,32", "real SDL launcher");
  assert.equal((await productState()).sharing, false);
  await screenshot(dashboard, "dashboard-launcher.png");
  console.log("Boot VM showed the QEMU framebuffer and the SDL launcher with sharing off."
    + (beforeProduct?.ok ? " Product HTTP was already ready at the first sampled framebuffer."
      : " The framebuffer arrived before product HTTP."));

  await form(dashboard, "observe", "token", token);
  await until(async () => (await text(dashboard, "cpu")).includes("%"), "guest CPU reading");
  await click(dashboard, "console");
  const product = await embedded(dashboard, session.preview, "/", "#access");
  for (const [path, options] of [["/api/state"], ["/api/feed"], ["/api/action", {method: "POST", body: "{}"}]]) {
    await until(async () => {
      const status = await product.evaluate(`fetch(${JSON.stringify(path)}, ${JSON.stringify(options)})
        .then(response => response.status)`);
      if (status === 503) return false;
      assert.equal(status, 403, path);
      return true;
    }, "guest rejected unauthenticated " + path);
  }
  await form(product, "access", "token", token);
  await until(() => product.evaluate('!document.getElementById("management").hidden'), "embedded management");
  const staging = await mkdtemp(join(tmpdir(), "retro-browser-"));
  const fixtures = ["FC Controller.nes", "SFC Controller.sfc"].map(name => resolve(fixturePath, name));
  const suffix = basename(staging).split("-").at(-1);
  const names = [];
  try {
    for (const fixture of fixtures) {
      const extension = extname(fixture);
      const file = join(staging, `Browser ${basename(fixture, extension)} ${suffix}${extension}`);
      await copyFile(fixture, file);
      names.push(await importROM(product, file));
    }
  } finally {
    await rm(staging, {recursive: true, force: true});
  }
  const sameSite = await connect(productURL + "/api/state", {
    headers: {...productHeaders, "Sec-Fetch-Site": "same-site"}
  });
  assert.equal(sameSite.status, 403);
  const production = await fetch(productURL + "/");
  assert.match(production.headers.get("Content-Security-Policy"), /frame-ancestors 'none'/);
  const {targetInfos} = await browser.call("Target.getTargets");
  const {browserContextId} = pages.find(({page}) => page === dashboard);
  assert.equal(targetInfos.filter(info => info.browserContextId === browserContextId && info.type === "page").length, 1);

  await click(dashboard, "tv-tab");
  await launchTV(names[0]);
  await tvVideo("100,176,255");
  await keyboard("z");
  await tvVideo("92,228,48");
  await dashboard.evaluate('document.getElementById("logs").focus()');
  await tvVideo("100,176,255");
  await focus();
  await keyboard("z");
  await tvVideo("92,228,48");
  await dashboard.evaluate("window.testDisplaySocket.close()");
  await live();
  await tvVideo("100,176,255");
  await focus();
  await keyboard("z");
  await tvVideo("92,228,48");
  await fkey(5);
  await tvVideo("100,176,255");
  await keyboard("z", "keyUp");
  await game(names[0]);
  await focus();
  await tap("Escape");
  await game(null);
  await launchTV(names[1]);
  await tvVideo("255,0,0");
  await keyboard("z");
  await tvVideo("0,255,0");
  await keyboard("z", "keyUp");
  await tvVideo("255,0,0");
  await screenshot(dashboard, "dashboard-live-sfc.png");

  const geometry = () => dashboard.evaluate(`(() => {
    const canvas = document.querySelector("#tv-stage canvas");
    const {width, height, x, y} = canvas.getBoundingClientRect();
    const controls = ["boot", "power", "fullscreen", "attach", "fault", "detach-update", "logs"];
    return {ratio: width / height, native: canvas.width / canvas.height, width, x, y, height,
      inView: controls.every(id => document.getElementById(id).getBoundingClientRect().bottom <= innerHeight)};
  })()`);
  const normal = await geometry();
  assert(normal.inView && Math.abs(normal.ratio - normal.native) < .01, JSON.stringify(normal));
  await dashboard.evaluate('document.getElementById("fullscreen").click()', {userGesture: true});
  await until(() => dashboard.evaluate('document.fullscreenElement?.id === "tv-frame"'), "TV fullscreen");
  await until(async () => (await geometry()).width > normal.width, "fullscreen scaling");
  const full = await geometry();
  assert(Math.abs(full.ratio - full.native) < .01, JSON.stringify(full));
  await dashboard.evaluate("document.exitFullscreen()", {userGesture: true});
  await dashboard.call("Input.dispatchMouseEvent", {
    type: "mousePressed", x: normal.x + normal.width / 2, y: normal.y + normal.height / 2,
    button: "left", buttons: 1, clickCount: 1
  });
  await dashboard.call("Input.dispatchMouseEvent", {
    type: "mouseReleased", x: normal.x + normal.width / 2, y: normal.y + normal.height / 2,
    button: "left", buttons: 0, clickCount: 1
  });
  assert.equal(await text(dashboard, "tv-focus-state"), "Keyboard active");
  await tap("Escape");
  await game(null);
  console.log("VNC keyboard selected FC/SFC, changed frames, reset and stopped, released on blur and socket loss; 1440×900 and fullscreen preserved aspect ratio");

  await dev("remove");
  await click(dashboard, "attach");
  await fkey(1);
  await fkey(2);
  await until(async () => (await productState()).device.bluetooth.devices.length === 1, "F1 Settings and F2 discovery");
  await click(dashboard, "pair-failure");
  await until(() => dashboard.evaluate('document.querySelector("#pair-failure").ariaPressed === "true"'), "pairing fault");
  assert.match((await action("pair-next", {}, 400)).error, /Simulated pairing failure/);
  await click(dashboard, "pair-failure");
  await until(() => dashboard.evaluate('document.querySelector("#pair-failure").ariaPressed === "false"'), "pairing restored");
  await fkey(3);
  await until(async () => (await text(dashboard, "controllers")).includes("Controller"), "native controller state");
  await tap("Escape");
  await launchTV(names[0]);
  const south = await dashboard.evaluate(`(() => {
    const r = document.querySelector(".south").getBoundingClientRect();
    return {x: r.x + r.width / 2, y: r.y + r.height / 2};
  })()`);
  await dashboard.call("Input.dispatchMouseEvent", {
    type: "mousePressed", ...south, button: "left", buttons: 1, clickCount: 1
  });
  try {
    await tvVideo("92,228,48");
  } finally {
    await dashboard.call("Input.dispatchMouseEvent", {
      type: "mouseReleased", ...south, button: "left", buttons: 0, clickCount: 1
    });
  }
  await tvVideo("100,176,255");
  await click(dashboard, "drop");
  await until(async () => await text(dashboard, "controllers") === "None", "virtual link drop");
  await upload(dashboard, fixtures[0], "insert");
  await delay(600);
  await fkey(1);
  await fkey(7);
  await game("Cartridge FC.nes");
  await fkey(1);
  await dashboard.evaluate(`(() => {
    const fault = document.getElementById("fault");
    fault.value = "corrupt";
    fault.dispatchEvent(new Event("change"));
  })()`);
  await delay(400);
  // F7 reads through the guest cartridge protocol, including the injected reply fault.
  await fkey(7);
  await until(async () => (await text(dashboard, "reader")).includes("CRC"), "guest cartridge error");
  await click(dashboard, "logs");
  await until(async () => (await text(dashboard, "journal")).includes("CRC"), "guest journal CRC");
  await dashboard.evaluate(`(() => {
    const fault = document.getElementById("fault");
    fault.value = "";
    fault.dispatchEvent(new Event("change"));
  })()`);
  await delay(300);
  await click(dashboard, "eject");
  await delay(350);
  await fkey(7);
  await until(async () => (await text(dashboard, "reader")).toLowerCase().includes("empty"), "ejected cartridge");
  await dev("remove");
  await tap("Escape");
  if ((await productState()).game) await tap("Escape");
  await game(null);
  await launchTV(names[0]);
  await tvVideo("100,176,255");
  await until(async () => (await text(dashboard, "game")).includes(names[0]), "FC guest status");
  await screenshot(dashboard, "dashboard-live-fc.png");

  await click(dashboard, "console");
  await click(product, "sharing");
  const {viewer} = await until(async () => {
    const state = await productState();
    return state.sharing && state;
  }, "sharing enabled");
  assert.equal((await fetch(session.preview + "/api/state", {
    headers: {Authorization: "Bearer " + viewer}
  })).status, 403);
  assert.equal((await fetch(dashboardURL + "/api/state", {
    headers: {Authorization: "Bearer " + viewer}
  })).status, 403);
  await until(() => product.evaluate('!document.getElementById("viewing").hidden'), "guest viewing link");
  await click(product, "viewing");
  const phone = await embedded(dashboard, session.preview, "/watch", "#speaker");
  await video(phone, "100,176,255");
  await phone.evaluate('document.getElementById("speaker").click()', {userGesture: true});
  await until(async () => await text(phone, "speaker") === "Mute", "audio enabled");
  await until(async () => (await text(phone, "receiver-status")) === "Live"
    && (await text(phone, "output")).startsWith("Output"), "phone transfer and audio indicators");
  await screenshot(dashboard, "dashboard-phone.png");
  await click(dashboard, "tv-tab");
  await focus();
  await keyboard("z");
  await tvVideo("92,228,48");
  await video(phone, "92,228,48");
  await fcAudio(phone);
  console.log("Embedded browser FC Web Audio:", await text(phone, "output"));
  assert.equal((await productState()).viewers, 1);
  await keyboard("z", "keyUp");
  await click(dashboard, "viewer");
  await phone.evaluate('document.getElementById("speaker").click()', {userGesture: true});
  await until(async () => (await text(phone, "output")).includes("Muted"), "audio muted");
  await click(dashboard, "console");
  await click(product, "sharing");
  await until(async () => !(await productState()).sharing && !await pixel(phone), "phone stream stopped");
  await click(dashboard, "tv-tab");
  await tvVideo("100,176,255");
  await dashboard.evaluate("window.displayBeforeRestart = window.testDisplaySocket");
  const before = (await productState()).library;
  await dev("service-restart");
  await until(async () => {
    try { return !(await productState()).game; } catch { return false; }
  }, "guest product after service restart");
  await live();
  assert(await dashboard.evaluate("window.displayBeforeRestart === window.testDisplaySocket"));
  assert.deepEqual((await productState()).library, before);
  console.log("Embedded management imported both ROMs; phone decoded video and FC audio; sharing stop and service restart preserved TV");

  await click(dashboard, "power");
  await until(async () => await text(dashboard, "vm") === "QEMU off", "dashboard poweroff", 60000);
  await click(dashboard, "boot");
  await live();
  await until(async () => {
    try { return (await productState()).library.length > 0; } catch { return false; }
  }, "product endpoint after reboot", 75000);
  assert.deepEqual((await productState()).library, before);
  console.log("Dashboard powered off and booted the same disk with a reconnected TV and the same library");
}

try {
  if (apOnly) await checkAP(await openManagement());
  else await checkDashboard();
} catch (error) {
  console.error(error);
  process.exitCode = 1;
} finally {
  for (const {page, targetId} of pages) {
    page.socket.close();
    await browser.call("Target.closeTarget", {targetId}).catch(() => {});
  }
  for (const browserContextId of contexts) {
    await browser.call("Target.disposeBrowserContext", {browserContextId}).catch(() => {});
  }
  browser.socket.close();
}
