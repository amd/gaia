// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import {
    hasGaiaBrowserCommand,
    matchBuiltinCommands,
    mergeWithBuiltinCommands,
} from '../builtinCommands';

const t = (key: string) => key;

describe('builtinCommands', () => {
    it('matches /gaia-browser by canonical name and /browser alias on desktop', () => {
        expect(matchBuiltinCommands('/', true, t).map((c) => c.name)).toEqual(['gaia-browser']);
        expect(matchBuiltinCommands('/ga', true, t).map((c) => c.name)).toEqual(['gaia-browser']);
        expect(matchBuiltinCommands('/br', true, t).map((c) => c.name)).toEqual(['gaia-browser']);
        expect(matchBuiltinCommands('/browser', true, t).map((c) => c.name)).toEqual(['gaia-browser']);
        expect(matchBuiltinCommands('/other', true, t)).toEqual([]);
    });

    it('hides desktop-only built-in commands outside the desktop app', () => {
        expect(matchBuiltinCommands('/gaia-browser', false, t)).toEqual([]);
        expect(matchBuiltinCommands('/browser', false, t)).toEqual([]);
    });

    it('detects /gaia-browser outside code spans', () => {
        expect(hasGaiaBrowserCommand('/gaia-browser')).toBe(true);
        expect(hasGaiaBrowserCommand('/gaia-browser open localhost:5173')).toBe(true);
        expect(hasGaiaBrowserCommand('check this with /GAIA-BROWSER!')).toBe(true);
        expect(hasGaiaBrowserCommand('use `/gaia-browser` in docs')).toBe(false);
        expect(hasGaiaBrowserCommand('open the browser')).toBe(false);
    });

    it('merges built-ins into the skill map without losing installed skills', () => {
        const merged = mergeWithBuiltinCommands(null, true, t);
        expect(merged.get('gaia-browser')?.name).toBe('gaia-browser');
    });
});
