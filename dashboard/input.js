const KEYS = ["KeyZ", "KeyX", "KeyA", "KeyS", "KeyQ", "KeyW", "ShiftRight",
              "Enter", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"];
const STANDARD = [0, 1, 2, 3, 4, 5, 8, 9, 12, 13, 14, 15];
const SDL = ["a", "b", "x", "y", "leftshoulder", "rightshoulder", "back", "start",
             "dpup", "dpdown", "dpleft", "dpright"];

export function sdlBindings(line) {
  const [guid, name, ...bindings] = line.trim().split(",");
  if (!/^[0-9a-f]{32}$/i.test(guid) || !name?.trim()) {
    throw Error("Paste an SDL mapping line with its 32-character GUID and controller name");
  }
  const controls = new Map();
  for (const binding of bindings) {
    const [target, value] = binding.split(":");
    if (!SDL.includes(target)) continue;
    const match = /^([+-]?)([ba])(\d+)(~?)$/.exec(value);
    if (!match || (match[2] === "b" && (match[1] || match[4]))) {
      throw Error("Unsupported SDL binding for " + target + ". Use raw browser buttons or axes.");
    }
    controls.set(target, {axis: match[2] === "a", index: Number(match[3]),
                          sign: match[1] === "-" ? -1 : 1, inverted: Boolean(match[4])});
  }
  if (!controls.size) throw Error("The mapping contains no console buttons");
  return controls;
}

export function standardMask(pad) {
  if (pad.mapping !== "standard") return 0;
  let mask = STANDARD.reduce((bits, index, target) =>
    bits | (pad.buttons[index]?.pressed ? 1 << target : 0), 0);
  const [x, y] = pad.axes;
  if (x < -.5) mask |= 1 << 10;
  if (x > .5) mask |= 1 << 11;
  if (y < -.5) mask |= 1 << 8;
  if (y > .5) mask |= 1 << 9;
  return mask;
}

export function sdlMask(pad, bindings) {
  return SDL.reduce((mask, key, target) => {
    const binding = bindings.get(key);
    if (!binding) return mask;
    const pressed = binding.axis
      ? pad.axes[binding.index] * binding.sign * (binding.inverted ? -1 : 1) > .5
      : pad.buttons[binding.index]?.pressed;
    return mask | (pressed ? 1 << target : 0);
  }, 0);
}

export class Input {
  constructor(stage, buttons, send) {
    this.send = send;
    this.stage = stage;
    this.keys = 0;
    this.pointers = new Map();
    this.lastInput = JSON.stringify({mask: 0, devices: []});
    this.lastSent = 0;
    this.inFlight = false;
    this.retryAfter = 0;
    this.mode = "standard";
    this.bindings = null;

    stage.addEventListener("keydown", event => this.key(event, true));
    stage.addEventListener("keyup", event => this.key(event, false));
    stage.addEventListener("focus", () => this.poll());
    stage.addEventListener("blur", () => { this.keys = 0; this.poll(); });
    window.addEventListener("blur", () => this.release());
    window.addEventListener("gamepadconnected", () => this.poll());
    window.addEventListener("gamepaddisconnected", () => this.poll());
    document.addEventListener("visibilitychange", () => this.release());

    for (const button of buttons) {
      button.addEventListener("pointerdown", event => {
        button.setPointerCapture(event.pointerId);
        this.pointers.set(event.pointerId, 1 << Number(button.dataset.pad));
        this.poll();
      });
      for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
        button.addEventListener(type, event => {
          this.pointers.delete(event.pointerId);
          this.poll();
        });
      }
    }
    const tick = () => {
      this.poll();
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }

  release() {
    this.keys = 0;
    this.pointers.clear();
    this.poll();
  }

  key(event, pressed) {
    const index = KEYS.indexOf(event.code);
    if (index < 0) return;
    event.preventDefault();
    if (pressed) this.keys |= 1 << index;
    else this.keys &= ~(1 << index);
    this.poll();
  }

  poll() {
    if (this.inFlight) return;
    const devices = [];
    let mask = 0;
    if (!document.hidden && document.hasFocus()) {
      if (document.activeElement === this.stage) {
        devices.push("Keyboard");
        mask = this.keys;
      }
      if (this.pointers.size) {
        devices.push("Virtual pad");
        for (const bits of this.pointers.values()) mask |= bits;
      }
      const pads = Array.from(navigator.getGamepads?.() || []).filter(pad => pad?.connected);
      if (this.mode === "standard" && pads.some(pad => pad.mapping === "standard")) {
        devices.push("Standard gamepad");
        for (const pad of pads) mask |= standardMask(pad);
      } else if (this.mode === "sdl" && this.bindings && pads.length) {
        devices.push("SDL gamepad");
        mask |= sdlMask(pads[0], this.bindings);
      }
    }
    const body = JSON.stringify({mask, devices});
    const now = performance.now();
    if (now < this.retryAfter) return;
    if (body === this.lastInput && (!devices.length || now - this.lastSent < 250)) return;
    this.inFlight = true;
    this.send(body).then(() => {
      this.lastInput = body;
      this.lastSent = now;
    }).catch(() => { this.retryAfter = performance.now() + 250; })
      .finally(() => { this.inFlight = false; });
  }
}
