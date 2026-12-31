// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The GitHub README and the landing page make the same claims in the same words.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import { DEMOS, HEADLINE, SUMMARY, WHY, YOUR_PC } from './site';

const plain = (text: string) => text.replace(/\*\*|\u2122/g, '').replace(/\s+/g, ' ');
const readme = plain(readFileSync(fileURLToPath(new URL('../../../README.md', import.meta.url)), 'utf8'));

describe('README.md', () => {
  it('opens with the headline and summary of the landing page', () => {
    expect(readme).toContain(plain(`AMD GAIA: ${HEADLINE.lead.replace(/^An/, 'an')} ${HEADLINE.accent}`));
    expect(readme).toContain(plain(SUMMARY));
  });

  it('gives the same reasons to pick GAIA', () => {
    for (const reason of WHY.items) expect(readme, reason.title).toContain(plain(reason.title));
  });

  it('gives the same model, download and limits for each PC', () => {
    for (const t of YOUR_PC.tiers) {
      expect(readme, t.pc).toContain(plain(`| ${t.pc} | ${t.model} | ${t.download} | ${t.gets} |`));
    }
  });

  it('links the same demos, and says what PC they ran on', () => {
    expect(readme).toContain(plain(DEMOS.body));
    for (const demo of DEMOS.items) expect(readme).toContain(demo.video);
  });
});
