// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A first read that ran before the backend answered is retried on backend-ready (#11033). */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useDeviceStore } from '../deviceStore';

let mode: 'down' | 'up' | 'forbidden';

beforeEach(() => {
    mode = 'down';
    useDeviceStore.setState({ available: null, enabled: null, status: null, devices: [], loadError: null });
    vi.spyOn(console, 'error').mockImplementation(() => {});
    vi.stubGlobal('fetch', vi.fn(async (input: string) => {
        if (mode === 'down') throw new TypeError('Failed to fetch');
        if (mode === 'forbidden') return new Response(JSON.stringify({ detail: 'off' }), { status: 403, headers: { 'content-type': 'application/json' } });
        const path = new URL(input, 'http://localhost').pathname;
        if (path === '/api/devices/feature') return Response.json({ enabled: true });
        if (path === '/api/devices/status') return Response.json({ listening: true, failed_redemptions: [] });
        return Response.json({ devices: [] });
    }));
});

afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

describe('deviceStore.refreshIfUnknown', () => {
    it('reads again after a network failure left available unknown', async () => {
        await useDeviceStore.getState().refresh();
        expect(useDeviceStore.getState().available).toBeNull();
        expect(useDeviceStore.getState().loadError).not.toBeNull();

        mode = 'up';
        await useDeviceStore.getState().refreshIfUnknown();
        expect(useDeviceStore.getState().available).toBe(true);
    });

    it('leaves a 403 answer alone', async () => {
        mode = 'forbidden';
        await useDeviceStore.getState().refresh();
        mode = 'up';
        await useDeviceStore.getState().refreshIfUnknown();
        expect(useDeviceStore.getState().available).toBe(false);
    });
});
