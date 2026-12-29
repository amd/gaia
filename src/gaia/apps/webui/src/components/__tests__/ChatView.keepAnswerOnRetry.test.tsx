// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Asking again never loses the answer already there: it gives way only to a
 * finished new one, and comes back when the retry is refused, fails or is stopped.
 */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatView } from '../ChatView';
import { useChatStore } from '../../stores/chatStore';
import type { Message, Session, StreamEvent, SystemStatus } from '../../types';
import * as api from '../../services/api';

vi.mock('../../services/api', async (importOriginal) => {
    const actual = await importOriginal<typeof api>();
    return Object.fromEntries(
        Object.entries(actual).map(([k, v]) => [k, typeof v === 'function' && !/^(Api|Stream)\w*Error$/.test(k) ? vi.fn() : v]),
    );
});

const mockedApi = vi.mocked(api);

const SESSION: Session = {
    id: 'session-1', title: 'Planets', created_at: '2026-06-10T00:00:00Z', updated_at: '2026-06-10T00:00:00Z',
    model: 'qwen', system_prompt: null, message_count: 4, document_ids: [], agent_type: 'gaia',
};
const READY = { init_state: 'ready', init_tasks: [] } as unknown as SystemStatus;
const LIMIT = 'GAIA stopped before sending this.';
const NOTE = 'Your earlier answer is still above.';

const row = (id: number, role: 'user' | 'assistant', content: string, extra: Partial<Message> = {}): Message => ({
    id, session_id: SESSION.id, role, content, created_at: '2026-06-10T00:00:00Z', rag_sources: null, ...extra,
});
const ORIGINAL = [
    row(1, 'user', 'List the planets'), row(2, 'assistant', 'Mercury and the rest'),
    row(3, 'user', 'Which is red?'), row(4, 'assistant', 'Mars.'),
];
const TEXTS = ORIGINAL.map((m) => m.content);

let server: Message[] = [];
let sends: { text: string; cbs: api.StreamCallbacks; from?: number }[] = [];

beforeEach(() => {
    vi.clearAllMocks();
    server = [...ORIGINAL];
    sends = [];
    mockedApi.getMessages.mockImplementation(async () => ({ messages: [...server], total: server.length }));
    mockedApi.getMessageCount.mockImplementation(async () => server.length);
    mockedApi.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {} });
    mockedApi.getContextUsage.mockResolvedValue({ available: false, reason: 'No answer yet.' });
    mockedApi.getStartScreen.mockResolvedValue({ agent_problem: null } as never);
    mockedApi.getPermissions.mockResolvedValue({ session_id: 'session', mode: 'ask', grants: [] });
    mockedApi.listDocuments.mockResolvedValue({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 });
    mockedApi.getSystemStatus.mockResolvedValue(READY);
    mockedApi.cancelStream.mockResolvedValue(undefined as never);
    mockedApi.sendMessageStream.mockImplementation((_sid, text, cbs) => {
        sends.push({ text: text as string, cbs: cbs as api.StreamCallbacks, from: (cbs as api.SendExtras).replaceFrom });
        return new AbortController();
    });
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
    useChatStore.setState({
        sessions: [SESSION], currentSessionId: SESSION.id, messages: [...server], documents: [],
        isStreaming: false, streamingContent: '', agentSteps: [], cards: [], isLoadingMessages: false,
        pendingPrompt: null, systemStatus: READY, messageQueues: {}, pendingDeleteIds: [],
    });
});

// A finished turn re-reads the chat 300 ms later; let that land here, not in the next test.
afterEach(async () => { await act(async () => { await new Promise((r) => setTimeout(r, 350)); }); });

const shown = () => useChatStore.getState().messages.map((m) => m.content);

async function open() {
    render(<ChatView sessionId={SESSION.id} />);
    await screen.findByText('Mars.');
}

/** Try again on the last answer, or Resend on the first question. */
async function askAgain(which: 'last' | 'first') {
    await act(async () => {
        if (which === 'last') fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
        else fireEvent.click(screen.getAllByRole('button', { name: 'Resend message' })[0]);
    });
    if (which === 'first') {
        await act(async () => {
            fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Delete and send' }));
        });
    }
    await waitFor(() => expect(sends).toHaveLength(1));
}

describe.each([['last', 'Which is red?', 3], ['first', 'List the planets', 1]] as const)('asking the %s question again', (which, question, id) => {
    beforeEach(open);

    it('names the question to replace', async () => {
        await askAgain(which);
        expect(sends[0]).toMatchObject({ text: question, from: id });
    });

    it('keeps every turn when the connection fails, with the reason under them', async () => {
        await askAgain(which);
        await act(async () => { sends[0].cbs.onError(new TypeError('Failed to fetch')); });

        expect(shown().slice(0, 5)).toEqual([...TEXTS, question]);
        expect(shown()[5]).toContain('Lost the connection');
        expect(await screen.findByText(NOTE)).toBeInTheDocument();
        expect(screen.getByText('Mars.')).toBeInTheDocument();
    });

    it('keeps them when the spend limit refuses it', async () => {
        await askAgain(which);
        server = [...ORIGINAL, row(5, 'user', question, { retry_of: id } as never), row(6, 'assistant', LIMIT, { no_answer: true } as never)];
        await act(async () => { sends[0].cbs.onDone({ type: 'done', content: LIMIT, message_id: 6, no_answer: true } as StreamEvent); });

        expect(shown()).toEqual([...TEXTS, question, LIMIT]);
        // Still so once the server's own rows are read back.
        await waitFor(() => expect(useChatStore.getState().messages.map((m) => m.id)).toEqual([1, 2, 3, 4, 5, 6]));
        expect(screen.getByText(NOTE)).toBeInTheDocument();
    });

    it('keeps them when the user stops it', async () => {
        await askAgain(which);
        // The chat is re-read soon after, so the server must hold the stopped try too.
        server = [...ORIGINAL, row(5, 'user', question, { retry_of: id } as never), row(6, 'assistant', 'Cancelled.')];
        await act(async () => { sends[0].cbs.onDone({ type: 'done', content: 'Cancelled.', message_id: 6, cancelled: true } as StreamEvent); });
        expect(shown().slice(0, 5)).toEqual([...TEXTS, question]);
    });

    it('lets a finished answer take their place', async () => {
        await askAgain(which);
        const before = ORIGINAL.slice(0, id - 1);
        server = [...before, row(5, 'user', question), row(6, 'assistant', 'A new answer')];
        await act(async () => { sends[0].cbs.onDone({ type: 'done', content: 'A new answer', message_id: 6 } as StreamEvent); });

        expect(shown()).toEqual([...before.map((m) => m.content), question, 'A new answer']);
        expect(screen.queryByText(NOTE)).toBeNull();
    });
});

describe('after a retry failed', () => {
    beforeEach(open);

    it('Try again asks the original question, and leaves one failed try', async () => {
        await askAgain('last');
        await act(async () => { sends[0].cbs.onError(new TypeError('Failed to fetch')); });
        await act(async () => { fireEvent.click(await screen.findByRole('button', { name: 'Try again' })); });
        await waitFor(() => expect(sends).toHaveLength(2));
        expect(sends[1].from).toBe(3);

        await act(async () => { sends[1].cbs.onError(new TypeError('Failed to fetch')); });
        expect(shown()).toHaveLength(6);
        expect(shown().slice(0, 5)).toEqual([...TEXTS, 'Which is red?']);
    });

    it('shows an answer the server finished after all instead of replacing it', async () => {
        await askAgain('last');
        await act(async () => { sends[0].cbs.onError(new TypeError('Failed to fetch')); });
        server = [...ORIGINAL.slice(0, 2), row(5, 'user', 'Which is red?'), row(6, 'assistant', 'Mars, the fourth.')];
        await act(async () => { fireEvent.click(await screen.findByRole('button', { name: 'Try again' })); });

        await waitFor(() => expect(shown()).toEqual(server.map((m) => m.content)));
        expect(sends).toHaveLength(1);
    });
});

it('keeps an edited question that fails beside the original', async () => {
    await open();
    fireEvent.click(screen.getAllByRole('button', { name: 'Edit message' })[1]);
    const editor = screen.getByRole('textbox', { name: 'Edit your message' });
    fireEvent.change(editor, { target: { value: 'Which is blue?' } });
    await act(async () => { fireEvent.keyDown(editor, { key: 'Enter' }); });
    await waitFor(() => expect(sends).toHaveLength(1));
    await act(async () => { sends[0].cbs.onError(new TypeError('Failed to fetch')); });
    expect(shown().slice(0, 5)).toEqual([...TEXTS, 'Which is blue?']);
});

it('goes out ahead of waiting messages instead of joining their line', async () => {
    useChatStore.setState({ messageQueues: { [SESSION.id]: [{ id: 9, text: 'later', state: 'failed' }] } });
    await open();
    await askAgain('last');
    expect(sends[0].from).toBe(3);
    expect(useChatStore.getState().messageQueues[SESSION.id].map((m) => m.text)).toEqual(['later']);
});
