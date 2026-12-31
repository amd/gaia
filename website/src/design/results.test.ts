// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { readFileSync } from 'node:fs';
import { describe, expect, it, vi } from 'vitest';
import { TASKS } from '../data/results';

describe('results page accessibility', () => {
  it('keeps each score paired with its model when the wide heading is hidden from readers', async () => {
    const fixture = JSON.parse(readFileSync(new URL('../../../tests/fixtures/github/releases.json', import.meta.url), 'utf8'));
    vi.stubGlobal('fetch', async (url: string) => Response.json(url.includes('/releases?') ? fixture.releases : fixture.repo));
    try {
      const { experimental_AstroContainer } = await import('astro/container');
      const Results = (await import('../pages/results.astro')).default;
      const container = await experimental_AstroContainer.create({ astroConfig: { site: 'https://amd-gaia.ai' } });
      const html = await container.renderToString(Results);
      const rows = [...html.matchAll(/<summary\b[^>]*class="g-task-cols[^"]*"[^>]*>([\s\S]*?)<\/summary>/g)];
      expect(rows).toHaveLength(TASKS.length);
      for (const [, row] of rows) {
        expect(row).not.toMatch(/aria-hidden="true"|md:hidden/);
        const names = [...row.matchAll(/<span [^>]*md:sr-only[^>]*>([^<]+)<\/span>/g)];
        expect(names.map((match) => match[1].trim())).toEqual(['Qwen4 35B', 'DeepSeek', 'Qwen3.5 2B']);
      }
      expect(html).toContain('g-head-blink');
      expect(html).toContain('g-head-still');
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('shows a still logo while the visitor has paused motion', () => {
    const css = readFileSync(new URL('./global.css', import.meta.url), 'utf8');
    expect(css).toMatch(
      /html\[data-motion='paused'\] \.g-head-blink,\s*html:not\(\[data-motion='paused'\]\) \.g-head-still\s*\{\s*display: none;/,
    );
  });
});
