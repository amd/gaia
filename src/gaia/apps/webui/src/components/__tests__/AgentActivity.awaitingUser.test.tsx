// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A turn blocked on an approval must not read as a command still running (#5705). */

import { render } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { AgentActivity } from '../AgentActivity';
import { MessageBubble } from '../MessageBubble';
import type { AgentStep, Message } from '../../types';

const runningShell: AgentStep = {
    id: 1, type: 'tool', label: 'run_shell_command', tool: 'run_shell_command',
    active: true, timestamp: Date.now() - 30_000,
};

// While the turn runs its steps sit behind one line, which names the step running now.
const row = () => document.querySelector('.flow-live-title')?.textContent;
const rowTimer = () => document.querySelector('.flow-live-row .flow-tool-latency')?.textContent;

describe('AgentActivity tool row', () => {
    it('times a running tool on its own row', () => {
        render(<AgentActivity steps={[runningShell]} isActive />);
        expect(row()).toBe('Running command');
        expect(rowTimer()).toMatch(/^\d+s$/);
    });

    it("says it is waiting on the row an approval holds, the turn's clock still counting", () => {
        render(<AgentActivity steps={[runningShell]} isActive awaitingUser />);
        expect(row()).toBe('Waiting for you');
        expect(rowTimer()).toMatch(/^\d+s$/);
        expect(document.querySelector('.flow-live-row .flow-tool-spinner')).toBeNull();
        // Which call is held stays one hover away, narration or not.
        expect(document.querySelector('.flow-live-row')?.getAttribute('title')).toBe('Running command');
    });
});

describe('MessageBubble with an approval open', () => {
    it("holds the tool row, the turn's clock still counting", () => {
        const streaming: Message = {
            id: -1, session_id: 's', role: 'assistant', content: '',
            created_at: '2026-10-16T00:00:00Z', rag_sources: null,
        };
        render(
            <MessageBubble message={streaming} isStreaming agentSteps={[runningShell]} agentStepsActive awaitingUser />,
        );
        expect(row()).toBe('Waiting for you');
        expect(rowTimer()).toMatch(/^\d+s$/);
    });
});
