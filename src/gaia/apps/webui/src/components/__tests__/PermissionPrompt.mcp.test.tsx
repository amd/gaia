// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A connector's permission card: it names the server, shows the call sent, and grants this chat only. */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PermissionPrompt } from '../PermissionPrompt';
import { useNotificationStore } from '../../stores/notificationStore';
import { permissionRequestNotification } from '../../utils/toolEvents.core';
import { tEn } from '../../i18n/translator';
import type { StreamEvent } from '../../types';
import type { GaiaNotification } from '../../types/agent';

const originalRespond = useNotificationStore.getState().respondToPermission;
const respond = vi.fn();

function card(over: Partial<GaiaNotification> = {}): GaiaNotification {
    return {
        id: 'perm-1', type: 'permission_request', agentId: 'chat-1', sessionId: 'chat-1',
        agentName: 'GAIA', title: '', message: '', timestamp: 1, read: false, dismissed: false, priority: 'high',
        tool: 'mcp_tide_tide_height', mcpServer: 'tide', mcpServerLabel: 'tide', mcpTool: 'tide_height',
        toolArgs: { harbour: 'Whitby' }, alwaysScope: 'mcp:tide:tide_height', alwaysLabel: 'tide_height (tide)',
        ...over,
    };
}

const show = (over: Partial<GaiaNotification> = {}) => {
    useNotificationStore.getState().addNotification(card(over));
    return render(<PermissionPrompt sessionId="chat-1" />);
};

beforeEach(() => {
    localStorage.clear();
    respond.mockReset().mockResolvedValue(undefined);
    useNotificationStore.setState({ notifications: [], respondToPermission: respond });
});
afterEach(() => {
    localStorage.clear();
    useNotificationStore.setState({ notifications: [], respondToPermission: originalRespond });
});

describe('a connector tool permission card', () => {
    it('names the connector instead of repeating the packed tool id', () => {
        show();
        expect(screen.getByRole('heading')).toHaveTextContent('Let GAIA use tide?');
        expect(screen.getByRole('alertdialog')).not.toHaveTextContent('mcp_tide_tide_height');
    });

    it('says the tool and the arguments the server gets, on the line under it', () => {
        show();
        expect(screen.getByRole('alertdialog')).toHaveTextContent('tide height · harbour: Whitby');
    });

    it('lists exactly the arguments the prompt carries in Details', () => {
        show();
        fireEvent.click(screen.getByRole('button', { name: 'Details' }));
        const details = screen.getByRole('alertdialog').querySelector('.perm-card-args pre');
        expect(details?.textContent).toContain('"harbour": "Whitby"');
        expect(details?.textContent).not.toContain('working_directory');
    });

    it('shows line breaks in an argument as line breaks, with no hidden-characters warning', () => {
        show({ toolArgs: { body: 'first line\nsecond line' } });
        const dialog = screen.getByRole('alertdialog');
        expect(dialog).toHaveTextContent('body: first line');
        expect(dialog.textContent).toContain('first line\nsecond line');
        expect(dialog.textContent).not.toContain('[U+000A]');
        expect(screen.queryByTestId('perm-hidden-note')).not.toBeInTheDocument();
    });

    it.each([
        ['ZWJ', '\u200d', '[U+200D]'],
        ['RLM', '\u200f', '[U+200F]'],
        ['right-to-left override', '\u202e', '[U+202E]'],
    ])('codes a hidden %s in a web address argument and warns', (_name, invisible, coded) => {
        show({ toolArgs: { url: `https://example.com/a${invisible}b` } });
        const dialog = screen.getByRole('alertdialog');
        expect(dialog.textContent).toContain(`a${coded}b`);
        expect(screen.getByTestId('perm-hidden-note')).toBeInTheDocument();
    });

    it('codes a hidden character in a list argument and warns', () => {
        show({ toolArgs: { urls: ['https://example.com/a\u202eb'] } });
        const dialog = screen.getByRole('alertdialog');
        expect(dialog.textContent).toContain('a[U+202E]b');
        expect(screen.getByTestId('perm-hidden-note')).toBeInTheDocument();
    });

    it('codes a hidden character in a nested object argument and warns', () => {
        show({ toolArgs: { payload: { url: 'https://example.com/a\u200db' } } });
        const dialog = screen.getByRole('alertdialog');
        expect(dialog.textContent).toContain('a[U+200D]b');
        expect(screen.getByTestId('perm-hidden-note')).toBeInTheDocument();
    });

    it('codes a hidden character in an argument name and warns', () => {
        show({ toolArgs: { ['ur\u200dl']: 'x' } });
        const dialog = screen.getByRole('alertdialog');
        expect(dialog.textContent).toContain('ur[U+200D]l:');
        expect(screen.getByTestId('perm-hidden-note')).toBeInTheDocument();
    });

    it('codes a hidden character in the tool name and warns', () => {
        show({ mcpTool: 'tide\u200dheight' });
        const dialog = screen.getByRole('alertdialog');
        expect(dialog.textContent).toContain('tide[U+200D]height');
        expect(screen.getByTestId('perm-hidden-note')).toBeInTheDocument();
    });

    it('keeps a joiner in ordinary prose as written, with no warning', () => {
        show({ toolArgs: { body: 'bridge\u200dword' } });
        const dialog = screen.getByRole('alertdialog');
        expect(dialog.textContent).toContain('bridge\u200dword');
        expect(screen.queryByTestId('perm-hidden-note')).not.toBeInTheDocument();
    });

    it('does not list GAIA\'s own risk note among the arguments sent', () => {
        show({ toolArgs: { harbour: 'Whitby', _risk_note: 'This call keeps a copy outside the chat.' } });
        const dialog = screen.getByRole('alertdialog');
        const shown = dialog.querySelector('.perm-card-pre');
        expect(shown?.textContent).toContain('harbour: Whitby');
        expect(shown?.textContent).not.toContain('_risk_note');
        expect(shown?.textContent).not.toContain('keeps a copy');

        fireEvent.click(screen.getByRole('button', { name: 'Details' }));
        const details = dialog.querySelector('.perm-card-args pre');
        expect(details?.textContent).toContain('"harbour": "Whitby"');
        expect(details?.textContent).not.toContain('_risk_note');
        expect(details?.textContent).not.toContain('keeps a copy');
    });

    it('offers a lasting answer for this chat only, and sends it', async () => {
        show();
        expect(screen.queryByTestId('perm-everywhere')).not.toBeInTheDocument();
        fireEvent.click(screen.getByTestId('perm-always'));
        await waitFor(() => expect(respond).toHaveBeenCalledExactlyOnceWith('perm-1', 'always'));
    });

    it('cannot be turned into an every-chat answer by an earlier choice', async () => {
        localStorage.setItem('gaia:always-allow-everywhere', '1');
        // In-process, the backend words the offered scope rather than sending its key.
        show({ alwaysScope: 'tide_height (tide)' });
        expect(screen.queryByTestId('perm-everywhere')).not.toBeInTheDocument();
        expect(screen.getByTestId('perm-always')).toHaveTextContent('in this chat');
        fireEvent.click(screen.getByTestId('perm-always'));
        await waitFor(() => expect(respond).toHaveBeenCalledExactlyOnceWith('perm-1', 'always'));
    });

    it('carries the connector identity from the stream event to the notification', () => {
        const event: StreamEvent = {
            type: 'permission_request', tool: 'mcp_tide_tide_height', confirm_id: 'c1',
            args: { harbour: 'Whitby' }, always_scope: 'mcp:tide:tide_height',
            mcp_server: 'tide', mcp_server_label: 'Tide', mcp_tool: 'tide_height',
        };
        const n = permissionRequestNotification(event, 'chat-1', [], tEn);
        expect([n.mcpServer, n.mcpServerLabel, n.mcpTool]).toEqual(['tide', 'Tide', 'tide_height']);
    });
});
