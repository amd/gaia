// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Phones and tablets shows on the PC once the backend answers, on or off, even if the first read ran before it was up (#11033). */

import { render, screen, waitFor } from '@testing-library/react';
import { act } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SettingsDialog } from '../SettingsDialog';
import { useChatStore } from '../../../stores/chatStore';
import { useDeviceStore } from '../../../stores/deviceStore';

vi.mock('../ConnectorsPane', () => ({ ConnectorsPane: () => <p>connectors pane</p> }));

const STATUS = {
    listening: true, port: 4243, error_code: null, error_detail: null, pairing_open: false, pairing_expires_at: null,
    idle_expiry_days: 90, pending_expiry_minutes: 10, failed_redemptions: [],
};

let backend: 'down' | 'up' | 'off' | 'forbidden';

beforeEach(() => {
    backend = 'down';
    useChatStore.setState({ settingsSection: null });
    useDeviceStore.setState({ available: null, enabled: null, status: null, devices: [], loadError: null });
    vi.spyOn(console, 'error').mockImplementation(() => {});
    vi.stubGlobal('fetch', vi.fn(async (input: string) => {
        if (backend === 'down') throw new TypeError('Failed to fetch');
        if (backend === 'forbidden') return new Response(JSON.stringify({ detail: 'off' }), { status: 403, headers: { 'content-type': 'application/json' } });
        const path = new URL(input, 'http://localhost').pathname;
        if (path === '/api/devices/feature') return Response.json({ enabled: backend === 'up' });
        if (path === '/api/devices/status') return Response.json(STATUS);
        return Response.json({ devices: [] });
    }));
});

afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

const tab = () => screen.queryByRole('button', { name: /^Phones and tablets/ });

describe('Phones and tablets row after a late backend', () => {
    it('stays hidden after a failed first read, then shows when Settings opens and the backend answers', async () => {
        await useDeviceStore.getState().refresh();
        expect(useDeviceStore.getState().available).toBeNull();
        render(<SettingsDialog onUseSkill={vi.fn()} />);

        backend = 'up';
        act(() => useChatStore.setState({ settingsSection: 'connectors' }));

        await waitFor(() => expect(tab()).toBeInTheDocument());
    });

    it('shows on the PC while phones and tablets are off', async () => {
        backend = 'off';
        await useDeviceStore.getState().refresh();
        expect(useDeviceStore.getState()).toMatchObject({ available: true, enabled: false });
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        act(() => useChatStore.setState({ settingsSection: 'connectors' }));

        expect(tab()).toBeInTheDocument();
    });

    it('stays hidden from a caller that is not the PC (403), and does not ask again', async () => {
        backend = 'forbidden';
        await useDeviceStore.getState().refresh();
        expect(useDeviceStore.getState().available).toBe(false);
        const calls = (fetch as ReturnType<typeof vi.fn>).mock.calls.length;
        render(<SettingsDialog onUseSkill={vi.fn()} />);
        act(() => useChatStore.setState({ settingsSection: 'connectors' }));

        expect(tab()).not.toBeInTheDocument();
        expect((fetch as ReturnType<typeof vi.fn>).mock.calls.length).toBe(calls);
    });
});
