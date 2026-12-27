// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import * as api from '../../services/api';
import { useChatStore } from '../../stores/chatStore';
import type { Message } from '../../types';
import { useMessageDeletion } from '../useMessageDeletion';

const row = (id: number): Message => ({
    id, session_id: 's1', role: 'user', content: `message ${id}`,
    created_at: '2026-01-01T00:00:00Z', rag_sources: null,
});

describe('useMessageDeletion', () => {
    beforeEach(() => {
        vi.spyOn(api, 'deleteMessage').mockResolvedValue(undefined as never);
        useChatStore.setState({ messages: [row(1), row(2)], isStreaming: false });
    });

    afterEach(() => {
        vi.restoreAllMocks();
    });

    it('drops the exit animation timer when the chat closes, and still deletes', () => {
        const set = vi.spyOn(window, 'setTimeout');
        const clear = vi.spyOn(window, 'clearTimeout');
        const { result, unmount } = renderHook(() => useMessageDeletion('s1', () => false, vi.fn()));
        act(() => result.current.handleDeleteMessage(1));
        const at = set.mock.calls.findIndex(([, delay]) => delay === 250);
        expect(at).toBeGreaterThanOrEqual(0);

        unmount();

        expect(clear).toHaveBeenCalledWith(set.mock.results[at].value);
        expect(api.deleteMessage).toHaveBeenCalledWith('s1', 1, { keepalive: true });
        expect(useChatStore.getState().messages.map((m) => m.id)).toEqual([2]);
    });
});
