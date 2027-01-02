// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

// Dragging over the chat offers the file drop only for files, not for dragged text.

import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { ChatView } from '../ChatView';
import { useChatStore } from '../../stores/chatStore';
import type { Session } from '../../types';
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

const OVERLAY = 'Drop files to add them to this chat';

beforeEach(() => {
    vi.clearAllMocks();
    mockedApi.getMessages.mockResolvedValue({ messages: [], total: 0 });
    mockedApi.getActiveRuns.mockResolvedValue({ session_ids: [], queued: [], awaiting_user: {} });
    mockedApi.getContextUsage.mockResolvedValue({ available: false, reason: 'No answer yet.' });
    mockedApi.getPermissions.mockResolvedValue({ session_id: 'session', mode: 'ask', grants: [] });
    mockedApi.listDocuments.mockResolvedValue({ documents: [], total: 0, total_size_bytes: 0, total_chunks: 0 });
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

async function dragOver(types: string[]) {
    const { container } = render(<ChatView sessionId={SESSION.id} />);
    const chat = container.querySelector('main.task-view') as HTMLElement;
    await act(async () => {
        fireEvent.dragOver(chat, { dataTransfer: { types } });
    });
}

it('shows the drop overlay for a dragged file', async () => {
    await dragOver(['Files']);
    expect(screen.getByText(OVERLAY)).toBeInTheDocument();
});

it('shows no overlay for dragged text', async () => {
    await dragOver(['text/plain']);
    expect(screen.queryByText(OVERLAY)).not.toBeInTheDocument();
});

it('clears the overlay when the file is dropped on the message box', async () => {
    const { container } = render(<ChatView sessionId={SESSION.id} />);
    const chat = container.querySelector('main.task-view') as HTMLElement;
    const composer = container.querySelector('.composer') as HTMLElement;
    mockedApi.uploadFile.mockResolvedValue({ url: '/api/files/photo.png' } as Awaited<ReturnType<typeof api.uploadFile>>);
    const file = new File(['x'], 'photo.png', { type: 'image/png' });
    await act(async () => {
        fireEvent.dragOver(chat, { dataTransfer: { types: ['Files'] } });
    });
    expect(screen.getByText(OVERLAY)).toBeInTheDocument();
    await act(async () => {
        fireEvent.drop(composer, { dataTransfer: { types: ['Files'], files: [file] } });
    });
    expect(screen.queryByText(OVERLAY)).not.toBeInTheDocument();
});

it('attaches a photo dropped on the chat instead of indexing it as a document', async () => {
    const { container } = render(<ChatView sessionId={SESSION.id} />);
    const chat = container.querySelector('main.task-view') as HTMLElement;
    mockedApi.uploadFile.mockResolvedValue({ url: '/api/files/sunset.png' } as Awaited<ReturnType<typeof api.uploadFile>>);
    const file = new File(['x'], 'sunset.png', { type: 'image/png' });
    await act(async () => {
        fireEvent.drop(chat, { dataTransfer: { types: ['Files'], files: [file] } });
    });
    expect(mockedApi.uploadFile).toHaveBeenCalledWith(file, expect.any(AbortSignal));
    expect(mockedApi.uploadDocumentBlob).not.toHaveBeenCalled();
});
