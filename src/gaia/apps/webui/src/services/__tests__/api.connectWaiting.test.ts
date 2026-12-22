// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, connectProviderWaitingForOs } from '../api';

function jsonResponse(body: unknown, status = 200): Response {
    return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

const fetchMock = () => fetch as ReturnType<typeof vi.fn>;
const ASKING_TEXT = 'macOS is asking GAIA for keychain access to read your saved Fireworks AI key. Look for a system dialog and click Always Allow; this updates once you answer.';
const ASKING = { detail: { status: 'os_prompt_waiting', message: ASKING_TEXT } };
const USERS_SERVER = { detail: "Your Lemonade Server at http://localhost:13305/api/v1 has no working AMD LLM Gateway provider, and GAIA does not change your server's setup." };
const CONNECTED = { id: 'fireworks', models_discovered: true, remembered: false, remember_error: null };

describe('connectProviderWaitingForOs', () => {
    beforeEach(() => {
        vi.useFakeTimers();
        vi.stubGlobal('fetch', vi.fn());
    });
    afterEach(() => {
        vi.useRealTimers();
        vi.unstubAllGlobals();
        vi.restoreAllMocks();
    });

    it('says the OS is asking, then connects once the user answers', async () => {
        fetchMock()
            .mockResolvedValueOnce(jsonResponse(ASKING, 409))
            .mockResolvedValueOnce(jsonResponse(CONNECTED));
        const waiting = vi.fn();
        const done = connectProviderWaitingForOs('fireworks', {}, waiting);
        await vi.advanceTimersByTimeAsync(2000);
        expect(await done).toMatchObject({ models_discovered: true });
        expect(waiting).toHaveBeenCalledWith(ASKING_TEXT);
        expect(fetchMock()).toHaveBeenCalledTimes(2);
    });

    it('fails at once on any other error', async () => {
        fetchMock().mockResolvedValueOnce(jsonResponse({ detail: 'bad key' }, 401));
        const waiting = vi.fn();
        await expect(connectProviderWaitingForOs('fireworks', {}, waiting)).rejects.toBeInstanceOf(ApiError);
        expect(waiting).not.toHaveBeenCalled();
    });

    it('fails at once on a 409 refusal that is not an OS prompt', async () => {
        fetchMock().mockResolvedValue(jsonResponse(USERS_SERVER, 409));
        const waiting = vi.fn();
        const err = await connectProviderWaitingForOs('amd', {}, waiting).catch((e) => e);
        expect(err).toBeInstanceOf(ApiError);
        expect(err.detail).toBe(USERS_SERVER.detail);
        expect(waiting).not.toHaveBeenCalled();
        expect(fetchMock()).toHaveBeenCalledTimes(1);
    });

    it('stops asking when told to', async () => {
        fetchMock().mockResolvedValue(jsonResponse(ASKING, 409));
        await expect(connectProviderWaitingForOs('fireworks', {}, vi.fn(), () => true)).rejects.toBeInstanceOf(ApiError);
        expect(fetchMock()).toHaveBeenCalledTimes(1);
    });
});
