// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createHash } from 'crypto';
import type { Plugin } from 'vite';
import directives from '../../../../ui/csp.json' with { type: 'json' };

/**
 * The desktop app loads the built page from `file://`, where no server sets a
 * Content-Security-Policy header, so the build writes one into a `<meta>` tag.
 * It is the policy `src/gaia/ui/csp.py` serves, plus the loopback backend the
 * desktop app talks to on a port picked at launch (see `utils/apiBase.ts`).
 * When the backend serves this page, its header applies as well and the
 * stricter of the two wins.
 */
export const LOOPBACK_BACKEND = [
    'http://127.0.0.1:*',
    'http://localhost:*',
    'https://127.0.0.1:*',
    'https://localhost:*',
] as const;

const INLINE_SCRIPT_RE = /<script\b(?![^>]*\bsrc\s*=)[^>]*>([\s\S]*?)<\/script\s*>/gi;

const CHARSET_META_RE = /<meta\s+charset=["']?[\w-]+["']?\s*\/?>/i;

// HTML parsing turns CRLF and lone CR into LF before the browser hashes a script.
const parsedNewlines = (text: string) => text.replace(/\r\n?/g, '\n');

function scriptHashes(html: string): string[] {
    return [...html.matchAll(INLINE_SCRIPT_RE)].map(
        (m) => `'sha256-${createHash('sha256').update(parsedNewlines(m[1]), 'utf8').digest('base64')}'`,
    );
}

/** The policy for *html*, allowing only the inline scripts it contains. */
export function desktopContentSecurityPolicy(html: string): string {
    return Object.entries(directives)
        // Chromium ignores frame-ancestors in a meta tag.
        .filter(([name]) => name !== 'frame-ancestors')
        .map(([name, sources]) => {
            if (name === 'script-src') return [name, ...sources, ...scriptHashes(html)].join(' ');
            if (['img-src', 'connect-src', 'media-src'].includes(name)) {
                return [name, ...sources, ...LOOPBACK_BACKEND].join(' ');
            }
            return [name, ...sources].join(' ');
        })
        .join('; ');
}

/** *html* with the policy as the first tag after its charset, ahead of any script. */
export function withDesktopCsp(html: string): string {
    const charset = CHARSET_META_RE.exec(html);
    if (!charset) throw new Error('index.html has no <meta charset> to place the Content-Security-Policy after');
    const tag = `<meta http-equiv="Content-Security-Policy" content="${desktopContentSecurityPolicy(html)}" />`;
    const at = charset.index + charset[0].length;
    return `${html.slice(0, at)}\n    ${tag}${html.slice(at)}`;
}

/** Vite plugin: write the policy into the built index.html (the dev server keeps none). */
export function desktopCspPlugin(): Plugin {
    return {
        name: 'gaia-desktop-csp',
        apply: 'build',
        transformIndexHtml: { order: 'post', handler: withDesktopCsp },
    };
}
