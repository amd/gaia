// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { StrictMode } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from '../../services/api';
import { ApiError } from '../../services/api';
import * as feedbackApi from '../../services/feedbackApi';
import { useChatStore } from '../../stores/chatStore';
import { EMPTY_DRAFT, useFeedbackStore } from '../../stores/feedbackStore';
import { markExplained, onUnexpected, reportUnexpected, watchWindowErrors } from '../../utils/unexpectedErrors';
import { FeedbackPrompt } from '../FeedbackPrompt';

vi.mock('../../services/feedbackApi', async (importOriginal) => ({
    ...await importOriginal<typeof import('../../services/feedbackApi')>(),
    feedbackOffer: vi.fn(),
}));
vi.mock('../../services/api', async (importOriginal) => ({
    ...await importOriginal<typeof import('../../services/api')>(),
    updateSettings: vi.fn(),
}));
const offer = vi.mocked(feedbackApi.feedbackOffer);
const save = vi.mocked(api.updateSettings);

const TEXT = 'Something went wrong in GAIA. Want to tell the team?';
const fail = (text: string) => act(async () => { reportUnexpected(text); });
const press = (name: string) => act(async () => { fireEvent.click(screen.getByRole('button', { name })); });

beforeEach(() => {
    vi.resetAllMocks();
    offer.mockResolvedValue({ enabled: true, blocked: null });
    useChatStore.setState({ currentSessionId: 's-1', draftInternet: true, locale: 'en' });
    useFeedbackStore.setState({ open: false, offer: null, error: null, draft: EMPTY_DRAFT, files: [], shot: null });
});

describe('FeedbackPrompt', () => {
    it('offers to report an error without taking the focus, and sends nothing', async () => {
        render(<><textarea aria-label="Message" /><FeedbackPrompt /></>);
        screen.getByRole('textbox').focus();
        await fail('crash one');
        expect(screen.getByRole('status')).toHaveTextContent(TEXT);
        expect(screen.getByRole('textbox')).toHaveFocus();
        await press('Send feedback');
        expect(useFeedbackStore.getState()).toMatchObject({ open: true, error: 'crash one', offer: null });
        expect(useFeedbackStore.getState().draft).toMatchObject({ kind: 'bug', error: true, logs: false });
        expect(screen.queryByText(TEXT)).toBeNull();
    });

    it('keeps an early crash while StrictMode remounts the listener', async () => {
        let finish!: () => void;
        offer.mockImplementationOnce(() => new Promise((resolve) => {
            finish = () => resolve({ enabled: true, blocked: null });
        }));
        reportUnexpected('Startup crash');
        render(<StrictMode><FeedbackPrompt /></StrictMode>);
        await act(async () => { finish(); });
        expect(offer).toHaveBeenCalledTimes(1);
        expect(screen.getByText(TEXT)).toBeInTheDocument();
    });

    it('keeps a late check from undoing a successful opt-out', async () => {
        let finish!: () => void;
        offer.mockImplementationOnce(() => new Promise((resolve) => {
            finish = () => resolve({ enabled: true, blocked: null });
        }));
        render(<FeedbackPrompt />);
        await fail('Slow permission check');
        await fail('Fast permission check');
        await press('Don’t show this on errors');
        expect(screen.queryByText(TEXT)).toBeNull();
        await act(async () => { finish(); });
        expect(screen.queryByText(TEXT)).toBeNull();
    });

    it('ignores background chat errors and dismisses an offer on a chat change', async () => {
        render(<FeedbackPrompt />);
        await act(async () => { reportUnexpected('Other chat', 's-2'); });
        expect(offer).not.toHaveBeenCalled();
        await act(async () => { reportUnexpected('Active chat', 's-1'); });
        expect(screen.getByText(TEXT)).toBeInTheDocument();
        act(() => useChatStore.setState({ currentSessionId: 's-2' }));
        expect(screen.queryByText(TEXT)).toBeNull();
    });

    it('drops a late reply even after switching back, without using up the offer', async () => {
        let finish!: () => void;
        offer.mockImplementationOnce(() => new Promise((resolve) => {
            finish = () => resolve({ enabled: true, blocked: null });
        }));
        render(<FeedbackPrompt />);
        await fail('Delayed reply');
        act(() => {
            useChatStore.setState({ currentSessionId: 's-2' });
            useChatStore.setState({ currentSessionId: 's-1' });
        });
        await act(async () => { finish(); });
        expect(screen.queryByText(TEXT)).toBeNull();
        await fail('Delayed reply');
        expect(screen.getByText(TEXT)).toBeInTheDocument();
    });

    it('shows once for the same error, whatever ids it names', async () => {
        render(<FeedbackPrompt />);
        await fail('turn 17 failed');
        await press('Dismiss');
        await fail('turn 18 failed');
        expect(screen.queryByText(TEXT)).toBeNull();
        await fail('another part failed');
        expect(screen.getByText(TEXT)).toBeInTheDocument();
    });

    it.each([
        ['the setting is off', { enabled: false, blocked: null }],
        ['Local only is on', { enabled: true, blocked: 'local_only' as const }],
        ['Internet is off for the chat', { enabled: true, blocked: 'internet_off' as const }],
    ])('stays away when %s', async (what, answer) => {
        offer.mockResolvedValue(answer);
        render(<FeedbackPrompt />);
        await fail(`error while ${what}`);
        expect(offer).toHaveBeenCalledWith('s-1');
        expect(screen.queryByText(TEXT)).toBeNull();
    });

    it('stays away when the backend cannot say, or a new chat has Internet off', async () => {
        offer.mockRejectedValue(new Error('down'));
        render(<FeedbackPrompt />);
        await fail('error with no backend');
        useChatStore.setState({ currentSessionId: null, draftInternet: false });
        await fail('error in a new chat');
        expect(offer).toHaveBeenCalledTimes(1);
        expect(screen.queryByText(TEXT)).toBeNull();
    });

    it('saves "Don’t show this on errors", and says when it could not', async () => {
        render(<FeedbackPrompt />);
        await fail('noisy error');
        save.mockRejectedValueOnce(new Error('disk is read-only'));
        await press('Don’t show this on errors');
        expect(screen.getByRole('status')).toHaveTextContent('disk is read-only');
        await press('Don’t show this on errors');
        expect(save).toHaveBeenLastCalledWith({ feedback_after_errors: false });
        expect(screen.queryByText(TEXT)).toBeNull();
    });
});

describe('unexpected errors', () => {
    const heard = vi.fn();
    let stop = () => {};
    let unwatch = () => {};
    beforeEach(() => { stop = onUnexpected(heard); unwatch = watchWindowErrors(); });
    afterEach(() => { stop(); unwatch(); });
    const reject = (reason: unknown) => window.dispatchEvent(Object.assign(new Event('unhandledrejection'), { reason }));

    it('hears a crash nothing caught', () => {
        window.dispatchEvent(new ErrorEvent('error', { error: new TypeError('x is undefined') }));
        reject(new RangeError('bad index'));
        expect(heard).toHaveBeenCalledTimes(2);
        expect(heard.mock.calls[0][0].text).toContain('x is undefined');
    });

    it('ignores failed or cancelled requests and errors with nothing to report', () => {
        const dropped = new Error('socket closed');
        markExplained(dropped);
        for (const reason of [
            new ApiError('No credit', 402, 'No credit', null), new DOMException('stopped', 'AbortError'),
            new TypeError('Failed to fetch'), dropped, 'text', undefined,
        ]) reject(reason);
        window.dispatchEvent(new ErrorEvent('error', { message: 'ResizeObserver loop completed' }));
        expect(heard).not.toHaveBeenCalled();
    });

    it('keeps an error from before anything listened', () => {
        stop();
        reportUnexpected('app crashed');
        stop = onUnexpected(heard);
        expect(heard).toHaveBeenCalledExactlyOnceWith({ key: 'app crashed', text: 'app crashed' });
    });
});
