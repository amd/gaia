// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PermissionModeChip } from '../PermissionModeChip';
import { useActiveAgentStore } from '../../stores/activeAgentStore';
import { useChatStore } from '../../stores/chatStore';
import { useNotificationStore } from '../../stores/notificationStore';
import { readsAs } from '../../test/readsAs';
import * as api from '../../services/api';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);

beforeEach(() => {
    vi.clearAllMocks();
    useChatStore.setState({ draftPermissionMode: 'ask' });
    useNotificationStore.setState({ notifications: [] });
    useActiveAgentStore.setState({ current: null });
    mockedApi.getPermissions.mockResolvedValue({ session_id: 'chat-1', mode: 'ask', grants: [] });
    mockedApi.setPermissionMode.mockResolvedValue({ session_id: 'chat-1', mode: 'full_access', grants: [] });
});

function openMenu() {
    fireEvent.click(screen.getByRole('button', { name: /Permission mode/ }));
    return screen.getByRole('dialog', { name: 'Permission mode' });
}

describe('PermissionModeChip on an existing chat', () => {
    it('shows the chat\'s current mode', async () => {
        mockedApi.getPermissions.mockResolvedValue({ session_id: 'chat-1', mode: 'full_access', grants: [] });
        render(<PermissionModeChip sessionId="chat-1" />);
        expect(await screen.findByRole('button', { name: 'Permission mode: full access' })).toBeInTheDocument();
        expect(mockedApi.getPermissions).toHaveBeenCalledWith('chat-1');
    });

    it('needs a confirming click before turning on full access', async () => {
        render(<PermissionModeChip sessionId="chat-1" />);
        await waitFor(() => expect(mockedApi.getPermissions).toHaveBeenCalled());
        const menu = openMenu();

        fireEvent.click(within(menu).getByRole('button', { name: /Full access/ }));
        expect(mockedApi.setPermissionMode).not.toHaveBeenCalled();
        expect(within(menu).getByRole('alert')).toHaveTextContent('without asking');

        fireEvent.click(within(menu).getByRole('button', { name: 'Turn it on' }));
        await waitFor(() => expect(mockedApi.setPermissionMode).toHaveBeenCalledExactlyOnceWith('chat-1', 'full_access'));
        expect(await screen.findByRole('button', { name: 'Permission mode: full access' })).toBeInTheDocument();
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('says the question already waiting still needs an answer after switching to full access', async () => {
        useNotificationStore.setState({
            notifications: [{
                id: 'n-1', type: 'permission_request', agentId: 'gaia', agentName: 'GAIA', title: 'Allow?', message: '',
                timestamp: 0, read: false, dismissed: false, priority: 'high', tool: 'run_shell_command', sessionId: 'chat-1', confirmId: 'c-1',
            }],
        });
        render(<PermissionModeChip sessionId="chat-1" />);
        await waitFor(() => expect(mockedApi.getPermissions).toHaveBeenCalled());
        const menu = openMenu();
        fireEvent.click(within(menu).getByRole('button', { name: /Full access/ }));
        fireEvent.click(within(menu).getByRole('button', { name: 'Turn it on' }));

        expect(await within(menu).findByRole('status')).toHaveTextContent('still needs your answer');
        expect(screen.getByRole('dialog', { name: 'Permission mode' })).toBeInTheDocument();
    });

    it('turns full access off without a confirmation', async () => {
        mockedApi.getPermissions.mockResolvedValue({ session_id: 'chat-1', mode: 'full_access', grants: [] });
        mockedApi.setPermissionMode.mockResolvedValue({ session_id: 'chat-1', mode: 'ask', grants: [] });
        render(<PermissionModeChip sessionId="chat-1" />);
        await screen.findByRole('button', { name: 'Permission mode: full access' });
        const menu = openMenu();
        fireEvent.click(within(menu).getByRole('button', { name: /Ask before acting/ }));
        await waitFor(() => expect(mockedApi.setPermissionMode).toHaveBeenCalledWith('chat-1', 'ask'));
    });

    it('shows why the mode could not be changed', async () => {
        mockedApi.setPermissionMode.mockRejectedValue(new Error('Chat not found'));
        render(<PermissionModeChip sessionId="chat-1" />);
        await waitFor(() => expect(mockedApi.getPermissions).toHaveBeenCalled());
        const menu = openMenu();
        fireEvent.click(within(menu).getByRole('button', { name: /Full access/ }));
        fireEvent.click(within(menu).getByRole('button', { name: 'Turn it on' }));
        expect(await within(menu).findByText('Chat not found')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Permission mode: ask before acting' })).toBeInTheDocument();
    });

    it('shows the saved mode when a running agent could not be told', async () => {
        mockedApi.getPermissions.mockResolvedValueOnce({ session_id: 'chat-1', mode: 'full_access', grants: [] });
        render(<PermissionModeChip sessionId="chat-1" />);
        await screen.findByRole('button', { name: 'Permission mode: full access' });
        mockedApi.setPermissionMode.mockRejectedValue(new Error('Ask is saved, but the running agent couldn\'t be told'));
        mockedApi.getPermissions.mockResolvedValue({ session_id: 'chat-1', mode: 'ask', grants: [] });
        const menu = openMenu();
        fireEvent.click(within(menu).getByRole('button', { name: /Ask before acting/ }));
        expect(await within(menu).findByText(/Ask is saved/)).toBeInTheDocument();
        expect(await screen.findByRole('button', { name: 'Permission mode: ask before acting' })).toBeInTheDocument();
    });
});

describe('PermissionModeChip in workspace mode', () => {
    it('switches to workspace without a confirmation', async () => {
        mockedApi.setPermissionMode.mockResolvedValue({
            session_id: 'chat-1', mode: 'workspace', grants: [], workspace_folders: ['/home/me/proj'], commands_ask: null,
        });
        render(<PermissionModeChip sessionId="chat-1" />);
        await waitFor(() => expect(mockedApi.getPermissions).toHaveBeenCalled());
        const menu = openMenu();
        fireEvent.click(within(menu).getByRole('button', { name: /Workspace/ }));

        await waitFor(() => expect(mockedApi.setPermissionMode).toHaveBeenCalledExactlyOnceWith('chat-1', 'workspace'));
        expect(await screen.findByRole('button', { name: 'Permission mode: workspace' })).toBeInTheDocument();
        expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('says why commands still ask when this PC has no sandbox', async () => {
        mockedApi.setPermissionMode.mockResolvedValue({
            session_id: 'chat-1', mode: 'workspace', grants: [], workspace_folders: ['/home/me/proj'], commands_ask: 'not_installed',
        });
        render(<PermissionModeChip sessionId="chat-1" />);
        await waitFor(() => expect(mockedApi.getPermissions).toHaveBeenCalled());
        const menu = openMenu();
        fireEvent.click(within(menu).getByRole('button', { name: /Workspace/ }));

        expect(await within(menu).findByRole('status')).toHaveTextContent('install bubblewrap');
        expect(screen.getByRole('dialog', { name: 'Permission mode' })).toBeInTheDocument();
    });

    it('says when the native agent has no Python to build its sandbox with', async () => {
        mockedApi.setPermissionMode.mockResolvedValue({
            session_id: 'chat-1', mode: 'workspace', grants: [], workspace_folders: ['/home/me/proj'], commands_ask: 'no_toolhost',
        });
        render(<PermissionModeChip sessionId="chat-1" />);
        await waitFor(() => expect(mockedApi.getPermissions).toHaveBeenCalled());
        const menu = openMenu();
        fireEvent.click(within(menu).getByRole('button', { name: /Workspace/ }));

        expect(await within(menu).findByRole('status')).toHaveTextContent('no Python for the sandbox');
    });

    it('shows why workspace could not be turned on', async () => {
        mockedApi.setPermissionMode.mockRejectedValue(new Error("Add a folder to this chat first: Workspace access covers only the chat's folders."));
        render(<PermissionModeChip sessionId="chat-1" />);
        await waitFor(() => expect(mockedApi.getPermissions).toHaveBeenCalled());
        const menu = openMenu();
        fireEvent.click(within(menu).getByRole('button', { name: /Workspace/ }));

        expect(await within(menu).findByText(/Add a folder to this chat first/)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Permission mode: ask before acting' })).toBeInTheDocument();
    });

    it('is not offered on Fast and light, which would refuse it', async () => {
        useActiveAgentStore.setState({ current: 'gaiacpp' });
        render(<PermissionModeChip sessionId="chat-1" />);
        await waitFor(() => expect(mockedApi.getPermissions).toHaveBeenCalled());
        const menu = openMenu();
        expect(within(menu).queryByRole('button', { name: /Workspace/ })).not.toBeInTheDocument();
        expect(within(menu).getByRole('button', { name: /Ask before acting/ })).toBeInTheDocument();
        expect(within(menu).getByRole('button', { name: /Full access/ })).toBeInTheDocument();
    });

    it('stays listed on Fast and light for a chat already on it, so it can be seen and left', async () => {
        useActiveAgentStore.setState({ current: 'gaiacpp' });
        mockedApi.getPermissions.mockResolvedValue({
            session_id: 'chat-1', mode: 'workspace', grants: [], workspace_folders: ['/home/me/proj'], commands_ask: null,
        });
        render(<PermissionModeChip sessionId="chat-1" />);
        expect(await screen.findByRole('button', { name: 'Permission mode: workspace' })).toBeInTheDocument();
        const menu = openMenu();
        expect(within(menu).getByRole('button', { name: /Workspace/ })).toHaveAttribute('aria-pressed', 'true');
    });
});

describe('PermissionModeChip before the chat exists', () => {
    it('holds the choice as the draft mode without calling the API', async () => {
        render(<PermissionModeChip sessionId={null} />);
        const menu = openMenu();
        fireEvent.click(within(menu).getByRole('button', { name: /Full access/ }));
        expect(useChatStore.getState().draftPermissionMode).toBe('ask');
        fireEvent.click(within(menu).getByRole('button', { name: 'Turn it on' }));

        await waitFor(() => expect(useChatStore.getState().draftPermissionMode).toBe('full_access'));
        expect(mockedApi.setPermissionMode).not.toHaveBeenCalled();
        expect(mockedApi.getPermissions).not.toHaveBeenCalled();
        expect(screen.getByRole('button', { name: 'Permission mode: full access' })).toBeInTheDocument();
    });
});

describe('PermissionModeChip in Arabic', () => {
    afterEach(() => act(() => useChatStore.getState().setLocale('en')));

    it('labels the ask mode with a verb, not "the question"', () => {
        act(() => useChatStore.getState().setLocale('ar'));
        render(<PermissionModeChip sessionId={null} />);
        expect(screen.getByText(readsAs('اسأل (Ask)'))).toBeInTheDocument();
    });
});

describe('PermissionModeChip before the saved mode is known', () => {
    it('says it is checking instead of promising to ask', async () => {
        let answer!: (v: { session_id: string; mode: 'full_access'; grants: [] }) => void;
        mockedApi.getPermissions.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
        render(<PermissionModeChip sessionId="chat-1" />);

        expect(screen.getByRole('button', { name: 'Permission mode: Checking…' })).toBeInTheDocument();
        expect(screen.queryByText('Ask')).not.toBeInTheDocument();

        await act(async () => { answer({ session_id: 'chat-1', mode: 'full_access', grants: [] }); });
        expect(await screen.findByRole('button', { name: 'Permission mode: full access' })).toBeInTheDocument();
    });

    it('does not re-read an open chat when the held new-chat choice changes', async () => {
        render(<PermissionModeChip sessionId="chat-1" />);
        await screen.findByRole('button', { name: 'Permission mode: ask before acting' });
        act(() => useChatStore.setState({ draftPermissionMode: 'full_access' }));
        expect(screen.getByRole('button', { name: 'Permission mode: ask before acting' })).toBeInTheDocument();
        expect(mockedApi.getPermissions).toHaveBeenCalledTimes(1);
    });

    it('shows the mode as unknown, with a warning, when it cannot be read', async () => {
        mockedApi.getPermissions.mockRejectedValue(new Error('backend unreachable'));
        render(<PermissionModeChip sessionId="chat-1" />);

        const chip = await screen.findByRole('button', { name: 'Permission mode: Unknown' });
        expect(chip).toHaveClass('is-warning');
        expect(screen.queryByText('Ask')).not.toBeInTheDocument();
    });
});
