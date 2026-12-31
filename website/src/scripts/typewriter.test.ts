// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, expect, it, vi } from 'vitest';

import { burstsFor, mountTypewriter } from './typewriter';

// The headline has just started moving, so the intro is still blank.
vi.mock('./starfield', () => ({ ARRIVE_S: 3.3, warpElapsed: () => 0 }));

describe('the intro typing in', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('reveals link text when focus arrives before the first frame', () => {
    const el = new EventTarget() as HTMLElement;
    el.matches = () => false;
    const label = { textContent: 'Install it', after: vi.fn() };
    const nextNode = vi.fn().mockReturnValueOnce(true);
    vi.stubGlobal('document', Object.assign(new EventTarget(), {
      documentElement: { dataset: {} },
      createTreeWalker: () => ({ nextNode, currentNode: label }),
      createElement: () => ({ before: vi.fn(), setAttribute: vi.fn() }),
    }));
    vi.stubGlobal('NodeFilter', { SHOW_TEXT: 4 });
    vi.stubGlobal('matchMedia', () => ({ matches: false }));
    vi.stubGlobal('requestAnimationFrame', () => 42);
    vi.stubGlobal('cancelAnimationFrame', vi.fn());

    const done = vi.fn();
    mountTypewriter(el, done);
    expect(label.textContent).toBe('');
    el.dispatchEvent(new Event('focusin'));
    expect(label.textContent).toBe('Install it');
    expect(cancelAnimationFrame).toHaveBeenCalledWith(42);
    // The download button waits for this.
    expect(done).toHaveBeenCalled();
  });

  it('delivers every character, in order, within a few seconds', () => {
    for (let seed = 0; seed < 200; seed++) {
      const bursts = burstsFor(160, seed);
      expect(bursts.at(-1)?.shown).toBe(160);
      expect(bursts[0].at).toBe(0);
      for (let i = 1; i < bursts.length; i++) {
        expect(bursts[i].shown).toBeGreaterThan(bursts[i - 1].shown);
        expect(bursts[i].at).toBeGreaterThan(bursts[i - 1].at);
      }
      expect(bursts.at(-1)!.at).toBeLessThan(6000);
    }
  });

  it('arrives in uneven bursts', () => {
    const sizes = burstsFor(160, 1).map((b, i, all) => b.shown - (all[i - 1]?.shown ?? 0));
    expect(new Set(sizes).size).toBeGreaterThan(2);
  });
});
