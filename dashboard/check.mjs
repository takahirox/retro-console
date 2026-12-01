// Run against a fresh dashboard and an isolated Chrome DevTools instance.
import assert from "node:assert/strict";
import {mkdir, readFile, writeFile} from "node:fs/promises";
import {execFile} from "node:child_process";
import {promisify} from "node:util";
import {setTimeout as delay} from "node:timers/promises";
import {resolve} from "node:path";

const [dashboardURL, debugURL, productURL, tokenFile, fixtureDir, screenshots] = process.argv.slice(2);
assert(screenshots, "Usage: node dashboard/check.mjs DASHBOARD DEVTOOLS PRODUCT TOKEN_FILE FIXTURES SCREENSHOTS");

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

const token = (await readFile(tokenFile, "utf8")).trim();
async function connect(url, options) {
  for (let attempt = 0; ; attempt++) {
    try {
      return await fetch(url, options);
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
const upload = async (app, name, form) => {
  await app.call("DOM.enable");
  const {root} = await app.call("DOM.getDocument");
  const {nodeId} = await app.call("DOM.querySelector", {nodeId: root.nodeId, selector: "#rom"});
  await app.call("DOM.setFileInputFiles", {nodeId, files: [resolve(fixtureDir, name)]});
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

try {
  const product = await newPage();
  await navigate(product, productURL, "#access");
  await until(async () => {
    if (!await product.evaluate('!!document.querySelector("#access").onsubmit')) {
      await navigate(product, productURL, "#access");
      return false;
    }
    await form(product, "access", "token", token);
    await delay(300);
    return product.evaluate('!document.querySelector("#management").hidden');
  }, "product management UI");
  const names = ["FC Controller.nes", "SFC Controller.sfc"];
  for (const name of names) {
    await upload(product, name, "upload");
    await until(async () => (await productState()).library.includes(name), name + " in guest library");
    const message = await text(product, "notice");
    assert(!message || message.includes("File exists"), message);
  }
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
  const play = async name => {
    await product.evaluate(`document.getElementById("library").value = ${JSON.stringify(name)}`);
    await click(product, "play");
    await until(async () => (await productState()).game === name, "browser launch");
  };
  await play(names[0]);
  await video(phone, "100,176,255");
  const key = (name, duration = "80") =>
    promisify(execFile)("scripts/qmp", ["key", name, duration], {timeout: 5000});
  await key("z", "2000");
  await video(phone, "92,228,48");
  await until(async () => Number((await text(phone, "output")).match(/Output ([0-9.]+)%/)?.[1]) > 1,
              "decoded FC audio");
  await screenshot(phone, "product-viewer-fc.png");
  await promisify(execFile)("scripts/qmp", ["screen", resolve(screenshots, "product-local-fc.png")]);
  await video(phone, "100,176,255");
  await play(names[1]);
  await video(phone, "255,0,0");
  await key("z", "1200");
  await video(phone, "0,255,0");
  await click(product, "reset");
  await until(async () => (await productState()).game === names[1], "reset");
  await click(product, "stop");
  await until(async () => !(await productState()).game && !await pixel(phone), "stop blanks stream");
  await play(names[0]);
  await video(phone, "100,176,255");
  await action("sharing", {enabled: false});
  await until(async () => !await pixel(phone), "sharing off");
  assert.equal((await productState()).game, names[0]);
  await action("sharing", {enabled: true});
  await navigate(phone, productURL + "/watch#" + (await productState()).viewer, "#speaker");
  await video(phone, "100,176,255");
  console.log("Independent Chromium management and viewer contexts decoded FC/SFC frames and FC audio, stop and reconnect");

  const dashboard = await newPage();
  await navigate(dashboard, dashboardURL, "#observe");
  await until(async () => await text(dashboard, "vm") === "QEMU running", "running QEMU");
  await form(dashboard, "observe", "token", token);
  await until(async () => (await text(dashboard, "game")).includes(names[0])
    && (await text(dashboard, "cpu")).includes("%"), "actual game and CPU reading");
  assert.strictEqual(await dashboard.evaluate('document.querySelector("#console").href'), productURL + "/");
  const session = await (await fetch(dashboardURL + "/api/session")).json();
  const dashboardHeaders = {Authorization: "Bearer " + session.token};
  const dev = async (action, extra = {}) => {
    const response = await fetch(dashboardURL + "/api/action", {
      method: "POST", headers: dashboardHeaders, body: JSON.stringify({action, ...extra})
    });
    const reply = await response.json();
    assert.equal(response.status, 200, reply.error);
  };
  await dev("remove");
  await click(dashboard, "attach");
  await action("discover");
  await until(async () => (await productState()).device.bluetooth.devices.length === 1, "virtual discovery");
  await click(dashboard, "pair-failure");
  await until(async () => await dashboard.evaluate('document.querySelector("#pair-failure").ariaPressed === "true"'),
              "failure injection");
  assert.match((await action("pair-next", {}, 400)).error, /Simulated pairing failure/);
  await click(dashboard, "pair-failure");
  await until(async () => await dashboard.evaluate('document.querySelector("#pair-failure").ariaPressed === "false"'),
              "pairing restored");
  await action("pair-next");
  await until(async () => (await text(dashboard, "controllers")).includes("Controller"), "native controller state");
  await dashboard.call("Page.bringToFront");
  await dashboard.call("Emulation.setFocusEmulationEnabled", {enabled: true});
  const south = await dashboard.evaluate(`(() => {
    const r = document.querySelector(".south").getBoundingClientRect();
    return {x: r.x + r.width / 2, y: r.y + r.height / 2};
  })()`);
  await dashboard.call("Input.dispatchMouseEvent", {
    type: "mousePressed", ...south, button: "left", buttons: 1, clickCount: 1
  });
  try {
    await video(phone, "92,228,48");
  } finally {
    await dashboard.call("Input.dispatchMouseEvent", {
      type: "mouseReleased", ...south, button: "left", buttons: 0, clickCount: 1
    });
  }
  await video(phone, "100,176,255");
  await click(dashboard, "drop");
  await until(async () => await text(dashboard, "controllers") === "None", "virtual link drop");
  await action("reconnect");
  await upload(dashboard, names[0], "insert");
  await until(async () => !(await text(dashboard, "message")), "insert status");
  await delay(400);
  await action("cartridge");
  await until(async () => (await text(dashboard, "game")) === "Cartridge FC.nes", "cartridge state");
  await dashboard.evaluate(`(() => {
    const fault = document.getElementById("fault");
    fault.value = "corrupt";
    fault.dispatchEvent(new Event("change"));
  })()`);
  await delay(400);
  assert.match((await action("cartridge", {}, 400)).error, /reply CRC/);
  await until(async () => (await text(dashboard, "reader")).includes("CRC"), "actual cartridge failure");
  await click(dashboard, "logs");
  await until(async () => (await text(dashboard, "journal")).includes("CRC"), "guest logs");
  await screenshot(dashboard, "product-dashboard.png");
  const before = (await productState()).library;
  await dev("service-restart");
  await until(async () => { try { return !(await productState()).game; } catch { return false; } }, "standalone recovery");
  assert.deepEqual((await productState()).library, before);
  await dev("reader-fault", {fault: ""});
  await dev("eject");
  await dev("remove");
  assert.equal((await fetch(dashboardURL + "/api/action", {method: "POST", body: "{}"})).status, 403);
  console.log("Dashboard used guest peripherals, raised actual pairing and CRC faults, showed guest metrics/journal and recovered service");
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
