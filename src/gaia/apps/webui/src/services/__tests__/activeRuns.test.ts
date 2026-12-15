// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** One shared poll of /api/chat/active that backs off while idle (#5256). */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BUSY_INTERVAL_MS, IDLE_MAX_MS, refreshActiveRuns, startActiveRunsPoll } from '../activeRuns';
import { useChatStore } from '../../stores/chatStore';
import * as api from '../api';

vi.mock('../api');
const mockedApi = vi.mocked(api);

const IDLE = { session_ids: [], queued: [], awaiting_user: {} };
const BUSY = { session_ids: ['a'], queued: [], awaiting_user: {} };

let stop: (() => void) | null = null;

/** Advance the clock and let the poll's promise chain settle. */
async function advance(ms: number) {
    await vi.advanceTimersByTimeAsync(ms);
}

beforeEach(() => {
    vi.useFakeTimers();
    vi.clearAllMocks();
    mockedApi.getActiveRuns.mockResolvedValue(IDLE);
    useChatStore.setState({ runningSessionIds: [], queuedSessionIds: [], awaitingBySession: {}, activeRunsAt: 0, isStreaming: false });
});

afterEach(() => {
    stop?.();
    stop = null;
    vi.useRealTimers();
});

describe('active-runs poll', () => {
    it('shares one request between callers', async () => {
        await Promise.all([refreshActiveRuns(), refreshActiveRuns(), refreshActiveRuns()]);
        expect(mockedApi.getActiveRuns).toHaveBeenCalledTimes(1);
        expect(useChatStore.getState().activeRunsAt).toBeGreaterThan(0);
    });

    it('backs off while idle, to at most IDLE_MAX_MS', async () => {
        stop = startActiveRunsPoll();
        await advance(0);
        expect(mockedApi.getActiveRuns).toHaveBeenCalledTimes(1);
        // 2 s, 4 s, 8 s, then every 15 s.
        await advance(2_000 + 4_000 + 8_000);
        expect(mockedApi.getActiveRuns).toHaveBeenCalledTimes(4);
        await advance(IDLE_MAX_MS);
        expect(mockedApi.getActiveRuns).toHaveBeenCalledTimes(5);
        // A minute idle costs a handful of calls, not one a second.
        await advance(60_000);
        expect(mockedApi.getActiveRuns).toHaveBeenCalledTimes(9);
    });

    it('polls every second while a chat runs', async () => {
        mockedApi.getActiveRuns.mockResolvedValue(BUSY);
        stop = startActiveRunsPoll();
        await advance(0);
        await advance(BUSY_INTERVAL_MS * 5);
        expect(mockedApi.getActiveRuns).toHaveBeenCalledTimes(6);
    });

    it('wakes at once when this window starts a turn', async () => {
        stop = startActiveRunsPoll();
        await advance(0);
        await advance(2_000 + 4_000);
        const before = mockedApi.getActiveRuns.mock.calls.length;
        useChatStore.setState({ isStreaming: true });
        await advance(0);
        expect(mockedApi.getActiveRuns).toHaveBeenCalledTimes(before + 1);
        await advance(BUSY_INTERVAL_MS);
        expect(mockedApi.getActiveRuns).toHaveBeenCalledTimes(before + 2);
    });

    it('keeps polling after a failed request', async () => {
        mockedApi.getActiveRuns.mockRejectedValueOnce(new Error('backend down'));
        stop = startActiveRunsPoll();
        await advance(0);
        await advance(2_000);
        expect(mockedApi.getActiveRuns).toHaveBeenCalledTimes(2);
    });

    it('shows no chat as running once GAIA cannot be reached (#6588)', async () => {
        useChatStore.setState({ runningSessionIds: ['a'], queuedSessionIds: ['b'] });
        mockedApi.getActiveRuns.mockRejectedValueOnce(new TypeError('Failed to fetch'));
        await refreshActiveRuns();
        expect(useChatStore.getState().runningSessionIds).toEqual([]);
        // Only a later answer from GAIA can say a chat is idle.
        expect(useChatStore.getState().activeRunsAt).toBe(0);
        expect(useChatStore.getState().queuedSessionIds).toEqual(['b']);
    });

    it('keeps the running chats when GAIA answered with an error', async () => {
        useChatStore.setState({ runningSessionIds: ['a'] });
        mockedApi.getActiveRuns.mockRejectedValueOnce(new Error('HTTP 500'));
        await refreshActiveRuns();
        expect(useChatStore.getState().runningSessionIds).toEqual(['a']);
    });

    it('stops cleanly, and a second start replaces the first', async () => {
        const first = startActiveRunsPoll();
        stop = startActiveRunsPoll();
        await advance(0);
        expect(mockedApi.getActiveRuns).toHaveBeenCalledTimes(1);
        first();
        stop();
        stop = null;
        await advance(60_000);
        expect(mockedApi.getActiveRuns).toHaveBeenCalledTimes(1);
    });
});

describe('a chat the list has not seen yet', () => {
    const known = (...ids: string[]) => ids.map((id) => ({
        id, title: id, created_at: '2026-11-28T09:00:00Z', updated_at: '2026-11-28T09:00:00Z', model: '',
        system_prompt: null, message_count: 0, document_ids: [],
    }));

    beforeEach(() => useChatStore.setState({ sessions: known('a') }));

    it('reloads the chat list once for a running chat it lacks, not on every poll', async () => {
        const reload = vi.fn(async () => {});
        mockedApi.getActiveRuns.mockResolvedValue({ session_ids: ['a', 'new'], queued: [], awaiting_user: {} });
        stop = startActiveRunsPoll({ onUnknownSession: reload });
        await advance(0);
        expect(reload).toHaveBeenCalledTimes(1);
        await advance(BUSY_INTERVAL_MS * 5);
        expect(mockedApi.getActiveRuns.mock.calls.length).toBeGreaterThanOrEqual(5);
        expect(reload).toHaveBeenCalledTimes(1);
    });

    it('asks again for the next new one, queued or waiting on the user', async () => {
        const reload = vi.fn(async () => {});
        mockedApi.getActiveRuns.mockResolvedValue({ session_ids: ['a'], queued: ['q'], awaiting_user: {} });
        stop = startActiveRunsPoll({ onUnknownSession: reload });
        await advance(0);
        expect(reload).toHaveBeenCalledTimes(1);
        mockedApi.getActiveRuns.mockResolvedValue({ session_ids: ['a'], queued: ['q'], awaiting_user: { w: 'permission' } });
        await advance(BUSY_INTERVAL_MS);
        expect(reload).toHaveBeenCalledTimes(2);
    });

    it('does not reload while every running chat is known', async () => {
        const reload = vi.fn(async () => {});
        useChatStore.setState({ sessions: known('a', 'b') });
        mockedApi.getActiveRuns.mockResolvedValue({ session_ids: ['a'], queued: ['b'], awaiting_user: { a: 'permission' } });
        stop = startActiveRunsPoll({ onUnknownSession: reload });
        await advance(0);
        await advance(BUSY_INTERVAL_MS * 3);
        expect(reload).not.toHaveBeenCalled();
    });

    it('waits for a reload in flight before asking again', async () => {
        let finish: () => void = () => {};
        const reload = vi.fn(() => new Promise<void>((done) => { finish = done; }));
        mockedApi.getActiveRuns.mockResolvedValue({ session_ids: ['n1'], queued: [], awaiting_user: {} });
        stop = startActiveRunsPoll({ onUnknownSession: reload });
        await advance(0);
        mockedApi.getActiveRuns.mockResolvedValue({ session_ids: ['n1', 'n2'], queued: [], awaiting_user: {} });
        await advance(BUSY_INTERVAL_MS * 2);
        expect(reload).toHaveBeenCalledTimes(1);
        finish();
        await advance(BUSY_INTERVAL_MS);
        expect(reload).toHaveBeenCalledTimes(2);
    });
});
