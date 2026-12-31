// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useCallback, useRef, useState } from 'react';

import { describeError, useT } from '@/i18n/useT';

/** Runs one request at a time and holds what to show about it; resolves false when it failed or one was already running. */
export function useWork() {
    const t = useT();
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const running = useRef(false);
    const run = useCallback(
        async (work: () => Promise<unknown>): Promise<boolean> => {
            if (running.current) return false;
            running.current = true;
            setBusy(true);
            setError(null);
            try {
                await work();
                return true;
            } catch (err) {
                setError(describeError(err, t));
                return false;
            } finally {
                running.current = false;
                setBusy(false);
            }
        },
        [t],
    );
    return { busy, error, setError, run };
}
