// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Messages queued in a chat go out when that chat's turn ends, even while
 * another chat is open, and are never dropped or sent twice (#5241).
 */

import { act } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../api';
import { refreshActiveRuns, startActiveRunsPoll } from '../activeRuns';
import { useChatStore } from '../../stores/chatStore';
import * as messageQueue from '../../utils/messageQueue';
import type { QueuedMessage } from '../../utils/messageQueue';
import type { Session, StreamEvent } from '../../types';
import type { StatusOutcome } from '../statusPoll';
import {
    QUEUE_BUSY_WAIT_MS,
    applyStatusOutcome,
    claimView,
    dispatchNext,
    idleByPoll,
    markActivity,
    resetQueueDispatch,
    sendInBackground,
    startQueueDispatcher,
    type QueuedSend,
    type SendOutcome,
} from '../queueDispatch';

vi.mock('../api');
const mockedApi = vi.mocked(api);

const A = 'chat-a';
const B = 'chat-b';

/** A sender whose sends the test settles by hand, in order. */
function manualSender() {
    const calls: { sessionId: string; text: string; settle: (o: SendOutcome) => void }[] = [];
    const send: QueuedSend = (sessionId, text) => new Promise((resolve) => {
        calls.push({ sessionId, text, settle: resolve });
    });
    return { send, calls };
}

function queue(sessionId: string, ...items: [string, QueuedMessage['state']][]) {
    useChatStore.getState().updateQueue(sessionId, (q) => items.reduce((acc, [t, st]) => messageQueue.enqueue(acc, t, st), q));
}

const states = (sessionId: string) =>
    (useChatStore.getState().messageQueues[sessionId] ?? []).map((m) => [m.text, m.state]);

/** A poll of GET /api/chat/active landing now. */
function poll(running: string[] = [], at = Date.now() + 1) {
    useChatStore.getState().setActiveRuns({ session_ids: running, queued: [], awaiting_user: {} }, at);
}

const flush = () => act(async () => { for (let i = 0; i < 5; i++) await Promise.resolve(); });

let stop: (() => void) | null = null;

beforeEach(() => {
    vi.clearAllMocks();
    resetQueueDispatch();
    useChatStore.setState({
        messageQueues: {},
        queueHolds: {},
        runningSessionIds: [],
        queuedSessionIds: [],
        activeRunsAt: 0,
        currentSessionId: null,
        systemStatus: null,
        backendConnected: true,
        awaitingStatus: false,
        sessions: [],
    });
    mockedApi.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {} });
});

afterEach(() => {
    stop?.();
    stop = null;
    vi.useRealTimers();
});

describe('a chat left while it was answering', () => {
    it('sends its queue, in order, once that chat\'s turn ends', async () => {
        const { send, calls } = manualSender();
        markActivity(A, 1_000);
        poll([A], 1_001);
        queue(A, ['first', 'queued'], ['second', 'queued']);
        stop = startQueueDispatcher(send);

        expect(calls).toHaveLength(0);  // still answering

        poll([], 2_000);
        expect(calls.map((c) => c.text)).toEqual(['first']);
        // The message going out stays in the store until the server takes it.
        expect(states(A)).toEqual([['first', 'starting'], ['second', 'queued']]);

        await act(async () => { calls[0].settle({ kind: 'accepted' }); });
        expect(states(A)).toEqual([['second', 'queued']]);
        // Its own turn is running now; a poll from before it started can't call the chat idle.
        poll([], 1_500);
        expect(calls).toHaveLength(1);

        poll([A], Date.now() + 10);
        poll([], Date.now() + 20);
        expect(calls.map((c) => c.text)).toEqual(['first', 'second']);
    });

    it('waits for the first poll after a reload before sending anything', () => {
        const { send, calls } = manualSender();
        queue(A, ['restored', 'queued']);
        stop = startQueueDispatcher(send);
        expect(calls).toHaveLength(0);
        poll([], 5);
        expect(calls.map((c) => c.text)).toEqual(['restored']);
    });

    it('holds through a restart, then asks at once whether the chat is idle and sends (#6644)', async () => {
        const { send, calls } = manualSender();
        stop = startQueueDispatcher(send);
        poll();
        const stopPoll = startActiveRunsPoll();
        await flush();
        useChatStore.setState({ backendConnected: false });
        useChatStore.getState().loseActiveRuns();
        queue(A, ['one', 'queued']);
        useChatStore.setState({ backendConnected: true, systemStatus: { init_state: 'initializing' } as never });
        poll();
        await flush();
        expect(calls).toHaveLength(0);

        useChatStore.getState().loseActiveRuns();
        mockedApi.getActiveRuns.mockClear();
        useChatStore.setState({ systemStatus: { init_state: 'ready' } as never });
        await flush();
        stopPoll();
        expect(mockedApi.getActiveRuns).toHaveBeenCalled();
        expect(calls.map((c) => c.text)).toEqual(['one']);
    });

    describe('a message read back from disk after a crash', () => {
        const saved = (at: number) => useChatStore.setState({
            messageQueues: messageQueue.restore({ [A]: [{ id: 1, text: 'hello', state: 'queued', at }] }),
        });
        const asked = (created_at: string) => mockedApi.getMessages.mockResolvedValue({
            messages: [{ role: 'user', content: 'hello', created_at }], total: 1,
        } as never);

        it('is dropped, not sent twice, when the chat already has it', async () => {
            const { send, calls } = manualSender();
            saved(Date.parse('2026-12-23T10:00:00Z'));
            asked('2026-12-23T10:00:05+00:00');
            stop = startQueueDispatcher(send);
            poll();
            await flush();
            expect(calls).toHaveLength(0);
            expect(states(A)).toEqual([]);
        });

        it('is sent when only an earlier message has the same words', async () => {
            const { send, calls } = manualSender();
            saved(Date.parse('2026-12-23T10:00:00Z'));
            asked('2026-12-23T09:00:00+00:00');
            stop = startQueueDispatcher(send);
            poll();
            await flush();
            expect(calls.map((c) => c.text)).toEqual(['hello']);
        });

        it('waits when the chat cannot be read', async () => {
            const { send, calls } = manualSender();
            saved(Date.now());
            mockedApi.getMessages.mockRejectedValue(new TypeError('Failed to fetch'));
            stop = startQueueDispatcher(send);
            poll();
            await flush();
            expect(calls).toHaveLength(0);
            expect(states(A)).toEqual([['hello', 'queued']]);
        });
    });

    it('keeps two chats\' queues apart, each in its own order', async () => {
        const { send, calls } = manualSender();
        queue(A, ['a1', 'queued'], ['a2', 'queued']);
        queue(B, ['b1', 'queued'], ['b2', 'queued']);
        stop = startQueueDispatcher(send);
        poll([], 10);

        const sent = (from = 0) => calls.slice(from).map((c) => `${c.sessionId}:${c.text}`).sort();
        expect(sent()).toEqual([`${A}:a1`, `${B}:b1`]);
        await act(async () => { calls[1].settle({ kind: 'accepted' }); calls[0].settle({ kind: 'accepted' }); });
        expect(states(A)).toEqual([['a2', 'queued']]);
        expect(states(B)).toEqual([['b2', 'queued']]);

        poll([], Date.now() + 10);
        expect(sent(2)).toEqual([`${A}:a2`, `${B}:b2`]);
    });

    it('leaves an open chat to its own view, and takes over when the view closes', async () => {
        const { send, calls } = manualSender();
        const release = claimView(A);
        queue(A, ['mine', 'queued']);
        stop = startQueueDispatcher(send);
        poll([], 10);
        expect(calls).toHaveLength(0);

        release();
        expect(calls.map((c) => c.text)).toEqual(['mine']);
    });
});

describe('GAIA cannot be reached (#6588)', () => {
    it('sends nothing while it is unreachable, and sends once it says the chat is idle', async () => {
        const { send, calls } = manualSender();
        markActivity(A, 1_000);
        poll([A], 1_001);
        queue(A, ['follow-up', 'queued']);
        stop = startQueueDispatcher(send);

        mockedApi.getActiveRuns.mockRejectedValueOnce(new TypeError('Failed to fetch'));
        await refreshActiveRuns();
        await flush();

        expect(useChatStore.getState().runningSessionIds).toEqual([]);
        expect(idleByPoll(A)).toBe(false);
        expect(calls).toHaveLength(0);
        expect(states(A)).toEqual([['follow-up', 'queued']]);

        await refreshActiveRuns();
        expect(calls.map((c) => c.text)).toEqual(['follow-up']);
    });
});

describe('GAIA answering a status check without a status', () => {
    /** A status check ending, with the store changes App.tsx's applyStatus makes for it. */
    function statusCheck(outcome: StatusOutcome) {
        applyStatusOutcome(outcome, (o) => {
            if (o.kind === 'unreachable') {
                useChatStore.setState({ backendConnected: false, systemStatus: null });
            } else if (o.kind === 'ok') {
                useChatStore.setState({ systemStatus: o.status });
                useChatStore.setState({ backendConnected: true });
            } else {
                useChatStore.setState({ backendConnected: true });
            }
        });
    }
    const READY: StatusOutcome = { kind: 'ok', status: { init_state: 'ready' } as never };

    it('holds a message typed at launch through a slow first check, and sends it once a status says GAIA is up', () => {
        const { send, calls } = manualSender();
        useChatStore.setState({ awaitingStatus: true });
        queue(A, ['typed at launch', 'queued']);
        stop = startQueueDispatcher(send);
        poll([], 10);

        statusCheck({ kind: 'slow' });
        statusCheck({ kind: 'error', httpStatus: 500, message: 'boom' });
        poll([], 20);
        expect(calls).toHaveLength(0);

        statusCheck(READY);
        expect(calls.map((c) => c.text)).toEqual(['typed at launch']);
    });

    it('sends nothing when a restarted backend answers slowly after being unreachable', () => {
        const { send, calls } = manualSender();
        stop = startQueueDispatcher(send);
        statusCheck(READY);
        statusCheck({ kind: 'unreachable', error: new TypeError('Failed to fetch') });
        queue(A, ['during restart', 'queued']);
        poll([], 10);

        statusCheck({ kind: 'slow' });
        poll([], 20);
        expect(useChatStore.getState().backendConnected).toBe(true);
        expect(calls).toHaveLength(0);
        expect(states(A)).toEqual([['during restart', 'queued']]);
    });

    it('sends the held message once a status check after the restart says GAIA is up', () => {
        const { send, calls } = manualSender();
        stop = startQueueDispatcher(send);
        statusCheck(READY);
        statusCheck({ kind: 'unreachable', error: new TypeError('Failed to fetch') });
        queue(A, ['during restart', 'queued']);
        poll([], 10);
        statusCheck({ kind: 'slow' });

        statusCheck(READY);
        expect(calls.map((c) => c.text)).toEqual(['during restart']);
    });
});

describe('a message added to a reply that ended with nobody watching', () => {
    it('goes out next if the reply never read it, and is not resent if it did', async () => {
        const { send, calls } = manualSender();
        mockedApi.getFollowUpOutcome.mockResolvedValue({ taken: ['was read'], returned: ['came back'] });
        queue(A, ['was read', 'delivered'], ['came back', 'delivered'], ['typed later', 'queued']);
        stop = startQueueDispatcher(send);

        poll([], 10);
        await flush();

        expect(mockedApi.getFollowUpOutcome).toHaveBeenCalledWith(A);
        expect(calls.map((c) => c.text)).toEqual(['came back']);
        expect(states(A)).toEqual([['came back', 'starting'], ['typed later', 'queued']]);
    });

    it('is shown as failed, never dropped, when the server has no record of it', async () => {
        const { send, calls } = manualSender();
        mockedApi.getFollowUpOutcome.mockResolvedValue({ taken: [], returned: [] });
        queue(A, ['lost?', 'delivered'], ['after', 'queued']);
        stop = startQueueDispatcher(send);

        poll([], 10);
        await flush();

        expect(states(A)).toEqual([['lost?', 'failed'], ['after', 'queued']]);
        // Order is kept: nothing jumps ahead of the failed message.
        expect(calls).toHaveLength(0);
    });

    it('is shown as failed when the record cannot be read', async () => {
        mockedApi.getFollowUpOutcome.mockRejectedValue(Object.assign(new Error('HTTP 500'), { httpStatus: 500 }));
        queue(A, ['d', 'delivered']);
        await dispatchNext(A, manualSender().send, () => true);
        expect(states(A)).toEqual([['d', 'failed']]);
        expect(useChatStore.getState().messageQueues[A][0].error).toContain('HTTP 500');
    });

    it('stays as it is when the chat turns out to be answering again', async () => {
        mockedApi.getFollowUpOutcome.mockRejectedValue(Object.assign(new Error('busy'), { httpStatus: 409 }));
        queue(A, ['d', 'delivered']);
        await dispatchNext(A, manualSender().send, () => true);
        expect(states(A)).toEqual([['d', 'delivered']]);
    });

    it('drops a queue when the chat was deleted before its outcome was read', async () => {
        mockedApi.getFollowUpOutcome.mockRejectedValue(Object.assign(new Error('gone'), { httpStatus: 404 }));
        queue(A, ['orphaned', 'delivered'], ['after', 'queued']);
        await dispatchNext(A, manualSender().send, () => true);
        expect(useChatStore.getState().messageQueues[A]).toBeUndefined();
    });

    it('waits while its offer to the reply is still in flight', async () => {
        const { send, calls } = manualSender();
        queue(A, ['offering', 'sending'], ['next', 'queued']);
        await dispatchNext(A, send, () => true);
        expect(mockedApi.getFollowUpOutcome).not.toHaveBeenCalled();
        expect(calls).toHaveLength(0);
    });
});

describe('a queued send that does not go through', () => {
    it('goes back to the front and tries again after a wait when the chat is busy', async () => {
        vi.useFakeTimers();
        const { send, calls } = manualSender();
        queue(A, ['first', 'queued'], ['second', 'queued']);
        stop = startQueueDispatcher(send);
        poll([], 10);

        await act(async () => { calls[0].settle({ kind: 'busy' }); });
        expect(states(A)).toEqual([['first', 'queued'], ['second', 'queued']]);
        expect(calls).toHaveLength(1);

        await act(async () => { vi.advanceTimersByTime(QUEUE_BUSY_WAIT_MS); });
        expect(calls.map((c) => c.text)).toEqual(['first', 'first']);
    });

    it('is shown as failed with the reason, holds the rest, and goes once the user retries', async () => {
        const { send, calls } = manualSender();
        queue(A, ['first', 'queued'], ['second', 'queued']);
        stop = startQueueDispatcher(send);
        poll([], 10);

        await act(async () => { calls[0].settle({ kind: 'failed', error: 'HTTP 500' }); });
        expect(states(A)).toEqual([['first', 'failed'], ['second', 'queued']]);
        expect(useChatStore.getState().messageQueues[A][0].error).toBe('HTTP 500');
        expect(calls).toHaveLength(1);

        const failed = useChatStore.getState().messageQueues[A][0];
        useChatStore.getState().updateQueue(A, (q) => messageQueue.promote(q, failed.id, 'failed', 'queued'));
        expect(calls.map((c) => c.text)).toEqual(['first', 'first']);
    });

    it('is shown as failed when the sender itself throws', async () => {
        queue(A, ['boom', 'queued']);
        await dispatchNext(A, () => Promise.reject(new Error('kaboom')), () => true);
        expect(states(A)).toEqual([['boom', 'failed']]);
    });
});

describe('never sending a message twice', () => {
    it('lets only one of two racing senders send', async () => {
        const first = manualSender();
        const second = manualSender();
        queue(A, ['once', 'queued']);

        const one = dispatchNext(A, first.send, () => true);
        const two = dispatchNext(A, second.send, () => true);
        first.calls[0].settle({ kind: 'accepted' });
        await Promise.all([one, two]);

        expect(first.calls.length + second.calls.length).toBe(1);
        expect(states(A)).toEqual([]);
    });

    it('does not send while the message ahead is still going out', async () => {
        const { send, calls } = manualSender();
        queue(A, ['first', 'queued'], ['second', 'queued']);
        void dispatchNext(A, send, () => true);
        resetQueueDispatch();  // even if the in-flight lock were lost
        await dispatchNext(A, send, () => true);
        expect(calls.map((c) => c.text)).toEqual(['first']);
    });

    it('sends nothing when the view can no longer send after asking the server', async () => {
        const { send, calls } = manualSender();
        mockedApi.getFollowUpOutcome.mockResolvedValue({ taken: [], returned: ['back'] });
        queue(A, ['back', 'delivered']);
        await dispatchNext(A, send, () => false);
        expect(calls).toHaveLength(0);
        expect(states(A)).toEqual([['back', 'queued']]);
    });
});

describe('a deleted chat', () => {
    it('takes its queue with it, and nothing is sent for it', () => {
        const { send, calls } = manualSender();
        queue(A, ['orphan', 'queued']);
        useChatStore.getState().removeSession(A);
        stop = startQueueDispatcher(send);
        poll([], 10);
        expect(calls).toHaveLength(0);
        expect(useChatStore.getState().messageQueues[A]).toBeUndefined();
    });

    it('does not bring a message back when its send fails after the chat was deleted', async () => {
        const { send, calls } = manualSender();
        queue(A, ['in flight', 'queued']);
        const done = dispatchNext(A, send, () => true);
        useChatStore.getState().removeSession(A);
        calls[0].settle({ kind: 'failed', error: 'Session not found' });
        await done;
        expect(useChatStore.getState().messageQueues[A]).toBeUndefined();
    });

    it('drops its whole queue once the server says the chat is gone, and does not retry', async () => {
        const { send, calls } = manualSender();
        queue(A, ['orphan', 'queued'], ['also orphan', 'queued']);
        stop = startQueueDispatcher(send);
        poll([], 10);

        await act(async () => { calls[0].settle({ kind: 'gone' }); });
        expect(useChatStore.getState().messageQueues[A]).toBeUndefined();
        poll([], 20);
        await flush();
        expect(calls).toHaveLength(1);
    });
});

describe('sending in the background', () => {
    let callbacks: api.StreamCallbacks;
    let controller: AbortController;

    beforeEach(() => {
        mockedApi.sendMessageStream.mockImplementation((_sid, _msg, cbs) => {
            callbacks = cbs as api.StreamCallbacks;
            controller = new AbortController();
            return controller;
        });
    });

    it('counts as sent once the server answers, then lets the run go on without it', async () => {
        const outcome = sendInBackground(A, 'hello');
        // The client's own "waiting" notice is not the server taking it.
        callbacks.onAgentEvent({ type: 'status', phase: 'waiting', message: api.SEND_WAITING_NOTICE_TEXT } as StreamEvent);
        expect(controller.signal.aborted).toBe(false);

        callbacks.onAgentEvent({ type: 'status', phase: 'queued' } as StreamEvent);
        await expect(outcome).resolves.toEqual({ kind: 'accepted' });
        expect(controller.signal.aborted).toBe(true);
        expect(mockedApi.sendMessageStream).toHaveBeenCalledWith(A, 'hello', expect.anything());
    });

    it('reports a busy chat or model as busy', async () => {
        const conflict = sendInBackground(A, 'x');
        callbacks.onError(Object.assign(new Error('busy'), { httpStatus: 409 }));
        await expect(conflict).resolves.toEqual({ kind: 'busy' });

        const model = sendInBackground(A, 'y');
        callbacks.onError(Object.assign(new Error('model busy'), { httpStatus: 429 }));
        await expect(model).resolves.toEqual({ kind: 'busy' });
    });

    it('reports a chat the server no longer has as gone', async () => {
        const outcome = sendInBackground(A, 'x');
        callbacks.onError(Object.assign(new Error('Session not found'), { httpStatus: 404 }));
        await expect(outcome).resolves.toEqual({ kind: 'gone' });
    });

    it('reports any other refusal as failed, with the reason', async () => {
        const outcome = sendInBackground(A, 'x');
        callbacks.onError(new Error('Failed to fetch'));
        await expect(outcome).resolves.toEqual({ kind: 'failed', error: 'Failed to fetch' });
    });

    it('counts a connection cut after the run started as sent', async () => {
        const outcome = sendInBackground(A, 'x');
        const dropped = new Error('cut');
        dropped.name = 'StreamDroppedError';
        callbacks.onError(dropped);
        await expect(outcome).resolves.toEqual({ kind: 'accepted' });
    });
});

describe('after a reload', () => {
    const KEY = 'gaia-chat-message-queues';
    const chat = (id: string, isPrivate: boolean) => ({ id, private: isPrivate }) as Session;
    const waiting = (id: number, text: string): QueuedMessage => ({ id, text, state: 'queued' });
    const savedTexts = (id: string) =>
        (JSON.parse(localStorage.getItem(KEY) ?? '{}')[id] as QueuedMessage[] | undefined)?.map((m) => m.text);

    /** A window that just opened, before its chat list loads. */
    async function openWindow(saved: Record<string, QueuedMessage[]> = {}) {
        localStorage.setItem(KEY, JSON.stringify(saved));
        vi.resetModules();
        return (await import('../../stores/chatStore')).useChatStore;
    }

    it('never saves a message queued before its chat is listed as private', async () => {
        const store = await openWindow();
        const writes = vi.spyOn(Storage.prototype, 'setItem');
        try {
            store.getState().updateQueue(A, () => [waiting(1, 'typed early')]);
            store.getState().setSessions([chat(A, true)]);
            store.getState().updateQueue(A, (q) => [...q, waiting(2, 'typed later')]);
            expect(store.getState().messageQueues[A]).toHaveLength(2);
            expect(writes).not.toHaveBeenCalledWith(expect.anything(), expect.stringContaining('typed'));
        } finally {
            writes.mockRestore();
        }
    });

    it.each(['listed', 'added'])('saves a message queued early once its chat is %s as not private', async (how) => {
        const store = await openWindow();
        store.getState().updateQueue(A, () => [waiting(1, 'typed early')]);
        expect(savedTexts(A)).toBeUndefined();
        if (how === 'listed') store.getState().setSessions([chat(A, false)]);
        else store.getState().addSession(chat(A, false));
        expect(savedTexts(A)).toEqual(['typed early']);
    });

    it('keeps messages already saved for a chat that is not listed yet', async () => {
        const store = await openWindow({ [A]: [waiting(4, 'from before')], [B]: [waiting(5, 'also from before')] });
        store.getState().updateQueue(A, (q) => [...q, waiting(6, 'typed early')]);
        expect(savedTexts(A)).toEqual(['from before']);
        expect(savedTexts(B)).toEqual(['also from before']);
        store.getState().setSessions([chat(A, false), chat(B, true)]);
        expect(savedTexts(A)).toEqual(['from before', 'typed early']);
        expect(savedTexts(B)).toBeUndefined();
    });

    it('keeps every chat\'s queue', async () => {
        useChatStore.getState().setSessions([chat(A, false), chat(B, false)]);
        queue(A, ['survives', 'queued']);
        queue(B, ['offered', 'sending']);
        const saved = localStorage.getItem('gaia-chat-message-queues');
        expect(saved).toBeTruthy();

        vi.resetModules();
        const { useChatStore: fresh } = await import('../../stores/chatStore');
        const restored = fresh.getState().messageQueues;
        expect(restored[A].map((m) => [m.text, m.state])).toEqual([['survives', 'queued']]);
        // Whether the reply got it is unknown, so the server is asked once the turn is over.
        expect(restored[B].map((m) => [m.text, m.state])).toEqual([['offered', 'delivered']]);
    });

    it('forgets a chat\'s queue once it empties', () => {
        queue(A, ['only', 'queued']);
        const [only] = useChatStore.getState().messageQueues[A];
        useChatStore.getState().updateQueue(A, (q) => messageQueue.remove(q, only.id));
        expect(JSON.parse(localStorage.getItem('gaia-chat-message-queues') ?? '{}')).toEqual({});
    });
});

describe('a queued message that may hold a token', () => {
    const KEY = 'gaia-chat-message-queues';
    const token = 'Zq81LmPx77RtYv02KdHs94Wb';

    it('waits in memory and is never written to disk', () => {
        useChatStore.getState().setSessions([{ id: A, private: false } as Session]);
        queue(A, [`here: ${token}`, 'queued'], ['what is new in 2026?', 'queued']);
        expect(useChatStore.getState().messageQueues[A]).toHaveLength(2);
        const saved = localStorage.getItem(KEY) ?? '';
        expect(saved).toContain('what is new in 2026?');
        expect(saved).not.toContain(token);
    });

    it('stays off disk when its chat is listed later or stops being private', async () => {
        localStorage.removeItem(KEY);
        vi.resetModules();
        const { useChatStore: fresh } = await import('../../stores/chatStore');
        fresh.getState().updateQueue(A, (q) => messageQueue.enqueue(messageQueue.enqueue(q, `here: ${token}`, 'queued'), 'and this', 'queued'));
        fresh.getState().setSessions([{ id: A, private: true } as Session]);
        fresh.getState().updateSessionInList(A, { private: false });
        expect(fresh.getState().messageQueues[A]).toHaveLength(2);
        const saved = localStorage.getItem(KEY) ?? '';
        expect(saved).toContain('and this');
        expect(saved).not.toContain(token);
    });

    it('leaves the disk at the next save when an older version wrote it there', async () => {
        localStorage.setItem(KEY, JSON.stringify({ [A]: [{ id: 1, text: `here: ${token}`, state: 'queued' }] }));
        vi.resetModules();
        const { useChatStore: fresh } = await import('../../stores/chatStore');
        expect(fresh.getState().messageQueues[A][0].text).toContain(token);
        fresh.getState().setSessions([{ id: A, private: false } as Session]);
        expect(localStorage.getItem(KEY)).not.toContain(token);
        expect(fresh.getState().messageQueues[A][0].text).toContain(token);
    });
});
