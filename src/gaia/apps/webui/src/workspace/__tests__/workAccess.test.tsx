// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, renderHook } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { useChatStore } from '../../stores/chatStore';
import { useWorkStore, type WorkRequest } from '../../stores/workStore';
import { useWorkAccess } from '../useWork';

vi.mock('../../services/api', () => ({ apiFetch: vi.fn(), listDocuments: vi.fn() }));

const load = vi.fn(async () => {});
beforeEach(() => {
    load.mockClear();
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
