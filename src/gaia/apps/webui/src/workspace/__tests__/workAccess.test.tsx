// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, renderHook } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { useChatStore } from '../../stores/chatStore';
import { useWorkStore, type WorkRequest } from '../../stores/workStore';
import type { Session } from '../../types';
import type { WorkDesk, WorkWatch } from '../../types/api.gen';
import { useWorkAccess } from '../useWork';

vi.mock('../../services/api', () => ({ apiFetch: vi.fn(), listDocuments: vi.fn() }));

const save = vi.fn(async (_change: (d: WorkDesk) => WorkDesk, _background?: string) => true);
const load = vi.fn(async () => {});
beforeEach(() => {
    load.mockClear();
    save.mockClear();
    useChatStore.setState({ ...useChatStore.getInitialState(), backendConnected: true });
});

it.each<[string, WorkRequest | null, number]>([
    ['reads the newer copy when nothing is open', null, 1],
    ['leaves an open page alone', { tab: 'projects' }, 0],
])('after a conflict with another window, coming back %s', async (_name, request, reads) => {
    useWorkStore.setState({ ...useWorkStore.getInitialState(), problem: 'conflict', request, load });
    renderHook(() => useWorkAccess(true, { current: async () => true }));
    load.mockClear();
    await act(async () => { window.dispatchEvent(new Event('focus')); });
    expect(load).toHaveBeenCalledTimes(reads);
});

it.each([[true, []], [false, ['chat-1']]])('deleting a followed chat (private: %s) leaves the follows %j', (isPrivate, left) => {
    const watch: WorkWatch = { kind: 'chat', id: 'chat-1', note: 'Call lawyer', seen: '1', due: 1000, paused: false, shelved: false };
    const desk: WorkDesk = { revision: 1, mode: 'personal', projects: [], watches: [watch], choices: [], dismissed: [] };
    useChatStore.setState({ sessions: [{ id: 'chat-1', private: isPrivate } as unknown as Session] });
    useWorkStore.setState({ ...useWorkStore.getInitialState(), desk, load, save });
    renderHook(() => useWorkAccess(true, { current: async () => true }));
    act(() => useChatStore.getState().removeSession('chat-1'));
    const after = save.mock.calls.reduce((d, [change]) => change(d), desk);
    expect(after.watches.map(w => w.id)).toEqual(left);
});
