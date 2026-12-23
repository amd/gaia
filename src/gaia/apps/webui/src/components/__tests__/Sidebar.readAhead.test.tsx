// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { Sidebar } from '../Sidebar';
import { useChatStore } from '../../stores/chatStore';
import * as api from '../../services/api';
import { openMessages } from '../../services/messagePrefetch';
import type { Session } from '../../types';

vi.mock('../../services/api');
const getMessages = vi.mocked(api.getMessages);

const chat = (id: string) => ({
    id, title: id, pinned: false, created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
    model: '', system_prompt: null, message_count: 2, document_ids: [],
}) as Session;

beforeEach(() => {
    getMessages.mockReset();
    getMessages.mockResolvedValue({ messages: [], total: 2 });
    useChatStore.setState({ sessions: [chat('Open'), chat('Other')], currentSessionId: 'Open', sidebarOpen: true, sidebarCollapsed: false });
});

it('starts reading a chat when its row is pressed, and opening it asks for nothing more', async () => {
    render(<Sidebar onNewChat={vi.fn()} />);
    fireEvent.pointerDown(screen.getByTitle('Other'), { pointerType: 'mouse', button: 0 });
    expect(getMessages.mock.calls).toEqual([['Other']]);
    await openMessages('Other');
    expect(getMessages.mock.calls).toEqual([['Other']]);
});

it('reads nothing for the chat already open', () => {
    render(<Sidebar onNewChat={vi.fn()} />);
    fireEvent.pointerDown(screen.getByTitle('Open'), { pointerType: 'mouse', button: 0 });
    expect(getMessages).not.toHaveBeenCalled();
});
