// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { expect, it } from 'vitest';
import { formatTokens } from '../format';

it.each([
    [0, '0'], [812, '812'], [999.6, '1K'], [1200, '1.2K'], [12_400, '12.4K'], [32_000, '32K'],
    [999_940, '999.9K'], [999_960, '1M'], [3_100_000, '3.1M'],
])('formatTokens(%s) reads %s', (n, text) => {
    expect(formatTokens(n)).toBe(text);
});
