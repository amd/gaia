// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// /results.md: the results page as Markdown. The router serves it at /results to
// a client that asks for text/markdown (workers/website-router).

import type { APIRoute } from 'astro';
import { renderResultsMd } from '../data/agent-docs';

export const GET: APIRoute = () =>
  new Response(renderResultsMd(), { headers: { 'Content-Type': 'text/markdown; charset=utf-8' } });
