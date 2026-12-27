// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { QueryClient } from '@tanstack/react-query';

import type { GaiaClient, SessionList, SystemStatus } from '@/api/client.types';
import { STATUS_IDLE_POLL_MS, STATUS_POLL_MS } from '@/api/constants';

import { fetchSessions, queryKeys, statusPollMs } from './queries';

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
