// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A call Auto mode flagged says why it asked, above the usual buttons. */

import { render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PermissionPrompt } from '../PermissionPrompt';
import { useNotificationStore } from '../../stores/notificationStore';
import { showPermissionRequest } from '../../utils/toolEvents';
import type { GaiaNotification } from '../../types/agent';

const originalRespond = useNotificationStore.getState().respondToPermission;

const REASON = 'This deletes your Documents folder, which is outside this chat\'s folder and cannot be undone.';

function show(over: Partial<GaiaNotification>) {
    useNotificationStore.getState().addNotification({
        id: 'perm-1', type: 'permission_request', agentId: 'chat-1', sessionId: 'chat-1',
        agentName: 'GAIA', title: '', message: '', timestamp: 1, read: false, dismissed: false,
        priority: 'high', tool: 'run_shell_command', toolLabel: 'running a shell command',
        toolArgs: { command: 'rm -rf ~/Documents' }, ...over,
    });
    render(<PermissionPrompt sessionId="chat-1" />);
}

beforeEach(() => {
    useNotificationStore.setState({ notifications: [], respondToPermission: vi.fn().mockResolvedValue(undefined) });
});
afterEach(() => {
    useNotificationStore.setState({ notifications: [], respondToPermission: originalRespond });
});

describe('a prompt Auto mode raised', () => {
    it('says Auto stopped to ask, and why', () => {
        show({ autoReason: REASON });
        const note = screen.getByTestId('perm-auto-reason');
        expect(note).toHaveTextContent(`Auto mode stopped to ask: ${REASON}`);
        // The command it asks about is still shown, and the buttons are the usual ones.
        expect(screen.getByText('rm -rf ~/Documents')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /Deny/ })).toBeInTheDocument();
    });

    it('says nothing about Auto on an ordinary prompt', () => {
        show({});
        expect(screen.queryByTestId('perm-auto-reason')).toBeNull();
    });

    it('shows characters that do not print as codes, so the reason reads as it is', () => {
        show({ autoReason: 'Deletes \u202Etxt.exe' });
        expect(screen.getByTestId('perm-auto-reason').textContent).not.toContain('\u202E');
    });

    it('carries the reason from the permission_request event', () => {
        showPermissionRequest({
            type: 'permission_request', tool: 'run_shell_command', confirm_id: 'c-9',
            args: { command: 'git push --force' }, auto_reason: `  ${REASON}  `,
        }, 'chat-1');
        const n = useNotificationStore.getState().notifications.find((x) => x.id === 'c-9');
        expect(n?.autoReason).toBe(REASON);
    });

    it('leaves a blank reason out', () => {
        showPermissionRequest({
            type: 'permission_request', tool: 'run_shell_command', confirm_id: 'c-10',
            args: { command: 'ls' }, auto_reason: '   ',
        }, 'chat-1');
        expect(useNotificationStore.getState().notifications.find((x) => x.id === 'c-10')?.autoReason).toBeUndefined();
    });
});
