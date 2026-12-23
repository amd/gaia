// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { createHash } from 'crypto';
import { readFileSync } from 'fs';
import { resolve } from 'path';
import { describe, it, expect } from 'vitest';
import { LOOPBACK_BACKEND, desktopContentSecurityPolicy, withDesktopCsp } from '../desktopCsp';

const THEME = "document.documentElement.setAttribute('data-theme', 'dark');";
const PAGE = `<!DOCTYPE html>\n<html>\n<head>\n    <meta charset="UTF-8" />\n    <script>${THEME}</script>\n    <script type="module" src="./assets/app.js"></script>\n</head>\n<body></body>\n</html>`;

function directives(policy: string): Record<string, string[]> {
    return Object.fromEntries(
        policy
            .split(';')
            .map((p) => p.trim())
            .filter(Boolean)
            .map((p) => {
                const [name, ...values] = p.split(/\s+/);
                return [name, values];
            }),
    );
}

const sha = (s: string) => `'sha256-${createHash('sha256').update(s, 'utf8').digest('base64')}'`;

/** The directives `src/gaia/ui/csp.py` serves, read from its source. */
function servedDirectives(): Record<string, string[]> {
    const py = readFileSync(resolve(__dirname, '../../../../../ui/csp.py'), 'utf-8');
    const found = [...py.matchAll(/^\s*f?"([a-z-]+-(?:src|uri|action|ancestors)) ([^"]*)",\r?$/gm)];
    expect(found.length).toBeGreaterThan(5);
    return Object.fromEntries(found.map((m) => [m[1], m[2].split(/\s+/)]));
}

describe('desktop window policy', () => {
    const policy = directives(desktopContentSecurityPolicy(PAGE));

    it('lets images load only from the app, inline data and the local backend', () => {
        expect(policy['img-src']).toEqual(["'self'", 'data:', 'blob:', ...LOOPBACK_BACKEND]);
    });

    it.each(['default-src', 'script-src', 'img-src', 'connect-src', 'media-src'])('allows no remote site in %s', (name) => {
        for (const source of policy[name]) {
            expect(['http:', 'https:', '*', 'http://*', 'https://*']).not.toContain(source);
            if (/^https?:\/\//.test(source)) expect(LOOPBACK_BACKEND).toContain(source);
        }
    });

    it('runs only its own scripts and the inline theme script', () => {
        expect(policy['script-src']).toEqual(["'self'", sha(THEME)]);
        expect(policy['object-src']).toEqual(["'none'"]);
        expect(policy['frame-src']).toEqual(["'none'"]);
    });

    it('hashes a CRLF script as the browser parses it, with LF line ends', () => {
        const body = '\r\n    var t = 1;\r    var u = 2;\r\n';
        const csp = directives(desktopContentSecurityPolicy(`<meta charset="UTF-8"><script>${body}</script>`));
        expect(csp['script-src']).toEqual(["'self'", sha('\n    var t = 1;\n    var u = 2;\n')]);
    });

    it('matches the policy the backend serves, plus the local backend', () => {
        const served = servedDirectives();
        // A <meta> policy cannot set frame-ancestors; Chromium ignores it there.
        delete served['frame-ancestors'];
        // Script hashes are computed per page.
        delete served['script-src'];
        const desktop = { ...policy };
        delete desktop['script-src'];
        for (const name of ['img-src', 'connect-src', 'media-src']) {
            desktop[name] = desktop[name].filter((s) => !(LOOPBACK_BACKEND as readonly string[]).includes(s));
        }
        expect(desktop).toEqual(served);
    });
});

describe('withDesktopCsp', () => {
    it('puts the policy ahead of every script', () => {
        const html = withDesktopCsp(PAGE);
        const meta = html.indexOf('http-equiv="Content-Security-Policy"');
        expect(meta).toBeGreaterThan(html.indexOf('<meta charset'));
        expect(meta).toBeLessThan(html.indexOf('<script'));
    });

    it('fails the build when the page has no charset tag to anchor it', () => {
        expect(() => withDesktopCsp('<html><head><script>x</script></head></html>')).toThrow(/meta charset/);
    });

    it("covers the app page's inline theme script", () => {
        const index = readFileSync(resolve(__dirname, '../../../index.html'), 'utf-8');
        expect(directives(desktopContentSecurityPolicy(index))['script-src']).toHaveLength(2);
    });
});
