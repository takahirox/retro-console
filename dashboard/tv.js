import RFB from "./novnc/core/rfb.js";

export class TV {
  constructor(session) {
    this.session = session;
    this.frame = document.getElementById("tv-frame");
    this.stage = document.getElementById("tv-stage");
    this.status = document.getElementById("tv-status");
    this.overlay = document.getElementById("tv-overlay");
    this.focusButton = document.getElementById("tv-focus");
    this.reconnect = document.getElementById("tv-reconnect");
    this.fullscreen = document.getElementById("fullscreen");
    this.focusLabel = document.getElementById("tv-focus-state");
    this.keys = document.querySelectorAll("[data-fkey]");
    this.retryAfter = 0;

    this.focusButton.onclick = () => this.client?.focus();
    this.reconnect.onclick = () => {
      this.disconnect();
      this.setStatus("Reconnecting to QEMU");
      this.retryAfter = Date.now() + 500;
    };
    this.fullscreen.onclick = async () => {
      if (document.fullscreenElement === this.frame) {
        await document.exitFullscreen();
      } else {
        await this.frame.requestFullscreen();
        this.client?.focus();
      }
    };
    document.addEventListener("fullscreenchange", () => {
      this.fullscreen.textContent = document.fullscreenElement === this.frame
        ? "Exit fullscreen" : "Fullscreen";
    });
    for (const button of this.keys) {
      button.onclick = () => {
        const number = Number(button.dataset.fkey);
        const code = "F" + number;
        const symbol = 0xffbd + number;
        const client = this.client;
        if (!client) return;
        client.sendKey(symbol, code, true);
        setTimeout(() => client.sendKey(symbol, code, false), 100);
        client.focus();
      };
    }
    this.stage.addEventListener("focusin", () => { this.focusLabel.textContent = "Keyboard active"; });
    this.stage.addEventListener("focusout", () => { this.focusLabel.textContent = "Click TV to focus"; });
    window.addEventListener("blur", () => this.blur());
    window.addEventListener("pagehide", () => this.disconnect());
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) this.blur();
    });
    this.setStatus("Checking QEMU");
  }

  blur() {
    this.client?.blur();
  }

  setStatus(message, live = false) {
    this.status.textContent = message;
    this.status.classList.toggle("active", live);
    this.overlay.textContent = message;
    this.overlay.hidden = live;
    this.focusButton.disabled = !live;
    for (const key of this.keys) key.disabled = !live;
  }

  disconnect() {
    const client = this.client;
    this.client = null;
    client?.blur();
    client?.disconnect();
  }

  update(state) {
    this.reconnect.disabled = !state.display;
    if (!state.display) {
      this.disconnect();
      this.setStatus(state.boot_error ? "Boot failed · see dashboard message"
        : state.vm === "off" ? "VM off · click Boot VM"
        : state.vm === "starting" ? "QEMU starting"
        : "Browser display unavailable · shut down and use Boot VM");
    } else if (!this.client && Date.now() >= this.retryAfter) {
      this.connect();
    }
  }

  connect() {
    this.setStatus("Connecting to QEMU display");
    const client = new RFB(this.stage, this.session.display, {
      wsProtocols: ["binary", "retro." + this.session.token],
    });
    this.client = client;
    client.scaleViewport = true;
    client.focusOnClick = true;
    client.background = "#090d13";
    client.addEventListener("connect", () => {
      if (this.client === client) this.setStatus("Live · QEMU framebuffer", true);
    });
    client.addEventListener("disconnect", () => {
      if (this.client !== client) return;
      this.client = null;
      this.retryAfter = Date.now() + 1800;
      this.setStatus("Display disconnected · retrying");
    });
  }
}
