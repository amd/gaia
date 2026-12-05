// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../services/api';
import * as feedbackApi from '../../services/feedbackApi';
import { useChatStore } from '../../stores/chatStore';
import { useFeedbackStore } from '../../stores/feedbackStore';
import type { FeedbackPreview } from '../../types/api.gen';
import { FeedbackDialog, MAX_FEEDBACK, PREVIEW_DELAY_MS } from '../FeedbackDialog';

vi.mock('../../services/feedbackApi', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../services/feedbackApi')>();
    return { ...actual, sendFeedback: vi.fn(), previewFeedback: vi.fn() };
});
const mocked = vi.mocked(feedbackApi);

const EMPTY = { message: '', kind: null, email: '', includeChat: false, chatId: null, includeLogs: false, includeSystem: false };
const open = (sessionId: string | null = null) => {
    act(() => {
        useChatStore.setState({ currentSessionId: sessionId, locale: 'en' });
        useFeedbackStore.setState({ open: true, prompted: false, error: null, draft: EMPTY });
    });
    return render(<FeedbackDialog />);
};
const box = () => screen.getByRole('textbox', { name: 'Your feedback' });
const sendBtn = () => screen.getByRole('button', { name: 'Send' });
const check = (name: RegExp | string) => screen.getByRole('checkbox', { name });
const type = (text: string) => fireEvent.change(box(), { target: { value: text } });
const preview = (payload: Record<string, unknown>, token: string | null = 'tok-1'): FeedbackPreview =>
    ({ destination: 'https://amd-gaia.ai/api/feedback', payload, token });
/** Open "See exactly what's sent" and let the debounced preview land. */
const seeWhatsSent = async () => {
    fireEvent.click(screen.getByRole('button', { name: 'See exactly what’s sent' }));
    await act(async () => { await vi.advanceTimersByTimeAsync(PREVIEW_DELAY_MS + 10); });
};

beforeEach(() => { vi.clearAllMocks(); vi.useFakeTimers({ shouldAdvanceTime: true }); });
afterEach(() => { vi.useRealTimers(); act(() => useFeedbackStore.setState({ open: false })); });

describe('FeedbackDialog', () => {
    it('stays shut until something opens it', () => {
        render(<FeedbackDialog />);
        expect(screen.queryByRole('dialog')).toBeNull();
    });

    it('offers email for issues, ideas or working together, opening the mail app', () => {
        open();
        expect(screen.getByRole('link', { name: 'Email gaia@amd.com' })).toHaveAttribute('href', 'mailto:gaia@amd.com');
    });

    it('sends nothing until there is a message', () => {
        open();
        expect(sendBtn()).toBeDisabled();
        type('   ');
        expect(sendBtn()).toBeDisabled();
        type('It froze');
        expect(sendBtn()).toBeEnabled();
    });

    it('attaches nothing personal unless ticked', async () => {
        mocked.sendFeedback.mockResolvedValue({ id: 1, duplicate: false });
        open('s-1');
        for (const name of [/Include this chat/, 'Include recent logs', 'Include PC specs and settings']) expect(check(name)).not.toBeChecked();
        type('Just words');
        await act(async () => { fireEvent.click(sendBtn()); });
        expect(mocked.sendFeedback).toHaveBeenCalledWith(expect.objectContaining({
            include_transcript: false, include_logs: false, include_system: false, email: null, error: null,
        }));
    });

    it('sends the message, kind and email, says thanks with the reference, and clears the draft', async () => {
        mocked.sendFeedback.mockResolvedValue({ id: 42, duplicate: false });
        open();
        fireEvent.click(screen.getByRole('button', { name: 'Bug' }));
        type('The answer stopped halfway');
        fireEvent.change(screen.getByRole('textbox', { name: /Email/ }), { target: { value: ' me@example.com ' } });
        await act(async () => { fireEvent.click(sendBtn()); });
        expect(mocked.sendFeedback).toHaveBeenCalledWith(expect.objectContaining({
            message: 'The answer stopped halfway', kind: 'bug', email: 'me@example.com', session_id: null, locale: 'en',
        }));
        expect(await screen.findByText('Thanks! The GAIA team has your feedback.')).toBeInTheDocument();
        expect(screen.getByText('#42')).toBeInTheDocument();
        expect(screen.getByText('Mention it if you write to gaia@amd.com.')).toBeInTheDocument();
        // A fresh draft: no message, and no email kept to be sent by default next time.
        expect(useFeedbackStore.getState().draft).toEqual(EMPTY);
    });

    it('keeps the text and says why when sending fails', async () => {
        mocked.sendFeedback.mockRejectedValue(new Error('Something odd'));
        open();
        type('Keep me');
        await act(async () => { fireEvent.click(sendBtn()); });
        expect(await screen.findByRole('alert')).toHaveTextContent('Not sent: Something odd');
        expect(box()).toHaveValue('Keep me');
        expect(sendBtn()).toBeEnabled();
    });

    it('says a rate limit in plain words', async () => {
        mocked.sendFeedback.mockRejectedValue(new ApiError('x', 429, 'Not sent: Too much feedback', null));
        open();
        type('Again');
        await act(async () => { fireEvent.click(sendBtn()); });
        expect(await screen.findByRole('alert')).toHaveTextContent('You’ve sent a lot of feedback just now. Try again in a few minutes.');
    });

    it('keeps a draft when closed by mistake', () => {
        const { unmount } = open();
        type('Half written');
        fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
        expect(screen.queryByRole('dialog')).toBeNull();
        unmount();
        act(() => useFeedbackStore.getState().show());
        render(<FeedbackDialog />);
        expect(box()).toHaveValue('Half written');
    });

    it('offers the chat only when one is open, and sends it only when ticked', async () => {
        mocked.sendFeedback.mockResolvedValue({ id: 7, duplicate: false });
        const { unmount } = open(null);
        expect(screen.queryByRole('checkbox', { name: /Include this chat/ })).toBeNull();
        unmount();
        open('s-1');
        fireEvent.click(check(/Include this chat/));
        type('See the chat');
        await act(async () => { fireEvent.click(sendBtn()); });
        expect(mocked.sendFeedback).toHaveBeenCalledWith(expect.objectContaining({ session_id: 's-1', include_transcript: true }));
    });

    it('never carries a ticked chat over to a different chat', async () => {
        mocked.sendFeedback.mockResolvedValue({ id: 8, duplicate: false });
        const { unmount } = open('chat-a');
        fireEvent.click(check(/Include this chat/));
        fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
        unmount();
        act(() => { useChatStore.setState({ currentSessionId: 'chat-b' }); useFeedbackStore.getState().show(); });
        render(<FeedbackDialog />);
        expect(check(/Include this chat/)).not.toBeChecked();
        type('About chat B');
        await act(async () => { fireEvent.click(sendBtn()); });
        expect(mocked.sendFeedback).toHaveBeenCalledWith(expect.objectContaining({ session_id: 'chat-b', include_transcript: false }));
    });

    it('says a paused intake is paused, not a network problem', async () => {
        mocked.sendFeedback.mockRejectedValue(new ApiError('x', 503, 'Not sent: Feedback is paused for today', null));
        open();
        type('Later then');
        await act(async () => { fireEvent.click(sendBtn()); });
        expect(await screen.findByRole('alert')).toHaveTextContent('Feedback is paused right now. Try again later, or email gaia@amd.com.');
    });

    it('sends with Ctrl+Enter', async () => {
        mocked.sendFeedback.mockResolvedValue({ id: 1, duplicate: false });
        open();
        type('Quick one');
        await act(async () => { fireEvent.keyDown(box(), { key: 'Enter', ctrlKey: true }); });
        expect(mocked.sendFeedback).toHaveBeenCalledTimes(1);
    });

    it('refuses a message over the limit and shows the count', () => {
        open();
        type('x'.repeat(MAX_FEEDBACK + 1));
        expect(sendBtn()).toBeDisabled();
        expect(box()).toHaveAttribute('aria-invalid', 'true');
        expect(screen.getByText(`${(MAX_FEEDBACK + 1).toLocaleString()} / ${MAX_FEEDBACK.toLocaleString()}`)).toBeInTheDocument();
    });

    describe('See exactly what’s sent', () => {
        it('shows the whole submission: the redacted message, kind, email, details and every attachment', async () => {
            mocked.previewFeedback.mockResolvedValue(preview({
                message: 'My key [redacted] leaked',
                kind: 'bug',
                email: 'me@example.com',
                meta: { app_version: '0.27.1', os: 'Windows 10.0.26200', model: 'Gemma-4-E4B-it-GGUF', locale: null },
                transcript: '--- user\nhello',
                system: 'PC\n- Memory: 64 GB',
                logs: 'Error shown:\nBoom',
            }));
            open('s-1');
            type('My key sk-abc leaked');
            await seeWhatsSent();
            expect(screen.getByText('https://amd-gaia.ai/api/feedback')).toBeInTheDocument();
            expect(screen.getByRole('region', { name: 'Message' })).toHaveTextContent('My key [redacted] leaked');
            expect(screen.getByText('me@example.com')).toBeInTheDocument();
            expect(screen.getByText('0.27.1')).toBeInTheDocument();
            expect(screen.queryByText('Language')).toBeNull();
            expect(screen.getByRole('region', { name: 'Chat' })).toHaveTextContent('--- user');
            expect(screen.getByRole('region', { name: 'PC specs and settings' })).toHaveTextContent('Memory: 64 GB');
            expect(screen.getByRole('region', { name: 'Logs' })).toHaveTextContent('Boom');
            expect(screen.getByText(/Anything attached is deleted there after 90 days/)).toBeInTheDocument();
        });

        it('asks for a preview of exactly the current choices', async () => {
            mocked.previewFeedback.mockResolvedValue(preview({ message: 'x', meta: {} }));
            open('s-1');
            type('x');
            fireEvent.click(check('Include PC specs and settings'));
            await seeWhatsSent();
            expect(mocked.previewFeedback).toHaveBeenLastCalledWith(expect.objectContaining({
                message: 'x', include_system: true, include_logs: false, include_transcript: false,
            }));
        });

        it('sends the previewed snapshot itself, so what was shown is what goes', async () => {
            mocked.previewFeedback.mockResolvedValue(preview({ message: 'Shown', meta: {} }, 'tok-9'));
            mocked.sendFeedback.mockResolvedValue({ id: 3, duplicate: false });
            open();
            type('Shown');
            await seeWhatsSent();
            await act(async () => { fireEvent.click(sendBtn()); });
            expect(mocked.sendFeedback).toHaveBeenCalledWith(expect.objectContaining({ preview_token: 'tok-9' }));
        });

        it('holds Send while the preview catches up with an edit, then sends the new snapshot', async () => {
            mocked.previewFeedback
                .mockResolvedValueOnce(preview({ message: 'First', meta: {} }, 'tok-old'))
                .mockResolvedValueOnce(preview({ message: 'First, edited', meta: {} }, 'tok-new'));
            mocked.sendFeedback.mockResolvedValue({ id: 4, duplicate: false });
            open();
            type('First');
            await seeWhatsSent();
            type('First, edited');
            expect(sendBtn()).toBeDisabled();
            expect(screen.queryByRole('region', { name: 'Message' })).toBeNull();
            await act(async () => { await vi.advanceTimersByTimeAsync(PREVIEW_DELAY_MS + 10); });
            expect(screen.getByRole('region', { name: 'Message' })).toHaveTextContent('First, edited');
            await act(async () => { fireEvent.click(sendBtn()); });
            expect(mocked.sendFeedback).toHaveBeenCalledWith(expect.objectContaining({ preview_token: 'tok-new' }));
        });

        it('shows a fresh preview when the old one can no longer be sent', async () => {
            mocked.previewFeedback.mockResolvedValue(preview({ message: 'x', meta: {} }, 'tok-1'));
            mocked.sendFeedback.mockRejectedValue(new ApiError('gone', 410, 'That preview is no longer current.', null));
            open();
            type('x');
            await seeWhatsSent();
            await act(async () => { fireEvent.click(sendBtn()); });
            expect(screen.getByRole('alert')).toHaveTextContent('That preview is no longer current. Check what’s sent again, then send.');
            await act(async () => { await vi.advanceTimersByTimeAsync(PREVIEW_DELAY_MS + 10); });
            expect(mocked.previewFeedback).toHaveBeenCalledTimes(2);
        });

        it('holds Send when the preview could not be shown, until the panel is closed', async () => {
            mocked.previewFeedback.mockRejectedValue(new Error('That chat no longer exists'));
            open('s-1');
            type('x');
            await seeWhatsSent();
            await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Couldn’t gather the details: That chat no longer exists'));
            // Nothing goes out unseen while the user is asking to see it.
            expect(sendBtn()).toBeDisabled();
            fireEvent.click(screen.getByRole('button', { name: 'Hide details' }));
            expect(sendBtn()).toBeEnabled();
        });
    });

    describe('Report this', () => {
        const report = (error: string) => {
            act(() => {
                useChatStore.setState({ currentSessionId: null, locale: 'en' });
                useFeedbackStore.setState({ open: false, error: null, draft: EMPTY });
                useFeedbackStore.getState().report(error);
            });
            render(<FeedbackDialog />);
        };

        it('opens as a bug with nothing from the chat in it and nothing ticked', async () => {
            mocked.sendFeedback.mockResolvedValue({ id: 11, duplicate: false });
            report('Model ran out of context\nTraceback line 2');
            expect(screen.getByRole('heading', { name: 'Report this problem' })).toBeInTheDocument();
            expect(screen.getByRole('button', { name: 'Bug' })).toHaveAttribute('aria-pressed', 'true');
            expect(box()).toHaveValue('');
            expect(box()).toHaveAttribute('placeholder', 'What were you doing when it failed?');
            expect(check('Include the full error and logs')).not.toBeChecked();
            expect(check('Include PC specs and settings')).not.toBeChecked();
            expect(sendBtn()).toBeDisabled();
            type('Summarizing a PDF');
            await act(async () => { fireEvent.click(sendBtn()); });
            expect(mocked.sendFeedback).toHaveBeenCalledWith(expect.objectContaining({
                message: 'Summarizing a PDF', kind: 'bug', include_logs: false, include_system: false, error: null,
            }));
        });

        it('sends the full error only with the logs ticked', async () => {
            mocked.sendFeedback.mockResolvedValue({ id: 12, duplicate: false });
            report('Boom\nline 2');
            fireEvent.click(check('Include the full error and logs'));
            type('It broke');
            await act(async () => { fireEvent.click(sendBtn()); });
            expect(mocked.sendFeedback).toHaveBeenCalledWith(expect.objectContaining({ include_logs: true, error: 'Boom\nline 2' }));
        });

        it('keeps a message already being written', () => {
            act(() => useFeedbackStore.setState({ open: false, error: null, draft: { ...EMPTY, message: 'Half written' } }));
            act(() => useFeedbackStore.getState().report('Boom'));
            render(<FeedbackDialog />);
            expect(box()).toHaveValue('Half written');
        });
    });
    describe('adversarial input', () => {
        it('shows the feedback ID and the key hash that go with the report', async () => {
            mocked.previewFeedback.mockResolvedValue(preview({
                message: 'x',
                meta: {},
                feedback_id: '1b4e28ba-2fa1-41d2-883f-0016d3cca427',
                feedback_key: 'a'.repeat(64),
            }));
            open();
            type('x');
            await seeWhatsSent();
            expect(screen.getByText('Feedback ID')).toBeInTheDocument();
            expect(screen.getByText('1b4e28ba-2fa1-41d2-883f-0016d3cca427')).toBeInTheDocument();
            expect(screen.getByText('a'.repeat(64))).toBeInTheDocument();
        });

        it('shows markup in a message or an attachment as text, never as HTML', async () => {
            const hostile = '<img src=x onerror="alert(1)"><script>alert(2)</script>';
            mocked.previewFeedback.mockResolvedValue(preview({ message: hostile, meta: {}, logs: hostile }));
            const { container } = open();
            type(hostile);
            await seeWhatsSent();
            expect(screen.getByRole('region', { name: 'Message' })).toHaveTextContent(hostile);
            expect(document.querySelector('.feedback img, .feedback script')).toBeNull();
            expect(container.ownerDocument.querySelectorAll('img[src="x"]')).toHaveLength(0);
        });

        it('shows the masked key the backend returns, not what was typed', async () => {
            mocked.previewFeedback.mockResolvedValue(preview({ message: 'Key [redacted]', meta: {}, logs: 'auth [redacted] failed' }));
            open();
            type('Key sk-ant-api03-FAKEFAKEFAKEFAKEFAKE1234567890');
            await seeWhatsSent();
            expect(screen.getByRole('region', { name: 'Message' })).toHaveTextContent('Key [redacted]');
            expect(screen.getByRole('region', { name: 'Message' })).not.toHaveTextContent('sk-ant-api03');
            expect(screen.getByRole('region', { name: 'Logs' })).toHaveTextContent('auth [redacted] failed');
        });

        it('counts an emoji or an Arabic letter as one character, as the intake does', () => {
            open();
            type('😀'.repeat(MAX_FEEDBACK));
            expect(sendBtn()).toBeEnabled();
            type('😀'.repeat(MAX_FEEDBACK) + 'ب');
            expect(sendBtn()).toBeDisabled();
        });

        it('keeps the text and says why when the server fails or the PC is offline', async () => {
            mocked.sendFeedback.mockRejectedValue(new ApiError('x', 502, "Couldn't reach amd-gaia.ai to send feedback (ConnectionError). Check the internet connection and try again; nothing was sent.", null));
            open();
            type('مرحبا 🙂');
            await act(async () => { fireEvent.click(sendBtn()); });
            expect(await screen.findByRole('alert')).toHaveTextContent('Couldn’t reach the GAIA team');
            expect(box()).toHaveValue('مرحبا 🙂');
            const refused = 'amd-gaia.ai refused the feedback: message is required';
            mocked.sendFeedback.mockRejectedValue(new ApiError(refused, 400, refused, null));
            await act(async () => { fireEvent.click(sendBtn()); });
            expect(await screen.findByRole('alert')).toHaveTextContent('message is required');
            expect(box()).toHaveValue('مرحبا 🙂');
        });
    });
});
