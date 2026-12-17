// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity } from '../AgentActivity';
import { stripIsolates } from '../../i18n/registry';
import { useChatStore } from '../../stores/chatStore';
import type { AgentStep } from '../../types';
import activityCss from '../AgentActivity.css?raw';

vi.mock('../../services/api');

const COMMAND = 'cd /var/folders/56/work; sleep 45; cat notes.txt';
const running: AgentStep = {
    id: 1, type: 'tool', label: 'Using tool', tool: 'run_shell_command',
    narration: `Running command: ${COMMAND}`, active: true, timestamp: 1,
};

afterEach(() => act(() => useChatStore.getState().setLocale('en')));

// A running step is named on the turn's live line, which splits a long command the same way as a row.
describe('a step row with a long command', () => {
    it('in Arabic keeps the verb and the command in separate parts, so the command is cut at its own end', () => {
        act(() => useChatStore.getState().setLocale('ar'));
        const { container } = render(<AgentActivity steps={[running]} isActive={true} />);
        const label = container.querySelector('.flow-live-title')!;
        expect(stripIsolates(label.querySelector('.flow-tool-arg')?.textContent ?? '')).toBe(COMMAND);
        expect(label.querySelector('.flow-tool-lead')?.textContent).toMatch(/[؀-ۿ]/);
        expect(label.querySelector('.flow-tool-arg')?.getAttribute('dir')).toBe('auto');
    });

    it('in English stays one line of text', () => {
        const { container } = render(<AgentActivity steps={[running]} isActive={true} />);
        expect(container.querySelector('.flow-tool-arg')).toBeNull();
        expect(container.querySelector('.flow-live-title')?.textContent).toBe(running.narration);
    });

    it('in Arabic leaves a sentence that merely contains a colon whole', () => {
        act(() => useChatStore.getState().setLocale('ar'));
        const sentence = 'مرحبًا بك: هذه جملة عادية وليست إجراءً';
        const { container } = render(<AgentActivity steps={[{ ...running, narration: sentence }]} isActive={true} />);
        expect(container.querySelector('.flow-tool-arg')).toBeNull();
        expect(container.querySelector('.flow-tool-lead')).toBeNull();
        expect(stripIsolates(container.querySelector('.flow-live-title')?.textContent ?? '')).toBe(sentence);
    });

    it('cuts only the command, never the verb', () => {
        expect(activityCss).toMatch(/\.flow-tool-arg\s*{[^}]*overflow:\s*hidden/);
        expect(activityCss).toMatch(/\.flow-tool-lead\s*{[^}]*flex-shrink:\s*0/);
    });
});
