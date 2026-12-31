// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// What the release-candidate entry RENDERS. pickReleaseCandidate decides
// whether there is a candidate (src/data/github.test.ts); this proves the
// markup then stays quiet — nothing at all without one, and collapsed with one.

import { describe, expect, it } from 'vitest';

import type { ReleaseCandidate as Candidate } from '../data/github';

const CANDIDATE: Candidate = {
  tag: 'v0.25.0-rc1',
  version: '0.25.0',
  htmlUrl: 'https://github.com/amd/gaia/releases/tag/v0.25.0-rc1',
  downloads: [
    {
      label: 'Windows — desktop app (.exe)',
      url: 'https://github.com/amd/gaia/releases/download/v0.25.0-rc1/gaia-agent-ui-0.25.0-rc.1-x64-setup.exe',
      sizeBytes: 120 * 1024 * 1024,
    },
  ],
};

async function render(candidate: Candidate | null): Promise<string> {
  const { experimental_AstroContainer } = await import('astro/container');
  const ReleaseCandidate = (await import('./ReleaseCandidate.astro')).default;
  const container = await experimental_AstroContainer.create();
  return container.renderToString(ReleaseCandidate, { props: { candidate } });
}

describe('ReleaseCandidate.astro', () => {
  it('renders nothing when there is no candidate', async () => {
    expect((await render(null)).trim()).toBe('');
  });

  it('renders one collapsed entry with the downloads and both install commands', async () => {
    const html = await render(CANDIDATE);

    expect(html.match(/<details/g)).toHaveLength(1);
    // Collapsed: `open` would put it on equal footing with the stable downloads.
    expect(html).not.toMatch(/<details[^>]*\sopen[\s>=]/);
    expect(html).toMatch(/v0\.25\.0-rc1<\/span>\s*<span[^>]*>release candidate<span[^>]*>: try it early<\/span><\/span>/);

    expect(html).toContain(`href="${CANDIDATE.downloads[0].url}"`);
    expect(html).toContain(`href="${CANDIDATE.htmlUrl}"`);
    expect(html).toContain('pip install amd-gaia==0.25.0rc1');
    expect(html).toContain('npm i -g @amd-gaia/agent-ui@0.25.0-rc.1');
  });

  it('copies the selected candidate even if the package registries have moved on', async () => {
    const html = await render({ ...CANDIDATE, tag: 'v0.28.3-rc17', version: '0.28.3', downloads: [] });
    for (const command of ['pip install amd-gaia==0.28.3rc17', 'npm i -g @amd-gaia/agent-ui@0.28.3-rc.17']) {
      expect(html).toContain(`>${command}</code>`);
      expect(html).toContain(`data-copy="${command}"`);
    }
    expect(html).not.toContain('--pre');
    expect(html).not.toContain('@next');
  });

  // It sits right under the stable download, so it must read as a line, never
  // as a second primary button.
  it('keeps the summary a small orange-edged line, not a button', async () => {
    const summary = (await render(CANDIDATE)).match(/<summary[^>]*>/)?.[0] ?? '';
    expect(summary).toContain('text-g-muted');
    expect(summary).toContain('text-[13px]');
    expect(summary).toContain('border-g-rc-dim');
    expect(summary).not.toContain('g-btn');
    expect(summary).not.toContain('g-label');
  });

  it('leaves out the download list when the release has no installers', async () => {
    const html = await render({ ...CANDIDATE, downloads: [] });
    expect(html).not.toContain('<ul');
    expect(html).toContain(`href="${CANDIDATE.htmlUrl}"`);
  });
});
