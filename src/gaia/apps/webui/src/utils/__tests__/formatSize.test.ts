// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { formatSize } from '../format';

describe('formatSize', () => {
    it('shows a size just under a unit boundary in the next unit', () => {
        expect(formatSize(1024 * 1024 - 1)).toBe('1 MB');
        expect(formatSize(1024 ** 3 - 1)).toBe('1 GB');
        expect(formatSize(1023)).toBe('1023 B');
    });

    it('keeps sizes that round below the boundary in their own unit', () => {
        expect(formatSize(1048524)).toBe('1023.9 KB');
        expect(formatSize(1536)).toBe('1.5 KB');
        expect(formatSize(0)).toBe('0 B');
    });

    it('stays in GB past the largest unit', () => {
        expect(formatSize(1024 ** 4 - 1)).toBe('1024 GB');
    });
});
