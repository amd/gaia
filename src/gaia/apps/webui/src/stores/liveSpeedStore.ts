// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

/** The model's writing speed while it writes, from the stream's `speed` events. */

import { create } from 'zustand';

/** A reading older than this is no longer live: the model stopped writing, e.g. to call a tool. */
export const LIVE_FRESH_MS = 2500;
/** Below this much writing, a rate is too early to mean anything. */
export const LIVE_MIN_MS = 1000;

export interface LiveSpeed {
    sessionId: string;
    /** Tokens written after the first. */
    tokens: number;
    /** Milliseconds since the first token. */
    ms: number;
    /** When the reading arrived, by `Date.now()`. */
    at: number;
}

interface LiveSpeedState {
    reading: LiveSpeed | null;
    take: (sessionId: string, tokens: number, ms: number) => void;
}

export const useLiveSpeedStore = create<LiveSpeedState>((set) => ({
    reading: null,
    // A step's first half second is too early to mean anything; the last reading stays until then.
    take: (sessionId, tokens, ms) => {
        if (ms >= LIVE_MIN_MS && tokens > 0) set({ reading: { sessionId, tokens, ms, at: Date.now() } });
    },
}));

/**
 * Tokens per second for *sessionId* while it is answering, or null when there is no live reading.
 * *since* is when this answer started, so a reading from the one before it never shows.
 */
export function liveRate(reading: LiveSpeed | null, sessionId: string | undefined, busy: boolean, since: number, now = Date.now()): number | null {
    if (!busy || !reading || reading.sessionId !== sessionId || reading.at < since) return null;
    if (now - reading.at > LIVE_FRESH_MS) return null;
    return (reading.tokens * 1000) / reading.ms;
}
