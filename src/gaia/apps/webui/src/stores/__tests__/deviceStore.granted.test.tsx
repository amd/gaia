// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** What a paired phone gave a new chat shows on the PC as a notice that opens the chat and asks nothing. */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { handleDeviceEvent, useDeviceStore } from '../deviceStore';
import { useNotificationStore } from '../notificationStore';
import { NotificationCenter } from '../../components/NotificationCenter';
import { stripIsolates } from '../../i18n/registry';
import type { DeviceAccessStatus, PairedDevice } from '../../services/devicesApi';

const STATUS: DeviceAccessStatus = {
    listening: true, port: 4243, error_code: null, error_detail: null, pairing_open: false, pairing_expires_at: null,
    idle_expiry_days: 90, pending_expiry_minutes: 10, failed_redemptions: [],
};
const PHONE: PairedDevice = { id: 'dev-1', name: 'Pixel 9', platform: 'android', status: 'allowed', created_at: '2026-12-01T10:00:00Z' };

const granted = (extra: Record<string, unknown> = {}) => ({
    type: 'device_granted', device_id: 'dev-1', session_id: 'chat-7', title: 'Tax receipts',
    folders: ['C:\\Users\\me\\Documents\\Taxes'], documents: 2, ...extra,
});

let devicesReply: { status: number; body: unknown };

beforeEach(() => {
    useDeviceStore.setState({ available: null, status: null, devices: [], loadError: null });
    useNotificationStore.setState({ notifications: [], typeFilter: null });
    devicesReply = { status: 200, body: { devices: [PHONE] } };
    vi.stubGlobal('fetch', vi.fn(async (input: string) => {
        const path = new URL(input, 'http://localhost').pathname;
        if (path === '/api/devices/feature') return Response.json({ enabled: true });
        if (path === '/api/devices/status') return Response.json(STATUS);
        if (path === '/api/devices') return new Response(JSON.stringify(devicesReply.body), { status: devicesReply.status, headers: { 'content-type': 'application/json' } });
        throw new Error(`no route for ${path}`);
    }));
});

afterEach(() => vi.unstubAllGlobals());

const notices = () => useNotificationStore.getState().notifications;

describe('device_granted', () => {
    it('names the phone from a fresh device list and says what the chat got', async () => {
        expect(handleDeviceEvent(granted())).toBe(true);
        await waitFor(() => expect(notices()).toHaveLength(1));
        const [n] = notices();
        expect(n.title).toBe('Pixel 9 gave a chat access to this PC');
        expect(stripIsolates(n.message)).toBe('Chat: Tax receipts. Folder: C:\\Users\\me\\Documents\\Taxes. 2 documents from your library.');
        expect(n.sessionId).toBe('chat-7');
        expect(n.actions).toEqual(['open_chat']);
        // Information only: nothing to allow, deny or review.
        expect(n.deviceId).toBeUndefined();
        expect(n.type).not.toBe('permission_request');
    });

    it('says "a paired device" when the phone is not in the list', async () => {
        devicesReply = { status: 200, body: { devices: [] } };
        handleDeviceEvent(granted());
        await waitFor(() => expect(notices()).toHaveLength(1));
        expect(notices()[0].title).toBe('A paired device gave a chat access to this PC');
    });

    it('still shows the notice when the device list cannot be read', async () => {
        devicesReply = { status: 500, body: { detail: 'boom' } };
        handleDeviceEvent(granted());
        await waitFor(() => expect(notices()).toHaveLength(1));
        expect(notices()[0].title).toBe('A paired device gave a chat access to this PC');
        expect(useDeviceStore.getState().loadError).toBeTruthy();
    });

    it('lists every folder, and leaves out what the grant did not include', async () => {
        handleDeviceEvent(granted({ title: null, folders: ['/home/me/a', '/home/me/b'], documents: 0 }));
        await waitFor(() => expect(notices()).toHaveLength(1));
        expect(stripIsolates(notices()[0].message)).toBe('Folders: /home/me/a, /home/me/b.');
    });

    it('shows one notice per chat when the same grant event repeats', async () => {
        handleDeviceEvent(granted());
        handleDeviceEvent(granted());
        await waitFor(() => expect(notices().length).toBeGreaterThan(0));
        await new Promise((r) => setTimeout(r, 20));
        expect(notices().filter((n) => n.id === 'device-granted-chat-7')).toHaveLength(1);
    });

    it('leaves other events alone', () => {
        expect(handleDeviceEvent({ type: 'device_grant_left' })).toBe(false);
        expect(handleDeviceEvent({ type: 'set_active_session' })).toBe(false);
        expect(handleDeviceEvent({})).toBe(false);
    });

    it('opens the chat from the notification panel', async () => {
        handleDeviceEvent(granted());
        await waitFor(() => expect(notices()).toHaveLength(1));
        const onOpenChat = vi.fn();
        const onClose = vi.fn();
        render(<NotificationCenter onClose={onClose} onOpenChat={onOpenChat} />);
        expect(screen.queryByRole('button', { name: 'Review' })).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Open chat' }));
        expect(onOpenChat).toHaveBeenCalledWith('chat-7');
        expect(onClose).toHaveBeenCalled();
    });
});
