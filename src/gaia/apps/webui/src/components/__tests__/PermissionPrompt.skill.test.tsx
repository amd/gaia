// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as skillsApi from '../../services/skillsApi';
import { useNotificationStore } from '../../stores/notificationStore';
import type { GaiaNotification } from '../../types/agent';
import { tEn } from '../../i18n/translator';
import { permissionRequestNotification, toolResultUpdates } from '../../utils/toolEvents.core';
import { PermissionPrompt } from '../PermissionPrompt';

vi.mock('../../services/skillsApi');

const originalRespond = useNotificationStore.getState().respondToPermission;
const respond = vi.fn();
const COMMAND = 'python add_comment.py ACME-7 --body hello';

function ask(over: Partial<GaiaNotification> = {}) {
    useNotificationStore.getState().addNotification({
        id: 'perm-1', type: 'permission_request', agentId: 'chat-1', sessionId: 'chat-1', agentName: 'GAIA', title: '', message: '',
        timestamp: 1, read: false, dismissed: false, priority: 'high', tool: 'run_shell_command', toolArgs: { command: COMMAND },
        alwaysScope: 'skill:acme-tracker:add', changesScope: 'all changes from acme-tracker',
        skill: { name: 'acme-tracker', kind: 'change', label: 'Add a comment', sentence: 'Add a comment to ACME-7: hello' },
        inWords: { text: 'Add a comment to ACME-7: hello', by: 'review', showCommand: false }, ...over,
    });
    render(<PermissionPrompt sessionId="chat-1" />);
}

beforeEach(() => {
    localStorage.clear();
    respond.mockReset().mockResolvedValue(undefined);
    useNotificationStore.setState({ notifications: [], respondToPermission: respond });
});
afterEach(() => useNotificationStore.setState({ notifications: [], respondToPermission: originalRespond }));

describe('an added skill asking to run something', () => {
    it('says it in words and keeps the command one click away', () => {
        ask();
        expect(screen.getByRole('alertdialog', { name: 'Let acme-tracker make this change?' })).toHaveTextContent('Add a comment to ACME-7: hello');
        expect(screen.queryByText(COMMAND)).not.toBeInTheDocument();
        fireEvent.click(screen.getByTestId('perm-show-command'));
        expect(screen.getByText(COMMAND)).toBeInTheDocument();
    });

    it.each([
        ['Allow once', 'allow'],
        ['Always run', 'always'],
        ['Deny', 'deny'],
    ])('%s answers %s', async (name, decision) => {
        ask();
        fireEvent.click(screen.getByRole('button', { name }));
        await waitFor(() => expect(respond).toHaveBeenCalledWith('perm-1', decision));
    });

    it('always runs a skill in every chat, so it offers no "every chat" box and ignores a ticked one', async () => {
        localStorage.setItem('gaia:always-allow-everywhere', '1');
        ask();
        expect(screen.queryByTestId('perm-everywhere')).not.toBeInTheDocument();
        fireEvent.click(screen.getByTestId('perm-always'));
        await waitFor(() => expect(respond).toHaveBeenCalledWith('perm-1', 'always'));
    });

    it('offers every change of the skill, behind one more click, even with the "every chat" box left ticked', async () => {
        localStorage.setItem('gaia:always-allow-everywhere', '1');
        ask();
        expect(screen.queryByTestId('perm-always-changes')).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: /More/ }));
        expect(screen.queryByTestId('perm-everywhere')).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Always run every change from acme-tracker' }));
        await waitFor(() => expect(respond).toHaveBeenCalledWith('perm-1', 'always_changes'));
    });

    it('says when something cannot be undone, on the question and on Always run', () => {
        ask({ skill: { name: 'acme-tracker', kind: 'irreversible', label: 'Delete a ticket' } });
        expect(screen.getByRole('heading')).toHaveTextContent("It can't be undone.");
        expect(screen.getByTestId('perm-always')).toHaveTextContent("Always run, even though it can't be undone");
    });

    it("shows a command its review doesn't list, with the model's words marked as such", () => {
        ask({ skill: { name: 'acme-tracker', kind: 'change', label: '' }, inWords: { text: 'Reading a ticket', by: 'model', showCommand: true } });
        expect(screen.getByRole('heading')).toHaveTextContent('Let acme-tracker run this command?');
        expect(screen.getByTestId('perm-in-words')).toHaveTextContent('GAIA says it does this: Reading a ticket');
        expect(screen.getByText(COMMAND)).toBeInTheDocument();
        expect(screen.queryByTestId('perm-show-command')).not.toBeInTheDocument();
    });

    it('never folds away a command that hides something', () => {
        ask({ toolArgs: { command: 'python add_comment.py \u202eevil' } });
        expect(screen.getByTestId('perm-hidden-note')).toBeInTheDocument();
        expect(screen.queryByTestId('perm-show-command')).not.toBeInTheDocument();
        expect(screen.getByText(/U\+202E/)).toBeInTheDocument();
    });

    it('signs in on the card and goes on by itself', async () => {
        const base = { name: 'acme-tracker', detail: '', health: { checked_at: '', checks: [], state: '' } };
        const token = { id: 's1', kind: 'token', text: '', detail: '', url: '', shared_with: [], commands: [], live: null };
        const done = { ...base, status: 'working', steps: [{ ...token, state: 'done' }] };
        vi.mocked(skillsApi.runSkillSetup).mockResolvedValue(done as never);
        ask({ tool: 'skill_sign_in', toolArgs: {}, alwaysScope: undefined, changesScope: undefined, inWords: undefined, skill: { name: 'acme-tracker', sign_in: true } });
        const box = await screen.findByLabelText('Paste the token');
        // Still "done" from before the sign-in was lost: that alone answers nothing.
        expect(respond).not.toHaveBeenCalled();
        fireEvent.change(box, { target: { value: 'tok' } });
        vi.mocked(skillsApi.runSkillSetup).mockResolvedValue({ ...done } as never);
        fireEvent.click(screen.getByRole('button', { name: 'Save' }));
        await waitFor(() => expect(respond).toHaveBeenCalledWith('perm-1', 'allow'));
    });
});

describe('what the agent sends', () => {
    it('reads the skill and the words off a request, and ignores the name skill_use carries', () => {
        const event = { type: 'permission_request', tool: 'run_shell_command', confirm_id: 'c', skill: { name: 'a' }, in_words: { text: ' Do it ', by: 'review', show_command: false } };
        const read = (e: unknown) => permissionRequestNotification(e as never, 'chat-1', [], tEn);
        expect(read(event)).toMatchObject({ skill: { name: 'a' }, inWords: { text: 'Do it', by: 'review', showCommand: false } });
        expect(read({ ...event, skill: 'a', in_words: undefined })).toMatchObject({ skill: undefined, inWords: undefined });
    });

    it('marks only a change that was not done', () => {
        const result = (outcome: string) => toolResultUpdates({ type: 'tool_result', skill: { name: 'a', sentence: 'Add x', outcome } } as never).skillNotDone;
        expect(result('not_done')).toEqual({ name: 'a', sentence: 'Add x', why: '' });
        expect(result('ran')).toBeUndefined();
    });
});
