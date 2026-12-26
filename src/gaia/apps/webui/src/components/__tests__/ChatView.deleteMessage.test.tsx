// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** Deleting a message is immediate, with Undo until the delete is sent (#7406). */

import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatView } from '../ChatView';
import { useChatStore } from '../../stores/chatStore';
import { useNotificationStore } from '../../stores/notificationStore';
import type { Message, Session, SystemStatus } from '../../types';
import * as api from '../../services/api';
import { REMOVE_UNDO_MS } from '../../utils/undo';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);

const SESSION: Session = {
    id: 'session-1', title: 'Canals', created_at: '2026-06-10T00:00:00Z', updated_at: '2026-06-10T00:00:00Z',
    model: 'qwen', system_prompt: null, message_count: 4, document_ids: [], agent_type: 'gaia',
};
const READY = { lemonade_running: true, initialized: true, init_state: 'ready', init_tasks: [] } as unknown as SystemStatus;

const row = (id: number, role: 'user' | 'assistant', content: string): Message => ({
    id, session_id: SESSION.id, role, content, created_at: '2026-06-10T00:00:00Z', rag_sources: null,
});

let server: Message[] = [];
let order: string[] = [];

beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    server = [
        row(1, 'user', 'Name a canal.'), row(2, 'assistant', 'The Suez Canal.'),
        row(3, 'user', 'How long is it?'), row(4, 'assistant', 'About 193 km.'),
    ];
    order = [];
    mockedApi.getMessages.mockImplementation(async () => ({ messages: [...server], total: server.length }));
    mockedApi.getMessageCount.mockImplementation(async () => server.length);
    mockedApi.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {} });
    mockedApi.getContextUsage.mockResolvedValue({ available: false, reason: 'No answer yet.' });
    mockedApi.getPermissions.mockResolvedValue({ session_id: 'session', mode: 'ask', grants: [] });
    mockedApi.listDocuments.mockResolvedValue({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 });
    mockedApi.getSystemStatus.mockResolvedValue(READY);
    mockedApi.deleteMessage.mockImplementation(async (_sid, id) => {
        await Promise.resolve();
        server = server.filter((m) => m.id !== id);
        order.push(`deleted ${id}`);
    });
    mockedApi.sendMessageStream.mockImplementation((_sid, text) => {
        order.push(`sent ${text}`);
        return new AbortController();
    });
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
    useChatStore.setState({
        sessions: [SESSION], currentSessionId: SESSION.id, messages: [...server], documents: [],
        isStreaming: false, streamingContent: '', agentSteps: [], cards: [], isLoadingMessages: false,
        pendingPrompt: null, systemStatus: READY, messageQueues: {}, pendingDeleteIds: [],
    });
});

afterEach(() => {
    cleanup();
    vi.useRealTimers();
});

const shownIds = () => useChatStore.getState().messages.map((m) => m.id);

/** Deletes the first answer, id 2, and lets its row finish leaving. */
async function deleteFirstAnswer() {
    render(<ChatView sessionId={SESSION.id} />);
    await waitFor(() => expect(screen.getByText('About 193 km.')).toBeTruthy());
    fireEvent.click(screen.getAllByRole('button', { name: 'Delete message' })[1]);
    act(() => { vi.advanceTimersByTime(300); });
    expect(shownIds()).toEqual([1, 3, 4]);
}

describe('deleting a message', () => {
    it('puts it back in its place on Undo, and never tells the server', async () => {
        await deleteFirstAnswer();
        fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
        expect(shownIds()).toEqual([1, 2, 3, 4]);
        expect(screen.queryByText('Message deleted.')).toBeNull();

        await act(async () => { await vi.advanceTimersByTimeAsync(REMOVE_UNDO_MS + 1000); });
        expect(mockedApi.deleteMessage).not.toHaveBeenCalled();
    });

    it('sends the delete once the Undo runs out', async () => {
        await deleteFirstAnswer();
        expect(mockedApi.deleteMessage).not.toHaveBeenCalled();
        await act(async () => { await vi.advanceTimersByTimeAsync(REMOVE_UNDO_MS); });
        expect(mockedApi.deleteMessage).toHaveBeenCalledWith(SESSION.id, 2, { keepalive: false });
        expect(screen.queryByRole('button', { name: 'Undo' })).toBeNull();
    });

    it('deletes before the next message goes out, so the model never reads it', async () => {
        await deleteFirstAnswer();
        const box = screen.getByRole('textbox', { name: /message/i });
        fireEvent.change(box, { target: { value: 'And how wide?' } });
        await act(async () => { fireEvent.keyDown(box, { key: 'Enter' }); });
        await waitFor(() => expect(mockedApi.sendMessageStream).toHaveBeenCalled());
        expect(order).toEqual(['deleted 2', 'sent And how wide?']);
    });

    it('keeps a second deleted message off the screen while the chat refreshes', async () => {
        await deleteFirstAnswer();
        fireEvent.click(screen.getAllByRole('button', { name: 'Delete message' })[2]);
        await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
        expect(mockedApi.deleteMessage).toHaveBeenCalledTimes(1);
        expect(mockedApi.getMessages.mock.calls.length).toBeGreaterThan(1);
        expect(shownIds()).toEqual([1, 3]);
        fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
        expect(shownIds()).toEqual([1, 3, 4]);
    });

    it('sends nothing when the delete fails: the message is back, and the text stays in the box', async () => {
        mockedApi.deleteMessage.mockRejectedValue(new Error('disk full'));
        await deleteFirstAnswer();
        const box = screen.getByRole('textbox', { name: /message/i });
        fireEvent.change(box, { target: { value: 'And how wide?' } });
        await act(async () => { fireEvent.keyDown(box, { key: 'Enter' }); });
        await waitFor(() => expect(screen.getByText(/Couldn't delete the message/)).toBeTruthy());
        await act(async () => { await vi.advanceTimersByTimeAsync(500); });
        expect(mockedApi.sendMessageStream).not.toHaveBeenCalled();
        expect(shownIds()).toEqual([1, 2, 3, 4]);
        expect(box).toHaveValue('And how wide?');
    });

    it('says a delete failed after the chat was left', async () => {
        useNotificationStore.setState({ notifications: [] });
        mockedApi.deleteMessage.mockRejectedValue(new Error('disk full'));
        await deleteFirstAnswer();
        cleanup();
        await waitFor(() => expect(useNotificationStore.getState().notifications.map((n) => n.title))
            .toEqual([expect.stringContaining("Couldn't delete the message")]));
    });

    it('finishes the delete when the desktop app is about to quit, and says so if it failed', async () => {
        let finish: () => void = () => {};
        mockedApi.deleteMessage.mockImplementationOnce(() => new Promise<void>((resolve) => { finish = resolve; }));
        await deleteFirstAnswer();
        let answer: string[] | null = null;
        await act(async () => { void window.gaiaFinishBeforeQuit!().then((a) => { answer = a; }); });
        expect(mockedApi.deleteMessage).toHaveBeenCalledTimes(1);
        expect(answer).toBeNull();
        await act(async () => { finish(); });
        expect(answer).toEqual([]);

        mockedApi.deleteMessage.mockRejectedValueOnce(new Error('disk full'));
        fireEvent.click(screen.getAllByRole('button', { name: 'Delete message' })[0]);
        await act(async () => {
            expect(await window.gaiaFinishBeforeQuit!()).toEqual([expect.stringContaining("Couldn't delete the message")]);
        });
        cleanup();
        expect(await window.gaiaFinishBeforeQuit!()).toEqual([]);
    });

    it('sends the delete when the chat is left', async () => {
        await deleteFirstAnswer();
        cleanup();
        expect(mockedApi.deleteMessage).toHaveBeenCalledWith(SESSION.id, 2, { keepalive: true });
    });
});
