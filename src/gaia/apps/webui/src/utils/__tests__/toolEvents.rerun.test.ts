// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A re-run of a call the user declined reaches the card with what it asks (#9855). */

import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { showPermissionRequest } from '../toolEvents';
import { useNotificationStore } from '../../stores/notificationStore';
import type { StreamEvent } from '../../types';

const SESSION = 'chat-1';
const QUESTION = [
    'You declined `git fetch origin` earlier in this request.',
    'My next step runs `git fetch origin main` another way:',
    '',
    "run_shell_command(command='git fetch origin main')",
    '',
    'I stopped instead of running it. Allow it once?',
].join('\n');

function prompt(over: Partial<StreamEvent> = {}) {
    showPermissionRequest({
        type: 'permission_request', tool: 'run_shell_command', tool_label: 'running a shell command',
        confirm_id: 'c-1', args: { command: 'git fetch origin main' }, ...over,
    }, SESSION);
    return useNotificationStore.getState().notifications[0];
}

beforeEach(() => useNotificationStore.setState({ notifications: [] }));
afterEach(() => useNotificationStore.setState({ notifications: [] }));

describe('a re-run of a declined call', () => {
    it('carries the question onto the prompt', () => {
        expect(prompt({ rerun_question: QUESTION })).toMatchObject({ rerunQuestion: QUESTION });
    });

    it('is never offered an always, whatever scope the event names', () => {
        // The backend withholds always_scope; a card must not offer it even if one arrives.
        const n = prompt({ rerun_question: QUESTION, always_scope: 'bash_execute:cmd:git fetch' });
        expect(n.alwaysScope).toBeUndefined();
        expect(n.alwaysLabel).toBeUndefined();
    });

    it('keeps the call and its risk, which the card shows beside the question', () => {
        const n = prompt({ rerun_question: QUESTION, risk: 'write' });
        expect(n.toolArgs).toEqual({ command: 'git fetch origin main' });
        expect(n.risk).toBe('write');
        // The heading is the tool's own, already translated; only the question is the backend's.
        expect(n.title).toBe('Allow running a shell command?');
        expect(n.message).toBe(QUESTION);
    });

    it('is dropped by a blank question, so an ordinary prompt stays ordinary', () => {
        const n = prompt({ rerun_question: '   ' });
        expect(n.rerunQuestion).toBeUndefined();
        expect(n.message).toBe('GAIA needs your OK before running a shell command.');
    });
});
