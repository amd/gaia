// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as feedbackApi from '../../services/feedbackApi';
import { useChatStore } from '../../stores/chatStore';
import { useFeedbackStore } from '../../stores/feedbackStore';
import type { FeedbackPromptStatus } from '../../types/api.gen';
import { FeedbackDialog } from '../FeedbackDialog';
import { BUSY_RETRY_MS, FeedbackPrompt, FIRST_CHECK_MS, RECHECK_MS, TYPING_QUIET_MS } from '../FeedbackPrompt';

vi.mock('../../services/feedbackApi', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../services/feedbackApi')>();
    return { ...actual, getFeedbackPrompt: vi.fn(), markFeedbackPrompted: vi.fn() };
});
const mocked = vi.mocked(feedbackApi);

const status = (over: Partial<FeedbackPromptStatus>): FeedbackPromptStatus => ({
    due: false, asked: false, version: '0.28.0', since: '2026-12-01T00:00:00+00:00',
    messages: 0, days: 0, min_messages: 30, min_days: 3, ...over,
});
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers();
    act(() => {
        useChatStore.setState({ runningSessionIds: [], currentSessionId: null, locale: 'en' });
        useFeedbackStore.setState({ open: false, prompted: false });
    });
    mocked.markFeedbackPrompted.mockResolvedValue(status({ asked: true }));
});
afterEach(() => vi.useRealTimers());

describe('FeedbackPrompt', () => {
    it('never asks in the first minutes after the app opens', async () => {
        mocked.getFeedbackPrompt.mockResolvedValue(status({ due: true }));
        render(<FeedbackPrompt />);
        await advance(FIRST_CHECK_MS - 1000);
        expect(mocked.getFeedbackPrompt).not.toHaveBeenCalled();
        expect(useFeedbackStore.getState().open).toBe(false);
    });

    it('records the ask before showing it, and shows the favor wording', async () => {
        mocked.getFeedbackPrompt.mockResolvedValue(status({ due: true }));
        render(<><FeedbackPrompt /><FeedbackDialog /></>);
        await advance(FIRST_CHECK_MS);
        expect(mocked.markFeedbackPrompted).toHaveBeenCalledTimes(1);
        expect(useFeedbackStore.getState()).toMatchObject({ open: true, prompted: true });
        expect(screen.getByRole('heading', { name: 'Could you do us a quick favor?' })).toBeInTheDocument();
        expect(screen.getByText(/helps us decide what to work on next/)).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Maybe later' })).toBeInTheDocument();
    });

    it('does not ask when recording the ask fails, so it can never ask twice', async () => {
        mocked.getFeedbackPrompt.mockResolvedValue(status({ due: true }));
        mocked.markFeedbackPrompted.mockRejectedValue(new Error('disk full'));
        const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
        render(<FeedbackPrompt />);
        await advance(FIRST_CHECK_MS);
        expect(useFeedbackStore.getState().open).toBe(false);
        expect(warn).toHaveBeenCalled();
    });

    it('stays quiet when another window already asked', async () => {
        const { ApiError } = await import('../../services/api');
        mocked.getFeedbackPrompt.mockResolvedValue(status({ due: true }));
        mocked.markFeedbackPrompted.mockRejectedValue(new ApiError('asked', 409, 'Feedback was already asked for this version.', null));
        const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
        render(<FeedbackPrompt />);
        await advance(FIRST_CHECK_MS);
        expect(useFeedbackStore.getState().open).toBe(false);
        expect(warn).not.toHaveBeenCalled();
    });

    it('waits while an answer is running, then asks', async () => {
        mocked.getFeedbackPrompt.mockResolvedValue(status({ due: true }));
        act(() => useChatStore.setState({ runningSessionIds: ['s1'] }));
        render(<FeedbackPrompt />);
        await advance(FIRST_CHECK_MS);
        expect(mocked.getFeedbackPrompt).not.toHaveBeenCalled();
        act(() => useChatStore.setState({ runningSessionIds: [] }));
        await advance(BUSY_RETRY_MS);
        expect(useFeedbackStore.getState().open).toBe(true);
    });

    it('waits while the user is typing', async () => {
        mocked.getFeedbackPrompt.mockResolvedValue(status({ due: true }));
        render(<FeedbackPrompt />);
        await advance(FIRST_CHECK_MS - 1000);
        act(() => { window.dispatchEvent(new KeyboardEvent('keydown', { key: 'a' })); });
        await advance(1000);
        expect(useFeedbackStore.getState().open).toBe(false);
        await advance(Math.max(BUSY_RETRY_MS, TYPING_QUIET_MS));
        expect(useFeedbackStore.getState().open).toBe(true);
    });

    it('checks again later when not enough use yet, and stops once this version was asked', async () => {
        mocked.getFeedbackPrompt.mockResolvedValueOnce(status({ due: false })).mockResolvedValueOnce(status({ asked: true }));
        render(<FeedbackPrompt />);
        await advance(FIRST_CHECK_MS);
        expect(mocked.getFeedbackPrompt).toHaveBeenCalledTimes(1);
        await advance(RECHECK_MS);
        expect(mocked.getFeedbackPrompt).toHaveBeenCalledTimes(2);
        await advance(RECHECK_MS * 3);
        expect(mocked.getFeedbackPrompt).toHaveBeenCalledTimes(2);
        expect(useFeedbackStore.getState().open).toBe(false);
    });

    it('opening Send feedback yourself uses the plain wording', () => {
        act(() => useFeedbackStore.getState().show());
        render(<FeedbackDialog />);
        expect(screen.getByRole('heading', { name: 'Send feedback' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
    });
});
