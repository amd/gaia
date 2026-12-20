// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, describe, expect, it, vi } from 'vitest';
import { examplePath, formatShortcut, isMacPlatform, isWindowsPlatform } from '../platform';

afterEach(() => vi.restoreAllMocks());

describe('formatShortcut', () => {
    it('uses macOS symbols in menu order on a Mac', () => {
        expect(formatShortcut('Mod+Shift+O', true)).toBe('⇧⌘O');
        expect(formatShortcut('Mod+K', true)).toBe('⌘K');
        expect(formatShortcut('Mod+,', true)).toBe('⌘,');
        expect(formatShortcut('Shift+Enter', true)).toBe('⇧Enter');
        expect(formatShortcut('Esc', true)).toBe('Esc');
    });

    it('spells out Ctrl elsewhere', () => {
        expect(formatShortcut('Mod+Shift+O', false)).toBe('Ctrl+Shift+O');
        expect(formatShortcut('Mod+,', false)).toBe('Ctrl+,');
        expect(formatShortcut('Shift+Enter', false)).toBe('Shift+Enter');
    });

    it('rejects a modifier it cannot label on both platforms', () => {
        expect(() => formatShortcut('Cmd+X', true)).toThrow(/unknown modifier\(s\) Cmd/);
        expect(() => formatShortcut('Meta+X', false)).toThrow(/unknown modifier\(s\) Meta/);
    });

    it('detects the platform from the browser', () => {
        vi.spyOn(navigator, 'platform', 'get').mockReturnValue('MacIntel');
        expect(isMacPlatform()).toBe(true);
        expect(formatShortcut('Mod+B')).toBe('⌘B');
        vi.spyOn(navigator, 'platform', 'get').mockReturnValue('Win32');
        expect(isMacPlatform()).toBe(false);
        expect(formatShortcut('Mod+B')).toBe('Ctrl+B');
    });
});

describe('isWindowsPlatform', () => {
    it('matches only Windows platforms', () => {
        for (const win of ['Win32', 'Win64', 'Windows']) {
            vi.spyOn(navigator, 'platform', 'get').mockReturnValue(win);
            expect(isWindowsPlatform()).toBe(true);
        }
        for (const nonWin of ['MacIntel', 'Linux x86_64', 'Darwin', '']) {
            vi.spyOn(navigator, 'platform', 'get').mockReturnValue(nonWin);
            expect(isWindowsPlatform()).toBe(false);
        }
    });
});

describe('examplePath', () => {
    it('shows a path in the form this platform uses', () => {
        expect(examplePath('MacIntel')).toBe('/Users/you/Documents/a.pdf');
        expect(examplePath('Win32')).toBe('C:\\Users\\you\\Documents\\manual.pdf');
        expect(examplePath('Linux x86_64')).toBe('/home/you/Documents/manual.pdf');
    });
});
