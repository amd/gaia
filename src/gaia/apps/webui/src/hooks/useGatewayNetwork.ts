// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useEffect, useState } from 'react';
import * as api from '../services/api';
import type { ProviderInfo } from '../types';
import { runWhileVisible } from '../utils/visibleInterval';

/** Whether the AMD gateway's host answers; null until the backend has said. Also every provider read. */
export function useGatewayNetwork() {
    const [read, setRead] = useState<{ providers: ProviderInfo[]; status: 'checking' | 'ready' | 'failed' }>({
        providers: [], status: 'checking',
    });
    const recheck = useCallback(() => {
        setRead((last) => ({ ...last, status: 'checking' }));
    }, []);
    useEffect(() => {
        if (read.status !== 'checking') return;
        let current = true;
        Promise.resolve(api.listProviders())
            .then((r) => {
                if (current) setRead({ providers: r?.providers ?? [], status: 'ready' });
            })
            .catch((err) => {
                if (!current) return;
                console.warn('[useGatewayNetwork] could not check the AMD gateway', err);
                // A failed refresh says nothing about whether the gateway is reachable.
                setRead((last) => ({ ...last, status: 'failed' }));
            });
        return () => { current = false; };
    }, [read]);
    const gateway = read.providers.find((p) => p.id === 'amd');
    const waiting = gateway?.key_state === 'waiting_for_os_permission' && !gateway.blocked;
    // Refresh only while the OS prompt is open. After an error, wait for an explicit retry.
    useEffect(() => {
        if (!waiting || read.status !== 'ready') return;
        return runWhileVisible(() => {
            const timer = window.setTimeout(recheck, api.CONNECT_RETRY_MS);
            return () => window.clearTimeout(timer);
        });
    }, [waiting, read, recheck]);
    return { network: gateway?.network ?? null, providers: read.providers, recheck, keyReadFailed: waiting && read.status === 'failed' };
}
