// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { memo } from 'react';

/**
 * How a chat, a stage or a step stands. Each has its own shape as well as its
 * colour, so the ring reads the same in grey.
 */
export type RingStatus = 'working' | 'current' | 'queued' | 'needs' | 'ready' | 'failed' | 'stopped' | 'idle';

const DOTS = { strokeDasharray: '0.01 4.189', strokeWidth: 1.9 };

function shape(status: RingStatus) {
    switch (status) {
        case 'working':
        case 'queued':
            return <circle className="ring-track" cx="10" cy="10" r="8" {...DOTS} />;
        case 'current':
            return <><circle cx="10" cy="10" r="8" /><circle cx="10" cy="10" r="2.4" fill="currentColor" stroke="none" /></>;
        case 'needs':
            return (
                <>
                    <circle className="ring-track" cx="10" cy="10" r="8" />
                    <path d="M10 2a8 8 0 1 1-8 8" />
                    <circle cx="10" cy="10" r="1.6" fill="currentColor" stroke="none" />
                </>
            );
        case 'ready':
            return <><circle cx="10" cy="10" r="8" /><path d="m6.9 10.3 2.2 2.2 4-4.6" /></>;
        case 'failed':
            return <><circle cx="10" cy="10" r="8" /><path d="M10 6.2v4.3M10 13.7v.01" /></>;
        case 'stopped':
            return <><circle cx="10" cy="10" r="8" /><rect x="7.6" y="7.6" width="4.8" height="4.8" rx="0.8" fill="currentColor" stroke="none" /></>;
        default:
            return <circle className="ring-track" cx="10" cy="10" r="8" />;
    }
}

/** A status as a ring. Decoration: the word beside it, or the row's label, says it. */
export const StatusRing = memo(function StatusRing({ status, size = 16 }: { status: RingStatus; size?: number }) {
    return (
        <span className={`status-ring is-${status}`} aria-hidden="true">
            <svg width={size} height={size} viewBox="0 0 20 20">{shape(status)}</svg>
            {status === 'working' && (
                <span className="ring-arc">
                    <svg width={size} height={size} viewBox="0 0 20 20"><path d="M10 2a8 8 0 0 1 8 8" /></svg>
                </span>
            )}
        </span>
    );
});

/** A status in its colour, e.g. "Working", with a slow sweep of light while work goes on. */
export const StatusWord = memo(function StatusWord({ status, word }: { status: RingStatus; word: string }) {
    return (
        <span className={`status-word is-${status}`}>
            {word}
            {status === 'working' && <span className="status-sweep" data-word={word} aria-hidden="true" />}
        </span>
    );
});
