// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// The open chat is deleted from somewhere else (another window, the TUI, the
// API, retention): the view leaves it for the most recent remaining chat, or
// the new-chat screen, and a turn it was streaming stops rendering (#10931).

import { act, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../services/api');

import App from '../App';
import * as api from '../services/api';
import { useChatStore } from '../stores/chatStore';
import { syncModelAfterSettingChange, useModelStore } from '../stores/modelStore';
import { useWorkStore } from '../stores/workStore';
import { chatDraftKey, readSavedDraft, writeSavedDraft } from '../utils/savedDraft';
import type { Session, StreamEvent } from '../types';

const mocked = vi.mocked(api);

const OPEN: Session = {
    id: 'sess-open-0001', title: 'Open chat', created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-03T00:00:00Z', model: '', system_prompt: null, message_count: 2,
    document_ids: [], agent_type: 'gaia',
};
const OLDER: Session = { ...OPEN, id: 'sess-older-0002', title: 'Older chat', updated_at: '2026-01-01T00:00:00Z' };
const NEWER: Session = { ...OPEN, id: 'sess-newer-0003', title: 'Newer chat', updated_at: '2026-01-02T00:00:00Z' };

/** The app's session event stream; a test pushes server events through `send`. */
class FakeEventSource {
    static last: FakeEventSource | null = null;
    onmessage: ((ev: { data: string }) => void) | null = null;
    onopen: (() => void) | null = null;
    onerror: (() => void) | null = null;
    constructor() { FakeEventSource.last = this; }
    close() { /* noop */ }
    addEventListener() { /* noop */ }
}

function deletedElsewhere(sessionId: string) {
    act(() => FakeEventSource.last?.onmessage?.({ data: JSON.stringify({ type: 'session_deleted', session_id: sessionId }) }));
}

let attaches: api.StreamCallbacks[];
let streams: AbortController[];

beforeEach(() => {
    attaches = [];
    streams = [];
    FakeEventSource.last = null;
    // App keeps the open chat in the URL; a leftover hash would open the last test's chat.
    window.history.replaceState(null, '', '/');
    vi.stubGlobal('EventSource', FakeEventSource);
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });

    mocked.getActiveModel.mockResolvedValue({
        provider: 'local', model: 'Gemma-4-E4B-it-GGUF', label: 'Gemma', remote: false, is_default: true,
    });
    mocked.checkSetup.mockResolvedValue({ ready: true, steps: [] });
    mocked.requestWarmUp.mockResolvedValue({ state: 'ready' });
    mocked.getWarmUp.mockResolvedValue({ state: 'ready' });
    mocked.getStartScreen.mockResolvedValue({ cards: [], working_folder: { path: '/w', name: 'w', gaia_folder: false, choosable: true } });
    mocked.getSetupPlan.mockRejectedValue(new Error('no plan'));
    mocked.getSystemStatus.mockResolvedValue({ lemonade_running: true, model_loaded: 'Gemma-4-E4B-it-GGUF' } as never);
    mocked.listAgents.mockResolvedValue({ agents: [], total: 0 });
    mocked.listSessions.mockResolvedValue({ sessions: [OPEN, NEWER, OLDER], total: 3 });
    mocked.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {} });
    mocked.getContextUsage.mockResolvedValue({ available: false, reason: 'No answer yet.' });
    mocked.getTunnelStatus.mockResolvedValue({ active: false } as never);
    mocked.getMessages.mockImplementation(async (sessionId: string) => ({ messages: sessionId === OPEN.id ? [{
        id: 1, session_id: OPEN.id, role: 'assistant', content: 'An old answer.',
        created_at: '2026-01-01T00:00:01Z', rag_sources: null,
    }] : [] }) as never);
    mocked.getPermissions.mockResolvedValue({ session_id: OPEN.id, mode: 'ask', grants: [] });
    mocked.listAllPermissions.mockResolvedValue({ default_mode: 'ask', sessions: [] });
    mocked.getSetupStatus.mockResolvedValue({ state: 'idle' });
    mocked.listDocuments.mockResolvedValue({ documents: [] } as never);
    mocked.getMessageCount.mockResolvedValue({ count: 0 } as never);
    mocked.attachToRun.mockImplementation((_sid, cbs) => {
        attaches.push(cbs as api.StreamCallbacks);
        const controller = new AbortController();
        streams.push(controller);
        return controller;
    });

    useModelStore.setState({ active: null, error: null, restoreNotice: null });
    useChatStore.setState({
        sessions: [OPEN, NEWER, OLDER], currentSessionId: OPEN.id, messages: [], agents: [], pendingPrompt: null,
        pendingDeleteIds: [], runningSessionIds: [],
        draftPermissionMode: 'ask', defaultPermissionMode: 'ask', showMemoryDashboard: false, showSchedules: false,
        settingsSection: null, draftDocumentIds: [], draftPrivate: false,
        isStreaming: false, streamingContent: '', agentSteps: [], cards: [],
    });
});

afterEach(() => {
    vi.clearAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
    localStorage.clear();
});

async function openChat() {
    render(<App />);
    expect(await screen.findByText('An old answer.')).toBeInTheDocument();
    await waitFor(() => expect(FakeEventSource.last).not.toBeNull());
}

describe('the open chat is deleted elsewhere', () => {
    it('leaves it for the most recent remaining chat, with no old messages', async () => {
        await openChat();

        deletedElsewhere(OPEN.id);

        expect(useChatStore.getState().currentSessionId).toBe(NEWER.id);
        expect(useChatStore.getState().sessions.map((s) => s.id)).toEqual([NEWER.id, OLDER.id]);
        await waitFor(() => expect(screen.queryByText('An old answer.')).not.toBeInTheDocument());
        // Memory stays where it was: the switch happens behind it.
        expect(useChatStore.getState().showMemoryDashboard).toBe(false);
    });

    it('shows the new-chat screen when no chat is left', async () => {
        mocked.listSessions.mockResolvedValue({ sessions: [OPEN], total: 1 });
        useChatStore.setState({ sessions: [OPEN] });
        await openChat();

        deletedElsewhere(OPEN.id);

        expect(useChatStore.getState().currentSessionId).toBeNull();
        expect(useChatStore.getState().sessions).toEqual([]);
        expect(await screen.findByRole('main', { name: 'New chat' })).toBeInTheDocument();
        expect(screen.queryByText('An old answer.')).not.toBeInTheDocument();
    });

    it('drops its saved draft and a first message handed to it', async () => {
        writeSavedDraft(chatDraftKey(OPEN.id), 'half a question');
        writeSavedDraft(chatDraftKey(NEWER.id), 'kept');
        await openChat();
        act(() => useChatStore.getState().setPendingPrompt({ sessionId: OPEN.id, text: 'first message' }));

        deletedElsewhere(OPEN.id);

        expect(readSavedDraft(chatDraftKey(OPEN.id))).toBe('');
        expect(readSavedDraft(chatDraftKey(NEWER.id))).toBe('kept');
        expect(useChatStore.getState().pendingPrompt).toBeNull();
    });
});

describe('a chat that is not open is deleted elsewhere', () => {
    it('leaves the open chat as it is', async () => {
        await openChat();

        deletedElsewhere(OLDER.id);

        expect(useChatStore.getState().currentSessionId).toBe(OPEN.id);
        expect(useChatStore.getState().sessions.map((s) => s.id)).toEqual([OPEN.id, NEWER.id]);
        expect(screen.getByText('An old answer.')).toBeInTheDocument();
    });

    it('ignores a chat this window is deleting itself', async () => {
        await openChat();
        act(() => useChatStore.getState().addPendingDelete(OPEN.id));

        deletedElsewhere(OPEN.id);

        // The sidebar's own delete finishes the job once the server confirms it.
        expect(useChatStore.getState().currentSessionId).toBe(OPEN.id);
        expect(useChatStore.getState().sessions.some((s) => s.id === OPEN.id)).toBe(true);
    });
});

describe('the open chat is deleted elsewhere mid-answer', () => {
    beforeEach(() => {
        mocked.getActiveRuns.mockResolvedValue({ session_ids: [OPEN.id], queued: [], awaiting_user: {} });
    });

    it('stops the stream and renders nothing more from it', async () => {
        render(<App />);
        await waitFor(() => expect(attaches).toHaveLength(1));
        act(() => attaches[0].onChunk({ type: 'chunk', content: 'Partial' } as unknown as StreamEvent));
        expect(await screen.findByText('Partial')).toBeInTheDocument();
        await waitFor(() => expect(FakeEventSource.last).not.toBeNull());

        deletedElsewhere(OPEN.id);

        expect(useChatStore.getState().currentSessionId).toBe(NEWER.id);
        expect(streams[0].signal.aborted).toBe(true);
        expect(useChatStore.getState().isStreaming).toBe(false);
        await waitFor(() => expect(screen.queryByText('Partial')).not.toBeInTheDocument());
        act(() => attaches[0].onChunk({ type: 'chunk', content: 'Orphaned text' } as unknown as StreamEvent));
        act(() => attaches[0].onDone({ type: 'done', message_id: 9, content: 'Orphaned text' } as unknown as StreamEvent));
        expect(screen.queryByText('Orphaned text')).not.toBeInTheDocument();
        expect(useChatStore.getState().streamingContent).toBe('');
        expect(screen.queryByRole('button', { name: 'Stop' })).not.toBeInTheDocument();
    });
});

describe('the list poll, when the event stream missed the delete', () => {
    const advance = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };

    beforeEach(() => {
        vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
    });

    it('keeps the open chat and draft when a chat moves between pages mid-poll', async () => {
        const key = chatDraftKey(OPEN.id);
        writeSavedDraft(key, 'Ask about the receipt');
        render(<App />);
        await advance(500);
        expect(screen.getByDisplayValue('Ask about the receipt')).toBeInTheDocument();

        // A duplicate across pages left only two unique rows of three.
        mocked.listSessions.mockResolvedValue({ sessions: [NEWER, OLDER], total: 3 });
        await advance(5_100);
        expect(useWorkStore.getState().sessionsReady).toBe(false);
        expect(useChatStore.getState().currentSessionId).toBe(OPEN.id);
        expect(readSavedDraft(key)).toBe('Ask about the receipt');
        expect(screen.getByDisplayValue('Ask about the receipt')).toBeInTheDocument();

        mocked.listSessions.mockResolvedValue({ sessions: [OPEN, NEWER, OLDER], total: 3 });
        await advance(5_100);
        expect(useWorkStore.getState().sessionsReady).toBe(true);
        expect(useChatStore.getState().currentSessionId).toBe(OPEN.id);
        expect(useChatStore.getState().sessions).toEqual([OPEN, NEWER, OLDER]);
        expect(readSavedDraft(key)).toBe('Ask about the receipt');
    });

    it('applies privacy changes on a partial page and waits for a complete list to confirm deletion', async () => {
        render(<App />);
        await advance(500);
        const partial = [{ ...NEWER, private: true }, OLDER];
        mocked.listSessions.mockResolvedValue({ sessions: partial, total: 3 });
        await advance(5_100);
        expect(useChatStore.getState().sessions.find(s => s.id === NEWER.id)?.private).toBe(true);
        expect(useChatStore.getState().currentSessionId).toBe(OPEN.id);
        expect(useWorkStore.getState().sessionsReady).toBe(false);

        // Same rows, but the server now confirms these are all the chats.
        mocked.listSessions.mockResolvedValue({ sessions: partial, total: 2 });
        await advance(5_100);
        expect(useChatStore.getState().currentSessionId).toBe(NEWER.id);
        expect(useChatStore.getState().sessions).toEqual(partial);
        expect(useWorkStore.getState().sessionsReady).toBe(true);
    });

    it.each(['model pick', 'model setting', 'poll'])('does not save a private queue when an older %s reply arrives', async (source) => {
        render(<App />);
        await advance(500);
        // An unrelated rename means the poll cannot skip the stale snapshot as unchanged.
        const before = { sessions: [OPEN, { ...NEWER, title: 'Renamed elsewhere' }, OLDER], total: 3 };
        let release!: () => void;
        mocked.listSessions.mockImplementationOnce(() => new Promise(resolve => { release = () => resolve(before); }));
        let switchModel: Promise<void> | undefined;
        if (source === 'poll') {
            await advance(5_100);
            act(() => useChatStore.getState().updateSessionInList(OPEN.id, { private: true }));
        } else {
            mocked.selectModel.mockResolvedValue(await mocked.getActiveModel());
            await act(async () => {
                switchModel = source === 'model pick' ? useModelStore.getState().select('Gemma-4-E4B-it-GGUF')
                    : syncModelAfterSettingChange('Gemma-4-E4B-it-GGUF');
            });
            mocked.listSessions.mockResolvedValue({ sessions: [{ ...OPEN, private: true }, NEWER, OLDER], total: 3 });
            await advance(5_100);
        }
        expect(release).toBeTypeOf('function');
        const current = () => useChatStore.getState().sessions.find(s => s.id === OPEN.id);
        expect(current()?.private).toBe(true);
        const writes = vi.spyOn(Storage.prototype, 'setItem');
        try {
            act(() => useChatStore.getState().updateQueue(OPEN.id, () => [{ id: 17, text: 'private estimate', state: 'failed' }]));
            await act(async () => { release(); await switchModel; });
            expect(writes).not.toHaveBeenCalledWith('gaia-chat-message-queues', expect.stringContaining('private estimate'));
            expect(current()?.private).toBe(true);
            expect(useChatStore.getState().messageQueues[OPEN.id]?.[0].text).toBe('private estimate');
        } finally {
            writes.mockRestore();
            act(() => useChatStore.getState().updateQueue(OPEN.id, () => []));
        }
    });

    it('keeps an unchanged privacy check ahead of an older reply and notices a later list replacement', async () => {
        const hidden = { ...OPEN, private: true };
        mocked.listSessions.mockResolvedValue({ sessions: [hidden, NEWER, OLDER], total: 3 });
        render(<App />);
        await advance(500);
        const original = useChatStore.getState().sessions;
        let release!: () => void;
        mocked.listSessions.mockImplementationOnce(() => new Promise(resolve => {
            release = () => resolve({ sessions: [OPEN, NEWER, OLDER], total: 3 });
        }));
        mocked.selectModel.mockResolvedValue(await mocked.getActiveModel());
        let pick!: Promise<void>;
        await act(async () => { pick = useModelStore.getState().select('Gemma-4-E4B-it-GGUF'); });
        await advance(5_100);
        await act(async () => { release(); await pick; });
        expect(useChatStore.getState().sessions).toBe(original);
        // The server hasn't changed since the last poll, but another
        // completed read replaced the list in the meantime.
        act(() => useChatStore.getState().setSessions([OPEN, NEWER, OLDER]));
        await advance(5_100);
        expect(useChatStore.getState().sessions.find(s => s.id === OPEN.id)?.private).toBe(true);
    });

    it('never turns a newly private chat public on an incomplete read', async () => {
        render(<App />);
        await advance(500);
        act(() => useChatStore.getState().updateSessionInList(OPEN.id, { private: true }));
        mocked.listSessions.mockResolvedValue({ sessions: [OPEN, NEWER], total: 3 });
        await advance(5_100);
        expect(useChatStore.getState().sessions.find(s => s.id === OPEN.id)?.private).toBe(true);
        expect(useWorkStore.getState().sessionsReady).toBe(false);
    });

    it.each(['link', 'last chat'])('waits for all pages before resolving a startup %s', async (source) => {
        useChatStore.setState({ sessions: [], currentSessionId: null });
        const target = { ...OPEN, id: '2676152b-4c2d-4b6e-af47-c790ffd3f2b7' };
        if (source === 'link') window.history.replaceState(null, '', '/#2676152');
        else localStorage.setItem('gaia:last-session', target.id);
        mocked.listSessions.mockResolvedValueOnce({ sessions: [NEWER, OLDER], total: 3 });
        mocked.listSessions.mockResolvedValue({ sessions: [target, NEWER, OLDER], total: 3 });
        render(<App />);
        await advance(500);
        expect(useChatStore.getState().currentSessionId).toBeNull();
        expect(screen.getByText(/Could not load chats/)).toBeVisible();
        if (source === 'link') expect(window.location.hash).toBe('#2676152');
        await advance(5_100);
        expect(useChatStore.getState().currentSessionId).toBe(target.id);
        expect(screen.queryByText(/Could not load chats/)).not.toBeInTheDocument();
    });

    it('keeps the open identity even if another refresh has already dropped the row', async () => {
        render(<App />);
        await advance(500);
        const sessions = [NEWER, OLDER];
        act(() => useChatStore.getState().setSessions(sessions));
        mocked.listSessions.mockResolvedValue({ sessions, total: 2, partial: true });
        await advance(5_100);
        expect(useChatStore.getState().currentSessionId).toBe(OPEN.id);
        expect(useWorkStore.getState().sessionsReady).toBe(false);

        mocked.listSessions.mockResolvedValue({ sessions, total: 2 });
        await advance(5_100);
        expect(useChatStore.getState().currentSessionId).toBe(NEWER.id);
        expect(useWorkStore.getState().sessionsReady).toBe(true);
    });

    it('closes the open chat once the server stops listing it', async () => {
        render(<App />);
        await advance(500);
        expect(screen.getByText('An old answer.')).toBeInTheDocument();

        mocked.listSessions.mockResolvedValue({ sessions: [NEWER, OLDER], total: 2 });
        await advance(5_100);

        expect(useChatStore.getState().currentSessionId).toBe(NEWER.id);
        await advance(500);
        expect(screen.queryByText('An old answer.')).not.toBeInTheDocument();
    });

    it('keeps a chat made here that the server has not listed yet', async () => {
        render(<App />);
        await advance(500);
        expect(screen.getByText('An old answer.')).toBeInTheDocument();

        const fresh: Session = { ...OPEN, id: 'sess-fresh-0004', title: 'New chat', message_count: 0 };
        act(() => {
            useChatStore.getState().addSession(fresh);
            useChatStore.getState().setCurrentSession(fresh.id);
        });
        // Each response changes the list. A local row only counts as server-listed
        // once the server includes it, even after several stale snapshots.
        for (const sessions of [[OPEN, OLDER], [OPEN, NEWER], [fresh, OPEN, NEWER]]) {
            mocked.listSessions.mockResolvedValue({ sessions, total: sessions.length });
            await advance(5_100);
            expect(useChatStore.getState().currentSessionId).toBe(fresh.id);
            expect(useChatStore.getState().sessions.filter((s) => s.id === fresh.id)).toHaveLength(1);
        }

        mocked.listSessions.mockResolvedValue({ sessions: [OPEN, NEWER], total: 2 });
        await advance(5_100);
        expect(useChatStore.getState().currentSessionId).toBe(OPEN.id);
        expect(useChatStore.getState().sessions.map((s) => s.id)).toEqual([OPEN.id, NEWER.id]);
    });
});
