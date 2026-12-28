// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { nextRunLine } from '../scheduleText';

const NOW = new Date('2026-03-06T12:00:00Z');

describe('nextRunLine', () => {
    it('says a time still to come is next', () => {
        expect(nextRunLine('2026-03-06T15:00:00Z', NOW)).toMatch(/^Next: /);
    });

    it('says a passed time is due, never next', () => {
        const line = nextRunLine('2026-03-06T10:00:00Z', NOW);
        expect(line).toMatch(/^Due .*2h ago/);
        expect(line).not.toContain('Next');
    });
});
