// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A call Auto mode flagged says why it asked, above the usual buttons. */

import { fireEvent, render, screen } from '@testing-library/react';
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

    it('shows a fixed reason from its code, in the chosen language, without repeating Auto mode', () => {
        show({ autoReason: 'Auto mode always asks before this.', autoReasonCode: 'always_asked' });
        expect(screen.getByTestId('perm-auto-reason').textContent).toBe('Auto mode always asks before this.');
    });

    it('says plainly that a check could not run, with what went wrong under Details', () => {
        const raw = 'Error in chat completions (status 500) from the model server at localhost:59331: {"error":"x"}';
        show({ autoReason: 'x', autoReasonCode: 'check_failed', autoReasonDetail: raw });
        expect(screen.getByTestId('perm-auto-reason').textContent).toBe("Auto mode couldn't check this action, so it's asking you.");
        expect(screen.queryByText(/status 500/)).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: 'Details' }));
        expect(screen.getByTestId('perm-auto-detail').textContent).toBe(raw);
    });

    it('shows the reason the model wrote, as it wrote it', () => {
        show({ autoReason: 'Borra la carpeta Documentos.', autoReasonCode: 'flagged' });
        expect(screen.getByTestId('perm-auto-reason')).toHaveTextContent('Borra la carpeta Documentos.');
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
        showPermissionRequest({
            type: 'permission_request', tool: 'run_shell_command', confirm_id: 'c-10',
            args: { command: 'pytest' }, auto_reason: 'x', auto_reason_code: 'check_failed',
            auto_reason_detail: ' timed out ',
        }, 'chat-1');
        const failed = useNotificationStore.getState().notifications.find((x) => x.id === 'c-10');
        expect(failed?.autoReasonCode).toBe('check_failed');
        expect(failed?.autoReasonDetail).toBe('timed out');
    });

    it('leaves a blank reason out', () => {
        showPermissionRequest({
            type: 'permission_request', tool: 'run_shell_command', confirm_id: 'c-10',
            args: { command: 'ls' }, auto_reason: '   ',
        }, 'chat-1');
        expect(useNotificationStore.getState().notifications.find((x) => x.id === 'c-10')?.autoReason).toBeUndefined();
    });
});
