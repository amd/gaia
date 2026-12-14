// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { allCallsFailed, consolidateSteps } from '../agentActivity.core';
import type { AgentStep } from '../../types';

const call = (id: number, success: boolean): AgentStep => ({
    id, type: 'tool', label: 'Using tool', tool: 'read_file', active: false, success, timestamp: id,
});

describe('allCallsFailed', () => {
    it('is true only when every call in the group failed', () => {
        expect(allCallsFailed(consolidateSteps([call(1, false), call(2, false)], false))).toBe(true);
        expect(allCallsFailed(consolidateSteps([call(1, false), call(2, true)], false))).toBe(false);
        expect(allCallsFailed([])).toBe(false);
    });
});
