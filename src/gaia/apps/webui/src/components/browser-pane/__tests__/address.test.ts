// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { normalizeAddress, shownAddress } from '../address';

describe('normalizeAddress', () => {
    it.each([
        ['example.com', 'https://example.com/'],
        ['  example.com/docs?q=1  ', 'https://example.com/docs?q=1'],
        ['sub.example.co.uk:8443/x', 'https://sub.example.co.uk:8443/x'],
        ['https://example.com', 'https://example.com'],
        ['http://example.com/plain', 'http://example.com/plain'],
        ['localhost:5173', 'http://localhost:5173/'],
        ['localhost', 'http://localhost/'],
        ['app.localhost:3000/settings', 'http://app.localhost:3000/settings'],
        ['127.0.0.1:8000', 'http://127.0.0.1:8000/'],
        ['127.4.5.6', 'http://127.4.5.6/'],
        ['[::1]:4000', 'http://[::1]:4000/'],
        ['192.168.1.20', 'https://192.168.1.20/'],
        ['file:///etc/hosts', 'file:///etc/hosts'],
        ['javascript:alert(1)', 'javascript:alert(1)'],
    ])('%s loads %s', (typed, url) => {
        expect(normalizeAddress(typed)).toBe(url);
    });

    it.each([[''], ['   '], ['two words'], ['intranet'], ['http//broken']])('%j is not a web address', (typed) => {
        expect(normalizeAddress(typed)).toBeNull();
    });
});

describe('shownAddress', () => {
    it.each([
        ['https://example.com/', 'example.com'],
        ['https://example.com/docs/?q=1#top', 'example.com/docs/?q=1#top'],
        ['http://localhost:5173/', 'localhost:5173'],
        ['http://127.0.0.1:18234/todo_list.html', '127.0.0.1:18234/todo_list.html'],
        ['http://example.com/', 'http://example.com/'],
        ['gaia-page://0123abcd/my%20site/todo%20list.html', 'todo list.html'],
        ['gaia-page://0123abcd/%FF', 'gaia-page://0123abcd/%FF'],
        ['about:blank', 'about:blank'],
        ['', ''],
    ])('%s shows as %s', (address, shown) => {
        expect(shownAddress(address)).toBe(shown);
    });
});
