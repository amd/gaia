// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// /sitemap.xml, which robots.txt points at. The Markdown copies stay out: they
// are alternates of the pages listed here, not pages of their own.

import type { APIRoute } from 'astro';
import { renderSitemap } from '../data/agent-docs';

export const GET: APIRoute = () =>
  new Response(renderSitemap(), { headers: { 'Content-Type': 'application/xml' } });
