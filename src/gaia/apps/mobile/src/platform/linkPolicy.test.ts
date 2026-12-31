// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { checkLink, isLoopbackLink } from './linkPolicy';

describe('checkLink', () => {
    it.each(['https://amd-gaia.ai/docs', 'HTTP://example.com/a?b=c', 'mailto:me@example.com', '  https://example.com  '])('allows %s', (url) => {
        expect(checkLink(url).allowed).toBe(true);
    });

    it.each([
        ['file:///C:/Windows/System32/calc.exe', 'file'],
        ['smb://host/share/x.exe', 'smb'],
        ['javascript:alert(1)', 'javascript'],
        ['java\nscript:alert(1)', 'javascript'],
        ['data:text/html,<script>1</script>', 'data'],
        ['gaia://pair?code=1', 'gaia'],
        ['tel:+15551234', 'tel'],
        ['https:evil', 'https'],
        ['//host/share/x.exe', null],
        ['/Windows/System32/calc.exe', null],
        ['', null],
    ])('refuses %j', (url, scheme) => {
        expect(checkLink(url)).toEqual({ allowed: false, scheme });
    });
});

describe('isLoopbackLink', () => {
    it.each([
        'http://127.0.0.1:8123/callback',
        'http://localhost/start',
        'HTTPS://LocalHost:9000',
        'http://127.1.2.3?x=1',
        'http://[::1]:8000/',
        'https://acme.example/authorize?client=1&redirect_uri=http%3A%2F%2Flocalhost%3A8123%2Fdone',
    ])('is the PC itself: %s', (url) => expect(isLoopbackLink(url)).toBe(true));

    it.each([
        'https://acme.example/device',
        'https://localhost.acme.example/',
        'https://acme.example/?next=localhost',
        'https://acme.example/authorize?redirect_uri=https%3A%2F%2Facme.example%2Fdone',
        '',
    ])('opens on the phone: %s', (url) => expect(isLoopbackLink(url)).toBe(false));
});
