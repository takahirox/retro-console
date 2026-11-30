// Run against a fresh dashboard and an isolated Chrome DevTools instance.
import assert from "node:assert/strict";
import {access, copyFile, mkdir, mkdtemp, readFile, rm, writeFile} from "node:fs/promises";
import {execFile} from "node:child_process";
import {request} from "node:http";
import {createServer} from "node:net";
import {tmpdir} from "node:os";
import {promisify} from "node:util";
import {setTimeout as delay} from "node:timers/promises";
import {resolve} from "node:path";

const [dashboardURL, debugURL, fixtureDir, screenshots, lanHost, lanPort, sshPort] = process.argv.slice(2);
assert(dashboardURL && debugURL && fixtureDir && screenshots && lanHost && lanPort && sshPort,
       "Usage: node dashboard/check.mjs DASHBOARD DEVTOOLS FIXTURES SCREENSHOTS LAN_IPV4 LAN_PORT SSH_PORT");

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
    socket.addEventListener("message", event => {
      const message = JSON.parse(event.data);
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

  async evaluate(expression) {
    const {result, exceptionDetails} = await this.call("Runtime.evaluate", {
      expression, returnByValue: true, awaitPromise: true
    });
    if (exceptionDetails) throw Error(exceptionDetails.exception?.description || exceptionDetails.text);
    return result.value;
  }

  async click(selector, insidePreview = false) {
    const point = await this.evaluate(`(() => {
      const iframe = document.querySelector("#phone");
      const doc = ${insidePreview} ? iframe.contentDocument : document;
      const box = doc.querySelector(${JSON.stringify(selector)}).getBoundingClientRect();
      const frame = ${insidePreview} ? iframe.getBoundingClientRect() : {left: 0, top: 0};
      return {x: frame.left + box.left + box.width / 2, y: frame.top + box.top + box.height / 2};
    })()`);
    for (const [type, buttons] of [["mousePressed", 1], ["mouseReleased", 0]]) {
      await this.call("Input.dispatchMouseEvent", {type, ...point, button: "left", buttons, clickCount: 1});
    }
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
  pages.push({page, targetId});
  await page.call("Page.enable");
  await page.call("Emulation.setDeviceMetricsOverride", {
    width: phone ? 390 : 1440, height: phone ? 720 : 900, deviceScaleFactor: 1, mobile: false
  });
  return page;
}

async function status(code, path, options, origin = dashboardURL) {
  const response = await fetch(origin + path, options);
  assert.equal(response.status, code, path);
  await response.body?.cancel();
}

let app;
try {
  app = await newPage();
  await app.call("Page.addScriptToEvaluateOnNewDocument", {source: `
    window.testPad = null;
    Object.defineProperty(navigator, 'getGamepads', {value: () => [window.testPad]});
  `});
  await app.call("Page.navigate", {url: dashboardURL});
  const show = name => app.evaluate(`document.querySelector('nav [data-panel="${name}"]').click()`);
  const action = name => until(() => app.evaluate(`(() => {
    const button = document.querySelector('[data-action="${name}"]');
    if (!button || button.disabled) return false;
    button.click();
    return true;
  })()`), "enabled " + name + " button");
  const ui = selector => app.evaluate(`document.querySelector(${JSON.stringify(selector)})?.textContent`);
  const token = (await (await fetch(dashboardURL + "/api/session")).json()).token;
  const headers = {Authorization: "Bearer " + token};
  const state = async () => (await fetch(dashboardURL + "/api/state", {headers})).json();
  const wait = (fn, label, timeout) => until(async () => fn(await state()), label, timeout);
  const operation = () => wait(s => !s.busy, "operation completion");
  const freshness = await state();
  assert.equal(freshness.phase, "Off");
  assert.deepEqual(freshness.library, []);
  await until(() => app.evaluate("document.documentElement.dataset.ready"), "dashboard initialization");

  await status(403, "/api/action", {method: "POST", body: "{}"});
  await status(403, "/api/session", {headers: {Origin: "http://example.invalid"}});
  const occupied = createServer();
  await new Promise((resolve, reject) => {
    occupied.once("error", reject);
    occupied.listen(Number(sshPort), "127.0.0.1", resolve);
  });
  try {
    await action("boot");
    await wait(s => s.phase === "Failed" && s.error?.includes("SSH port") && !s.busy,
               "boot failure on occupied SSH port");
  } finally {
    await new Promise(resolve => occupied.close(resolve));
  }
  await action("boot");
  await wait(s => s.busy === "Boot VM" && ["Booting", "Connecting"].includes(s.phase), "visible boot phase");
  await wait(s => s.phase === "Running" && s.arch === "aarch64" && !s.busy, "real AArch64 guest", 120_000);
  await wait(s => s.cpu !== null && s.memory?.[1] > s.memory?.[0], "guest CPU and RAM");
  const ssh = command => promisify(execFile)("scripts/vm", ["ssh", command], {
    env: {...process.env, SSH_PORT: sshPort}, timeout: 15_000
  });
  const {stdout: markerOutput} = await ssh("file=$(mktemp -p . dashboard-check.XXXXXXXX); printf dashboard-restart > \"$file\"; basename \"$file\"");
  const marker = markerOutput.trim();
  assert.match(marker, /^dashboard-check\.[A-Za-z0-9]{8}$/);
  console.log("Recovered from an occupied SSH port, booted AArch64, and read guest CPU / RAM");

  const upload = async (id, file) => {
    await app.call("DOM.enable");
    const {root} = await app.call("DOM.getDocument");
    const {nodeId} = await app.call("DOM.querySelector", {nodeId: root.nodeId, selector: "#" + id});
    await app.call("DOM.setFileInputFiles", {nodeId, files: [resolve(fixtureDir, file)]});
  };
  const launchLibrary = async (name) => {
    await until(() => app.evaluate(`(() => {
      const list = document.querySelector("#rom-list");
      if (![...list.options].some(option => option.value === ${JSON.stringify(name)})) return false;
      list.value = ${JSON.stringify(name)};
      return true;
    })()`), "library option visible in the dashboard");
    await action("play-library");
    await wait(s => s.game?.source === "library" && s.game.name === name && !s.busy, "digital game launch");
  };
  const pixel = (page, selector, inside = false) => page.evaluate(`(() => {
    const doc = ${inside} ? document.querySelector('#phone').contentDocument : document;
    const canvas = doc?.querySelector(${JSON.stringify(selector)});
    return canvas && !canvas.hidden ? Array.from(canvas.getContext('2d')
      .getImageData(canvas.width / 2, canvas.height / 2, 1, 1).data).slice(0, 3).join(',') : '';
  })()`);
  const video = (color, page = app, selector = "#game-screen", preview = false) =>
    until(async () => await pixel(page, selector, preview) === color, selector + " showing " + color);
  const focus = () => app.evaluate("document.querySelector('#stage').focus()");
  const key = (pressed) => app.call("Input.dispatchKeyEvent", {
    type: pressed ? "keyDown" : "keyUp", code: "KeyZ", key: "z", windowsVirtualKeyCode: 90
  });
  const pad = (pressed, mapping = "standard", index = 0) => app.evaluate(
    `window.testPad = {connected:true,mapping:${JSON.stringify(mapping)},axes:[0,0],
    buttons:Array.from({length:16},(_,i)=>({pressed:i===${pressed ? index : -1}}))};
    dispatchEvent(new Event('gamepadconnected')); true`);
  const disconnect = () => app.evaluate(
    "window.testPad=null; dispatchEvent(new Event('gamepaddisconnected')); true");
  const measure = async (page, selector) => {
    const value = await page.evaluate("document.querySelector(" + JSON.stringify(selector) + ").textContent");
    return Number(value.match(/Output ([0-9.]+)%/)?.[1] || 0);
  };
  const checkLayout = async (selectors, insidePreview = false) => {
    const result = await app.evaluate(`(() => {
      const doc = ${insidePreview} ? document.querySelector("#phone").contentDocument : document;
      const {clientWidth, clientHeight} = doc.documentElement;
      return (${JSON.stringify(selectors)}).map(selector => {
        const r = doc.querySelector(selector).getBoundingClientRect();
        const fits = r.width > 0 && r.height > 0 && r.left >= 0 && r.top >= 0
          && r.right <= clientWidth && r.bottom <= clientHeight;
        return {selector, fits, bounds: [r.left, r.top, r.right, r.bottom]};
      });
    })()`);
    assert(result.every(element => element.fits), JSON.stringify(result.filter(element => !element.fits)));
  };
  const checkAspect = async () => {
    const ratios = await app.evaluate(`(() => {
      const canvas = document.querySelector("#game-screen");
      const box = canvas.getBoundingClientRect();
      return [box.width / box.height, Math.min(256, canvas.width) / canvas.height];
    })()`);
    assert(Math.abs(ratios[0] - ratios[1]) < .002, ratios);
  };
  const save = async (name) => {
    await mkdir(screenshots, {recursive: true});
    const {data} = await app.call("Page.captureScreenshot", {format: "png", fromSurface: true});
    await writeFile(resolve(screenshots, name), Buffer.from(data, "base64"));
  };

  const capture = async (name, color, panel) => {
    await video(color, app, "#watch-screen", true);
    await until(() => app.evaluate(
      'document.querySelector("#phone").contentDocument?.querySelector("#receiver-status")?.textContent === "Live"'
    ), "live receiver statistics");
    await checkLayout([".toolbar", "nav", "#stage", panel, ".metrics", "#virtual-pad", "#phone", "#events"]);
    await save(name);
  };

  for (const [name, initial, pressed] of [
    ["FC Controller.nes", "100,176,255", "92,228,48"],
    ["SFC Controller.sfc", "255,0,0", "0,255,0"]
  ]) {
    await show("cartridge");
    await upload("cartridge-file", name);
    await wait(s => s.cartridge === name && !s.busy, "inserted cartridge");
    await action("play-cartridge");
    await wait(s => s.game?.name === name && s.fps > 0 && !s.busy, "game frames");
    await video(initial);
    await checkAspect();
    await focus();
    await key(true);
    await wait(s => s.mask === 1 && s.devices.includes("Keyboard"), "keyboard button active");
    await video(pressed);
    await key(false);
    await wait(s => s.mask === 0, "keyboard released");
    await video(initial);

    await pad(true);
    await wait(s => s.mask === 1 && s.devices.includes("Standard gamepad"), "standard gamepad button active");
    await video(pressed);
    await pad(false);
    await wait(s => s.mask === 0 && s.devices.includes("Standard gamepad"), "gamepad button released");
    await video(initial);
    await pad(true);
    await video(pressed);
    await disconnect();
    await wait(s => !s.mask && !s.devices.includes("Standard gamepad"), "gamepad disconnected");
    await video(initial);

    if (name.endsWith(".nes")) {
      await action("stream-start");
      await wait(s => s.streaming && s.clients === 1 && s.stream_bps > 0, "phone client statistics");
      await capture("dashboard-fc.png", initial, "#panel-cartridge");
    }
    await action("reset");
    await wait(s => !s.busy && s.events.some(e => e.message.startsWith("Reset " + name)), "game reset");
    await video(initial);
    await action("eject");
    await wait(s => !s.game && !s.cartridge && !s.busy, "eject stops game and empties slot");
    await show("library");
    await upload("library-file", name);
    await wait(s => s.library.includes(name) && !s.busy, "browser library import");
    await launchLibrary(name);
    await video(initial);
    if (name.endsWith(".sfc")) await capture("dashboard-sfc.png", initial, "#panel-library");
    console.log(name + ": cartridge and library launch, viewport aspect, reset, eject and keyboard/gamepad colors passed");
  }

  const invalid = async (name, content, code) => {
    await status(code, "/api/library", {method: "POST", headers: {...headers,
      "Content-Type": "application/octet-stream", "X-ROM-Name": encodeURIComponent(name)}, body: content});
    await operation();
  };
  await invalid("Broken.nes", "!", 202);
  await wait(s => s.error?.includes("iNES header"), "malformed ROM error");
  await invalid("Broken.sfc", "!", 202);
  await wait(s => s.error?.includes("Import ROM"), "malformed SFC error");
  const unsupported = await readFile(resolve(fixtureDir, "FC Controller.nes"));
  unsupported[6] |= 0xf0;
  unsupported[7] |= 0xf0;
  await invalid("Unsupported.nes", unsupported, 202);
  await wait(s => /mapper/i.test(s.error || ""), "unsupported NES mapper error");
  await invalid("Unsupported.txt", "!", 400);
  await invalid("../escaped.nes", "!", 400);
  // The server rejects the declared size before reading the body. Send only the headers.
  const oversized = await new Promise((resolve, reject) => {
    const uploadRequest = request(dashboardURL + "/api/library", {
      method: "POST", signal: AbortSignal.timeout(5_000),
      headers: {...headers, "Content-Type": "application/octet-stream",
        "X-ROM-Name": "Too%20large.nes", "Content-Length": 4 * 1024 * 1024 + 513}
    }, resolve);
    uploadRequest.on("error", reject);
    uploadRequest.end();
  });
  oversized.resume();
  assert.equal(oversized.statusCode, 413, "oversized ROM upload");
  assert.deepEqual((await state()).library, ["FC Controller.nes", "SFC Controller.sfc"]);
  await assert.rejects(access(".dev/dashboard/escaped.nes"), {code: "ENOENT"});
  await show("library");
  const longName = "W".repeat(228) + ".nes";
  const uploadDir = await mkdtemp(resolve(tmpdir(), "retro-console-"));
  try {
    const longFile = resolve(uploadDir, longName);
    await copyFile(resolve(fixtureDir, "FC Controller.nes"), longFile);
    await upload("library-file", longFile);
    await wait(s => s.library.includes(longName) && !s.busy, "long filename import");
    await show("cartridge");
    await upload("cartridge-file", longFile);
    await wait(s => s.cartridge === longName && !s.busy, "long filename cartridge insertion");
  } finally {
    await rm(uploadDir, {recursive: true});
  }
  await show("library");
  await launchLibrary(longName);
  await until(async () => await ui("#game-name") === longName, "long filename in the viewport footer");
  await until(async () => await ui(".metrics .cartridge-name") === longName,
    "long cartridge filename in the runtime monitor");
  await video("100,176,255");
  await video("100,176,255", app, "#watch-screen", true);
  console.log("Oversized upload returned HTTP 413, preserved the library, and a later valid ROM launched");
  for (const [panel, controls] of [
    ["library", ['#panel-library [data-panel="cartridge"]']],
    ["cartridge", ['[data-action="play-cartridge"]', '[data-action="eject"]']]
  ]) {
    await show(panel);
    await until(async () => await ui(`#panel-${panel} .cartridge-name`) === longName,
      "long cartridge filename in the " + panel + " panel");
    await checkLayout([
      "#game-frame", "#fullscreen", ...controls, ".metrics", ".phone-card", "#preview-toggle", "#phone"
    ]);
    await checkLayout([".watch", "#connect", "#speaker"], true);
    assert(await app.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth"),
           "long ROM filename must not cause horizontal scrolling in the " + panel + " panel");
  }
  await action("eject");
  await wait(s => !s.cartridge && s.game?.name === longName && !s.busy, "eject while a digital game runs");
  console.log("Long ROM filename kept the viewport, cartridge controls, and full phone preview visible at 1440×900");

  await show("audio");
  await app.click("#mute");
  await app.click("#speaker", true);
  await focus();
  await key(true);
  await video("92,228,48");
  await video("92,228,48", app, "#watch-screen", true);
  const loud = await until(async () => {
    const level = await measure(app, "#audio-output");
    return level > 1 && level;
  }, "FC pulse in dashboard audio");
  await until(async () => await app.evaluate(
    'Number(document.querySelector("#phone").contentDocument.querySelector("#output").textContent.match(/Output ([0-9.]+)%/)?.[1])'
  ) > 1, "FC pulse in phone preview audio");
  await wait(s => s.peak > .1, "guest audio activity");
  await app.evaluate('const volume = document.querySelector("#volume"); volume.value = 15; volume.dispatchEvent(new Event("input"));');
  const quiet = await until(async () => {
    const level = await measure(app, "#audio-output");
    return level > 0 && level < loud / 2 && level;
  }, "volume attenuation");
  await app.click("#mute");
  await focus();
  await key(true);
  await until(async () => (await ui("#audio-output")).includes("0.0% RMS · Muted"), "mute reaches audio graph");
  await key(false);
  await video("100,176,255");
  console.log("FC browser audio: " + loud + "% RMS at 70%, " + quiet + "% RMS at 15%, zero when muted");

  await show("video");
  await app.evaluate('const scale = document.querySelector("#scale"); scale.value = "native"; scale.dispatchEvent(new Event("change"));');
  assert.equal(await app.evaluate('document.querySelector("#game-screen").getBoundingClientRect().width'), 256);
  await app.click("#fullscreen");
  await until(() => app.evaluate('document.fullscreenElement?.id === "stage"'), "fullscreen");
  await app.evaluate("document.exitFullscreen()");
  await show("input");
  await app.evaluate(`const mapping = document.querySelector("#mapping"); mapping.value = "sdl";
    const line = document.querySelector("#sdl-line");
    line.value = "030000004c050000c405000000010000,PS4 Controller,a:b1,b:b2,dpup:-a1,";
    mapping.dispatchEvent(new Event("change"));`);
  await pad(true, "", 1);
  await wait(s => s.mask === 1 && s.devices.includes("SDL gamepad"), "SDL mapped input");
  await video("92,228,48");
  await disconnect();
  await video("100,176,255");

  await show("streaming");
  const local = await app.evaluate('document.querySelector("#viewer-url").value');
  assert.equal(new URL(local).origin, dashboardURL);
  const lanURL = "http://" + lanHost + ":" + lanPort;
  await assert.rejects(fetch(lanURL + "/watch"));
  await app.evaluate(`document.querySelector("#lan-address").value = ${JSON.stringify(lanHost)};
    document.querySelector("#lan-port").value = ${JSON.stringify(lanPort)};`);
  await action("lan-on");
  await wait(s => s.lan === lanURL, "LAN listener");
  await status(404, "/api/session", {}, lanURL);
  await status(403, "/api/action", {method: "POST", headers, body: "{}"}, lanURL);
  await status(403, "/api/feed", {}, lanURL);
  const remoteURL = await until(async () => {
    const url = await app.evaluate('document.querySelector("#viewer-url").value');
    return url && new URL(url).origin === lanURL && url;
  }, "LAN viewer URL displayed in the dashboard");
  const phone = await newPage(true);
  await phone.call("Page.navigate", {url: remoteURL});
  await video("100,176,255", phone, "#watch-screen");
  await phone.click("#speaker");
  await app.call("Page.bringToFront");
  await focus();
  await key(true);
  await video("92,228,48", phone, "#watch-screen");
  await until(async () => await measure(phone, "#output") > 1, "FC pulse in LAN browser");
  await key(false);
  await video("100,176,255", phone, "#watch-screen");
  const transfer = await until(async () => {
    const value = await phone.evaluate('document.querySelector("#transfer").textContent');
    return /[1-9][0-9]*\.[0-9] fps.*[1-9][0-9]*\.[0-9] KiB\/s/.test(value) && value;
  }, "nonzero LAN receiver statistics");
  await phone.click("#connect");
  await wait(s => s.clients === 1, "LAN viewer disconnected");
  await phone.click("#connect");
  await wait(s => s.clients === 2, "LAN viewer reconnected");
  await video("100,176,255", phone, "#watch-screen");
  await app.call("Page.bringToFront");
  await app.click("#preview-toggle");
  await wait(s => s.clients === 1, "phone preview disconnected");
  await app.click("#preview-toggle");
  await video("100,176,255", app, "#watch-screen", true);
  await action("stream-stop");
  await wait(s => !s.streaming && !s.lan && !s.clients && !s.busy, "stop closes LAN listener and viewers");
  await assert.rejects(fetch(lanURL + "/watch"));
  await status(403, "/api/feed", {headers: {Authorization: "Bearer " + new URL(local).hash.slice(1)}});
  await video("100,176,255");
  console.log("LAN browser decoded guest video and audio, reconnected, and stopped · " + transfer);

  await action("stop");
  await wait(s => !s.game && !s.frame && !s.busy, "stop game");

  const {stdout: consolePidOutput} = await ssh('pgrep -u "$(id -u)" -x retro-console');
  const consolePid = consolePidOutput.trim();
  assert.match(consolePid, /^[1-9][0-9]*$/, "one running guest console");
  const stallDir = await mkdtemp(resolve(tmpdir(), "retro-console-stall-"));
  try {
    const stalledRom = resolve(stallDir, "Stalled.nes");
    await writeFile(stalledRom, Buffer.alloc(4 * 1024 * 1024));
    await show("cartridge");
    // Stop the guest reader so the upload fills the SSH channel and blocks the host pipe.
    await ssh("kill -STOP " + consolePid);
    await upload("cartridge-file", stalledRom);
    const recoveryButtons = () => app.evaluate(`["shutdown", "restart"].map(action =>
      document.querySelector('[data-action="' + action + '"]').disabled)`);
    await until(async () => await ui("#operation") === "Insert cartridge", "visible cartridge transfer");
    assert.deepEqual(await recoveryButtons(), [true, true], "VM controls disabled during upload");
    await wait(s => s.vm_running && !s.busy && !s.cartridge
                  && s.error?.includes("Insert cartridge: Guest console request timed out"),
               "stalled transfer timed out without inserting the cartridge", 22_000);
    await until(async () => (await ui("#error"))?.includes("Guest console request timed out")
                           && await ui("#operation") === "Idle"
                           && (await recoveryButtons()).every(disabled => !disabled),
                "visible transfer error, idle operation, and enabled VM recovery controls");
  } finally {
    try {
      await ssh("kill -CONT " + consolePid + " 2>/dev/null || true");
    } finally {
      await rm(stallDir, {recursive: true});
    }
  }
  console.log("Stalled cartridge transfer timed out, cleared the operation, and re-enabled VM recovery");

  await action("restart");
  await wait(s => s.busy === "Restart VM", "VM restart requested");
  await wait(s => s.phase === "Running" && !s.busy && s.library.length === 3, "restart and persistent library", 120_000);
  const {stdout: persisted} = await ssh("cat " + marker + " && rm " + marker);
  assert.equal(persisted, "dashboard-restart");
  await action("shutdown");
  await wait(s => s.phase === "Off" && !s.vm_running && !s.busy, "clean VM shutdown", 60_000);
  await wait(s => s.events.some(e => e.level === "error" && !Number.isNaN(Date.parse(e.time))),
             "timestamped errors");
  await action("clear-log");
  await wait(s => !s.events.length, "cleared log");
  console.log("VM restart and shutdown, persistent guest data and library, and timestamped error/clear passed");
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
