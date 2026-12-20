// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A re-run of a declined call says what was declined and what is asked now (#9855). */

import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PermissionPrompt } from '../PermissionPrompt';
import { useNotificationStore } from '../../stores/notificationStore';
import type { GaiaNotification } from '../../types/agent';

const originalRespond = useNotificationStore.getState().respondToPermission;

// The backend's own words and layout (Agent._rerun_question): three paragraphs,
// the call set off by blank lines. The middle one is render_call's result — for
// a shell call that is the bare command, exactly as it would run.
const QUESTION = [
    'You declined `git fetch origin` earlier in this request. My next step to finish “tidy the repo” runs `git fetch origin main` another way:',
    'git fetch origin main',
    'I stopped instead of running it. Allow it once?',
].join('\n\n');

function show(over: Partial<GaiaNotification>) {
    useNotificationStore.getState().addNotification({
        id: 'perm-1', type: 'permission_request', agentId: 'chat-1', sessionId: 'chat-1',
        agentName: 'GAIA', title: '', message: '', timestamp: 1, read: false, dismissed: false,
        priority: 'high', tool: 'run_shell_command', toolLabel: 'running a shell command',
        toolArgs: { command: 'git fetch origin main' }, ...over,
    });
    render(<PermissionPrompt sessionId="chat-1" />);
}

beforeEach(() => {
    useNotificationStore.setState({ notifications: [], respondToPermission: vi.fn().mockResolvedValue(undefined) });
});
afterEach(() => {
    useNotificationStore.setState({ notifications: [], respondToPermission: originalRespond });
});

describe('a re-run of a declined call', () => {
    it('asks with the re-run question, in place of the generic one', () => {
        show({ rerunQuestion: QUESTION });

        const asked = screen.getByTestId('perm-rerun-question');
        expect(asked.textContent).toBe(QUESTION);
    });

    it("keeps the question's blank lines, which set the call apart from the sentences around it", () => {
        show({ rerunQuestion: QUESTION });

        // The text arrives whole, blank lines included. That they are drawn as
        // breaks is the stylesheet's doing (.perm-card-question), shown in the
        // browser screenshots rather than here: jsdom lays nothing out.
        expect(screen.getByTestId('perm-rerun-question').textContent).toBe(QUESTION);
        expect(QUESTION.split('\n\n')).toHaveLength(3);
    });

    it('keeps the heading of the call it asks about', () => {
        show({ rerunQuestion: QUESTION });

        expect(screen.getByRole('heading')).toHaveTextContent('Run this command?');
    });

    it('still shows the command that would run, so the question is not taken on trust', () => {
        show({ rerunQuestion: QUESTION });

        expect(screen.getByText('git fetch origin main')).toBeInTheDocument();
    });

    it('offers allow once and deny, and never an always', () => {
        show({ rerunQuestion: QUESTION });

        expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Deny' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /Always allow/ })).toBeNull();
    });

    it('codes a hidden character in the question rather than showing nothing there', () => {
        show({ rerunQuestion: 'You declined `ls\u{202E}rm`.\n\nRun `ls` another way. Allow it once?' });

        expect(screen.getByTestId('perm-rerun-question').textContent).toContain('[U+202E]');
    });

    it('keeps its own text direction, as the risk notes do, in a right-to-left UI', () => {
        // The backend writes the question in English whatever the UI language, and it
        // quotes commands. Isolated, it cannot reorder the Arabic around it.
        show({ rerunQuestion: QUESTION });

        const asked = screen.getByTestId('perm-rerun-question');
        expect(asked.querySelector(':scope > bdi')).not.toBeNull();
    });

    it('adds nothing to an ordinary prompt', () => {
        show({});

        // An ordinary command card has no question line of its own; only its heading.
        expect(screen.queryByTestId('perm-rerun-question')).toBeNull();
        expect(screen.getByRole('heading')).toHaveTextContent('Run this command?');
    });
});
