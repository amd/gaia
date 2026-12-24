// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The message box works while GAIA starts: a message waits in the chat's queue and goes out once. */

import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatView } from '../ChatView';
import { useChatStore } from '../../stores/chatStore';
import { forgetModelChecks, useModelNeededStore } from '../../stores/modelNeededStore';
import { resetQueueDispatch } from '../../services/queueDispatch';
import * as messageQueue from '../../utils/messageQueue';
import type { ModelNeed, Session } from '../../types';
import * as api from '../../services/api';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);
const STARTING = { init_state: 'initializing' } as never;
const READY = { init_state: 'ready' } as never;

const SESSION: Session = {
    id: 'session-start', title: 'Existing chat', created_at: '2026-06-10T00:00:00Z', updated_at: '2026-06-10T00:00:00Z',
    model: 'gemma', system_prompt: null, message_count: 0, document_ids: [], agent_type: 'gaia',
};

const queue = () => (useChatStore.getState().messageQueues[SESSION.id] ?? []).map((m) => [m.text, m.state]);
const sent = () => mockedApi.sendMessageStream.mock.calls.map((c) => c[1]);
const settle = () => new Promise((r) => setTimeout(r, 0));

async function open() {
    let view!: ReturnType<typeof render>;
    await act(async () => { view = render(<ChatView sessionId={SESSION.id} />); await settle(); });
    return view;
}
async function set(state: Partial<ReturnType<typeof useChatStore.getState>>) {
    await act(async () => { useChatStore.setState(state); await settle(); });
}
async function type(text: string) {
    await act(async () => {
        const box = screen.getByLabelText('Message');
        fireEvent.change(box, { target: { value: text } });
        fireEvent.keyDown(box, { key: 'Enter' });
        await settle();
    });
}

beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    resetQueueDispatch();
    forgetModelChecks();
    useModelNeededStore.setState({ need: null });
    mockedApi.getModelNeed.mockResolvedValue({ needed: false } as ModelNeed);
    mockedApi.getMessages.mockResolvedValue({ messages: [], total: 0 });
    mockedApi.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {} });
    mockedApi.getContextUsage.mockResolvedValue({ available: false, reason: 'No answer yet.' });
    mockedApi.getPermissions.mockResolvedValue({ session_id: SESSION.id, mode: 'ask', grants: [] });
    mockedApi.listDocuments.mockResolvedValue({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 });
    mockedApi.sendMessageStream.mockImplementation(() => new AbortController());
    useChatStore.setState({
        sessions: [SESSION], currentSessionId: SESSION.id, messages: [], documents: [], isStreaming: false,
        streamingContent: '', agentSteps: [], isLoadingMessages: false, pendingPrompt: null, systemStatus: STARTING, awaitingStatus: false,
        messageQueues: {}, queueHolds: {}, backendConnected: true, runningSessionIds: [], queuedSessionIds: [],
        activeRunsAt: Date.now(),
    });
});

describe('an open chat while GAIA starts', () => {
    it('takes focus and text', async () => {
        await open();
        const box = screen.getByLabelText('Message');
        expect(box).toBeEnabled();
        expect(box).toHaveFocus();
    });

    it('keeps a sent message on screen, then sends it once when GAIA is ready', async () => {
        await open();
        await type('hello');

        expect(sent()).toEqual([]);
        expect(queue()).toEqual([['hello', 'queued']]);
        expect(screen.getByText('Sends when GAIA is ready.')).toBeInTheDocument();
        expect(screen.getByLabelText('Message')).toHaveValue('');

        await set({ systemStatus: READY });
        await set({ systemStatus: STARTING });
        await set({ systemStatus: READY });
        expect(sent()).toEqual(['hello']);
    });

    it('gives a waiting message back to the box on Edit, and drops it on Remove', async () => {
        await open();
        await type('one');
        fireEvent.click(screen.getByRole('button', { name: 'Edit queued message: one' }));
        expect(screen.getByLabelText('Message')).toHaveValue('one');
        expect(queue()).toEqual([]);

        await type('two');
        fireEvent.click(screen.getByRole('button', { name: 'Remove queued message: two' }));
        await set({ systemStatus: READY });
        expect(sent()).toEqual([]);
    });

    it('still has the message after a reload', async () => {
        await open();
        await type('hello');
        const saved = Object.keys(localStorage).map((k) => localStorage.getItem(k)!).find((v) => v.includes('hello'))!;
        expect(messageQueue.restore(JSON.parse(saved))[SESSION.id]).toMatchObject([{ text: 'hello', state: 'queued' }]);
    });

    it('waits until a window that just opened has heard whether GAIA is up', async () => {
        useChatStore.setState({ systemStatus: null, awaitingStatus: true });
        await open();
        await type('hello');
        expect(sent()).toEqual([]);

        await set({ systemStatus: STARTING, awaitingStatus: false });
        expect(sent()).toEqual([]);
        await set({ systemStatus: READY });
        expect(sent()).toEqual(['hello']);
    });

    it('waits through a backend restart instead of sending to one that is gone', async () => {
        await open();
        await type('hello');

        await set({ backendConnected: false, systemStatus: null });
        expect(sent()).toEqual([]);
        expect(screen.getByText('Sends when GAIA is ready.')).toBeInTheDocument();

        await set({ backendConnected: true, systemStatus: STARTING });
        expect(sent()).toEqual([]);
        await set({ systemStatus: READY });
        expect(sent()).toEqual(['hello']);
    });

    it('keeps the message, with the reason, when the chat model is missing and the download is declined', async () => {
        mockedApi.getModelNeed.mockResolvedValue({ job: 'chat', needed: true } as ModelNeed);
        await open();
        await type('hello');
        await set({ systemStatus: READY });
        expect(useModelNeededStore.getState().need).not.toBeNull();
        expect(screen.getByText('hello')).toBeInTheDocument();

        await act(async () => { useModelNeededStore.getState().settle(false); await settle(); });
        expect(sent()).toEqual([]);
        expect(queue()).toEqual([['hello', 'failed']]);
        expect(screen.getByText(/Not sent\. Chatting needs a model/)).toBeInTheDocument();
    });

    it('keeps a retired agent’s chat read-only', async () => {
        await set({ sessions: [{ ...SESSION, agent_type: 'jira' }] });
        await open();
        expect(screen.getByLabelText('Message')).toBeDisabled();
    });
});
