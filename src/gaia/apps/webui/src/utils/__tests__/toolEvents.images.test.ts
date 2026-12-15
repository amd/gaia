// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { describe, expect, it } from 'vitest';
import { toolResultUpdates } from '../toolEvents.core';
import type { StreamEvent } from '../../types';

describe('toolResultUpdates images mapping', () => {
    it('maps non-empty event.images onto step.images', () => {
        const event = {
            type: 'tool_result',
            summary: 'Screenshot captured',
            success: true,
            images: ['/api/files/uploads/tool-1-1.png', '/api/files/uploads/tool-1-2.jpg'],
        } as StreamEvent;

        const updates = toolResultUpdates(event);
        expect(updates.images).toEqual([
            '/api/files/uploads/tool-1-1.png',
            '/api/files/uploads/tool-1-2.jpg',
        ]);
    });

    it('omits step.images when event.images is empty or absent', () => {
        expect(
            toolResultUpdates({ type: 'tool_result', summary: 'Done', success: true, images: [] } as StreamEvent).images
        ).toBeUndefined();
        expect(
            toolResultUpdates({ type: 'tool_result', summary: 'Done', success: true } as StreamEvent).images
        ).toBeUndefined();
    });
});
