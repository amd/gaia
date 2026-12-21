// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Deny on a "device paired" notice: a failed unpair must show, since the device keeps its access. */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../services/devicesApi', () => ({ removeDevice: vi.fn() }));

import { NotificationCenter } from '../NotificationCenter';
import { useNotificationStore } from '../../stores/notificationStore';
import { useDeviceStore } from '../../stores/deviceStore';
import { removeDevice } from '../../services/devicesApi';
import { ApiError } from '../../services/api';
import type { GaiaNotification } from '../../types/agent';

const pairedNotice: GaiaNotification = {
    id: 'n-dev',
    type: 'security_alert',
    agentId: 'gaia',
    agentName: 'GAIA',
    title: 'A device paired with this PC',
    message: 'Phone (iOS) is waiting for you to allow or deny it.',
    timestamp: Date.now(),
    read: false,
    dismissed: false,
    priority: 'high',
    deviceId: 'dev-1',
};

const DENY_FAILED = /Could not unpair this device/;

beforeEach(() => {
    vi.mocked(removeDevice).mockReset();
    useDeviceStore.setState({ refresh: vi.fn().mockResolvedValue(undefined) });
    useNotificationStore.setState({ notifications: [pairedNotice], typeFilter: null });
});

const clickDeny = () => fireEvent.click(screen.getByRole('button', { name: 'Deny' }));

describe('NotificationCenter device Deny', () => {
    it('says so when unpairing fails, and leaves the notice open', async () => {
        vi.mocked(removeDevice).mockRejectedValue(new ApiError('boom', 500, 'boom', null));
        render(<NotificationCenter onClose={vi.fn()} />);
        clickDeny();
        expect((await screen.findByRole('alert')).textContent).toMatch(DENY_FAILED);
        expect(useNotificationStore.getState().notifications[0].response).toBeUndefined();
        expect(screen.getByRole('button', { name: 'Deny' })).toBeTruthy();
    });

    it('says so when the request never reaches the server', async () => {
        vi.mocked(removeDevice).mockRejectedValue(new TypeError('Failed to fetch'));
        render(<NotificationCenter onClose={vi.fn()} />);
        clickDeny();
        expect((await screen.findByRole('alert')).textContent).toMatch(DENY_FAILED);
    });

    it('clears the error once a retry succeeds', async () => {
        vi.mocked(removeDevice).mockRejectedValueOnce(new ApiError('boom', 500, 'boom', null)).mockResolvedValueOnce(undefined);
        render(<NotificationCenter onClose={vi.fn()} />);
        clickDeny();
        await screen.findByRole('alert');
        clickDeny();
        await waitFor(() => expect(useNotificationStore.getState().notifications[0].response).toBe('deny'));
        expect(screen.queryByRole('alert')).toBeNull();
        expect(screen.getByText('Denied')).toBeTruthy();
    });

    it('treats 404 as already unpaired, with no error', async () => {
        vi.mocked(removeDevice).mockRejectedValue(new ApiError('gone', 404, 'gone', null));
        render(<NotificationCenter onClose={vi.fn()} />);
        clickDeny();
        await waitFor(() => expect(useNotificationStore.getState().notifications[0].response).toBe('deny'));
        expect(screen.queryByRole('alert')).toBeNull();
    });
});
