// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PermissionPrompt } from '../PermissionPrompt';
import { useNotificationStore } from '../../stores/notificationStore';
import { useChatStore } from '../../stores/chatStore';
import type { GaiaNotification } from '../../types/agent';

const originalRespond = useNotificationStore.getState().respondToPermission;
const respond = vi.fn();

function request(over: Partial<GaiaNotification> = {}): GaiaNotification {
    return {
        id: 'perm-1', type: 'permission_request', agentId: 'chat-1', sessionId: 'chat-1',
        agentName: 'GAIA', title: 'Allow run_shell_command?', message: '', timestamp: 1,
        read: false, dismissed: false, priority: 'high', tool: 'run_shell_command',
        toolArgs: { command: 'gh issue list --limit 5' }, alwaysScope: 'gh issue list', ...over,
    };
}

const box = () => screen.getByRole('checkbox', { name: 'Keep for every chat, even after GAIA restarts' });

beforeEach(() => {
    localStorage.clear();
    respond.mockReset().mockResolvedValue(undefined);
    useNotificationStore.setState({ notifications: [], respondToPermission: respond });
});
afterEach(() => {
    localStorage.clear();
    useNotificationStore.setState({ notifications: [], respondToPermission: originalRespond });
});

describe('PermissionPrompt: always allow in every chat', () => {
    it('starts unticked, so "always" stays in this chat until the person chooses otherwise', async () => {
        useNotificationStore.getState().addNotification(request());
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(box()).not.toBeChecked();
        fireEvent.click(screen.getByRole('button', { name: 'Always allow gh issue list in this chat' }));
        await waitFor(() => expect(respond).toHaveBeenCalledExactlyOnceWith('perm-1', 'always'));
    });

    it('ticking it rewords the button and keeps the grant for every chat', async () => {
        useNotificationStore.getState().addNotification(request());
        render(<PermissionPrompt sessionId="chat-1" />);
        fireEvent.click(box());
        expect(screen.queryByRole('button', { name: /in this chat/ })).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Always allow gh issue list in every chat' }));
        await waitFor(() => expect(respond).toHaveBeenCalledExactlyOnceWith('perm-1', 'always_everywhere'));
    });

    it('never changes what Allow once or Deny answer', async () => {
        useNotificationStore.getState().addNotification(request());
        render(<PermissionPrompt sessionId="chat-1" />);
        fireEvent.click(box());
        fireEvent.click(screen.getByRole('button', { name: 'Allow once' }));
        await waitFor(() => expect(respond).toHaveBeenCalledExactlyOnceWith('perm-1', 'allow'));
    });

    it('remembers the choice for the next prompt', () => {
        useNotificationStore.getState().addNotification(request());
        const { unmount } = render(<PermissionPrompt sessionId="chat-1" />);
        fireEvent.click(box());
        unmount();
        useNotificationStore.setState({ notifications: [] });
        useNotificationStore.getState().addNotification(request({ id: 'perm-2', alwaysScope: 'git status' }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(box()).toBeChecked();
        expect(screen.getByRole('button', { name: 'Always allow git status in every chat' })).toBeInTheDocument();
        fireEvent.click(box());
        expect(localStorage.getItem('gaia:always-allow-everywhere')).toBeNull();
    });

    it('is not offered on a skill grant, which ends with the chat even when the box was left ticked', async () => {
        localStorage.setItem('gaia:always-allow-everywhere', '1');
        useNotificationStore.getState().addNotification(request({
            tool: 'send-email/create_draft', toolArgs: { _exact_text: 'Save this draft' },
            alwaysScope: 'run_skill_tool:send-email/create_draft', alwaysLabel: 'new drafts in your mailbox',
        }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Always allow new drafts in your mailbox in this chat' }));
        await waitFor(() => expect(respond).toHaveBeenCalledExactlyOnceWith('perm-1', 'always'));
    });

    it('is not offered where "always" is not', () => {
        useNotificationStore.getState().addNotification(request({ alwaysScope: undefined }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    });

    it('is not offered for a call that needs fresh consent each time', () => {
        useNotificationStore.getState().addNotification(request({ tool: 'share_engineering_context', toolArgs: { text: 'x' } }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    });

    it('says the repeat hint for every chat when ticked', () => {
        localStorage.setItem('gaia:always-allow-everywhere', '1');
        const store = useNotificationStore.getState();
        store.addNotification(request({ id: 'old', response: 'allow', respondedAt: 1 }));
        store.addNotification(request({ id: 'perm-1' }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByText(/stops asking about/)).toHaveTextContent('in every chat');
    });

    it('cannot be changed while the answer is on its way', async () => {
        let finish: () => void = () => {};
        respond.mockReturnValueOnce(new Promise<void>((resolve) => { finish = resolve; }));
        useNotificationStore.getState().addNotification(request());
        render(<PermissionPrompt sessionId="chat-1" />);
        fireEvent.click(screen.getByRole('button', { name: /Always allow/ }));
        await waitFor(() => expect(box()).toBeDisabled());
        await act(async () => { finish(); });
    });

    it('keeps Enter from answering: focus lands on the card, not on the box', () => {
        useChatStore.setState({ currentSessionId: 'chat-1' });
        useNotificationStore.getState().addNotification(request());
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(document.activeElement).toBe(screen.getByRole('alertdialog'));
    });
});

describe('PermissionPrompt: always allow code', () => {
    const code = (scope: string) => request({ toolArgs: { command: 'python x.py' }, alwaysScope: scope });

    it.each(['bash_execute', 'wait_for_condition'])('names the language, says how far it reaches, and is never kept for every chat (%s)', async (tool) => {
        localStorage.setItem('gaia_always_everywhere', '1');
        useNotificationStore.getState().addNotification(request());
        const first = render(<PermissionPrompt sessionId="chat-1" />);
        fireEvent.click(box());
        first.unmount();
        useNotificationStore.setState({ notifications: [] });

        useNotificationStore.getState().addNotification({ ...code(`${tool}:chat:python`), tool });
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByTestId('perm-always-note')).toHaveTextContent('This lets GAIA read and change any file you can, start other programs and use the internet.');
        expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Always allow running Python code in this chat' }));
        await waitFor(() => expect(respond).toHaveBeenCalledExactlyOnceWith('perm-1', 'always'));
    });

    it('names every program on the line', () => {
        useNotificationStore.getState().addNotification(code('bash_execute:chat:mkdir, python'));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByTestId('perm-always')).toHaveTextContent('Always allow running mkdir, python commands in this chat');
        expect(screen.getByTestId('perm-always-note')).toBeInTheDocument();
    });

    it('allows a server and a port on this PC for this chat, without claiming it reaches every file', () => {
        useNotificationStore.getState().addNotification(code('bash_execute:chat:python -m http.server on 127.0.0.1, curl localhost:8123'));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByTestId('perm-always')).toHaveTextContent('Always allow running python -m http.server on 127.0.0.1, curl localhost:8123 commands in this chat');
        expect(screen.queryByTestId('perm-always-note')).not.toBeInTheDocument();
        expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    });

    it('still says it for a server anyone can reach', () => {
        useNotificationStore.getState().addNotification(code('bash_execute:chat:curl localhost:8123, python -m http.server'));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.getByTestId('perm-always-note')).toHaveTextContent('read and change any file you can');
    });

    it.each([
        ['warned', 'because of the note above'], ['one_time', 'approved one at a time'],
        ['delete', 'can delete files'], ['unnamed', "can't name everything"],
    ])('says why there is no always allow (%s)', (noAlways, words) => {
        useNotificationStore.getState().addNotification(request({ alwaysScope: undefined, noAlways }));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.queryByTestId('perm-always')).not.toBeInTheDocument();
        expect(screen.getByTestId('perm-always-note')).toHaveTextContent(words);
    });

    it('says nothing about reach for an ordinary command', () => {
        useNotificationStore.getState().addNotification(code('bash_execute:cmd:mkdir'));
        render(<PermissionPrompt sessionId="chat-1" />);
        expect(screen.queryByTestId('perm-always-note')).not.toBeInTheDocument();
        expect(box()).toBeInTheDocument();
    });
});
