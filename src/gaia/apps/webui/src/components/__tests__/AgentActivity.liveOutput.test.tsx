// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** While a command runs, its row shows a timer and the last lines it printed. */

import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AgentActivity } from '../AgentActivity';
import { stripIsolates } from '../../i18n/registry';
import { useChatStore } from '../../stores/chatStore';
import type { StreamEvent } from '../../types';
import { COMMAND_OUTPUT_PHASE, applyStatusEvent, selectToolStatus } from '../../utils/statusEvents';
import { toolResultUpdates } from '../../utils/toolEvents';

vi.mock('../../services/api');

const ids = { current: 0 };

function runCommand() {
    useChatStore.getState().addAgentStep({
        id: ++ids.current, type: 'tool', label: 'run_shell_command', tool: 'run_shell_command',
        active: true, timestamp: Date.now() - 4_000,
    });
}

function printed(lines: string[]) {
    // As the sidecar relays it: a phase, the last line as the message, and the lines.
    applyStatusEvent({ type: 'status', phase: COMMAND_OUTPUT_PHASE, message: lines[lines.length - 1], lines } as StreamEvent, ids);
}

const liveLines = () => [...document.querySelectorAll('.flow-tool-live-line')].map((el) => el.textContent);

beforeEach(() => useChatStore.getState().resetStreaming());
afterEach(() => useChatStore.setState({ locale: 'en' }));

describe('a running command', () => {
    it('shows its timer and latest lines on its own row, not on the live line', () => {
        runCommand();
        printed(['step 1']);
        printed(['step 1', 'step 2']);

        const state = useChatStore.getState();
        expect(selectToolStatus(state)).toBeNull();
        expect(state.liveStatus).toBeNull();
        render(<AgentActivity steps={state.agentSteps} isActive />);
        // The turn's one line names the command and its output sits right under it.
        expect(document.querySelector('.flow-live-title')?.textContent).toBe('Running command');
        expect(document.querySelector('.flow-live-row .flow-tool-latency')?.textContent).toMatch(/^\d+s$/);
        expect(liveLines()).toEqual(['step 1', 'step 2']);
        expect(screen.getByRole('group', { name: 'Output so far' })).toBeVisible();

        // Opened, the card's running row carries the output instead, never both.
        fireEvent.click(screen.getByRole('button', { expanded: false }));
        expect(document.querySelector('.flow-card .flow-tool-label')?.textContent).toBe('Running command');
        expect(document.querySelectorAll('.flow-tool-live')).toHaveLength(1);
        expect(document.querySelector('.flow-card .flow-tool-live')).not.toBeNull();
    });

    it('shows just the timer while it has printed nothing', () => {
        runCommand();
        render(<AgentActivity steps={useChatStore.getState().agentSteps} isActive />);
        expect(document.querySelector('.flow-tool-latency')?.textContent).toMatch(/^\d+s$/);
        expect(document.querySelector('.flow-tool-live')).toBeNull();
    });

    it('drops the lines once it ends, leaving its result in the opened row', () => {
        runCommand();
        printed(['step 1']);
        useChatStore.getState().updateLastToolStep(toolResultUpdates({
            type: 'tool_result', summary: 'printed 1 line', success: true,
        } as StreamEvent));

        const [step] = useChatStore.getState().agentSteps;
        expect(step.liveOutput).toBeUndefined();
        render(<AgentActivity steps={useChatStore.getState().agentSteps} isActive={false} />);
        expect(document.querySelector('.flow-tool-live')).toBeNull();
    });

    it('is not shown while the call waits for an approval', () => {
        runCommand();
        printed(['step 1']);
        render(<AgentActivity steps={useChatStore.getState().agentSteps} isActive awaitingUser />);
        expect(document.querySelector('.flow-tool-live')).toBeNull();
    });

    it('lands on no row when no call is running', () => {
        runCommand();
        useChatStore.getState().updateLastToolStep({ active: false, success: true });
        printed(['late']);
        expect(useChatStore.getState().agentSteps[0].liveOutput).toBeUndefined();
    });

    it('keeps output left to right inside an Arabic page', () => {
        useChatStore.setState({ locale: 'ar' });
        runCommand();
        printed(['ls -la', 'total 8']);
        render(<div dir="rtl"><AgentActivity steps={useChatStore.getState().agentSteps} isActive /></div>);
        expect(document.querySelector('.flow-tool-live pre')?.getAttribute('dir')).toBe('ltr');
        expect(stripIsolates(document.querySelector('.flow-tool-live')?.getAttribute('aria-label') ?? '')).toMatch(/^المخرجات حتى الآن/);
    });
});
