// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The context meter shows once the window is past half full, tracks each turn, and names turns before they leave view. */

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatView } from '../ChatView';
import { useChatStore } from '../../stores/chatStore';
import { useLiveSpeedStore } from '../../stores/liveSpeedStore';
import type { ContextUsage, Session, StreamEvent } from '../../types';
import * as api from '../../services/api';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);
// A variable, not a literal: compiles before and after #5242 adds `queued` and `awaiting_user`.
const NO_ACTIVE_RUNS = { session_ids: [], queued: [], awaiting_user: {} };

const SESSION: Session = {
    id: 'session-c',
    title: 'Context chat',
    created_at: '2026-06-10T00:00:00Z',
    updated_at: '2026-06-10T00:00:00Z',
    model: 'qwen',
    system_prompt: null,
    message_count: 0,
    document_ids: [],
    agent_type: 'gaia',
};

function usage(over: Partial<ContextUsage> = {}): ContextUsage {
    return {
        window: 32768, reply_reserve: 4096, system: 3000, tools: 2000, documents: 0, history: 1000, query: 0,
        used: 6000, history_budget: 12000, history_used: 1000, turns_in_view: 2, turns_hidden: 0,
        at_risk: [], at_risk_tokens: 0, ...over,
    };
}

let callbacks: api.StreamCallbacks | null = null;

beforeEach(() => {
    vi.clearAllMocks();
    callbacks = null;
    // The server holds what the chat shows, so a background refresh never wipes the test's messages.
    mockedApi.getMessages.mockImplementation(async () => {
        const { messages } = useChatStore.getState();
        return { messages, total: messages.length };
    });
    mockedApi.getMessageCount.mockImplementation(async () => useChatStore.getState().messages.length);
    mockedApi.getActiveRuns.mockResolvedValue(NO_ACTIVE_RUNS);
    mockedApi.getPermissions.mockResolvedValue({ session_id: 'session', mode: 'ask', grants: [] });
    mockedApi.listDocuments.mockResolvedValue({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 });
    mockedApi.updateSession.mockResolvedValue(undefined as never);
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

const meter = () => screen.getByRole('button', { name: /^Context \d+% full/ });

describe('context meter', () => {
    it('fills when a turn pulls in a long document', async () => {
        mockedApi.getContextUsage
            .mockResolvedValueOnce({ available: true, ...usage() })
            .mockResolvedValueOnce({ available: true, ...usage({ documents: 14000, used: 20000 }) });
        render(<ChatView sessionId={SESSION.id} />);
        await act(async () => {});
        expect(meter().textContent).not.toContain('61%');

        await act(async () => {
            fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'summarise report.pdf' } });
            fireEvent.click(screen.getByLabelText('Send'));
        });
        await act(async () => {
            callbacks!.onDone({ type: 'done', content: 'summary', message_id: 2 } as StreamEvent);
        });
        expect(meter().textContent).toContain('61%');

        fireEvent.click(meter());
        expect(screen.getByText('Documents').closest('div')?.textContent).toContain('14K');
    });

    it('updates live from the turn\'s own measurement', async () => {
        mockedApi.getContextUsage.mockResolvedValue({ available: true, ...usage() });
        render(<ChatView sessionId={SESSION.id} />);
        await act(async () => {});
        await act(async () => {
            fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'q' } });
            fireEvent.click(screen.getByLabelText('Send'));
        });
        act(() => {
            callbacks!.onAgentEvent({ type: 'context_usage', ...usage({ query: 14000, used: 20000 }) } as unknown as StreamEvent);
        });
        expect(meter().textContent).toContain('61%');
    });

    it('keeps the latest measured size when a context request returns late or the prompt shrinks', async () => {
        let resolve!: (value: { available: true } & ContextUsage) => void;
        mockedApi.getContextUsage.mockReturnValueOnce(new Promise((done) => { resolve = done; }));
        render(<ChatView sessionId={SESSION.id} />);
        await act(async () => {});
        await act(async () => {
            fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'q' } });
            fireEvent.click(screen.getByLabelText('Send'));
        });
        const tick = (used: number) => act(() => {
            const live = { start_tokens: 22849 };
            callbacks!.onAgentEvent({ type: 'context_usage', ...usage({ used, window: 1048576, live }) } as unknown as StreamEvent);
        });
        tick(83796);
        await act(async () => resolve({ available: true, ...usage() }));
        expect(meter().textContent).toContain('22.8K → 83.8K');
        tick(77309);
        expect(meter().textContent).toContain('22.8K → 77.3K');
    });

    it('passes the model’s live writing speed to the strip, for this chat only', async () => {
        mockedApi.getContextUsage.mockResolvedValue({ available: true, ...usage() });
        useLiveSpeedStore.setState({ reading: null });
        render(<ChatView sessionId={SESSION.id} />);
        await act(async () => {});
        await act(async () => {
            fireEvent.change(screen.getByLabelText('Message'), { target: { value: 'q' } });
            fireEvent.click(screen.getByLabelText('Send'));
        });
        act(() => {
            callbacks!.onAgentEvent({ type: 'speed', tokens: 120, ms: 3000 } as StreamEvent);
        });
        expect(useLiveSpeedStore.getState().reading).toMatchObject({ sessionId: SESSION.id, tokens: 120, ms: 3000 });
        // A meter reading isn't a step of the turn.
        expect(useChatStore.getState().agentSteps.some((s) => s.label?.includes('speed'))).toBe(false);
    });

    it('warns before older turns are dropped and names them', async () => {
        mockedApi.getContextUsage.mockResolvedValue({
            available: true,
            ...usage({ at_risk: ['what is in the Q3 plan?', 'list the owners'], at_risk_tokens: 9000 }),
        });
        render(<ChatView sessionId={SESSION.id} />);
        await act(async () => {});
        // The resource strip has a status of its own; pick the context warning.
        const warning = screen.getAllByRole('status').find((el) => el.classList.contains('context-warning'))!;
        // One line until the user asks for the turns it means.
        expect(warning.textContent).not.toContain('what is in the Q3 plan?');
        fireEvent.click(within(warning).getByRole('button', { name: 'Details' }));
        expect(warning.textContent).toContain('oldest 2 turns');
        expect(warning.textContent).toContain('what is in the Q3 plan?');
        expect(warning.textContent).toContain('list the owners');

        fireEvent.click(within(warning).getByRole('button', { name: 'Dismiss' }));
        expect(document.querySelector('.context-warning')).toBeNull();
    });

    it('shows no meter, not a dash, when there is nothing to measure', async () => {
        mockedApi.getContextUsage.mockResolvedValue({ available: false, reason: 'Measured once GAIA has answered in this chat.' });
        render(<ChatView sessionId={SESSION.id} />);
        await act(async () => {});
        expect(mockedApi.getContextUsage).toHaveBeenCalled();
        expect(document.querySelector('.context-meter:not(.spend-meter)')).toBeNull();
        expect(screen.queryByTitle('Measured once GAIA has answered in this chat.')).toBeNull();
    });
});
