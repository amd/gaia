// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Loaded as a file, not a blob: the app's Content-Security-Policy runs only its own scripts.
class GaiaSpeech extends AudioWorkletProcessor {
  constructor({ processorOptions: { rate, jitterSamples } }) {
    super();
    this.step = rate / sampleRate;
    this.jitter = jitterSamples;
    this.chunks = []; this.pos = 0; this.buffered = 0;
    this.playing = false; this.ending = false; this.played = 0; this.lastReport = 0;
    this.port.onmessage = (e) => {
      const m = e.data;
      if (m.type === 'push') { this.chunks.push(m.samples); this.buffered += m.samples.length; this.ending = false; }
      else if (m.type === 'end') { this.ending = true; }
      else if (m.type === 'flush') { this.chunks = []; this.pos = 0; this.buffered = 0; this.playing = false; this.ending = false; this.port.postMessage({ type: 'idle', played: this.played }); }
    };
  }
  sample(k) {
    let i = 0;
    while (i < this.chunks.length && k >= this.chunks[i].length) { k -= this.chunks[i].length; i++; }
    return i < this.chunks.length ? this.chunks[i][k] : 0;
  }
  process(_inputs, outputs) {
    const out = outputs[0][0];
    if (!this.playing && (this.buffered >= this.jitter || (this.ending && this.buffered > 0))) this.playing = true;
    if (!this.playing) { out.fill(0); return true; }
    for (let j = 0; j < out.length; j++) {
      if (this.buffered - this.pos < 2) { out.fill(0, j); break; }
      const i = Math.floor(this.pos), f = this.pos - i;
      const a = this.sample(i), b = this.sample(i + 1);
      out[j] = a + (b - a) * f;
      this.pos += this.step;
    }
    const whole = Math.floor(this.pos);
    let drop = whole;
    while (this.chunks.length && drop >= this.chunks[0].length) { drop -= this.chunks[0].length; this.buffered -= this.chunks[0].length; this.played += this.chunks[0].length; this.chunks.shift(); }
    this.pos -= whole - drop;
    if (this.buffered - this.pos < 2) {
      this.played += Math.max(0, this.buffered);
      this.chunks = []; this.pos = 0; this.buffered = 0; this.playing = false;
      this.port.postMessage({ type: 'idle', played: this.played });
    } else if (currentTime - this.lastReport > 0.05) {
      this.lastReport = currentTime;
      this.port.postMessage({ type: 'progress', played: this.played + Math.floor(this.pos) });
    }
    return true;
  }
}
registerProcessor('gaia-speech', GaiaSpeech);
