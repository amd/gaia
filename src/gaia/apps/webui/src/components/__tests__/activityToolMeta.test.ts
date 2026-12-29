// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { Eye, Globe, MousePointer2, Wrench } from 'lucide-react';
import { expect, it } from 'vitest';
import { getToolMeta } from '../activityToolMeta';

it('distinguishes looking at the screen from operating a control', () => {
    const read = JSON.stringify({ operation: 'controls', query: 'visual question Which item is selected?' });
    const click = JSON.stringify({ operation: 'click', control: 'View' });
    expect(getToolMeta('pc_app', { detail: read }).icon).toBe(Eye);
    expect(getToolMeta('pc_app', { detail: click }).icon).toBe(MousePointer2);
});

it('keeps the pointer for desktop connectors and a neutral icon for unknown tools', () => {
    expect(getToolMeta('mcp_gaia-computer_click').icon).toBe(MousePointer2);
    expect(getToolMeta('mcp_other_lookup').icon).toBe(Globe);
    expect(getToolMeta('unrecognized').icon).toBe(Wrench);
});
