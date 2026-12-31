// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The download button's entrance. It waits, its space kept, while the headline
// settles and the intro types itself in; then it loads like a 90s installer: a
// dashed outline marches in, the fill arrives in blocks and the label blinks on.
// The header's Install button gets the same outline briefly, last. Hovering
// either brings the outline back and gives the starfield some thrust. Without JS, or with motion off, both are just there.

import { THRUST, type ThrustEventDetail } from './starfield';

/** The corner cut, as `.g-chamfer-btn` in global.css draws it. */
const CUT = 12;
const PAUSE_MS = 250; // between the intro ending and the outline starting
const ARRIVE_MS = 2000; // the whole entrance; matches g-btn-* in global.css
const HEADER_MS = 1600;
/** The button is never held back longer than this, whatever happened above it. */
const LATEST_MS = 12000;

/** The button's outline as SVG points, starting at the top-left cut. */
export const outline = (w: number, h: number, cut = CUT): string =>
  [[cut, 0], [w, 0], [w, h - cut], [w - cut, h], [0, h], [0, cut]].map((p) => p.join(',')).join(' ');

const still = () =>
  matchMedia('(prefers-reduced-motion: reduce)').matches || document.documentElement.dataset.motion === 'paused';

const SVG = 'http://www.w3.org/2000/svg';

/** Runs the marching outline on `btn`, replacing any already there. Returns its remover. */
function march(btn: HTMLElement): () => void {
  btn.querySelector('.g-btn-ants')?.remove();
  const { offsetWidth: w, offsetHeight: h } = btn;
  if (!w || !h) return () => {};
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('class', 'g-btn-ants');
  svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
  svg.setAttribute('aria-hidden', 'true');
  const edge = document.createElementNS(SVG, 'polygon');
  edge.setAttribute('points', outline(w, h));
  svg.append(edge);
  btn.append(svg);
  return () => svg.remove();
}

const thrust = (detail: ThrustEventDetail) => document.dispatchEvent(new CustomEvent(THRUST, { detail }));

/** Runs the outline and pushes the stars while a mouse is over `btn`. */
export function mountButtonHover(btn: HTMLElement): void {
  let off = () => {};
  btn.addEventListener('pointerenter', (e) => {
    if (e.pointerType !== 'mouse' || still()) return;
    off = march(btn);
    thrust({ on: true });
  });
  btn.addEventListener('pointerleave', () => {
    off();
    thrust({ on: false });
  });
  btn.addEventListener('click', () => {
    if (!still()) thrust({ on: false, kick: true });
  });
}

/**
 * Hides `buttons` until the returned function is called, then brings them in
 * and runs the outline round `last` for a moment.
 */
export function mountButtonArrival(buttons: HTMLElement[], last: HTMLElement | null): () => void {
  // A link straight to the download shows it at once.
  if (still() || location.hash) return () => {};

  let started = false;
  const timers: number[] = [];
  const after = (ms: number, fn: () => void) => timers.push(window.setTimeout(fn, ms));
  const wait = buttons.map((b) => b.parentElement ?? b);
  wait.forEach((el) => el.classList.add('g-btn-wait'));

  let shown = false;
  const showNow = () => {
    // Later hovers run their own outline; this must not take it away.
    if (shown) return;
    shown = started = true;
    timers.forEach(clearTimeout);
    wait.forEach((el) => el.classList.remove('g-btn-wait', 'g-btn-arrive'));
    buttons.forEach((b) => b.querySelector('.g-btn-ants')?.remove());
  };
  const start = () => {
    if (started) return;
    started = true;
    after(PAUSE_MS, () => {
      buttons.forEach((b) => march(b));
      wait.forEach((el) => el.classList.replace('g-btn-wait', 'g-btn-arrive'));
    });
    after(PAUSE_MS + ARRIVE_MS, () => {
      showNow();
      if (last && !last.matches(':hover')) {
        const off = march(last);
        window.setTimeout(off, HEADER_MS);
      }
    });
  };

  // Someone already reaching for it gets it immediately.
  for (const b of buttons) {
    b.addEventListener('focus', showNow, { once: true });
    b.addEventListener('pointerenter', showNow, { once: true });
  }
  document.addEventListener('gaia-motion', showNow, { once: true });
  after(LATEST_MS, showNow);
  return start;
}
