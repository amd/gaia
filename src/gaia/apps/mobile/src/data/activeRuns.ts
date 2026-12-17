// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useQuery } from '@tanstack/react-query';

import { APP_POLL_MS, RUNNING_CHATS_POLL_MS } from '@/api/constants';
import type { ListedRuns } from '@/state/chatRuns';

import { useGaiaClient } from './GaiaClientProvider';
import { requireClient } from './queries';

export const activeRunsKey = ['chat', 'active'] as const;

/** Which chats on the PC have a turn running, queued or waiting on the person; re-read while the app is open (paused in the background by the focus manager). */
export function useActiveRuns() {
    const client = useGaiaClient();
    return useQuery<ListedRuns>({
        queryKey: activeRunsKey,
        enabled: client !== null,
        queryFn: async ({ signal }) => {
            const askedAt = Date.now();
            return { ...(await requireClient(client).getActiveRuns({ signal })), askedAt };
        },
        refetchInterval: (query) => (query.state.data?.session_ids.length ? RUNNING_CHATS_POLL_MS : APP_POLL_MS),
    });
}
