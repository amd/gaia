// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useChatStore } from '../../stores/chatStore';
import { resetUndo, undoNow, useUndoStore } from '../../stores/undoStore';
import * as messageQueue from '../messageQueue';
import { removeQueuedWithUndo } from '../queueUndo';

const texts = () => (useChatStore.getState().messageQueues.s1 ?? []).map((m) => m.text);

beforeEach(() => {
    vi.useFakeTimers();
    resetUndo();
    useChatStore.setState({
        sessions: [{ id: 's1' } as never],
        messageQueues: {},
    });
    for (const text of ['one', 'two', 'three']) {
        useChatStore.getState().updateQueue('s1', (q) => messageQueue.enqueue(q, text, 'queued'));
    }
});

afterEach(() => {
    resetUndo();
    vi.useRealTimers();
});

describe('removing a queued message', () => {
    it('takes it out of the line now, so nothing sends it during the hold', () => {
        const id = useChatStore.getState().messageQueues.s1[1].id;
        removeQueuedWithUndo('s1', id);
        expect(texts()).toEqual(['one', 'three']);
        expect(useUndoStore.getState().entry?.message.key).toBe('undo.queuedRemoved');
        act(() => { vi.advanceTimersByTime(4000); });
        expect(texts()).toEqual(['one', 'three']);
    });

    it('Undo restores exactly that message at its place', () => {
        const before = useChatStore.getState().messageQueues.s1;
        removeQueuedWithUndo('s1', before[1].id);
        act(() => undoNow());
        expect(useChatStore.getState().messageQueues.s1).toEqual(before);
    });

    it('restores the first and last messages in place too', () => {
        const before = useChatStore.getState().messageQueues.s1;
        removeQueuedWithUndo('s1', before[0].id);
        act(() => undoNow());
        removeQueuedWithUndo('s1', before[2].id);
        act(() => undoNow());
        expect(texts()).toEqual(['one', 'two', 'three']);
    });

    it('stays removed once the hold has ended', () => {
        removeQueuedWithUndo('s1', useChatStore.getState().messageQueues.s1[0].id);
        act(() => { vi.advanceTimersByTime(5100); });
        expect(useUndoStore.getState().entry).toBeNull();
        undoNow();
        expect(texts()).toEqual(['two', 'three']);
    });

    it('does not bring a message back into a chat that was deleted', () => {
        removeQueuedWithUndo('s1', useChatStore.getState().messageQueues.s1[0].id);
        useChatStore.getState().removeSession('s1');
        act(() => undoNow());
        expect(useChatStore.getState().messageQueues.s1).toBeUndefined();
    });
});
