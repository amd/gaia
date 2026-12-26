// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { expect, it } from 'vitest';

import { AGENT_PROMPT } from '../data/site';

it('renders a linkable, selectable prompt before clipboard support loads', async () => {
  const { experimental_AstroContainer } = await import('astro/container');
  const AgentPrompt = (await import('./AgentPrompt.astro')).default;
  const container = await experimental_AstroContainer.create();
  const html = await container.renderToString(AgentPrompt);

  expect(html).toContain('id="agent-prompt"');
  expect(html).toContain('href="/llms.txt"');
  expect(html).toContain(`data-agent-prompt>${AGENT_PROMPT}</p>`);
  expect(html).toMatch(/<button[^>]*data-copy-agent-prompt[^>]*hidden[^>]*>.*Copy prompt/s);
  expect(html).toContain('role="status"');
});
