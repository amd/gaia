// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';

import { AGENT_GUIDE, AGENT_PROMPT } from '../data/site';

async function render(id: string): Promise<string> {
  const { experimental_AstroContainer } = await import('astro/container');
  const AgentPrompt = (await import('./AgentPrompt.astro')).default;
  const container = await experimental_AstroContainer.create();
  return container.renderToString(AgentPrompt, { props: { id } });
}

describe('AgentPrompt.astro', () => {
  it('renders the live guide and a visible copy action', async () => {
    const html = await render('agent-prompt');

    expect(html).toContain('id="agent-prompt"');
    expect(html).toContain('aria-labelledby="agent-prompt-title"');
    expect(html).toContain(`href="${AGENT_GUIDE}"`);
    expect(html).toContain('data-copy-agent-prompt');
    expect(html).toContain('aria-label="Copy the prompt"');
    expect(html).toMatch(/data-copy-label[^>]*>Copy</);
  });

  it('supports independent section and title IDs', async () => {
    const html = await render('second-prompt');

    expect(html).toContain('id="second-prompt"');
    expect(html).toContain('id="second-prompt-title"');
    expect(html).toContain('aria-labelledby="second-prompt-title"');
  });

  it('keeps the prompt selectable and exposes live copy status', async () => {
    const html = await render('agent-prompt');

    expect(html).toContain(AGENT_PROMPT);
    expect(html).toContain('data-agent-prompt');
    expect(html).not.toContain('tabindex="0"');
    expect(html).not.toContain('role="region"');
    expect(html).toContain('role="status"');
    expect(html).toContain('aria-live="polite"');
    expect(html).toContain('aria-atomic="true"');
  });
});
