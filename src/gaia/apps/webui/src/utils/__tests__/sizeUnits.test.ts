// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// @vitest-environment node

import { describe, expect, it } from 'vitest';
import {
    binaryGbToDecimalGb, bytesToDecimalGb, decimalGbToBinaryGb, formatBinaryFitGb, formatBinaryGbNumber,
    formatBinarySize, formatDecimalBytes, formatDecimalGbAsBinary, formatDecimalSize, formatWholeDecimalGb,
    GB_PER_GIB, totalMemoryBinary,
} from '../sizeUnits.core';

const GIB = 1024 ** 3;

describe('size units', () => {
    it('keeps the two GB counts apart', () => {
        expect(bytesToDecimalGb(1e9)).toBe(1);
        expect(GB_PER_GIB).toBeCloseTo(1.073741824, 9);
        expect(binaryGbToDecimalGb(1)).toBeCloseTo(1.073741824, 9);
        expect(decimalGbToBinaryGb(GB_PER_GIB)).toBeCloseTo(1, 9);
        expect(decimalGbToBinaryGb(137.4)).toBeCloseTo(128, 1);
    });

    it('shows zero, fractional and large decimal GB figures for file and download sizes', () => {
        expect(formatDecimalSize(0)).toBe('0.0 GB');
        expect(formatDecimalSize(0.4)).toBe('400 MB');
        expect(formatDecimalSize(23.3)).toBe('23.3 GB');
        expect(formatDecimalSize(1500)).toBe('1.5 TB');
        expect(formatDecimalBytes(0)).toBe('0.0 GB');
        expect(formatDecimalBytes(0.4e9)).toBe('400 MB');
        expect(formatDecimalBytes(1500e9)).toBe('1.5 TB');
        // The same 128 GiB in bytes is 137.4 decimal GB as a file size.
        expect(formatDecimalBytes(128 * GIB)).toBe('137.4 GB');
        expect(formatWholeDecimalGb(251.4)).toBe('251 GB');
    });

    it('shows memory in binary GB, zero, fractional and large', () => {
        expect(formatBinaryGbNumber(0)).toBe('0.0');
        expect(formatBinaryGbNumber(0.4e9)).toBe('0.4');
        // Exactly 1 GiB is 1.0 binary GB.
        expect(formatBinaryGbNumber(GIB)).toBe('1.0');
        expect(formatBinaryGbNumber(128 * GIB)).toBe('128.0');
        expect(formatBinarySize(0)).toBe('0.0 GB');
        expect(formatBinarySize(0.4)).toBe('410 MB');
        expect(formatBinarySize(128)).toBe('128.0 GB');
        expect(formatBinarySize(1500)).toBe('1.5 TB');
    });

    it('converts backend decimal memory figures for binary display', () => {
        expect(formatDecimalGbAsBinary(103.1)).toBe('96.0 GB');
        expect(formatDecimalGbAsBinary(137.4)).toBe('128.0 GB');
        expect(formatBinaryFitGb(103.1)).toBe('96.0 GB');
        expect(formatBinaryFitGb(0)).toBe('0.0 GB');
    });

    it('reads Lemonade installed memory in GiB as binary GB, with a decimal OS fallback', () => {
        expect(totalMemoryBinary('128.00 GB', null)).toBe('128.0 GB');
        expect(totalMemoryBinary(null, 137.4)).toBe('128.0 GB');
        expect(totalMemoryBinary(null, null)).toBeNull();
        expect(totalMemoryBinary('unknown', null)).toBe('unknown');
    });
});
