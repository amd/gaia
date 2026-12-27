// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A memory save a private chat refused reads as "not saved", never as saved and never as an error. */

import { render } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity, stepsSummary } from '../AgentActivity';
import { useChatStore } from '../../stores/chatStore';
import { toolResultUpdates } from '../../utils/toolEvents';
import type { AgentStep, StreamEvent } from '../../types';

vi.mock('../../services/api');

const refused: AgentStep = {
    id: 1, type: 'tool', label: 'Using tool', tool: 'remember', narration: 'Saving to memory: Locker code is 7731',
    active: false, success: true, skipped: true, timestamp: 1,
    result: "skipped: This is a private chat, so nothing is saved to memory. Don't tell the user it was stored.",
};

describe('a refused memory save', () => {
    beforeEach(() => useChatStore.setState({ agentSteps: [], locale: 'en' }));

    it('is marked skipped from the tool result, on the event or relayed', () => {
        const base = { type: 'tool_result', summary: 'x', success: true } as StreamEvent;
        expect(toolResultUpdates({ ...base, status: 'skipped' } as StreamEvent).skipped).toBe(true);
        expect(toolResultUpdates({ ...base, data: { status: 'skipped' } } as StreamEvent).skipped).toBe(true);
        expect(toolResultUpdates({ ...base, status: 'stored' } as StreamEvent).skipped).toBeUndefined();
    });

    it('says nothing was saved, in the header and the row, with no error and no model text', () => {
        expect(stepsSummary([refused])).toBe('Nothing was saved to memory');
        const { container } = render(<AgentActivity steps={[refused]} isActive={false} running={false} />);
        expect(container.querySelector('.flow-tool-label')?.textContent).toBe('Nothing was saved to memory');
        expect(container.querySelector('.flow-tool.error')).toBeNull();
        expect(container.textContent).not.toContain("Don't tell the user");
    });

    it('beside a save that went through, counts the refused one on it', () => {
        const kept: AgentStep = { ...refused, id: 2, skipped: undefined, result: 'stored' };
        expect(stepsSummary([refused, kept])).toBe('Saved 1 thing to memory (1 not saved)');
        expect(stepsSummary([refused, refused, kept, kept])).toBe('Saved 2 things to memory (2 not saved)');
    });

    it('never folds a refused save into a kept one as one row saved twice', () => {
        const kept: AgentStep = { ...refused, id: 2, skipped: undefined, result: 'stored', narration: 'Saving to memory: Flight TP 1351' };
        const { container } = render(<AgentActivity steps={[refused, kept]} isActive={false} running={false} />);
        expect(container.textContent).not.toContain('×2');
        expect(container.querySelector('.flow-steps-text')?.textContent).toBe('Saved 1 thing to memory (1 not saved)');
    });

    it('leaves a save that went through as saved', () => {
        expect(stepsSummary([{ ...refused, skipped: undefined }])).toBe('Saved 1 thing to memory');
    });
});
