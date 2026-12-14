// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Auto mode on the composer's permission chip: GAIA decides which actions need asking. */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { PermissionModeChip } from '../PermissionModeChip';
import { useChatStore } from '../../stores/chatStore';
import { useNotificationStore } from '../../stores/notificationStore';
import * as api from '../../services/api';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);

beforeEach(() => {
    vi.clearAllMocks();
    useChatStore.setState({ draftPermissionMode: 'ask' });
    useNotificationStore.setState({ notifications: [] });
    mockedApi.getPermissions.mockResolvedValue({ session_id: 'chat-1', mode: 'ask', grants: [] });
    mockedApi.setPermissionMode.mockResolvedValue({ session_id: 'chat-1', mode: 'auto', grants: [] });
});

function openMenu() {
    fireEvent.click(screen.getByRole('button', { name: /Permission mode/ }));
    return screen.getByRole('dialog', { name: 'Permission mode' });
}

describe('Auto on the permission chip', () => {
    it('lists Auto between Ask and Full access, saying what it does', async () => {
        render(<PermissionModeChip sessionId="chat-1" />);
        await waitFor(() => expect(mockedApi.getPermissions).toHaveBeenCalled());
        const items = within(openMenu()).getAllByRole('button').map((b) => b.textContent ?? '');
        expect(items[0]).toMatch(/^Ask before acting/);
        expect(items[1]).toMatch(/^Auto/);
        expect(items[1]).toMatch(/GAIA asks before anything that could do lasting harm/);
        expect(items[2]).toMatch(/^Workspace/);
        expect(items[3]).toMatch(/^Full access/);
        expect(items).toHaveLength(4);
    });

    it('turns Auto on with one click, no warning', async () => {
        render(<PermissionModeChip sessionId="chat-1" />);
        await waitFor(() => expect(mockedApi.getPermissions).toHaveBeenCalled());
        fireEvent.click(within(openMenu()).getByRole('button', { name: /^Auto/ }));
        await waitFor(() => expect(mockedApi.setPermissionMode).toHaveBeenCalledExactlyOnceWith('chat-1', 'auto'));
        expect(await screen.findByRole('button', { name: 'Permission mode: auto' })).toHaveTextContent('Auto');
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    });

    it('says the question already waiting still needs an answer after switching to Auto', async () => {
        useNotificationStore.setState({
            notifications: [{
                id: 'n-1', type: 'permission_request', agentId: 'gaia', agentName: 'GAIA', title: 'Allow?', message: '',
                timestamp: 0, read: false, dismissed: false, priority: 'high', tool: 'run_shell_command', sessionId: 'chat-1', confirmId: 'c-1',
            }],
        });
        render(<PermissionModeChip sessionId="chat-1" />);
        await waitFor(() => expect(mockedApi.getPermissions).toHaveBeenCalled());
        const menu = openMenu();
        fireEvent.click(within(menu).getByRole('button', { name: /^Auto/ }));
        expect(await within(menu).findByRole('status')).toHaveTextContent('Auto starts from the next step');
    });

    it('holds Auto as the new chat\'s mode without calling the API', () => {
        render(<PermissionModeChip sessionId={null} />);
        fireEvent.click(within(openMenu()).getByRole('button', { name: /^Auto/ }));
        expect(useChatStore.getState().draftPermissionMode).toBe('auto');
        expect(mockedApi.setPermissionMode).not.toHaveBeenCalled();
    });
});
