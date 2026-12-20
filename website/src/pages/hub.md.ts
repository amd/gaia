// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// /hub.md: the skills page as Markdown. The router serves it at /hub to a
// client that asks for text/markdown (workers/website-router).

import type { APIRoute } from 'astro';
import { renderHubMd } from '../data/agent-docs';
import { getHubSkills } from '../data/hub';

export const GET: APIRoute = async () =>
  new Response(renderHubMd({ skills: await getHubSkills() }), {
    headers: { 'Content-Type': 'text/markdown; charset=utf-8' },
  });
