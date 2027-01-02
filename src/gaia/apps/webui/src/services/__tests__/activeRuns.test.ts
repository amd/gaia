// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** One shared poll of /api/chat/active that backs off while idle (#5256). */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BUSY_INTERVAL_MS, IDLE_MAX_MS, refreshActiveRuns, startActiveRunsPoll } from '../activeRuns';
import { useChatStore } from '../../stores/chatStore';
import { selectPromptingSessionIds, useNotificationStore } from '../../stores/notificationStore';
import { buildTrayActivity } from '../../utils/trayActivity';
import * as api from '../api';
import type { GaiaNotification } from '../../types/agent';
import type { ActiveRuns, Session } from '../../types';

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

describe('a turn that ended', () => {
    const chat = { id: 'a', title: 'A' } as Session;
    beforeEach(() => useChatStore.setState({ sessions: [chat], runningSessionIds: ['a'], currentSessionId: null }));

    it('has its outcome in the list before it stops counting as running', async () => {
        const seen: unknown[] = [];
        const unsubscribe = useChatStore.subscribe((s) => seen.push([s.runningSessionIds.length, s.sessions[0].last_run_status]));
        mockedApi.getSession.mockResolvedValue({ ...chat, last_run_status: 'done', unread: true });
        await refreshActiveRuns();
        unsubscribe();
        expect(seen).toEqual([[1, 'done'], [0, 'done']]);
    });

    it('keeps a queued message private if the outcome arrives after a privacy change', async () => {
        let finish!: () => void;
        mockedApi.getSession.mockImplementationOnce(() => new Promise(resolve => {
            finish = () => resolve({ ...chat, private: false, last_run_status: 'done', unread: true });
        }));
        const read = refreshActiveRuns();
        await advance(1);
        const store = useChatStore.getState();
        store.updateSessionInList(chat.id, { private: true, document_ids: ['replacement'] });
        const writes = vi.spyOn(Storage.prototype, 'setItem');
        try {
            store.updateQueue(chat.id, () => [{ id: 41, text: 'hidden follow-up', state: 'queued' }]);
            finish();
            await read;
            expect(writes).not.toHaveBeenCalledWith('gaia-chat-message-queues', expect.stringContaining('hidden follow-up'));
            expect(useChatStore.getState().sessions[0]).toMatchObject({
                private: true, document_ids: ['replacement'], last_run_status: 'done', unread: true,
            });
        } finally {
            writes.mockRestore();
            store.updateQueue(chat.id, () => []);
        }
    });

    it('still stops running when its outcome cannot be read', async () => {
        mockedApi.getSession.mockRejectedValue(new Error('gone'));
        await refreshActiveRuns();
        expect(useChatStore.getState().runningSessionIds).toEqual([]);
    });

    it('waits only so long for an outcome', async () => {
        mockedApi.getSession.mockReturnValue(new Promise(() => {}));
        const done = refreshActiveRuns();
        await advance(2_000);
        await done;
        expect(useChatStore.getState().runningSessionIds).toEqual([]);
    });

    it('asks nothing more while it runs, nor for the open chat', async () => {
        mockedApi.getActiveRuns.mockResolvedValue(BUSY);
        await refreshActiveRuns();
        mockedApi.getActiveRuns.mockResolvedValue(IDLE);
        useChatStore.setState({ currentSessionId: 'a' });
        await refreshActiveRuns();
        expect(mockedApi.getSession).not.toHaveBeenCalled();
    });
});

describe('a chat that waited on the user', () => {
    const chat = { id: 'a', title: 'A', updated_at: '' } as Session;
    const WAITING: ActiveRuns = { session_ids: ['a'], queued: [], awaiting_user: { a: 'permission' } };
    const ASKING: ActiveRuns = { session_ids: ['a'], queued: [], awaiting_user: { a: 'question' } };
    const prompt = (): GaiaNotification => ({
        id: 'p-1', type: 'permission_request', agentId: 'a', agentName: 'GAIA', sessionId: 'a', title: 'Save 2 new files?',
        message: '', timestamp: Date.now(), read: false, dismissed: false, priority: 'high', tool: 'write_file',
    });
    const prompting = () => selectPromptingSessionIds(useNotificationStore.getState());
    const questions = () => Object.keys(useChatStore.getState().liveQuestions);
    const trayNeedsYou = () => {
        const chatState = useChatStore.getState();
        return buildTrayActivity({
            ...chatState, setupRunning: false, notifications: useNotificationStore.getState().notifications,
        }).needsYou;
    };
    const poll = async (runs: ActiveRuns) => {
        await advance(10);
        mockedApi.getActiveRuns.mockResolvedValue(runs);
        await refreshActiveRuns();
    };

    beforeEach(async () => {
        useChatStore.setState({ sessions: [chat], currentSessionId: 'b', liveQuestions: {}, awaitingUser: false });
        useNotificationStore.setState({ notifications: [prompt()] });
        mockedApi.getSession.mockResolvedValue({ ...chat, last_run_status: 'done', unread: true });
        await poll(WAITING);
        expect(prompting()).toEqual(['a']);
        expect(trayNeedsYou()).toHaveLength(1);
    });

    it('stops asking when its prompt timed out in the background, though the turn goes on', async () => {
        await poll(BUSY);
        expect(prompting()).toEqual([]);
        expect(trayNeedsYou()).toEqual([]);
        expect(useChatStore.getState().runningSessionIds).toEqual(['a']);
    });

    it('stops asking when its turn finished or was stopped in the background, and shows how it ended', async () => {
        await poll(IDLE);
        expect(prompting()).toEqual([]);
        expect(trayNeedsYou()).toEqual([]);
        expect(useChatStore.getState().sessions[0]).toMatchObject({ last_run_status: 'done', unread: true });
    });

    it('stops asking once a restarted backend answers, and shows the turn failed', async () => {
        mockedApi.getActiveRuns.mockRejectedValueOnce(new TypeError('Failed to fetch'));
        await refreshActiveRuns();
        // A lost connection alone does not say the prompt is gone.
        expect(prompting()).toEqual(['a']);
        mockedApi.getSession.mockResolvedValue({ ...chat, last_run_status: 'failed' });
        await poll(IDLE);
        expect(prompting()).toEqual([]);
        expect(useChatStore.getState().awaitingBySession).toEqual({});
        expect(useChatStore.getState().sessions[0].last_run_status).toBe('failed');
    });

    it('drops the dead card of the chat that is open with nothing running', async () => {
        useChatStore.setState({ currentSessionId: 'a' });
        await poll(IDLE);
        expect(prompting()).toEqual([]);
    });

    it('keeps asking while GAIA still waits', async () => {
        await poll(WAITING);
        expect(prompting()).toEqual(['a']);
    });

    it('keeps a prompt that arrived after the list was asked for', async () => {
        await advance(10);
        let answer!: (runs: ActiveRuns) => void;
        mockedApi.getActiveRuns.mockReturnValue(new Promise((done) => { answer = done; }));
        const polled = refreshActiveRuns();
        useNotificationStore.setState({ notifications: [prompt()] });
        answer(BUSY);
        await polled;
        expect(prompting()).toEqual(['a']);
    });

    it('leaves the chat followed live to its own stream', async () => {
        useChatStore.setState({ currentSessionId: 'a', isStreaming: true });
        useChatStore.getState().openQuestion('q-1', 'a', null);
        await poll(BUSY);
        expect(prompting()).toEqual(['a']);
        expect(questions()).toEqual(['q-1']);
    });

    it('closes a question GAIA stopped waiting on, and keeps one it still waits on', async () => {
        useNotificationStore.setState({ notifications: [] });
        useChatStore.getState().openQuestion('q-1', 'a', null);
        await poll(ASKING);
        expect(questions()).toEqual(['q-1']);
        await poll(BUSY);
        expect(questions()).toEqual([]);
    });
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
