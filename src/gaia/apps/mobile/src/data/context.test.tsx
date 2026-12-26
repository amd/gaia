// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react-native';
import type { ReactNode } from 'react';

import type { ContextUsageResult, GaiaClient, StreamEvent } from '@/api/client.types';
import { createFakeClient } from '@/api/fake';

import { useContextUsage } from './context';
import { GaiaClientProvider } from './GaiaClientProvider';

const NO_EVENTS: readonly StreamEvent[] = [];

function setup() {
    const signals: AbortSignal[] = [];
    const fake = createFakeClient({ contextUsage: { available: false, reason: 'No reply yet.' } as ContextUsageResult });
    const client: GaiaClient = {
        ...fake,
        getContextUsage: (sessionId, options) => {
            if (options?.signal) signals.push(options.signal);
            // Still in flight across the next renders, as a read over a fresh TLS handshake is.
            return new Promise((resolve) => setTimeout(resolve, 30)).then(() => fake.getContextUsage(sessionId, options));
        },
    };
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
    const wrapper = ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={queryClient}>
            <GaiaClientProvider client={client}>{children}</GaiaClientProvider>
        </QueryClientProvider>
    );
    return { signals, queryClient, wrapper };
}

describe('the chat screen context reading', () => {
    let queryClient: QueryClient | undefined;
    afterEach(() => queryClient?.clear());

    it('reads once while the chat re-renders, as each typed letter does, and cancels nothing', async () => {
        const env = setup();
        queryClient = env.queryClient;
        const hook = await renderHook(({ running }: { running: boolean }) => useContextUsage('s1', NO_EVENTS, running), {
            wrapper: env.wrapper,
            initialProps: { running: false },
        });
        await waitFor(() => expect(hook.result.current.unavailable).toBe('No reply yet.'));
        for (let i = 0; i < 10; i++) await hook.rerender({ running: false });
        await waitFor(() => expect(env.queryClient.isFetching()).toBe(0));
        expect(env.signals).toHaveLength(1);
        expect(env.signals.filter((s) => s.aborted)).toHaveLength(0);
    });

    it('reads again once when a turn ends', async () => {
        const env = setup();
        queryClient = env.queryClient;
        const hook = await renderHook(({ running }: { running: boolean }) => useContextUsage('s1', NO_EVENTS, running), {
            wrapper: env.wrapper,
            initialProps: { running: false },
        });
        await waitFor(() => expect(hook.result.current.unavailable).toBe('No reply yet.'));
        await hook.rerender({ running: true });
        await hook.rerender({ running: true });
        expect(env.signals).toHaveLength(1);
        await hook.rerender({ running: false });
        for (let i = 0; i < 5; i++) await hook.rerender({ running: false });
        await waitFor(() => expect(env.queryClient.isFetching()).toBe(0));
        expect(env.signals).toHaveLength(2);
        expect(env.signals.filter((s) => s.aborted)).toHaveLength(0);
    });
});
