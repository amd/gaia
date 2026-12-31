// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';

import { burstsFor } from './typewriter';

describe('the intro typing in', () => {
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
