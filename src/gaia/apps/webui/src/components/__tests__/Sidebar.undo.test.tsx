// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Sidebar } from '../Sidebar';
import { UndoBar } from '../UndoBar';
import { useChatStore } from '../../stores/chatStore';
import { resetUndo } from '../../stores/undoStore';
import { useModelStore } from '../../stores/modelStore';
import * as api from '../../services/api';
import type { Session } from '../../types';

vi.mock('../../services/api');

const mockedApi = vi.mocked(api);

function chat(id: string, title: string, updated: Date): Session {
    return {
        id, title, created_at: updated.toISOString(), updated_at: updated.toISOString(),
        model: '', system_prompt: null, message_count: 2, document_ids: [], inference_remote: false,
    };
}

const SESSIONS = [
    chat('a', 'Fix the build', new Date(2026, 8, 29, 9)),
    chat('b', 'Plan the trip', new Date(2026, 8, 29, 8)),
];

function setVisibility(state: 'hidden' | 'visible') {
    Object.defineProperty(document, 'visibilityState', { value: state, configurable: true });
}

async function advance(ms: number) {
    await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
}

function deleteChat(title: string) {
    fireEvent.click(screen.getByRole('button', { name: `Delete ${title}` }));
    fireEvent.click(screen.getByRole('button', { name: `Confirm delete ${title}` }));
}

function show() {
    render(<><Sidebar onNewChat={vi.fn()} /><UndoBar /></>);
}

beforeEach(() => {
    resetUndo();
    vi.clearAllMocks();
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 8, 29, 12));
    mockedApi.deleteSession.mockResolvedValue(undefined);
    mockedApi.searchSessions.mockResolvedValue({ query: '', results: [] });
    useModelStore.setState({
        active: { provider: 'local', model: 'Gemma-4-E4B-it-GGUF', label: 'Gemma', remote: false, is_default: true },
    });
    useChatStore.setState({
        sessions: SESSIONS, currentSessionId: null, runningSessionIds: [], pendingDeleteIds: [],
        sidebarOpen: true, sidebarCollapsed: false, settingsSection: null,
        showMemoryDashboard: false, showSchedules: false, messageQueues: {}, locale: 'en',
    });
});

afterEach(() => {
    resetUndo();
    setVisibility('visible');
    vi.useRealTimers();
});

describe('deleting a chat is held for Undo', () => {
    it('calls the delete API only after 5 s, and the row is gone then', async () => {
        show();
        deleteChat('Plan the trip');
        expect(screen.getByText('Chat deleted')).toBeInTheDocument();
        await advance(4900);
        expect(mockedApi.deleteSession).not.toHaveBeenCalled();
        await advance(200);
        expect(mockedApi.deleteSession).toHaveBeenCalledExactlyOnceWith('b');
        await advance(500);
        expect(screen.queryByText('Plan the trip')).not.toBeInTheDocument();
        expect(useChatStore.getState().sessions.map((s) => s.id)).toEqual(['a']);
    });

    it('Undo within 5 s makes no API call and puts the row back', async () => {
        show();
        deleteChat('Plan the trip');
        await advance(1000);
        fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
        await advance(10_000);
        expect(mockedApi.deleteSession).not.toHaveBeenCalled();
        expect(screen.getByText('Plan the trip')).toBeInTheDocument();
        expect(useChatStore.getState().sessions.map((s) => s.id)).toEqual(['a', 'b']);
    });

    it('sends the first delete at once when another chat is deleted during the hold', async () => {
        show();
        deleteChat('Plan the trip');
        deleteChat('Fix the build');
        expect(mockedApi.deleteSession).toHaveBeenCalledExactlyOnceWith('b');
        await advance(5100);
        expect(mockedApi.deleteSession).toHaveBeenCalledTimes(2);
        expect(mockedApi.deleteSession).toHaveBeenLastCalledWith('a');
    });

    it('sends a pending delete at once when the page is hidden', async () => {
        show();
        deleteChat('Plan the trip');
        setVisibility('hidden');
        act(() => { document.dispatchEvent(new Event('visibilitychange')); });
        expect(mockedApi.deleteSession).toHaveBeenCalledExactlyOnceWith('b', { keepalive: true });
        await advance(6000);
        expect(mockedApi.deleteSession).toHaveBeenCalledTimes(1);
    });

    it('sends a pending delete at once on pagehide', () => {
        show();
        deleteChat('Plan the trip');
        act(() => { window.dispatchEvent(new Event('pagehide')); });
        expect(mockedApi.deleteSession).toHaveBeenCalledExactlyOnceWith('b', { keepalive: true });
    });

    it('says so and offers Try again when the delete fails, with the row back', async () => {
        vi.spyOn(console, 'error').mockImplementation(() => {});
        mockedApi.deleteSession.mockRejectedValueOnce(new Error('Database is locked'));
        show();
        deleteChat('Plan the trip');
        await advance(5100);
        expect(screen.getByRole('alert')).toHaveTextContent("Couldn't delete this chat: Database is locked");
        expect(screen.getByText('Plan the trip')).toBeInTheDocument();
        expect(useChatStore.getState().sessions.map((s) => s.id)).toContain('b');

        fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
        await advance(100);
        expect(mockedApi.deleteSession).toHaveBeenCalledTimes(2);
        expect(useChatStore.getState().sessions.map((s) => s.id)).toEqual(['a']);
    });

    it('also reports a failure of the delete sent at once on hide', async () => {
        vi.spyOn(console, 'error').mockImplementation(() => {});
        mockedApi.deleteSession.mockRejectedValueOnce(new Error('offline'));
        show();
        deleteChat('Plan the trip');
        act(() => { window.dispatchEvent(new Event('pagehide')); });
        await advance(10);
        expect(screen.getByRole('alert')).toHaveTextContent('offline');
    });

    it('reopens the chat that was open when Undo is pressed', async () => {
        useChatStore.setState({ currentSessionId: 'b' });
        show();
        deleteChat('Plan the trip');
        expect(useChatStore.getState().currentSessionId).toBeNull();
        fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
        expect(useChatStore.getState().currentSessionId).toBe('b');
    });
});

describe('the Undo bar', () => {
    it('is a polite status with a real Undo button', () => {
        show();
        deleteChat('Plan the trip');
        const bar = screen.getByText('Chat deleted').closest('[role="status"]')!;
        expect(bar).toHaveAttribute('aria-live', 'polite');
        expect(screen.getByRole('button', { name: 'Undo' }).tagName).toBe('BUTTON');
    });

    it('pauses its clock while it has focus and resumes on blur', async () => {
        show();
        deleteChat('Plan the trip');
        const undo = screen.getByRole('button', { name: 'Undo' });
        await advance(2000);
        act(() => undo.focus());
        await advance(20_000);
        expect(mockedApi.deleteSession).not.toHaveBeenCalled();
        act(() => undo.blur());
        await advance(2900);
        expect(mockedApi.deleteSession).not.toHaveBeenCalled();
        await advance(200);
        expect(mockedApi.deleteSession).toHaveBeenCalledExactlyOnceWith('b');
    });

    it('pauses while the pointer is over it', async () => {
        show();
        deleteChat('Plan the trip');
        const bar = screen.getByRole('button', { name: 'Undo' }).parentElement!;
        fireEvent.mouseEnter(bar);
        await advance(20_000);
        expect(mockedApi.deleteSession).not.toHaveBeenCalled();
        fireEvent.mouseLeave(bar);
        await advance(5100);
        expect(mockedApi.deleteSession).toHaveBeenCalledTimes(1);
    });
});
