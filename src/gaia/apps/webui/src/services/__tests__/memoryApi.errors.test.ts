// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../apiFetch';
import { deleteKnowledge, getMemoryStats } from '../memoryApi';

describe('memoryApi through the shared fetch helper', () => {
    beforeEach(() => vi.stubGlobal('fetch', vi.fn()));
    afterEach(() => {
        vi.unstubAllGlobals();
        vi.restoreAllMocks();
    });

    const mockFetch = () => fetch as ReturnType<typeof vi.fn>;

    it('throws an ApiError carrying the status and the backend detail', async () => {
        mockFetch().mockResolvedValue(
            new Response(JSON.stringify({ detail: 'Memory item not found' }), {
                status: 404,
                headers: { 'content-type': 'application/json' },
            }),
        );
        const err = await deleteKnowledge('k1').catch((e: unknown) => e);
        expect(err).toBeInstanceOf(ApiError);
        expect((err as ApiError).httpStatus).toBe(404);
        expect((err as ApiError).detail).toBe('Memory item not found');
        expect((err as ApiError).message).toBe('Memory item not found');
    });

    it('fails loudly on a 200 that is not JSON instead of returning undefined', async () => {
        // The SPA's index.html, served because the route was not mounted.
        mockFetch().mockResolvedValue(
            new Response('<!doctype html><html></html>', {
                status: 200,
                headers: { 'content-type': 'text/html' },
            }),
        );
        await expect(getMemoryStats()).rejects.toThrow(/expected JSON/);
    });

    it('sends the UI header on reads too', async () => {
        mockFetch().mockResolvedValue(
            new Response(JSON.stringify({}), { status: 200, headers: { 'content-type': 'application/json' } }),
        );
        await getMemoryStats();
        const init = mockFetch().mock.calls[0][1] as RequestInit;
        expect(init.method).toBe('GET');
        expect((init.headers as Record<string, string>)['x-gaia-ui']).toBe('1');
    });
});
