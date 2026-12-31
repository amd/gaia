// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** A message typed while GAIA answers is shown, offered to the running reply, and otherwise answered next. */

import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatView, QUEUE_BUSY_WAIT_MS } from '../ChatView';
import { useChatStore } from '../../stores/chatStore';
import type { Session, StreamEvent } from '../../types';
import * as api from '../../services/api';
import { resetQueueDispatch } from '../../services/queueDispatch';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);
// A variable, not a literal: compiles before and after #5242 adds `queued` and `awaiting_user`.
const NO_ACTIVE_RUNS = { session_ids: [], queued: [], awaiting_user: {} };

const SESSION: Session = {
    id: 'session-q',
    title: 'Queue chat',
    created_at: '2026-06-10T00:00:00Z',
    updated_at: '2026-06-10T00:00:00Z',
    model: 'qwen',
    system_prompt: null,
    message_count: 0,
    document_ids: [],
    agent_type: 'gaia',
};

let streams: api.StreamCallbacks[] = [];
const current = () => streams[streams.length - 1];

beforeEach(() => {
    vi.clearAllMocks();
    streams = [];
    // The server holds what the chat shows, so a background refresh never wipes the test's messages.
    mockedApi.getMessages.mockImplementation(async () => {
        const { messages } = useChatStore.getState();
        return { messages, total: messages.length };
    });
    mockedApi.getMessageCount.mockImplementation(async () => useChatStore.getState().messages.length);
    mockedApi.getActiveRuns.mockResolvedValue(NO_ACTIVE_RUNS);
    mockedApi.getContextUsage.mockResolvedValue({ available: false, reason: 'No answer yet.' });
    mockedApi.getPermissions.mockResolvedValue({ session_id: 'session', mode: 'ask', grants: [] });
    mockedApi.listDocuments.mockResolvedValue({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 });
    mockedApi.updateSession.mockResolvedValue(undefined as never);
    mockedApi.cancelStream.mockResolvedValue({ cancelled: true });
    mockedApi.sendMessageStream.mockImplementation((_sid, _msg, cbs) => {
        streams.push(cbs as api.StreamCallbacks);
        return new AbortController();
    });
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
    useChatStore.setState({
        sessions: [SESSION],
        currentSessionId: SESSION.id,
        messages: [],
        documents: [],
        isStreaming: false,
        streamingContent: '',
        agentSteps: [],
        cards: [],
        isLoadingMessages: false,
        pendingPrompt: null,
        systemStatus: null,
        messageQueues: {},
        queueHolds: {},
        runningSessionIds: [],
        queuedSessionIds: [],
        activeRunsAt: 0,
    });
    resetQueueDispatch();
});

async function type(text: string) {
    await act(async () => {
        fireEvent.change(screen.getByLabelText('Message'), { target: { value: text } });
        fireEvent.keyDown(screen.getByLabelText('Message'), { key: 'Enter' });
    });
}

/**
 * Render, let the history load land, then hold every later history fetch.
 * Each answer refetches the history 300 ms later; this mock's history is
 * empty, so on a slow run that refetch would wipe the turns under test.
 */
async function renderLoaded() {
    render(<ChatView sessionId={SESSION.id} />);
    await act(async () => {});
    mockedApi.getMessages.mockReturnValue(new Promise(() => {}));
}

async function startTurn() {
    await renderLoaded();
    await type('first question');
    expect(streams).toHaveLength(1);
}

const userBubbles = () => useChatStore.getState().messages.filter((m) => m.role === 'user').map((m) => m.content);

describe('a pasted token', () => {
    it('leaves the chat once a skill took it', async () => {
        await renderLoaded();
        await type('use tok-SECRET-1');
        expect(userBubbles()).toEqual(['use tok-SECRET-1']);
        act(() => current().onAgentEvent({ type: 'token_removed', text: 'use [token removed]' } as StreamEvent));
        expect(userBubbles()).toEqual(['use [token removed]']);
        expect(screen.queryByText(/tok-SECRET-1/)).toBeNull();
    });
});

describe('messages typed during a reply', () => {
    it('three messages sent back to back each get their own answer, in order (#5248)', async () => {
        await renderLoaded();
        await type('Reply with just the word ONE.');
        await type('Then reply with just the word TWO.');
        await type('Then reply with just the word THREE.');

        expect(streams).toHaveLength(1);
        expect(mockedApi.sendFollowUp).not.toHaveBeenCalled();
        expect(screen.getAllByText('Queued. Sends when this reply ends.')).toHaveLength(2);

        for (const [i, word] of ['ONE', 'TWO', 'THREE'].entries()) {
            expect(mockedApi.sendMessageStream.mock.calls[i][1]).toBe(`${i === 0 ? 'Reply' : 'Then reply'} with just the word ${word}.`);
            await act(async () => {
                current().onDone({ type: 'done', content: word, message_id: 100 + i } as StreamEvent);
            });
        }

        expect(streams).toHaveLength(3);
        const answers = useChatStore.getState().messages.filter((m) => m.role === 'assistant').map((m) => m.content);
        expect(answers).toEqual(['ONE', 'TWO', 'THREE']);
        expect(screen.queryByLabelText('Messages waiting to send')).toBeNull();
    });

    it('folds a long queue without changing order, supports Escape and takes one item back for editing', async () => {
        await startTurn();
        for (const text of ['first waiting', 'second waiting', 'third waiting', 'fourth waiting']) await type(text);
        const toggle = screen.getByRole('button', { name: '4 queued first waiting' });
        expect(toggle).toHaveAttribute('aria-expanded', 'false');
        expect(screen.queryByRole('list', { name: 'Messages waiting to send' })).toBeNull();
        fireEvent.click(toggle);
        const rows = () => Array.from(document.querySelectorAll('.queued-message-text'), (e) => e.textContent);
        expect(rows()).toEqual(['first waiting', 'second waiting', 'third waiting', 'fourth waiting']);
        const edit = () => screen.getByRole('button', { name: 'Edit queued message: third waiting' });
        fireEvent.keyDown(edit(), { key: 'Escape' });
        expect(toggle).toHaveFocus();
        expect(toggle).toHaveAttribute('aria-expanded', 'false');
        fireEvent.click(toggle);
        fireEvent.click(edit());
        expect(screen.getByLabelText('Message')).toHaveValue('third waiting');
        expect(screen.getByLabelText('Message')).toHaveFocus();
        expect(toggle).toHaveAttribute('aria-expanded', 'false');
        fireEvent.click(toggle);
        fireEvent.click(screen.getByRole('button', { name: 'Remove queued message: second waiting' }));
        expect(rows()).toEqual(['first waiting', 'fourth waiting']);
        expect(mockedApi.sendFollowUp).not.toHaveBeenCalled();
        expect(streams).toHaveLength(1);
        for (const [i, text] of ['first question', 'first waiting', 'fourth waiting'].entries()) {
            expect(mockedApi.sendMessageStream.mock.calls[i][1]).toBe(text);
            await act(async () => {
                current().onDone({ type: 'done', content: 'ok', message_id: 200 + i } as StreamEvent);
            });
        }
        expect(screen.getByLabelText('Message')).toHaveValue('third waiting');
    });

    it('go to the running reply only when the user asks, and show once it reads them', async () => {
        mockedApi.sendFollowUp.mockResolvedValue({ delivered: true });
        await startTurn();

        await type('also check the totals');
        expect(mockedApi.sendFollowUp).not.toHaveBeenCalled();
        expect(screen.getByLabelText('Message')).toHaveProperty('value', '');

        await act(async () => {
            fireEvent.click(screen.getByText('Add to this reply'));
        });
        expect(mockedApi.sendFollowUp).toHaveBeenCalledWith(SESSION.id, 'also check the totals');
        expect(screen.getByText(/GAIA reads it at its next step/)).toBeTruthy();

        act(() => {
            current().onAgentEvent({ type: 'followup_taken', text: 'also check the totals' } as StreamEvent);
        });
        expect(userBubbles()).toEqual(['first question', 'also check the totals']);
        expect(screen.queryByLabelText('Messages waiting to send')).toBeNull();
        expect(streams).toHaveLength(1);
    });

    it('stay queued, saying so, when the running reply cannot take them', async () => {
        mockedApi.sendFollowUp.mockRejectedValue(new Error('409'));
        await startTurn();
        await type('second');

        await act(async () => {
            fireEvent.click(screen.getByText('Add to this reply'));
        });
        expect(screen.getByText("Can't add to this reply; it will send when the reply ends.")).toBeTruthy();
        expect(screen.queryByText('Queued. Sends when this reply ends.')).toBeNull();

        await act(async () => {
            current().onDone({ type: 'done', content: 'answer one', message_id: 2 } as StreamEvent);
        });
        expect(mockedApi.sendMessageStream.mock.calls[1][1]).toBe('second');
    });

    it('are not offered to a reply that said it cannot take them', async () => {
        await startTurn();
        act(() => {
            current().onAgentEvent({ type: 'followup_unavailable' } as StreamEvent);
        });
        await type('second');

        expect(screen.getByText('Queued. Sends when this reply ends.')).toBeTruthy();
        expect(screen.queryByText('Add to this reply')).toBeNull();

        // The next reply starts fresh and may take them.
        await act(async () => {
            current().onDone({ type: 'done', content: 'answer one', message_id: 2 } as StreamEvent);
        });
        await type('third');
        expect(screen.getByText('Add to this reply')).toBeTruthy();
    });

    it('are sent next when the reply ended before reading them', async () => {
        mockedApi.sendFollowUp.mockResolvedValue({ delivered: true });
        await startTurn();
        await type('late addition');
        await act(async () => {
            fireEvent.click(screen.getByText('Add to this reply'));
        });

        await act(async () => {
            current().onAgentEvent({ type: 'followup_returned', texts: ['late addition'] } as StreamEvent);
            current().onDone({ type: 'done', content: 'answer', message_id: 2 } as StreamEvent);
        });
        expect(mockedApi.sendMessageStream.mock.calls[1][1]).toBe('late addition');
    });

    it('go back into the box to be edited, ahead of what is typed there', async () => {
        await startTurn();
        await type('second');
        await type('third');
        fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'half a thought' } });
        await act(async () => {
            fireEvent.click(screen.getByRole('button', { name: 'Edit queued message: second' }));
        });
        expect(screen.getByLabelText('Message')).toHaveProperty('value', 'second\n\nhalf a thought');
        expect(screen.getByLabelText('Message')).toHaveFocus();
        expect(screen.queryByRole('button', { name: 'Edit queued message: second' })).toBeNull();
        expect(screen.getByRole('button', { name: 'Edit queued message: third' })).toBeInTheDocument();

        await act(async () => {
            current().onDone({ type: 'done', content: 'answer one', message_id: 2 } as StreamEvent);
        });
        expect(mockedApi.sendMessageStream.mock.calls[1][1]).toBe('third');
    });

    it('come back for editing, last first, on the up arrow in an empty box', async () => {
        await startTurn();
        await type('second');
        await type('third');
        await act(async () => { fireEvent.keyDown(screen.getByLabelText('Message'), { key: 'ArrowUp' }); });
        expect(screen.getByLabelText('Message')).toHaveProperty('value', 'third');
        expect(screen.getByRole('button', { name: 'Edit queued message: second' })).toBeInTheDocument();
    });

    it('go back into the composer when the user stops the reply', async () => {
        await startTurn();
        await type('never mind this');

        await act(async () => {
            fireEvent.click(screen.getByLabelText('Stop'));
        });
        await act(async () => {
            current().onDone({ type: 'done', content: 'partial', message_id: 2, cancelled: true } as StreamEvent);
        });
        expect(streams).toHaveLength(1);
        expect(screen.getByLabelText('Message')).toHaveProperty('value', 'never mind this');
        expect(screen.queryByLabelText('Messages waiting to send')).toBeNull();
    });

    it('wait and try again when the chat is still busy, instead of turning into an error', async () => {
        await startTurn();
        await type('next one');
        await act(async () => {
            current().onDone({ type: 'done', content: 'answer', message_id: 2 } as StreamEvent);
        });
        expect(mockedApi.sendMessageStream.mock.calls[1][1]).toBe('next one');

        vi.useFakeTimers();
        try {
            await act(async () => {
                // The module is automocked, so its constructor sets nothing.
                current().onError(Object.assign(new api.ApiError('HTTP 409: busy', 409, 'busy', null), { httpStatus: 409 }));
            });
            expect(userBubbles()).toEqual(['first question']);
            // Nothing is replying here, so it says what it is waiting on (#5712).
            expect(screen.getByText('GAIA is still busy in this chat. Trying again in a few seconds.')).toBeTruthy();
            expect(streams).toHaveLength(2);

            await act(async () => { vi.advanceTimersByTime(QUEUE_BUSY_WAIT_MS); });
            expect(streams).toHaveLength(3);
            expect(mockedApi.sendMessageStream.mock.calls[2][1]).toBe('next one');
        } finally {
            vi.useRealTimers();
        }
    });
});
