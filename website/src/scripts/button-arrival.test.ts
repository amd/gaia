// Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

import { outline } from './button-arrival';

describe('the outline on the install buttons', () => {
  it('follows the two cut corners', () => {
    expect(outline(200, 50)).toBe('12,0 200,0 200,38 188,50 0,50 0,12');
  });

  it('cuts the corners by the same amount as the button itself', () => {
    const css = readFileSync('src/design/global.css', 'utf8');
    expect(css).toContain('polygon(12px 0, 100% 0, 100% calc(100% - 12px), calc(100% - 12px) 100%, 0 100%, 0 12px)');
  });
});
