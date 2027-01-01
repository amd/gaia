// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The GitHub README and the landing page make the same claims in the same words.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import { AGENT_PROMPT, DEMOS, IMPORT_SKILLS, HEADLINE, NATIVE_AGENT, RECOMMENDED_PC, SUMMARY, WHY, YOUR_PC } from './site';

const plain = (text: string) => text.replace(/\*\*|\u2122/g, '').replace(/\s+/g, ' ');
const readme = plain(readFileSync(fileURLToPath(new URL('../../../README.md', import.meta.url)), 'utf8'));

describe('README.md', () => {
  it('opens with the headline and summary of the landing page', () => {
    expect(readme).toContain(plain(`AMD GAIA: ${HEADLINE.lead.replace(/^An/, 'an')} ${HEADLINE.accent}`));
    expect(readme).toContain(plain(SUMMARY));
  });

  it('gives the same reasons to pick GAIA', () => {
    // A README reason may be shorter than the site's, never different.
    for (const reason of WHY.items) {
      const row = readme.split(`| ${plain(reason.title)} | `)[1]?.split(' |')[0].replace(/ \[.*$/, '');
      expect(row, reason.title).toBeTruthy();
      expect(plain(reason.body), reason.title).toContain(row);
    }
  });

  it('gives the same model, download and limits for each PC', () => {
    for (const t of YOUR_PC.tiers) {
      expect(readme, t.pc).toContain(plain(`| ${t.pc} | ${t.model} | ${t.mode} | ${t.download} | ${t.good} |`));
    }
  });

  it('reports the same measured start-up time and test conditions', () => {
    const start = NATIVE_AGENT.stats.find((stat) => stat.label.includes('start-up'));
    expect(start).toBeDefined();
    expect(start?.label).toMatch(/median.*windows/i);
    expect(NATIVE_AGENT.note).toContain('listing tools with a warm cache');
    expect(readme).toContain(`| Start-up | ${start?.value} to list tools on one Windows PC with a warm cache (median) |`);
  });

  it('recommends the same hardware', () => {
    for (const r of RECOMMENDED_PC.items) {
      expect(readme, r.pc).toContain(plain(`| ${r.label} | ${r.pc} | ${r.body.replace(/\.$/, '')}`));
    }
  });

  it('gives the same prompt and skill commands', () => {
    expect(readme).toContain(AGENT_PROMPT);
    for (const p of IMPORT_SKILLS.paths) expect(readme).toContain(p.code);
  });

  it('links the same demos, and says what PC they ran on', () => {
    expect(readme).toContain(plain(DEMOS.body));
    for (const demo of DEMOS.items) {
      expect(readme).toContain(demo.video);
      expect(readme).toContain(plain(demo.madeWith));
    }
  });
});
