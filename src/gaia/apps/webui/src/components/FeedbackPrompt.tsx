// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { useEffect } from 'react';
import { isModalOpen } from '../hooks/useEscapeToClose';
import { ApiError } from '../services/api';
import { getFeedbackPrompt, markFeedbackPrompted } from '../services/feedbackApi';
import { useChatStore } from '../stores/chatStore';
import { useFeedbackStore } from '../stores/feedbackStore';

/** Never in the first minutes after the app opens. */
export const FIRST_CHECK_MS = 3 * 60_000;
/** Use grows during a session, so a "not yet" is asked again now and then. */
export const RECHECK_MS = 30 * 60_000;
/** Busy right now: look again shortly. */
export const BUSY_RETRY_MS = 60_000;
/** Someone who typed this recently is in the middle of something. */
export const TYPING_QUIET_MS = 30_000;

/**
 * GAIA's own ask for feedback: once per version, after real use of it (the
 * backend decides), and only at a quiet moment. It is recorded before it is
 * shown, so a failure can only skip it, never show it twice.
 */
export function FeedbackPrompt() {
    useEffect(() => {
        let stopped = false;
        let timer: ReturnType<typeof setTimeout> | undefined;
        let lastKey = 0;
        const onKey = () => { lastKey = Date.now(); };
        window.addEventListener('keydown', onKey, true);

        const schedule = (ms: number) => { timer = setTimeout(() => void check(), ms); };
        const quiet = () =>
            document.visibilityState === 'visible'
            && useChatStore.getState().runningSessionIds.length === 0
            && !useFeedbackStore.getState().open
            && !isModalOpen()
            && Date.now() - lastKey > TYPING_QUIET_MS;

        const check = async () => {
            if (stopped) return;
            if (!quiet()) return schedule(BUSY_RETRY_MS);
            try {
                const status = await getFeedbackPrompt();
                if (stopped || status.asked) return;
                if (!status.due) return schedule(RECHECK_MS);
                if (!quiet()) return schedule(BUSY_RETRY_MS);
                await markFeedbackPrompted();
                if (!stopped) useFeedbackStore.getState().ask();
            } catch (err) {
                // Another window asked first; this one stays quiet.
                if (err instanceof ApiError && err.httpStatus === 409) return;
                console.warn('[FeedbackPrompt] could not check whether to ask for feedback; not asking this session', err);
            }
        };

        schedule(FIRST_CHECK_MS);
        return () => {
            stopped = true;
            clearTimeout(timer);
            window.removeEventListener('keydown', onKey, true);
        };
    }, []);
    return null;
}
