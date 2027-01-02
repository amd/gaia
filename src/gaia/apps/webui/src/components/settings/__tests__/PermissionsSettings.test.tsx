// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PermissionsSettings } from '../PermissionsSettings';
import { useChatStore } from '../../../stores/chatStore';
import * as api from '../../../services/api';
import { usePermissionModeEvents } from '../../../utils/permissionModeEvents';
import type { Session, SessionPermissions } from '../../../types';

vi.mock('../../../services/api');

const mockedApi = vi.mocked(api);

const CHAT: Session = {
    id: 'chat-1', title: 'Release prep', created_at: '', updated_at: '', model: '',
    system_prompt: null, message_count: 3, document_ids: [],
};

const ROWS: SessionPermissions[] = [
    {
        session_id: 'chat-1',
        mode: 'ask',
        grants: [
            { key: 'shell:git status', label: 'git status' },
            { key: 'shell:gh issue list', label: 'gh issue list' },
        ],
    },
    { session_id: 'chat-2', mode: 'full_access', grants: [] },
];

afterEach(() => { vi.useRealTimers(); });

/** Runs out a removal's Undo, so its call goes out. Real time still moves, so findBy and waitFor work. */
const fakeClock = () => vi.useFakeTimers({ shouldAdvanceTime: true });
const finish = () => act(async () => { await vi.advanceTimersByTimeAsync(6000); });

beforeEach(() => {
    vi.clearAllMocks();
    useChatStore.setState({ sessions: [CHAT] });
    mockedApi.listAllPermissions.mockResolvedValue({ default_mode: 'ask', sessions: ROWS });
    mockedApi.revokeGrants.mockResolvedValue({ ...ROWS[0], grants: [] });
    mockedApi.setPermissionMode.mockResolvedValue({ ...ROWS[1], mode: 'ask' });
});

describe('PermissionsSettings', () => {
    it('lists each chat\'s grants under its title', async () => {
        render(<PermissionsSettings />);
        const card = await screen.findByRole('region', { name: 'Release prep' });
        expect(within(card).getByText('git status')).toBeInTheDocument();
        expect(within(card).getByText('gh issue list')).toBeInTheDocument();
        // A chat not in the sidebar list is labelled by its id.
        expect(screen.getByRole('region', { name: 'chat-2' })).toBeInTheDocument();
    });

    it('revokes one grant by its key, then reloads', async () => {
        fakeClock();
        render(<PermissionsSettings />);
        fireEvent.click(await screen.findByRole('button', { name: 'Revoke git status' }));
        await finish();
        await waitFor(() => expect(mockedApi.revokeGrants).toHaveBeenCalledExactlyOnceWith('chat-1', 'shell:git status'));
        await waitFor(() => expect(mockedApi.listAllPermissions).toHaveBeenCalledTimes(2));
    });

    it('revokes every grant in a chat', async () => {
        fakeClock();
        render(<PermissionsSettings />);
        fireEvent.click(await screen.findByRole('button', { name: 'Revoke all in this chat' }));
        await finish();
        await waitFor(() => expect(mockedApi.revokeGrants).toHaveBeenCalledExactlyOnceWith('chat-1'));
    });

    it('puts the grants back when revoke-all fails', async () => {
        mockedApi.revokeGrants.mockRejectedValue(new Error('Chat is gone'));
        fakeClock();
        render(<PermissionsSettings />);
        fireEvent.click(await screen.findByRole('button', { name: 'Revoke all in this chat' }));
        await finish();
        expect(await screen.findByRole('alert')).toHaveTextContent('Chat is gone');
        expect(screen.getByText('git status')).toBeInTheDocument();
    });

    describe('removing a grant is held for Undo', () => {
        const SAVED = [
            { key: 'run_shell_command:gh issue list', label: 'gh issue list', at: 1 },
            { key: 'write_file:notes.md', label: 'editing notes.md', at: 2 },
        ];
        const show = () => render(<PermissionsSettings />);
        const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
        const ready = async () => { await act(async () => { await vi.advanceTimersByTimeAsync(0); }); };

        beforeEach(() => {
            vi.useFakeTimers();
            mockedApi.listAllPermissions.mockResolvedValue({ default_mode: 'ask', sessions: ROWS, saved: SAVED });
            mockedApi.removeSavedGrants.mockResolvedValue({ saved: [] });
        });

        it('hides the row and revokes only after 6 s', async () => {
            show();
            await ready();
            fireEvent.click(screen.getByRole('button', { name: 'Revoke git status' }));
            expect(screen.getByText('Removed git status')).toBeInTheDocument();
            expect(screen.queryByText('git status', { selector: 'code' })).not.toBeInTheDocument();
            await advance(5900);
            expect(mockedApi.revokeGrants).not.toHaveBeenCalled();
            await advance(200);
            expect(mockedApi.revokeGrants).toHaveBeenCalledExactlyOnceWith('chat-1', 'shell:git status');
        });

        it('revokes at 6 s even when the bar has keyboard focus', async () => {
            show();
            await ready();
            fireEvent.click(screen.getByRole('button', { name: 'Revoke git status' }));
            const bar = screen.getByRole('button', { name: 'Undo' });
            act(() => bar.focus());
            fireEvent.focus(bar);
            await advance(6100);
            expect(mockedApi.revokeGrants).toHaveBeenCalledExactlyOnceWith('chat-1', 'shell:git status');
        });

        it('revokes at 6 s even while the pointer is over the bar', async () => {
            show();
            await ready();
            fireEvent.click(screen.getByRole('button', { name: 'Revoke git status' }));
            fireEvent.mouseEnter(screen.getByRole('button', { name: 'Undo' }).parentElement!);
            await advance(6100);
            expect(mockedApi.revokeGrants).toHaveBeenCalledExactlyOnceWith('chat-1', 'shell:git status');
        });

        it('Undo puts the row back and makes no call', async () => {
            show();
            await ready();
            fireEvent.click(screen.getByRole('button', { name: 'Revoke git status' }));
            fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
            await advance(10_000);
            expect(mockedApi.revokeGrants).not.toHaveBeenCalled();
            expect(screen.getByText('git status', { selector: 'code' })).toBeInTheDocument();
        });

        it('Undo of Revoke all brings every row back', async () => {
            show();
            await ready();
            fireEvent.click(screen.getByRole('button', { name: 'Revoke all in this chat' }));
            expect(screen.getByText('Removed all of them')).toBeInTheDocument();
            const chat = screen.getByRole('region', { name: 'Release prep' });
            expect(within(chat).queryByText('gh issue list')).not.toBeInTheDocument();
            fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
            await advance(10_000);
            expect(mockedApi.revokeGrants).not.toHaveBeenCalled();
            expect(within(screen.getByRole('region', { name: 'Release prep' })).getByText('gh issue list')).toBeInTheDocument();
            expect(screen.getByText('git status', { selector: 'code' })).toBeInTheDocument();
        });

        it('holds a saved grant too, and Remove all revokes them in one call', async () => {
            show();
            await ready();
            fireEvent.click(screen.getByRole('button', { name: 'Remove all' }));
            expect(mockedApi.removeSavedGrants).not.toHaveBeenCalled();
            await advance(6100);
            expect(mockedApi.removeSavedGrants).toHaveBeenCalledExactlyOnceWith();
        });

        it('Undo of a saved grant keeps it', async () => {
            show();
            await ready();
            fireEvent.click(screen.getByRole('button', { name: 'Remove editing notes.md' }));
            fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
            await advance(10_000);
            expect(mockedApi.removeSavedGrants).not.toHaveBeenCalled();
            expect(screen.getByText('editing notes.md')).toBeInTheDocument();
        });

        it('a second removal makes the first final, and only the latest can be undone', async () => {
            show();
            await ready();
            fireEvent.click(screen.getByRole('button', { name: 'Revoke git status' }));
            fireEvent.click(screen.getByRole('button', { name: 'Remove editing notes.md' }));
            expect(mockedApi.revokeGrants).toHaveBeenCalledExactlyOnceWith('chat-1', 'shell:git status');
            expect(screen.getAllByRole('button', { name: 'Undo' })).toHaveLength(1);
            expect(screen.getByText('Removed editing notes.md')).toBeInTheDocument();
        });

        it('closing Settings makes a waiting removal final', async () => {
            const { unmount } = show();
            await ready();
            fireEvent.click(screen.getByRole('button', { name: 'Revoke git status' }));
            unmount();
            expect(mockedApi.revokeGrants).toHaveBeenCalledExactlyOnceWith('chat-1', 'shell:git status');
        });

        it('revokes at once when the page is hidden', async () => {
            show();
            await ready();
            fireEvent.click(screen.getByRole('button', { name: 'Revoke git status' }));
            Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
            act(() => { document.dispatchEvent(new Event('visibilitychange')); });
            Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true });
            expect(mockedApi.revokeGrants).toHaveBeenCalledExactlyOnceWith('chat-1', 'shell:git status', { keepalive: true });
        });

        it('sends a held saved-grant removal with keepalive when the page is hidden', async () => {
            show();
            await ready();
            fireEvent.click(screen.getByRole('button', { name: 'Remove all' }));
            act(() => { window.dispatchEvent(new Event('pagehide')); });
            expect(mockedApi.removeSavedGrants).toHaveBeenCalledExactlyOnceWith(undefined, { keepalive: true });
        });

        it('puts the row back and says why when the revoke fails', async () => {
            mockedApi.revokeGrants.mockRejectedValue(new Error('Chat is gone'));
            show();
            await ready();
            fireEvent.click(screen.getByRole('button', { name: 'Revoke git status' }));
            await advance(6100);
            expect(screen.getByRole('alert')).toHaveTextContent('Chat is gone');
            expect(screen.getByText('git status', { selector: 'code' })).toBeInTheDocument();
        });
    });

    it('turns off full access for a chat', async () => {
        render(<PermissionsSettings />);
        fireEvent.click(await screen.findByRole('button', { name: 'Turn off full access' }));
        await waitFor(() => expect(mockedApi.setPermissionMode).toHaveBeenCalledWith('chat-2', 'ask'));
    });

    it('tells the open chat its full access is off', async () => {
        const seen: string[] = [];
        function ChatChip() {
            usePermissionModeEvents('chat-2', (mode) => seen.push(mode));
            return null;
        }
        render(<><ChatChip /><PermissionsSettings /></>);
        fireEvent.click(await screen.findByRole('button', { name: 'Turn off full access' }));
        await waitFor(() => expect(seen).toEqual(['ask']));
    });

    it('leaves the open chat on Full access when turning it off fails', async () => {
        mockedApi.setPermissionMode.mockRejectedValue(new Error('Server unreachable'));
        const seen: string[] = [];
        function ChatChip() {
            usePermissionModeEvents('chat-2', (mode) => seen.push(mode));
            return null;
        }
        render(<><ChatChip /><PermissionsSettings /></>);
        fireEvent.click(await screen.findByRole('button', { name: 'Turn off full access' }));
        expect(await screen.findByRole('alert')).toHaveTextContent('Server unreachable');
        expect(mockedApi.setPermissionMode).toHaveBeenCalledExactlyOnceWith('chat-2', 'ask');
        expect(seen).toEqual([]);
    });

    it('shows why a revoke failed', async () => {
        mockedApi.revokeGrants.mockRejectedValue(new Error('Chat is gone'));
        fakeClock();
        render(<PermissionsSettings />);
        fireEvent.click(await screen.findByRole('button', { name: 'Revoke git status' }));
        await finish();
        expect(await screen.findByRole('alert')).toHaveTextContent('Chat is gone');
    });

    it('says when nothing is allowed', async () => {
        mockedApi.listAllPermissions.mockResolvedValue({ default_mode: 'ask', sessions: [] });
        render(<PermissionsSettings />);
        expect(await screen.findByText(/Every chat asks before acting/)).toBeInTheDocument();
    });

    it('turns off Auto for a chat', async () => {
        mockedApi.listAllPermissions.mockResolvedValue({
            default_mode: 'ask', sessions: [{ session_id: 'chat-3', mode: 'auto', grants: [] }],
        });
        render(<PermissionsSettings />);
        fireEvent.click(await screen.findByRole('button', { name: 'Turn off Auto' }));
        await waitFor(() => expect(mockedApi.setPermissionMode).toHaveBeenCalledWith('chat-3', 'ask'));
    });

    it.each(['auto', 'full_access'] as const)('leaves out plain Auto chats when new chats start in %s', async (default_mode) => {
        mockedApi.listAllPermissions.mockResolvedValue({
            default_mode,
            sessions: [
                { session_id: 'plain-auto', mode: 'auto', grants: [] },
                { session_id: 'auto-with-grant', mode: 'auto', grants: ROWS[0].grants },
                { session_id: 'full', mode: 'full_access', grants: [] },
            ],
        });
        render(<PermissionsSettings />);
        expect(await screen.findByRole('region', { name: 'auto-with-grant' })).toBeInTheDocument();
        expect(screen.getByRole('region', { name: 'full' })).toBeInTheDocument();
        expect(screen.queryByRole('region', { name: 'plain-auto' })).not.toBeInTheDocument();
    });

    it('turns off Workspace for a chat, by its own name', async () => {
        mockedApi.listAllPermissions.mockResolvedValue({
            default_mode: 'ask', sessions: [{ session_id: 'chat-4', mode: 'workspace', grants: [] }],
        });
        render(<PermissionsSettings />);
        fireEvent.click(await screen.findByRole('button', { name: 'Turn off Workspace' }));
        expect(screen.queryByRole('button', { name: 'Turn off full access' })).toBeNull();
        await waitFor(() => expect(mockedApi.setPermissionMode).toHaveBeenCalledWith('chat-4', 'ask'));
    });

    it('never offers Workspace as the default for new chats', async () => {
        mockedApi.listAllPermissions.mockResolvedValue({ default_mode: 'ask', sessions: [] });
        render(<PermissionsSettings />);
        const radios = await screen.findAllByRole('radio');
        expect(radios.map((r) => r.textContent)).toEqual(['Ask', 'Auto', 'Full access']);
    });

    describe('default for new chats', () => {
        const choice = async (name: 'Ask' | 'Auto' | 'Full access') => {
            const radio = await screen.findByRole('radio', { name });
            await waitFor(() => expect(radio).toBeEnabled());
            return radio;
        };

        beforeEach(() => {
            mockedApi.setDefaultPermissionMode.mockResolvedValue({ default_mode: 'full_access' });
        });

        it('shows the saved default', async () => {
            mockedApi.listAllPermissions.mockResolvedValue({ default_mode: 'full_access', sessions: [] });
            render(<PermissionsSettings />);
            await waitFor(async () => expect(await choice('Full access')).toHaveAttribute('aria-checked', 'true'));
            expect(await choice('Ask')).toHaveAttribute('aria-checked', 'false');
            expect(screen.getByText(/Every new chat runs commands and changes files without asking/)).toBeInTheDocument();
        });

        it('saves nothing until the risk is acknowledged', async () => {
            render(<PermissionsSettings />);
            const full = await choice('Full access');
            fireEvent.click(full);
            const warning = await screen.findByRole('alert');
            expect(warning).toHaveTextContent(/without asking you first/);
            expect(warning).not.toHaveTextContent(/TUI|\/full-access/);
            expect(full).toHaveAttribute('aria-checked', 'false');
            expect(mockedApi.setDefaultPermissionMode).not.toHaveBeenCalled();

            fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
            expect(screen.queryByRole('alert')).not.toBeInTheDocument();
            expect(mockedApi.setDefaultPermissionMode).not.toHaveBeenCalled();
        });

        it('turns it on after the explicit confirm, then reloads', async () => {
            render(<PermissionsSettings />);
            fireEvent.click(await choice('Full access'));
            fireEvent.click(screen.getByRole('button', { name: 'Turn on full access for new chats' }));
            await waitFor(() => expect(mockedApi.setDefaultPermissionMode).toHaveBeenCalledExactlyOnceWith('full_access'));
            await waitFor(() => expect(mockedApi.listAllPermissions).toHaveBeenCalledTimes(2));
        });

        it('chooses Auto with one click, no warning', async () => {
            mockedApi.setDefaultPermissionMode.mockResolvedValue({ default_mode: 'auto' });
            render(<PermissionsSettings />);
            fireEvent.click(await choice('Auto'));
            await waitFor(() => expect(mockedApi.setDefaultPermissionMode).toHaveBeenCalledExactlyOnceWith('auto'));
            expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        });

        it('says what Auto means for new chats', async () => {
            mockedApi.listAllPermissions.mockResolvedValue({ default_mode: 'auto', sessions: [] });
            render(<PermissionsSettings />);
            expect(await screen.findByText(/ask before anything that could do lasting harm/)).toBeInTheDocument();
        });

        it('goes back to Ask with one click', async () => {
            mockedApi.listAllPermissions.mockResolvedValue({ default_mode: 'full_access', sessions: [] });
            mockedApi.setDefaultPermissionMode.mockResolvedValue({ default_mode: 'ask' });
            render(<PermissionsSettings />);
            await waitFor(async () => expect(await choice('Full access')).toHaveAttribute('aria-checked', 'true'));
            fireEvent.click(await choice('Ask'));
            await waitFor(() => expect(mockedApi.setDefaultPermissionMode).toHaveBeenCalledExactlyOnceWith('ask'));
        });

        it('a saved change moves the new-chat mode at once, every way', async () => {
            useChatStore.setState({
                defaultPermissionMode: 'full_access', draftPermissionMode: 'full_access', draftPermissionModeChosen: false,
            });
            mockedApi.listAllPermissions.mockResolvedValue({ default_mode: 'full_access', sessions: [] });
            mockedApi.setDefaultPermissionMode.mockImplementation(async (mode) => {
                mockedApi.listAllPermissions.mockResolvedValue({ default_mode: mode, sessions: [] });
                return { default_mode: mode };
            });
            render(<PermissionsSettings />);
            await waitFor(async () => expect(await choice('Full access')).toHaveAttribute('aria-checked', 'true'));

            fireEvent.click(await choice('Ask'));
            await waitFor(() => expect(useChatStore.getState().draftPermissionMode).toBe('ask'));
            expect(useChatStore.getState().defaultPermissionMode).toBe('ask');

            fireEvent.click(await choice('Auto'));
            await waitFor(() => expect(useChatStore.getState().draftPermissionMode).toBe('auto'));

            fireEvent.click(await choice('Full access'));
            fireEvent.click(screen.getByRole('button', { name: 'Turn on full access for new chats' }));
            await waitFor(() => expect(useChatStore.getState().draftPermissionMode).toBe('full_access'));
            expect(useChatStore.getState().defaultPermissionMode).toBe('full_access');
        });

        it('shows why saving failed and keeps the saved choice', async () => {
            mockedApi.setDefaultPermissionMode.mockRejectedValue(new Error('config is read-only'));
            render(<PermissionsSettings />);
            const full = await choice('Full access');
            fireEvent.click(full);
            fireEvent.click(screen.getByRole('button', { name: 'Turn on full access for new chats' }));
            expect(await screen.findByText('config is read-only')).toBeInTheDocument();
            expect(full).toHaveAttribute('aria-checked', 'false');
            expect(await choice('Ask')).toHaveAttribute('aria-checked', 'true');
        });
    });

    describe('allowed in every chat', () => {
        const SAVED = [
            { key: 'run_shell_command:gh issue list', label: 'gh issue list', at: 1 },
            { key: 'write_file:notes.md', label: 'editing notes.md', at: 2 },
        ];

        it('says how to add one when there is none', async () => {
            render(<PermissionsSettings />);
            const card = await screen.findByRole('region', { name: 'Allowed in every chat' });
            expect(card).toHaveTextContent('Nothing is allowed in every chat');
            expect(within(card).queryByRole('button')).not.toBeInTheDocument();
        });

        it('never says nothing is allowed while one is', async () => {
            mockedApi.listAllPermissions.mockResolvedValue({ default_mode: 'ask', sessions: [], saved: SAVED });
            render(<PermissionsSettings />);
            await screen.findByText('gh issue list');
            expect(screen.queryByText('No chat has full access or anything allowed without asking.')).not.toBeInTheDocument();
        });

        it('lists each one and removes it by its key, then reloads', async () => {
            mockedApi.listAllPermissions.mockResolvedValue({ default_mode: 'ask', sessions: [], saved: SAVED });
            mockedApi.removeSavedGrants.mockResolvedValue({ saved: [SAVED[1]] });
            fakeClock();
            render(<PermissionsSettings />);
            const card = await screen.findByRole('region', { name: 'Allowed in every chat' });
            expect(within(card).getByText('gh issue list')).toBeInTheDocument();
            expect(within(card).getByText('editing notes.md')).toBeInTheDocument();
            fireEvent.click(within(card).getByRole('button', { name: 'Remove gh issue list' }));
            await finish();
            await waitFor(() => expect(mockedApi.removeSavedGrants).toHaveBeenCalledExactlyOnceWith('run_shell_command:gh issue list'));
            await waitFor(() => expect(mockedApi.listAllPermissions).toHaveBeenCalledTimes(2));
        });

        it('removes them all at once', async () => {
            mockedApi.listAllPermissions.mockResolvedValue({ default_mode: 'ask', sessions: [], saved: SAVED });
            mockedApi.removeSavedGrants.mockResolvedValue({ saved: [] });
            fakeClock();
            render(<PermissionsSettings />);
            fireEvent.click(await screen.findByRole('button', { name: 'Remove all' }));
            await finish();
            await waitFor(() => expect(mockedApi.removeSavedGrants).toHaveBeenCalledExactlyOnceWith());
        });

        it('shows why a removal failed, and keeps the row', async () => {
            mockedApi.listAllPermissions.mockResolvedValue({ default_mode: 'ask', sessions: [], saved: SAVED });
            mockedApi.removeSavedGrants.mockRejectedValue(new Error("Couldn't remove it (disk full), so it is still allowed."));
            fakeClock();
            render(<PermissionsSettings />);
            fireEvent.click(await screen.findByRole('button', { name: 'Remove gh issue list' }));
            await finish();
            expect(await screen.findByRole('alert')).toHaveTextContent('still allowed');
            expect(screen.getByText('gh issue list')).toBeInTheDocument();
        });
    });
});
