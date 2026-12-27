// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render } from '@testing-library/react';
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

function openedText(step: AgentStep): string {
    const { container } = render(<AgentActivity steps={[step]} isActive={false} running={false} />);
    fireEvent.click(container.querySelector('.flow-tool-label')!);
    return container.querySelector('.flow-tool-detail')?.textContent ?? '';
}

describe('an opened private memory step', () => {
    beforeEach(() => {
        useChatStore.setState({ agentSteps: [], locale: 'en' });
    });

    const forgot = { narration: 'Deleting from memory: [private]', summary: 'Forgot a private memory' };

    it('says a private memory was forgotten', () => {
        expect(openedText(finished(forgot))).toContain('Forgot a private memory');
    });

    it('leaves the id to Details, and keeps the words a forget was asked with', () => {
        const byId = { ...finished(forgot), detail: 'id: mc46ac16e8fd97649' };
        expect(openedText(byId)).not.toContain('mc46ac16e8fd97649');
        expect(openedText({ ...byId, detail: 'knowledge_id: my shellfish allergy' })).toContain('my shellfish allergy');
    });

    it('says it in the language of the app', () => {
        useChatStore.setState({ locale: 'de' });
        const text = openedText(finished(forgot));
        expect(text).toContain('Private Erinnerung vergessen');
        expect(text).not.toContain('Forgot');
    });

    it('drops the words a save showed before its result said the memory is private', () => {
        const saving: AgentStep = {
            ...CALLED, tool: 'remember', narration: 'Saving to memory: Seeing a therapist', detail: 'fact: Seeing a therapist',
        };
        const done = {
            ...saving,
            ...toolResultUpdates({
                type: 'tool_result', tool: 'remember', success: true, summary: 'Saved a private memory',
                narration: 'Saving to memory', detail: 'fact: [private]',
            } as StreamEvent),
        };
        expect(rowText(done)).toBe('Saved to memory');
        const text = openedText(done);
        expect(text).toContain('Saved a private memory');
        expect(text).not.toContain('therapist');
    });
});

describe('the finished forget row', () => {
    beforeEach(() => {
        useChatStore.setState({ agentSteps: [], locale: 'en' });
    });

    it('names the memory the result says went', () => {
        expect(rowText(finished({ narration: 'Deleting from memory: Allergic to shellfish' }))).toBe('Deleted from memory: Allergic to shellfish');
    });

    it('says a sensitive memory went without naming it', () => {
        const text = rowText(finished({ narration: 'Deleting from memory: [private]' }));

        expect(text).toBe('Deleted a private memory');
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

        expect(text).toContain('حذف ذكرى خاصة');
        expect(text).not.toContain('[private]');
    });
});
