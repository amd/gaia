// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// /index.md: the landing page as Markdown. The router serves it at / to a
// client that asks for text/markdown (workers/website-router).

import type { APIRoute } from 'astro';
import { renderIndexMd } from '../data/agent-docs';
import { getStableRelease } from '../data/github';

export const GET: APIRoute = async () => {
  const stable = await getStableRelease();
  const release = { tag: stable.tag, version: stable.version };
  return new Response(renderIndexMd({ release }), {
    headers: { 'Content-Type': 'text/markdown; charset=utf-8' },
  });
};
