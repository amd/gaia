// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// /llms.txt: the guide to GAIA for AI agents, and the link the landing page
// offers to paste into one. Content and rules: src/data/agent-docs.ts.

import type { APIRoute } from 'astro';
import { renderLlmsTxt } from '../data/agent-docs';
import { getStableRelease } from '../data/github';
import { getHubSkills } from '../data/hub';

export const GET: APIRoute = async () => {
  const stable = await getStableRelease();
  const release = { tag: stable.tag, version: stable.version };
  const body = renderLlmsTxt({ release, skills: await getHubSkills() });
  return new Response(body, { headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
};
