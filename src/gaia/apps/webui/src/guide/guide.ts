// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import bundle from './guide.generated.json';

/** One piece of a guide page, as util/build_app_guide.py cuts it from the docs. */
export interface GuideBlock {
    type: string;
    md?: string;
    level?: number;
    text?: string;
    id?: string;
    title?: string;
    href?: string;
    icon?: string;
    caption?: string;
    cols?: number;
    kind?: string;
    src?: string;
    poster?: string;
    alt?: string;
    width?: number;
    children?: GuideBlock[];
}

export interface GuidePage {
    /** '' for the overview, else the page's path under guides/agent-ui. */
    id: string;
    title: string;
    heading: string;
    description: string;
    blocks: GuideBlock[];
}

export const GUIDE = bundle as { source: string; pages: GuidePage[] };

export const DOCS_SITE = 'https://amd-gaia.ai/docs';
const ROOT = '/guides/agent-ui';

/** The same page on the docs site. */
export function guideHref(page: string, anchor?: string): string {
    return `${DOCS_SITE}${ROOT}${page ? `/${page}` : ''}${anchor ? `#${anchor}` : ''}`;
}

export type GuideLink = { kind: 'page'; page: string; anchor?: string } | { kind: 'external'; url: string };

/** Where a link in the guide goes: a page of the bundled guide, or a site opened outside the app. */
export function resolveGuideLink(href: string, current = ''): GuideLink {
    if (href.startsWith('#')) return { kind: 'page', page: current, anchor: href.slice(1) || undefined };
    if (href === ROOT || href.startsWith(`${ROOT}/`) || href.startsWith(`${ROOT}#`)) {
        const [path, anchor] = href.slice(ROOT.length).split('#', 2);
        const page = path.replace(/^\//, '');
        if (GUIDE.pages.some((p) => p.id === page)) return { kind: 'page', page, anchor: anchor || undefined };
    }
    if (href.startsWith('/')) return { kind: 'external', url: `${DOCS_SITE}${href}` };
    return { kind: 'external', url: href };
}
