// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The intro under the headline arrives like a page over a dial-up modem: in
// uneven bursts, behind a blinking red block cursor, once the headline has
// settled. The full text keeps its place from the start, so nothing below it
// moves, and links and screen readers have all of it throughout.

import { SCRAMBLE, hash } from './scramble';
import { ARRIVE_S, warpElapsed } from './starfield';

export interface Burst {
  /** Characters shown once this burst has landed. */
  shown: number;
  /** Milliseconds after the start. */
  at: number;
}

/** The bursts that deliver `length` characters: 1 to 6 at a time, with a stall now and then. */
export function burstsFor(length: number, seed: number): Burst[] {
  const out: Burst[] = [];
  let shown = 0;
  let at = 0;
  for (let i = 0; shown < length; i++) {
    shown = Math.min(length, shown + 1 + Math.floor(hash(i + seed, 1) * 6));
    out.push({ shown, at });
    at += 22 + hash(i + seed, 2) * 34 + (hash(i + seed, 3) > 0.92 ? 140 : 0);
  }
  return out;
}

/** Types `el` in, then calls `done`. Returns a stop function that shows the rest at once. */
export function mountTypewriter(el: HTMLElement, done: () => void = () => {}): () => void {
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches || document.documentElement.dataset.motion === 'paused';
  if (still || warpElapsed() >= ARRIVE_S || el.matches(':focus-within')) {
    done();
    return () => {};
  }

  // Each text node becomes its typed part and a transparent rest.
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  const nodes: Text[] = [];
  while (walker.nextNode()) nodes.push(walker.currentNode as Text);
  const parts = nodes.map((typed) => {
    const text = (typed.textContent ?? '').replace(/\s+/g, ' ');
    const rest = document.createElement('span');
    rest.className = 'g-type-rest';
    rest.textContent = text;
    typed.textContent = '';
    typed.after(rest);
    return { typed, rest, text };
  });
  const cursor = document.createElement('span');
  cursor.className = 'g-type-cursor';
  cursor.setAttribute('aria-hidden', 'true');
  parts[0].rest.before(cursor);

  const show = (count: number) => {
    let left = count;
    for (const p of parts) {
      const n = Math.min(p.text.length, Math.max(0, left));
      if (left > 0) p.rest.before(cursor);
      p.typed.textContent = p.text.slice(0, n);
      p.rest.textContent = p.text.slice(n);
      left -= p.text.length;
    }
  };

  const total = parts.reduce((sum, p) => sum + p.text.length, 0);
  const bursts = burstsFor(total, Math.floor(Math.random() * 1e6));
  let raf = 0;
  let start = 0;
  let next = 0;
  const frame = (now: number) => {
    if (!start && warpElapsed() >= ARRIVE_S * SCRAMBLE.settleAt) start = now;
    if (start) {
      const from = next;
      while (next < bursts.length && now - start >= bursts[next].at) next++;
      if (next > from) show(bursts[next - 1].shown);
    }
    if (next < bursts.length) raf = requestAnimationFrame(frame);
    else done();
  };
  const stop = () => {
    cancelAnimationFrame(raf);
    el.removeEventListener('focusin', stop);
    document.removeEventListener('gaia-motion', stop);
    show(total);
    done();
  };
  // A keyboard user can reach a link before its label has appeared.
  el.addEventListener('focusin', stop, { once: true });
  document.addEventListener('gaia-motion', stop, { once: true });
  raf = requestAnimationFrame(frame);
  return stop;
}
