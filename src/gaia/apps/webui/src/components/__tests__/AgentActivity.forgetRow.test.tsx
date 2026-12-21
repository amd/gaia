// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { render } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity } from '../AgentActivity';
import { useChatStore } from '../../stores/chatStore';
import { toolResultUpdates } from '../../utils/toolEvents';
import type { AgentStep } from '../../types';
import type { StreamEvent } from '../../types/stream';

vi.mock('../../services/api');

const FSI = '⁨';
const PDI = '⁩';

// forget is called with an id the row hides; the result says which memory went.
const CALLED: AgentStep = {
    id: 1, type: 'tool', label: 'Using tool', tool: 'forget', narration: 'Deleting from memory', active: true, timestamp: 1,
};

function finished(result: Partial<StreamEvent>): AgentStep {
    return { ...CALLED, ...toolResultUpdates({ type: 'tool_result', tool: 'forget', success: true, summary: 'Deleted', ...result } as StreamEvent) };
}

function rowText(step: AgentStep): string {
    const { container } = render(<AgentActivity steps={[step]} isActive={false} running={false} />);
    return container.querySelector('.flow-tool-label')?.textContent ?? '';
}

describe('the finished forget row', () => {
    beforeEach(() => {
        useChatStore.setState({ agentSteps: [], locale: 'en' });
    });

    it('names the memory the result says went', () => {
        expect(rowText(finished({ narration: 'Deleting from memory: Allergic to shellfish' }))).toBe('Deleted from memory: Allergic to shellfish');
    });

    it('says a sensitive memory went without naming it', () => {
        const text = rowText(finished({ narration: 'Deleting from memory: [private]' }));

        expect(text).toBe('Deleted a sensitive memory');
        expect(text).not.toContain('[private]');
    });

    it('keeps the plain label when an older agent sends no name', () => {
        expect(rowText(finished({}))).toBe('Deleted from memory');
    });

    it('names it in Arabic, the memory kept as its own LTR island', () => {
        useChatStore.setState({ locale: 'ar' });
        const text = rowText(finished({ narration: 'Deleting from memory: Allergic to shellfish' }));

        expect(text).toContain('حذف من الذاكرة');
        expect(text).toContain(`${FSI}Allergic to shellfish${PDI}`);
    });

    it('says a sensitive memory went in Arabic', () => {
        useChatStore.setState({ locale: 'ar' });

        const text = rowText(finished({ narration: 'Deleting from memory: [private]' }));

        expect(text).toContain('حذف ذكرى حساسة');
        expect(text).not.toContain('[private]');
    });
});
