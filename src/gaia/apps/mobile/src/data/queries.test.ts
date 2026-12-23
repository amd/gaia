// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook } from '@testing-library/react-native';
import { createElement, type ReactNode } from 'react';

import type { GaiaClient, SessionList, SystemStatus } from '@/api/client.types';
import { STATUS_IDLE_POLL_MS, STATUS_POLL_MS } from '@/api/constants';

import { fetchSessions, markBackendStalled, queryKeys, resetBackendHealth, statusPollMs, useStatusHealth } from './queries';

describe('the chat list', () => {
    const chats = { sessions: [{ id: 'a' }], total: 1 } as unknown as SessionList;
    const empty = { sessions: [], total: 0 } as SessionList;

    it('outlasts one empty reply, and clears on the second in a row', async () => {
        const cache = new QueryClient();
        const read = async (reply: SessionList) => {
            const list = await fetchSessions({ listSessions: async () => reply } as unknown as GaiaClient, cache);
            cache.setQueryData(queryKeys.sessions, list);
            return list.sessions.length;
        };
        expect(await read(empty)).toBe(0);
        expect(await read(chats)).toBe(1);
        expect(await read(empty)).toBe(1);
        expect(await read(chats)).toBe(1);
        expect(await read(empty)).toBe(1);
        expect(await read(empty)).toBe(0);
        cache.clear();
    });
});

describe('the status poll', () => {
    it('stays scheduled when the PC is healthy, so an idle app notices it going away', () => {
        const healthy = { lemonade_running: true } as SystemStatus;
        expect(statusPollMs(healthy, false)).toBe(STATUS_IDLE_POLL_MS);
        expect(statusPollMs(healthy, true)).toBe(STATUS_POLL_MS);
    });
});

describe('the status health when the paired PC changes', () => {
    it('starts the next PC with a clean record', async () => {
        const queryClient = new QueryClient();
        const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client: queryClient }, children);
        const { result } = await renderHook(() => useStatusHealth(), { wrapper });
        await act(async () => markBackendStalled(queryClient));
        expect(result.current.stalled).toBe(true);
        await act(async () => resetBackendHealth(queryClient));
        expect(result.current).toEqual({ slow: false, lost: false, slowPending: false, stalled: false });
    });
});
