// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// With the disk full, an answer stays on screen marked unsaved, and the reason is plain.

import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { ChatView } from '../ChatView';
import { useChatStore } from '../../stores/chatStore';
import type { Session, StreamEvent } from '../../types';
import * as api from '../../services/api';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);

const SESSION: Session = {
    id: 'session-1',
    title: 'Plant questions',
    created_at: '2026-11-04T00:00:00Z',
    updated_at: '2026-11-04T00:00:00Z',
    model: 'qwen',
    system_prompt: null,
    message_count: 0,
    document_ids: [],
    agent_type: 'gaia',
};


let callbacks: api.StreamCallbacks | null = null;

beforeEach(() => {
    vi.clearAllMocks();
    callbacks = null;
    mockedApi.getMessages.mockResolvedValue({ messages: [], total: 0 });
    mockedApi.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {} });
    mockedApi.listTurnChanges.mockResolvedValue({ turns: [] });
    mockedApi.getContextUsage.mockResolvedValue({ available: false, reason: 'No answer yet.' });
    mockedApi.getPermissions.mockResolvedValue({ session_id: 'session', mode: 'ask', grants: [] });
    mockedApi.listDocuments.mockResolvedValue({
        documents: [],
        total: 0,
        total_size_bytes: 0,
        total_chunks: 0,
    });
    mockedApi.sendMessageStream.mockImplementation((_sid, _msg, cbs) => {
        callbacks = cbs as api.StreamCallbacks;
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
    });
});

async function answerWith(done: Partial<StreamEvent>) {
    render(<ChatView sessionId={SESSION.id} />);
    await act(async () => {
        fireEvent.change(screen.getByLabelText('Message'), {
            target: { value: 'Add plant_manual.md to my documents' },
        });
        fireEvent.click(screen.getByLabelText('Send'));
    });
    await act(async () => {
        callbacks!.onDone({ type: 'done', message_id: 7, content: 'Added it.', ...done } as StreamEvent);
    });
}

const NOT_SAVED = "The disk is full (C:), so GAIA couldn't save this answer; copy it if you need it, then free some space and you can carry on.";
const SAVE = "The disk is full (C:), so GAIA couldn't save this; free some space on it and you can carry on.";

it('keeps an answer a full disk kept from being saved, and says so', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
        await answerWith({ message_id: undefined, not_saved: NOT_SAVED });
        mockedApi.getMessages.mockClear();
        await act(async () => { await vi.advanceTimersByTimeAsync(1_000); });
        // Reading the chat back would wipe the only copy off the screen.
        expect(mockedApi.getMessages).not.toHaveBeenCalled();
        expect(screen.getByText('Added it.')).toBeInTheDocument();
        expect(screen.getByRole('alert')).toHaveTextContent(NOT_SAVED);
    } finally {
        vi.useRealTimers();
    }
});

it('says it in the app language', async () => {
    useChatStore.setState({ locale: 'de' });
    try {
        render(<ChatView sessionId={SESSION.id} />);
        act(() => useChatStore.setState({
            messages: [{ id: 1, session_id: SESSION.id, role: 'assistant', content: 'Hallo', created_at: SESSION.created_at, rag_sources: null, notSaved: NOT_SAVED }],
        }));
        expect(await screen.findByText(/Der Datenträger ist voll/)).toHaveTextContent('C:');
    } finally {
        useChatStore.setState({ locale: 'en' });
    }
});

it('a message that could not be saved shows the reason, no bug link and no reconnect', async () => {
    render(<ChatView sessionId={SESSION.id} />);
    await act(async () => {
        fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'Hello' } });
        fireEvent.click(screen.getByLabelText('Send'));
    });
    await act(async () => { callbacks!.onError(new Error(SAVE)); });
    expect(screen.getByText(SAVE)).toBeInTheDocument();
    expect(screen.queryByText(/Report it on GitHub/)).not.toBeInTheDocument();
    expect(mockedApi.attachToRun).not.toHaveBeenCalled();
});

it('a turn the full disk ended offers no model server log', async () => {
    await answerWith({ content: SAVE, failed: true, failure: 'disk_full', not_saved: SAVE, stats: { model: 'qwen' } as StreamEvent['stats'] });
    expect(screen.getByText(SAVE)).toBeInTheDocument();
    expect(screen.queryByText(/model server/i)).not.toBeInTheDocument();
});
