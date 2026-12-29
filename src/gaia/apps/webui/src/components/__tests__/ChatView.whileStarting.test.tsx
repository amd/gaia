// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The message box works while GAIA starts: a message waits in the chat's queue and goes out once. */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatView } from '../ChatView';
import * as dictation from '../DictationButton';
import { useReadAloudStore } from '../../stores/readAloudStore';
import { useBrowserPaneStore } from '../../stores/browserPaneStore';
import { useChatStore } from '../../stores/chatStore';
import { forgetModelChecks, useModelNeededStore } from '../../stores/modelNeededStore';
import { resetQueueDispatch } from '../../services/queueDispatch';
import * as messageQueue from '../../utils/messageQueue';
import type { ModelNeed, Session } from '../../types';
import * as api from '../../services/api';
import { chatDraftKey, clearSavedDraft, readDraft, readSavedDraft } from '../../utils/savedDraft';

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
    mockedApi.listSkills.mockResolvedValue({ skills: [], invalid: {} });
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
    it('keeps the first spoken request through startup and reads its single reply', async () => {
        const text = 'Read the active worksheet name';
        const initial = useReadAloudStore.getState();
        const read = vi.fn().mockResolvedValue(undefined);
        mockedApi.getSession.mockResolvedValue(SESSION);
        useChatStore.setState({ pendingPrompt: { sessionId: SESSION.id, text, voice: true } });
        try {
            await open();
            expect(queue()).toEqual([]);
            expect(screen.getByText(text)).toBeVisible();
            expect(screen.getByText('Sends when GAIA is ready.')).toBeVisible();
            expect(sent()).toEqual([]);
            await set({ systemStatus: READY });
            await waitFor(() => expect(sent()).toEqual([text]));
            const callbacks = mockedApi.sendMessageStream.mock.calls[0][2];
            if (typeof callbacks === 'function') throw new Error('Missing stream callbacks');
            act(() => {
                useReadAloudStore.setState({ settings: null, read });
                callbacks.onDone({ type: 'done', message_id: 41, content: 'The Returns sheet is active.' });
            });
            expect(read).toHaveBeenCalledExactlyOnceWith(`${SESSION.id}:41`, expect.stringContaining('Returns'));
        } finally {
            act(() => useReadAloudStore.setState({ read: initial.read, settings: initial.settings }));
        }
    });

    it('keeps a late voice transcript as a draft behind an opening browser request', async () => {
        let finish: ((text: string) => void) | undefined;
        const speech = vi.spyOn(dictation, 'DictationButton').mockImplementation(({ onText, onCommand }) => {
            if (onCommand) finish = onCommand;
            return <button onClick={() => onText('dictated')}>{onCommand ? 'Speak request' : 'Dictate only'}</button>;
        });
        try {
            await open();
            expect(screen.getByText('Dictate only')).toBeVisible();
            await set({ systemStatus: READY });
            expect(screen.getByText('Speak request')).toBeVisible();
            const pendingPrompt = { sessionId: SESSION.id, text: '/browser Read the menu', browser: true };
            await set({ pendingPrompt, isLoadingMessages: true });
            expect(screen.getByText('Dictate only')).toBeVisible();
            await act(async () => { finish!('Read this later'); await settle(); });
            expect(sent()).toEqual([]);
            expect(queue()).toEqual([]);
            expect(useChatStore.getState().pendingPrompt).toBe(pendingPrompt);
            expect(screen.getByLabelText('Message')).toHaveValue('Read this later');
        } finally {
            speech.mockRestore();
        }
    });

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

    it.each([false, true])('shows a browser opening during startup and keeps its draft (private %s)', async (privateChat) => {
        const text = '/browser Read this menu';
        const key = chatDraftKey(SESSION.id);
        clearSavedDraft(key);
        useChatStore.setState({
            sessions: [{ ...SESSION, private: privateChat }],
            pendingPrompt: { sessionId: SESSION.id, browser: true, text, followUps: ['Check the prices'] },
        });
        const first = await open();
        expect(screen.getByText(/Read this menu/)).toBeVisible();
        expect(screen.getByText(/Check the prices/)).toBeVisible();
        expect(screen.getByText('Sends when GAIA is ready.')).toBeVisible();
        expect(queue()).toEqual([]);
        expect(sent()).toEqual([]);
        fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'For two' } });
        const expected = text + '\n\nCheck the prices\n\nFor two';
        expect(readDraft(key)).toBe(expected);
        expect(readSavedDraft(key)).toBe(privateChat ? '' : expected);
        first.unmount();
        // Reopening without the original tab requires explicit Send.
        await set({ pendingPrompt: null, systemStatus: READY });
        await open();
        expect(screen.getByLabelText('Message')).toHaveValue(expected);
        expect(sent()).toEqual([]);
        clearSavedDraft(key);
    });

    it('retains the whole page request when switching away and back during model confirmation', async () => {
        const text = 'Inspect this site';
        const key = chatDraftKey(SESSION.id);
        let finish!: () => void;
        mockedApi.getModelNeed.mockImplementationOnce(() => new Promise((resolve) => {
            finish = () => resolve({ needed: false } as ModelNeed);
        }));
        useChatStore.setState({ pendingPrompt: { sessionId: SESSION.id, browser: true, text } });
        await open();
        fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'Look for discounts' } });
        await set({ systemStatus: READY });
        await act(async () => { await settle(); });
        expect(mockedApi.getModelNeed).toHaveBeenCalledWith('chat');
        const expected = text + '\n\nLook for discounts';
        expect(readSavedDraft(key)).toBe(expected);
        // Navigation cancels the foreground request without necessarily unmounting this view.
        await set({ pendingPrompt: null });
        const setControl = vi.fn().mockResolvedValue(undefined);
        const previous = useBrowserPaneStore.getState().pane;
        vi.stubGlobal('gaiaBrowserPane', { setControl });
        try {
            useBrowserPaneStore.setState({ pane: {
                chat: SESSION.id, activeTabId: 1, tabs: [{ id: 1, control: 'user' }],
            } as never });
            await act(async () => { finish(); await settle(); });
            expect(setControl).not.toHaveBeenCalled();
        } finally {
            useBrowserPaneStore.setState({ pane: previous });
            vi.unstubAllGlobals();
        }
        expect(screen.getByLabelText('Message')).toHaveValue(expected);
        expect(readDraft(key)).toBe(expected);
        expect(sent()).toEqual([]);
        clearSavedDraft(key);
    });

    it('sends the browser opening once and keeps only the typed follow-up when ready', async () => {
        const text = 'Inspect the page';
        useChatStore.setState({ pendingPrompt: { sessionId: SESSION.id, browser: true, text } });
        await open();
        fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'Next' } });
        await set({ systemStatus: READY });
        await act(async () => { await settle(); });
        expect(sent()).toEqual([text]);
        expect(readDraft(chatDraftKey(SESSION.id))).toBe('Next');
        expect(screen.getByLabelText('Message')).toHaveValue('Next');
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

    it.each(['first message', 'follow-up'])('keeps a private %s in this window only, says so, and sends it when GAIA is ready', async (kind) => {
        useChatStore.setState({
            sessions: [{ ...SESSION, private: true }],
            pendingPrompt: kind === 'first message' ? { sessionId: SESSION.id, text: 'hello' } : null,
        });
        const writes = vi.spyOn(Storage.prototype, 'setItem');
        try {
            await open();
            if (kind === 'follow-up') await type('hello');
            expect(queue()).toEqual([['hello', 'queued']]);
            expect(screen.getByText(/^Waiting only in this window\./)).toBeInTheDocument();
            expect(writes).not.toHaveBeenCalledWith(expect.anything(), expect.stringContaining('hello'));

            await set({ systemStatus: READY });
            expect(sent()).toEqual(['hello']);
            expect(writes).not.toHaveBeenCalledWith(expect.anything(), expect.stringContaining('hello'));
        } finally {
            writes.mockRestore();
        }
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
