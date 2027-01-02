// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Loaded as a file, not a blob: the app's Content-Security-Policy runs only its own scripts.
class GaiaMicFrames extends AudioWorkletProcessor {
  constructor({ processorOptions: { rate, frameSamples } }) {
    super();
    this.step = sampleRate / rate;
    this.t = 0; this.prev = 0; this.lp = 0;
    // One-pole low-pass near 7 kHz, so decimation doesn't fold hiss into speech.
    this.alpha = 1 - Math.exp(-2 * Math.PI * 7000 / sampleRate);
    this.frame = new Int16Array(frameSamples); this.n = 0;
    this.on = true;
    this.port.onmessage = (e) => { this.on = e.data === 'resume' ? true : e.data === 'pause' ? false : this.on; if (!this.on) this.n = 0; };
  }
  process(inputs) {
    const input = inputs[0];
    const ch = input && input[0];
    if (!ch || !this.on) return true;
    const x = new Float32Array(ch.length);
    for (let i = 0; i < ch.length; i++) { this.lp += this.alpha * (ch[i] - this.lp); x[i] = this.lp; }
    const at = (k) => (k < 0 ? this.prev : x[k]);
    while (this.t < x.length - 1) {
      const i = Math.floor(this.t), f = this.t - i;
      const v = at(i) + (at(i + 1) - at(i)) * f;
      const s = Math.max(-1, Math.min(1, v));
      this.frame[this.n++] = s < 0 ? s * 32768 : s * 32767;
      if (this.n === this.frame.length) {
        const out = this.frame; this.frame = new Int16Array(out.length); this.n = 0;
        this.port.postMessage(out.buffer, [out.buffer]);
      }
      this.t += this.step;
    }
    this.t -= x.length;
    this.prev = x[x.length - 1];
    return true;
  }
}
registerProcessor('gaia-mic-frames', GaiaMicFrames);
