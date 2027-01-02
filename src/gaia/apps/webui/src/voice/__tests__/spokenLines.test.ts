// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import controller from '../controller.ts?raw';
import { tEn } from '../../i18n/useT';

// The server speaks only the first sentence of a status line; the yes/no question goes whole.
describe('voice mode: what GAIA says on its own', () => {
    const keys = [...controller.matchAll(/\b(?:say|announce)\('(voice\.\w+)'/g)]
        .map((m) => m[1] as Parameters<typeof tEn>[0]).filter((key) => key !== 'voice.askYesNo');

    it('finds the lines', () => {
        expect(keys).toEqual(expect.arrayContaining(['voice.question', 'voice.stillWaiting', 'voice.standbyOn']));
    });

    it.each([...new Set(keys)])('says all of %s', (key) => {
        expect(tEn(key)).not.toMatch(/[.!?…]+["')\]]*\s+\S/);
    });
});
