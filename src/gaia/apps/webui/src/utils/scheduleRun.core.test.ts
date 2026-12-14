// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { parseScheduleRunMarker } from './scheduleRun.core';

describe('parseScheduleRunMarker', () => {
    it('reads the run number and time', () => {
        expect(parseScheduleRunMarker('[schedule-run] Run #3 · 2026-11-12 09:00 UTC')).toEqual({ n: '3', time: '2026-11-12 09:00 UTC' });
    });
    it('ignores any other message', () => {
        expect(parseScheduleRunMarker('[schedule-run] later')).toBeNull();
        expect(parseScheduleRunMarker('hello')).toBeNull();
    });
});
