// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { PermissionPrompt } from '../PermissionPrompt';
import { useNotificationStore } from '../../stores/notificationStore';

const originalRespond = useNotificationStore.getState().respondToPermission;
const respond = vi.fn().mockResolvedValue(undefined);
beforeEach(() => {
    vi.clearAllMocks();
    useNotificationStore.setState({ notifications: [], respondToPermission: respond });
});
afterEach(() => { useNotificationStore.setState({ notifications: [], respondToPermission: originalRespond }); });

it.each(['share_engineering_context', 'append_engineering_context', 'approve_engineering_code', 'start_gaia_fix', 'open_engineering_app', 'revoke_engineering_context', 'allow_path_access', 'trust_project_folder'])(
    'shows one-time approval without an always option for %s', async (tool) => {
        useNotificationStore.getState().addNotification({ id: 'decision', type: 'permission_request', agentId: 'session', sessionId: 'session', agentName: 'GAIA', title: 'Review selected context', message: 'Share with configured provider', timestamp: 1, read: false, dismissed: false, priority: 'high', tool, toolArgs: { context: 'private sample' }, alwaysScope: tool });
        render(<PermissionPrompt sessionId="session" />);
        expect(screen.queryByRole('button', { name: /Always allow/ })).not.toBeInTheDocument();
        // The card words its own question; the stored English message is for the notification list.
        expect(screen.getByRole('alertdialog')).toHaveTextContent(tool === 'allow_path_access'
            ? "GAIA wants to use a file or folder outside this chat. This chat can't reach it yet. Allow it for this chat?"
            : tool === 'trust_project_folder'
                ? "GAIA would put this folder's CLAUDE.md, AGENTS.md and skills in the model's prompt, now and every time you work in it."
                : `GAIA needs your OK before ${tool}.`);
        fireEvent.click(screen.getByRole('button', { name: 'Details' }));
        expect(screen.getByText(/private sample/)).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: tool === 'allow_path_access' ? 'Allow for this chat' : tool === 'trust_project_folder' ? 'Trust this folder' : 'Allow once' }));
        await waitFor(() => expect(respond).toHaveBeenCalledWith('decision', 'allow'));
    }
);
