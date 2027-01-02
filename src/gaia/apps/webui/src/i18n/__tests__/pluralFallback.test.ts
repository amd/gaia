// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The phone runs on Hermes, which has no Intl.PluralRules on iOS: plurals then come from the CLDR table. */

import { afterEach, describe, expect, it, vi } from 'vitest';
import { pluralCategory } from '../../utils/plural.core';
import { stripIsolates, translateBare } from '../registry';

const LOCALES = ['en', 'de', 'es-419', 'pt-BR', 'ar'];
const COUNTS = Array.from({ length: 121 }, (_, n) => n);

afterEach(() => {
    vi.unstubAllGlobals();
});

describe('plural forms without Intl.PluralRules', () => {
    it('the table agrees with Intl.PluralRules for every shipped language', () => {
        for (const code of LOCALES) {
            const rules = new Intl.PluralRules(code);
            for (const n of COUNTS) expect([code, n, pluralCategory(code, n)]).toEqual([code, n, rules.select(n)]);
        }
    });

    it('picks the same message with and without Intl.PluralRules', () => {
        const withIntl = LOCALES.flatMap((code) => COUNTS.map((n) => translateBare(code, 'sidebar.matchCount.other', { n })));
        vi.stubGlobal('Intl', Object.assign(Object.create(Intl), { PluralRules: undefined }));
        const without = LOCALES.flatMap((code) => COUNTS.map((n) => translateBare(code, 'sidebar.matchCount.other', { n })));
        expect(without.map(stripIsolates)).toEqual(withIntl.map(stripIsolates));
    });
});
