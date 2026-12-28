// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/**
 * Contract tests for the streaming-cards wiring in ChatView (issue #2108):
 * `tool_result` events with a non-empty `render` field append a card to the
 * store, the live streaming bubble shows cards mid-stream, and cards survive
 * onDone / handleStop / resetStreaming / onError in the ways #1580's
 * session-switch guard already established for agent steps.
 */

import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatView } from '../ChatView';
import { useChatStore } from '../../stores/chatStore';
import type { AgentInfo, Session, StreamEvent } from '../../types';
import * as api from '../../services/api';
import { RenderCard } from '../render/RenderCard';
// The real tool_result an in-process agent streams for an approved edit;
// test_edit_diff_card.py pins it to what /chat/send actually sends.
import inProcessEditDiff from './fixtures/inprocess-edit-diff-tool-result.json';

vi.mock('../../services/api');
vi.mock('../../hooks/useConnectorsSSE', () => ({ useConnectorsSSE: vi.fn() }));

const mockedApi = vi.mocked(api);

const SESSION: Session = {
    id: 'session-1',
    // Deliberately NOT 'New Task' — skips onDone's auto-title branch entirely.
    title: 'Existing chat',
    created_at: '2026-06-10T00:00:00Z',
    updated_at: '2026-06-10T00:00:00Z',
    model: 'qwen',
    system_prompt: null,
    message_count: 0,
    document_ids: [],
    agent_type: 'gaia',
};

const DOC_AGENT: AgentInfo = {
    id: 'doc',
    name: 'Doc Agent',
    description: 'Search and answer questions from indexed documents.',
    source: 'builtin',
    conversation_starters: ['Find contract clauses'],
    models: [],
    tags: ['rag', 'files'],
    icon: 'file-text',
    tools_count: 3,
};

const threadPayload = {
    columns: ['From', 'Subject'],
    rows: [['Alice', 'Server down']],
};

const toolResultWithRender = {
    type: 'tool_result',
    tool: 'get_thread',
    summary: 'Read thread',
    render: 'table',
    data: threadPayload,
} as unknown as StreamEvent;

const toolResultWithoutRender = {
    type: 'tool_result',
    tool: 'search_documents',
    summary: 'ok',
} as unknown as StreamEvent;

let capturedCallbacks: api.StreamCallbacks | null = null;

beforeEach(() => {
    vi.clearAllMocks();
    capturedCallbacks = null;

    mockedApi.getMessages.mockResolvedValue({ messages: [], total: 0 });
    mockedApi.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {} });
    mockedApi.getContextUsage.mockResolvedValue({ available: false, reason: 'No answer yet.' });
    mockedApi.getStartScreen.mockResolvedValue({ agent_problem: null } as never);
    mockedApi.getPermissions.mockResolvedValue({ session_id: 'session', mode: 'ask', grants: [] });
    mockedApi.listDocuments.mockResolvedValue({
        documents: [],
        total: 0,
        total_size_bytes: 0,
        total_chunks: 0,
    });
    mockedApi.cancelStream.mockResolvedValue(undefined as never);
    mockedApi.updateSession.mockResolvedValue(undefined as never);
    mockedApi.sendMessageStream.mockImplementation((_sid, _msg, cbs) => {
        capturedCallbacks = cbs as api.StreamCallbacks;
        return new AbortController();
    });

    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', {
        configurable: true,
        value: vi.fn(),
    });

    useChatStore.setState({
        agents: [DOC_AGENT],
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

afterEach(() => {
    vi.useRealTimers();
});

/** Type/render + click Send, and wait for sendMessageStream to be invoked. */
async function driveSend() {
    render(<ChatView sessionId={SESSION.id} />);

    await act(async () => {
        fireEvent.change(screen.getByLabelText('Message'), {
            target: { value: 'show the outage thread' },
        });
        fireEvent.click(screen.getByLabelText('Send'));
    });

    expect(capturedCallbacks).not.toBeNull();
}

describe('ChatView streaming cards (#2108)', () => {
    it('appends a card on tool_result.render and shows it in the live streaming bubble', async () => {
        await driveSend();

        act(() => {
            capturedCallbacks!.onAgentEvent({ type: 'tool_start', tool: 'get_thread' } as unknown as StreamEvent);
        });
        act(() => {
            capturedCallbacks!.onAgentEvent(toolResultWithRender);
        });

        const cards = useChatStore.getState().cards;
        expect(cards).toHaveLength(1);
        expect(cards[0].render).toBe('table');

        // Live bubble renders the card mid-stream, before any onDone.
        expect(screen.getByText('Server down')).toBeInTheDocument();
    });

    it('does not append a card for a tool_result without a render field', async () => {
        await driveSend();

        act(() => {
            capturedCallbacks!.onAgentEvent(toolResultWithoutRender);
        });

        expect(useChatStore.getState().cards).toEqual([]);
        expect(document.querySelector('.render-card')).toBeNull();
    });

    it('onDone transfers cards onto the finalized message and clears the store', async () => {
        vi.useFakeTimers();
        try {
            await driveSend();

            act(() => {
                capturedCallbacks!.onAgentEvent({ type: 'tool_start', tool: 'get_thread' } as unknown as StreamEvent);
            });
            act(() => {
                capturedCallbacks!.onAgentEvent(toolResultWithRender);
            });

            // The backend's view of getMessages does NOT return a cards field —
            // the refetch-merge must reattach cards from the pre-refetch message.
            mockedApi.getMessages.mockResolvedValue({
                messages: [
                    {
                        id: 10,
                        session_id: SESSION.id,
                        role: 'user',
                        content: 'show the outage thread',
                        created_at: '2026-07-16T00:00:00.000Z',
                        rag_sources: null,
                    },
                    {
                        id: 11,
                        session_id: SESSION.id,
                        role: 'assistant',
                        content: 'Here is the thread.',
                        created_at: '2026-07-16T00:00:01.000Z',
                        rag_sources: null,
                    },
                ],
                total: 2,
            });

            act(() => {
                capturedCallbacks!.onDone({ type: 'done', content: 'Here is the thread.' } as unknown as StreamEvent);
            });

            // Advance past the 300ms refetch, then flush the resolved-promise microtasks.
            act(() => {
                vi.advanceTimersByTime(400);
            });
            await act(async () => {});

            expect(screen.getByText('Server down')).toBeInTheDocument();
            expect(useChatStore.getState().cards).toEqual([]);

            const assistantMsg = useChatStore.getState().messages.find((m) => m.role === 'assistant');
            expect(assistantMsg?.cards).toHaveLength(1);
        } finally {
            vi.useRealTimers();
        }
    });

    it.each([12, undefined])('keeps Connect cards on the right repeated reply after refresh (done id %s)', async (messageId) => {
        vi.useFakeTimers();
        mockedApi.listConnectors.mockResolvedValue({ connectors: [] });
        const content = 'Please connect your account.';
        const reply = (id: number) => ({
            id, session_id: SESSION.id, role: 'assistant' as const, content,
            created_at: '2026-07-16T00:00:01.000Z', rag_sources: null,
        });
        const connect = (provider: string) => ({
            render: 'connect_account', data: { kind: 'connect_account', providers: [provider] },
        });
        const google = connect('google');
        const work = connect('microsoft_work');
        const confirmation = { action: 'Send reply', summary: 'To: pat' };
        await driveSend();
        act(() => {
            useChatStore.setState(({ messages }) => ({ messages: [
                // These saved rows disappeared in another window. Neither should take
                // the temporary reply's place or pass on a card by matching text.
                reply(7),
                { ...reply(8), content: 'Calendar', cards: [google] },
                { ...reply(10), cards: [google] },
                ...messages,
            ] }));
            capturedCallbacks!.onAgentEvent({ type: 'tool_start', tool: 'list_inbox' });
            capturedCallbacks!.onAgentEvent({ type: 'tool_result', tool: 'list_inbox', ...work });
            capturedCallbacks!.onAgentEvent({ type: 'needs_confirmation', ...confirmation });
        });
        const saved = [
            { ...reply(9), content: 'Calendar' },
            { ...reply(10), agent_steps: [{ type: 'tool', ...google }] },
            { ...reply(12), agent_steps: [{ type: 'tool', ...work }] },
            reply(14),
        ];
        mockedApi.getMessages.mockResolvedValue({ messages: saved, total: saved.length });
        act(() => {
            capturedCallbacks!.onDone({ type: 'done', content, message_id: messageId });
        });
        await act(async () => { await vi.advanceTimersByTimeAsync(400); });

        expect(useChatStore.getState().messages.map((m) => m.cards)).toEqual([
            undefined, [google], [work, { render: 'needs_confirmation', data: confirmation }], undefined,
        ]);
    });

    it('a finished turn keeps its live confirmation card beside the saved tool card', async () => {
        vi.useFakeTimers();
        try {
            await driveSend();
            act(() => {
                capturedCallbacks!.onAgentEvent({ type: 'tool_start', tool: 'get_thread' } as unknown as StreamEvent);
            });
            act(() => {
                capturedCallbacks!.onAgentEvent(toolResultWithRender);
            });
            act(() => {
                capturedCallbacks!.onAgentEvent({
                    type: 'needs_confirmation', action: 'Send reply', summary: 'To: pat',
                } as unknown as StreamEvent);
            });

            mockedApi.getMessages.mockResolvedValue({
                messages: [
                    {
                        id: 11,
                        session_id: SESSION.id,
                        role: 'assistant',
                        content: 'Here is your inbox summary.',
                        created_at: '2026-07-16T00:00:01.000Z',
                        rag_sources: null,
                        agent_steps: [
                            { id: 1, type: 'tool', tool: 'get_thread', active: false, render: 'table', data: threadPayload },
                        ],
                    } as never,
                ],
                total: 1,
            });
            act(() => {
                capturedCallbacks!.onDone({ type: 'done', content: 'Here is your inbox summary.' } as unknown as StreamEvent);
            });
            act(() => {
                vi.advanceTimersByTime(400);
            });
            await act(async () => {});

            const assistantMsg = useChatStore.getState().messages.find((m) => m.role === 'assistant');
            expect(assistantMsg?.cards?.map((c) => c.render)).toEqual(['table', 'needs_confirmation']);
        } finally {
            vi.useRealTimers();
        }
    });

    it('a reloaded chat draws the cards its saved tool steps made', async () => {
        mockedApi.getMessages.mockResolvedValue({
            messages: [
                {
                    id: 21,
                    session_id: SESSION.id,
                    role: 'assistant',
                    content: 'Enjoy.',
                    created_at: '2026-07-16T00:00:01.000Z',
                    rag_sources: null,
                    agent_steps: [
                        { id: 1, type: 'tool', tool: 'search_documents', active: false },
                        { id: 2, type: 'tool', tool: 'get_thread', active: false, render: 'table', data: threadPayload },
                    ],
                } as never,
            ],
            total: 1,
        });

        render(<ChatView sessionId={SESSION.id} />);
        await act(async () => {});

        const assistantMsg = useChatStore.getState().messages.find((m) => m.id === 21);
        expect(assistantMsg?.cards).toEqual([{ render: 'table', data: threadPayload }]);
        expect(screen.getByText('Server down')).toBeInTheDocument();
    });

    it('Stop transfers in-flight cards onto the stopped message', async () => {
        vi.useFakeTimers();
        try {
            await driveSend();

            act(() => {
                capturedCallbacks!.onChunk({ type: 'chunk', content: 'partial answer text' } as unknown as StreamEvent);
            });
            act(() => {
                capturedCallbacks!.onAgentEvent({ type: 'tool_start', tool: 'get_thread' } as unknown as StreamEvent);
            });
            act(() => {
                capturedCallbacks!.onAgentEvent(toolResultWithRender);
            });

            act(() => {
                fireEvent.click(screen.getByLabelText('Stop'));
            });
            // The server closes a stopped turn with a done carrying the partial
            // text; the refetch that follows returns no cards field.
            mockedApi.getMessages.mockResolvedValue({
                messages: [
                    { id: 10, session_id: SESSION.id, role: 'user', content: 'show the outage thread', created_at: '2026-07-16T00:00:00.000Z', rag_sources: null },
                    { id: 11, session_id: SESSION.id, role: 'assistant', content: 'partial answer text', created_at: '2026-07-16T00:00:01.000Z', rag_sources: null },
                ],
                total: 2,
            });
            act(() => {
                capturedCallbacks!.onDone({ type: 'done', content: 'partial answer text' } as unknown as StreamEvent);
            });

            // Past the 300ms refetch, under the 3s message-poll interval so a
            // stray poll doesn't clobber the partial message.
            act(() => {
                vi.advanceTimersByTime(400);
            });
            await act(async () => {});

            const assistantMsg = useChatStore.getState().messages.find((m) => m.role === 'assistant');
            expect(assistantMsg?.cards).toHaveLength(1);
            expect(screen.getByText('Server down')).toBeInTheDocument();
            expect(useChatStore.getState().cards).toEqual([]);
        } finally {
            vi.useRealTimers();
        }
    });

    it('resetStreaming (session switch) wipes in-flight cards', async () => {
        await driveSend();

        act(() => {
            capturedCallbacks!.onAgentEvent(toolResultWithRender);
        });
        expect(useChatStore.getState().cards).toHaveLength(1);

        act(() => {
            useChatStore.getState().resetStreaming();
        });

        expect(useChatStore.getState().cards).toEqual([]);
    });

    it('onError clears cards', async () => {
        await driveSend();

        act(() => {
            capturedCallbacks!.onAgentEvent(toolResultWithRender);
        });
        expect(useChatStore.getState().cards).toHaveLength(1);

        act(() => {
            capturedCallbacks!.onError(new Error('boom'));
        });

        expect(useChatStore.getState().cards).toEqual([]);
    });
});

describe('approved edit diff card from an in-process agent (#3710)', () => {
    const diffEvent = inProcessEditDiff as unknown as StreamEvent;

    it('RenderCard draws the event payload as a diff', () => {
        const { container } = render(
            <RenderCard render={inProcessEditDiff.render} data={inProcessEditDiff.data} />
        );

        expect(screen.queryByText('Card failed to render')).toBeNull();
        expect(screen.queryByText(/Invalid diff payload/)).toBeNull();
        const lines = Array.from(container.querySelectorAll('.render-diff__line')).map((l) => l.textContent);
        expect(lines).toContain('-alpha');
        expect(lines).toContain('+beta');
    });

    it('ChatView mounts the diff card from the streamed tool_result', async () => {
        await driveSend();

        act(() => {
            capturedCallbacks!.onAgentEvent({ type: 'tool_start', tool: 'edit_file' } as unknown as StreamEvent);
        });
        act(() => {
            capturedCallbacks!.onAgentEvent(diffEvent);
        });

        const cards = useChatStore.getState().cards;
        expect(cards).toHaveLength(1);
        expect(cards[0]).toEqual({ render: 'diff', data: inProcessEditDiff.data });
        expect(screen.queryByText('Card failed to render')).toBeNull();
        const lines = Array.from(document.querySelectorAll('.render-diff__line')).map((l) => l.textContent);
        expect(lines).toContain('+beta');
    });
});
