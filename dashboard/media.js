// Both the dashboard and phone use the same framed RGBA/PCM receiver.
export class Receiver {
  constructor(stage, canvas, placeholder, onStatus) {
    this.stage = stage;
    this.canvas = canvas;
    this.placeholder = placeholder;
    this.context = canvas.getContext("2d");
    this.onStatus = onStatus;
    this.scale = "fit";
    this.volume = .7;
    this.muted = true;
    new ResizeObserver(() => this.resize()).observe(stage);
  }

  resize() {
    if (!this.canvas.width || !this.canvas.height) return;
    const width = Math.min(this.canvas.width, 256);
    const height = this.canvas.height;
    const fit = Math.min(this.stage.clientWidth / width, this.stage.clientHeight / height);
    const scale = this.scale === "native" ? Math.min(fit, 1)
      : this.scale === "integer" && fit >= 1 ? Math.floor(fit) : fit;
    this.canvas.style.width = width * scale + "px";
    this.canvas.style.height = height * scale + "px";
  }

  connect(token) {
    this.disconnect();
    this.token = token;
    this.request = new AbortController();
    this.run(this.request.signal);
  }

  disconnect() {
    this.request?.abort();
    this.request = null;
    this.blank();
    this.onStatus("Disconnected");
  }

  blank() {
    this.canvas.hidden = true;
    this.placeholder.hidden = false;
    for (const source of this.sources || []) source.stop();
    this.audioTime = 0;
  }

  async run(signal) {
    while (!signal.aborted) {
      try {
        this.onStatus("Connecting");
        const response = await fetch("/api/feed", {
          headers: {Authorization: "Bearer " + this.token}, signal, cache: "no-store"
        });
        if (!response.ok) throw Error("Stream unavailable (" + response.status + ")");
        this.onStatus("Connected · waiting for frames");
        await this.receive(response.body, signal);
      } catch (error) {
        if (!signal.aborted) this.onStatus(error.message);
      }
      if (!signal.aborted) {
        this.blank();
        await new Promise(resolve => setTimeout(resolve, 750));
      }
    }
  }

  async receive(body, signal) {
    let buffered = new Uint8Array();
    let frames = 0;
    let bytes = 0;
    let tick = performance.now();
    const reader = body.getReader();
    try {
      while (!signal.aborted) {
        const {done, value} = await reader.read();
        if (done || signal.aborted) break;
        bytes += value.length;
        const joined = new Uint8Array(buffered.length + value.length);
        joined.set(buffered);
        joined.set(value, buffered.length);
        let offset = 0;
        const header = new DataView(joined.buffer);
        while (offset + 4 <= joined.length && !signal.aborted) {
          const length = header.getUint32(offset);
          if (length > 2 * 1024 * 1024) throw Error("Invalid media packet size");
          if (offset + 4 + length > joined.length) break;
          if (length) {
            await this.render(joined.subarray(offset + 4, offset + 4 + length), signal);
            frames++;
          }
          offset += 4 + length;
        }
        buffered = joined.slice(offset);
        const elapsed = (performance.now() - tick) / 1000;
        if (!signal.aborted && elapsed >= 1) {
          this.onStatus(frames ? "Live" : "Connected · waiting for frames", {
            fps: frames / elapsed, bytes: bytes / elapsed
          });
          frames = bytes = 0;
          tick = performance.now();
        }
      }
    } finally {
      await reader.cancel().catch(() => {});
    }
  }

  async render(packet, signal) {
    const fields = new DataView(packet.buffer, packet.byteOffset, packet.byteLength);
    const width = fields.getUint16(0);
    const height = fields.getUint16(2);
    const rate = fields.getUint32(4);
    const channels = fields.getUint8(8);
    const end = 17 + fields.getUint32(13);
    const compressed = new Blob([packet.subarray(17, end)]);
    const pixels = await new Response(compressed.stream().pipeThrough(
      new DecompressionStream("deflate"))).arrayBuffer();
    if (signal.aborted) return;
    if (this.canvas.width !== width || this.canvas.height !== height) {
      this.canvas.width = width;
      this.canvas.height = height;
    }
    this.canvas.hidden = false;
    this.placeholder.hidden = true;
    this.resize();
    this.context.putImageData(new ImageData(new Uint8ClampedArray(pixels), width, height), 0, 0);
    this.playAudio(new DataView(packet.buffer, packet.byteOffset + end, packet.byteLength - end),
                   rate, channels);
  }

  async toggleAudio() {
    if (!this.audio) {
      this.audio = new AudioContext({latencyHint: "interactive"});
      this.gain = this.audio.createGain();
      this.analyser = this.audio.createAnalyser();
      this.analyser.fftSize = 1024;
      this.audioSamples = new Float32Array(this.analyser.fftSize);
      this.gain.connect(this.analyser).connect(this.audio.destination);
      this.sources = new Set();
      this.audioTime = 0;
    }
    this.muted = !this.muted;
    this.setVolume(this.volume);
    if (!this.muted) await this.audio.resume();
  }

  setVolume(volume) {
    this.volume = volume;
    if (this.gain) this.gain.gain.value = this.muted ? 0 : volume;
  }

  audioLevel() {
    if (!this.analyser || this.audio.state !== "running") return null;
    this.analyser.getFloatTimeDomainData(this.audioSamples);
    return Math.sqrt(this.audioSamples.reduce((sum, value) => sum + value ** 2, 0)
                     / this.audioSamples.length);
  }

  playAudio(pcm, rate, channels) {
    if (this.audio?.state !== "running" || !pcm.byteLength) return;
    const time = this.audio.currentTime;
    // Catch up after a stalled tab instead of accumulating stale audio.
    if (this.audioTime > time + .12) return;
    const frames = pcm.byteLength / (channels * 2);
    const buffer = this.audio.createBuffer(channels, frames, rate);
    for (let channel = 0; channel < channels; channel++) {
      const output = buffer.getChannelData(channel);
      for (let index = 0; index < frames; index++) {
        output[index] = pcm.getInt16((index * channels + channel) * 2, true) / 32768;
      }
    }
    const source = this.audio.createBufferSource();
    source.buffer = buffer;
    source.connect(this.gain);
    source.onended = () => this.sources.delete(source);
    this.sources.add(source);
    if (this.audioTime < time) this.audioTime = time + .026;
    source.start(this.audioTime);
    this.audioTime += buffer.duration;
  }
}
