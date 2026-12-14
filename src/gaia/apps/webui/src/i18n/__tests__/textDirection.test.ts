// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { dominantDirection } from '../textDirection.core';

describe('dominantDirection', () => {
    it('is rtl for an Arabic-majority line, even one that starts with a product name', () => {
        expect(dominantDirection('وجدت أربع فواتير من الأسبوع الماضي')).toBe('rtl');
        expect(dominantDirection('GAIA يعمل على جهازك المحلي بدون إنترنت')).toBe('rtl');
    });

    it('is ltr for an English-majority line that starts with an Arabic word', () => {
        expect(dominantDirection('مرحبا, which is hello in Arabic.')).toBe('ltr');
    });

    it('is auto when neither side has a clear majority', () => {
        expect(dominantDirection('مرحبا hello')).toBe('auto');
    });

    it('ignores digits, punctuation and spaces', () => {
        expect(dominantDirection('مرحبا 12345 67890 !!! ... hi')).toBe('rtl');
        expect(dominantDirection('1234 567 !?')).toBe('auto');
    });

    it('is auto for an empty string', () => {
        expect(dominantDirection('')).toBe('auto');
    });
});
